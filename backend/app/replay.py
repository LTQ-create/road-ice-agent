"""Read-only replay of the published ice-warning alert policies.

This module answers a question the live rule engine cannot: how were the headline
counts (739 tasks / 27 hits for the static cutoff, 955 / 36 for the online
controller) computed. It replays frozen per-issuance scores from a compact ledger
that ships with the repository, so a clean clone reproduces them without the raw
archives or a model retrain.

It is deliberately decoupled from `risk_engine.py`. That module is the single
source of the live rule and must stay import-free, clock-free and JSON-only so it
can run verbatim inside an AgentArts code node. This module reads files and is
used only by the read-only replay endpoint. Nothing in the evaluation path calls
it, and it must never be used to make a live risk decision.

Standard library only. The backend environment deliberately does not carry
pandas/numpy (see backend/requirements-lock.txt), and this endpoint must not be
the reason a heavyweight dependency enters the product.

The ACI threshold is stored per issuance in the ledger rather than recomputed
here. ACI steps a single global threshold after every issuance, and most
issuances share a timestamp with other stations, so recomputing would make the
result depend on row order. See scripts/export_replay_ledger.py.
"""

import csv
import gzip
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


COOLDOWN_MINUTES = 30
LEAD_QUANTILES = (0.10, 0.50, 0.90)
DISCLAIMER_ZH = (
    "公开数据离线回放上限，非中国公路实测：移动测温与路面状态由固定站档案记录代理，"
    "提前量相对归档报文时刻计算，未核实窗口是未知结果而非误报。"
)
SOURCE = {
    "mi": {
        "network": "Michigan RWIS",
        "provider": "IEM / NOAA MADIS",
        "url": "https://mesonet.agron.iastate.edu/request/rwis/fe.phtml?network=MI_RWIS",
    },
    "in": {
        "network": "Indiana RWIS",
        "provider": "IEM / NOAA MADIS",
        "url": "https://mesonet.agron.iastate.edu/request/rwis/fe.phtml?network=IN_RWIS",
    },
}


class LedgerUnavailable(RuntimeError):
    """The ledger is missing, unreadable, or does not match its manifest hash."""


@dataclass(frozen=True)
class Issuance:
    station: str
    issued_at: datetime
    score: float | None
    theta: float | None
    ice: int | None
    first_ice_at: datetime | None


@dataclass(frozen=True)
class Dataset:
    key: str
    rows: tuple
    digest: str
    events: int
    stations: int
    issuances: int
    window_start: str
    window_end: str


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _timestamp(text):
    return datetime.fromisoformat(text) if text else None


def _number(text):
    return float(text) if text not in ("", None) else None


def _read_ledger(path):
    """Parse the gzipped ledger into typed rows.

    A blank score means the model had no features for that issuance. Those rows are
    kept rather than dropped: they can never fire, but they still belong to the
    event denominator the published rates are computed against.

    Row order is preserved and used as the tie-break when two issuances share a
    station and timestamp, so the replay is reproducible for a fixed file.
    """
    rows = []
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or ())
        missing = {"station", "issued_at", "score", "ice", "first_ice_at"} - fields
        if missing:
            raise LedgerUnavailable(f"回放账本缺少必要字段：{sorted(missing)}")
        has_theta = "theta" in fields
        for record in reader:
            try:
                rows.append(Issuance(
                    station=record["station"],
                    issued_at=_timestamp(record["issued_at"]),
                    score=_number(record["score"]),
                    theta=_number(record["theta"]) if has_theta else None,
                    ice=None if record["ice"] in ("", None) else int(float(record["ice"])),
                    first_ice_at=_timestamp(record["first_ice_at"]),
                ))
            except (TypeError, ValueError) as error:
                raise LedgerUnavailable("回放账本存在无法解析的行") from error
    return tuple(rows)


def load_dataset(root, key):
    """Load one ledger, verifying it against the manifest before use.

    A hash mismatch is treated as unavailable rather than as a warning: the whole
    point of the endpoint is that its numbers match the published ones.
    """
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise LedgerUnavailable("回放清单 manifest.json 缺失")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = manifest["datasets"][key]
    except (OSError, ValueError, KeyError) as error:
        raise LedgerUnavailable(f"回放清单缺少数据集 {key}") from error
    path = root / entry["file"]
    if not path.exists():
        raise LedgerUnavailable(f"回放账本 {entry['file']} 缺失")
    digest = _sha256(path)
    if digest != entry["sha256"]:
        raise LedgerUnavailable(f"回放账本 {entry['file']} 校验失败")
    try:
        rows = _read_ledger(path)
    except (OSError, EOFError, UnicodeDecodeError) as error:
        raise LedgerUnavailable(f"回放账本 {entry['file']} 无法读取") from error
    return Dataset(
        key=key,
        rows=rows,
        digest=digest,
        events=int(entry.get("events", 0)),
        stations=int(entry.get("stations", 0)),
        issuances=int(entry.get("rows", len(rows))),
        window_start=str(entry.get("window_start_utc", "")),
        window_end=str(entry.get("window_end_utc", "")),
    )


def quantile(ordered, fraction):
    """Linear-interpolated quantile, matching the experiment's pandas default.

    The published lead-time percentiles came from pandas, so the endpoint has to
    interpolate the same way or the numbers would not line up.
    """
    if not ordered:
        return None
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _accept(rows, thresholds):
    """Apply the station cooldown and return the dispatched row indexes.

    Same rule the experiment uses: earliest qualifying issuance wins, and the next
    one for that station must be at least the horizon later.
    """
    horizon = timedelta(minutes=COOLDOWN_MINUTES)
    by_station = defaultdict(list)
    for index, row in enumerate(rows):
        limit = thresholds[index]
        if limit is None or row.score is None or not row.score > limit:
            continue
        by_station[row.station].append(index)
    accepted = []
    for indexes in by_station.values():
        indexes.sort(key=lambda i: (rows[i].issued_at, i))
        next_allowed = None
        for index in indexes:
            issued = rows[index].issued_at
            if next_allowed is None or issued >= next_allowed:
                accepted.append(index)
                next_allowed = issued + horizon
    return accepted


def _measure(rows, thresholds):
    """Count tasks, hits and lead times for one threshold series."""
    accepted = _accept(rows, thresholds)
    hits = set()
    leads = []
    false_tasks = 0
    unverified = 0
    for index in accepted:
        row = rows[index]
        if row.ice == 1:
            key = (row.station, row.first_ice_at)
            if key not in hits:
                hits.add(key)
                leads.append((row.first_ice_at - row.issued_at).total_seconds() / 60)
        elif row.ice == 0:
            false_tasks += 1
        else:
            unverified += 1
    tasks = len(accepted)
    leads.sort()
    result = {
        "tasks": tasks,
        "events_hit": len(hits),
        "verified_false_tasks": false_tasks,
        "unverified_tasks": unverified,
        "task_precision": len(hits) / tasks if tasks else None,
        "detection_rate": None,
        "tasks_per_day": None,
        "lead_minutes": None,
    }
    if hits:
        result["lead_minutes"] = {
            f"p{int(q * 100):02d}": quantile(leads, q) for q in LEAD_QUANTILES
        }
        result["lead_minutes"]["max"] = leads[-1]
    return result


def _window_days(rows):
    if not rows:
        return None
    start = min(row.issued_at for row in rows)
    end = max(row.issued_at for row in rows)
    span = (end - start).total_seconds() / 86400
    return span if span > 0 else None


def _count_events(rows):
    return len({(row.station, row.first_ice_at) for row in rows if row.ice == 1})


def _matched_workload(rows, target_tasks, events, days):
    """Hits a static cutoff reaches when widened to the same dispatch count.

    Bisect the sorted negative scores until the cooldown-selected count stops
    exceeding the controller's count. A tighter cutoff can only remove candidates,
    so the task count is monotone along the sorted scores.
    """
    negatives = sorted({row.score for row in rows if row.ice == 0 and row.score is not None})
    if not negatives:
        return None

    def tasks_at(cutoff):
        return len(_accept(rows, [cutoff] * len(rows)))

    low, high = 0, len(negatives) - 1
    if tasks_at(negatives[low]) <= target_tasks:
        chosen = negatives[low]
    else:
        while high - low > 1:
            middle = (low + high) // 2
            if tasks_at(negatives[middle]) <= target_tasks:
                high = middle
            else:
                low = middle
        chosen = negatives[high]

    result = _measure(rows, [chosen] * len(rows))
    hits = result["events_hit"]
    return {
        "note": "静态阈值放宽到与在线控制器相同的任务量后达到的命中数；"
                "差值越小，说明命中增量越主要来自工作量而非自适应机制。",
        "static_cutoff": chosen,
        "tasks": result["tasks"],
        "events_hit": hits,
        "task_precision": result["task_precision"],
        "detection_rate": hits / events if events else None,
        "tasks_per_day": result["tasks"] / days if days else None,
    }


def build_response(dataset, manifest, include_controller=True):
    """Assemble the read-only payload for one dataset.

    `dataset=in` has no committed controller threshold and no matched-workload
    comparison, so those keys are present but null. Returning null rather than
    omitting them keeps the shape stable for the frontend.
    """
    rows = dataset.rows
    days = _window_days(rows)
    events = _count_events(rows)
    static_policy = manifest["policies"]["prior_calibration"]

    baseline = _measure(rows, [static_policy["cutoff"]] * len(rows))
    baseline["detection_rate"] = baseline["events_hit"] / events if events else None
    baseline["tasks_per_day"] = (
        baseline["tasks"] / days if days and baseline["tasks"] else None)

    controller = None
    matched = None
    if include_controller and any(row.theta is not None for row in rows):
        controller = _measure(rows, [row.theta for row in rows])
        controller["detection_rate"] = (
            controller["events_hit"] / events if events else None)
        controller["tasks_per_day"] = (
            controller["tasks"] / days if days and controller["tasks"] else None)
        # A plain cutoff widened to the controller's dispatch count isolates how much
        # of the hit difference comes from the larger workload rather than adaptation.
        matched = _matched_workload(rows, controller["tasks"], events, days)

    return {
        "simulated": True,
        "data_mode": "offline_replay",
        "dataset": dataset.key,
        "source": {
            **SOURCE[dataset.key],
            "window_start_utc": dataset.window_start,
            "window_end_utc": dataset.window_end,
            "window_days": round(days, 4) if days else None,
            "issuances": dataset.issuances,
            "stations": dataset.stations,
            "events": events,
        },
        "ledger_sha256": dataset.digest,
        "baseline": {
            "id": "prior_calibration",
            "label": static_policy["label"],
            "rule": static_policy["rule"],
            "parameters": {
                "cutoff": static_policy["cutoff"],
                "cooldown_minutes": COOLDOWN_MINUTES,
            },
            "metrics": baseline,
        },
        "controller": None if controller is None else {
            "id": "alert_rate_aci",
            "label": manifest["policies"]["alert_rate_aci"]["label"],
            "rule": manifest["policies"]["alert_rate_aci"]["rule"],
            "parameters": {
                "theta_start": manifest["policies"]["alert_rate_aci"]["theta_start"],
                "gamma": manifest["policies"]["alert_rate_aci"]["gamma"],
                "target_alert_rate":
                    manifest["policies"]["alert_rate_aci"]["target_alert_rate"],
                "cooldown_minutes": COOLDOWN_MINUTES,
            },
            "metrics": controller,
        },
        "matched_workload_static": matched,
        "disclaimer": {"zh": DISCLAIMER_ZH, "must_show_in_ui": True},
    }