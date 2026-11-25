"""Freeze per-issuance scores into a compact ledger the read-only API can replay.

The replay endpoint must answer "how were the 36 hits computed" from a clean clone
without the raw archives (tens of MB) or a model retrain. Two policies matter to the
API: the static calibration cutoff and the ACI rate controller.

Two things make this ledger small and order-independent.

1. Only the holdout window is kept. The rolling policies need 14 days of history,
   but neither policy the API exposes does.

2. The ACI threshold is stored per issuance rather than recomputed by the API.
   ACI is a *global* threshold stepped after every single issuance, and 424,392 of
   the 486,044 rows share a timestamp with another station. Replaying therefore
   depends on the order in which same-instant issuances are stepped: sorting by
   `issued_at` alone yields 37 hits, by `issued_at, station` 38, and the legacy
   frame order 36. Freezing `theta` per row removes that dependency - the replay
   computes the same counts whatever order it reads the rows in.

`theta` is recorded to six decimals. Verified that rounding at this precision
leaves both policies at their published counts.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from iem_alert_physical_comparison import cooldown_selection
from iem_online_threshold_replay import aci_thresholds


SCORE_DECIMALS = 6
HOLDOUT_START = "2026-02-15"
HOLDOUT_END = "2026-04-01"

# Published Michigan holdout counts: (tasks, events_hit, verified_false, unverified).
# The export refuses to write a ledger that cannot reproduce them.
EXPECTED = {
    "prior_calibration": (739, 27, 321, 391),
    "alert_rate_aci": (955, 36, 407, 512),
}


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def summarize(frame, cutoff):
    accepted = cooldown_selection(frame, frame["score"], cutoff)
    hits = accepted.loc[accepted.ice.eq(1)].groupby(["station", "first_ice_at"]).ngroups
    return (len(accepted), int(hits), int(accepted.ice.eq(0).sum()),
            int(accepted.ice.isna().sum()))


def write_ledger(frame, path):
    # Explicit line terminator and float format keep the byte stream stable across
    # operating systems. The manifest hashes this file, and a CRLF/LF split would
    # make verification fail on the other platform.
    frame.to_csv(path, index=False, compression="gzip",
                 float_format=f"%.{SCORE_DECIMALS}f", lineterminator="\n",
                 date_format="%Y-%m-%dT%H:%M:%S")


def build_michigan(source, static_cutoff, aci):
    rows = pd.read_csv(source, usecols=["station", "issued_at", "local_thermal", "ice",
                                        "first_ice_at"],
                       parse_dates=["issued_at", "first_ice_at"])
    rows = rows.loc[(rows.issued_at >= HOLDOUT_START) & (rows.issued_at < HOLDOUT_END)].copy()
    rows["score"] = rows["local_thermal"].round(SCORE_DECIMALS)
    # ACI steps one global threshold over the issuances in chronological order. The
    # per-issuance threshold is what a replay actually needs, so it is materialized
    # here instead of being recomputed from a row order the ledger cannot preserve.
    rows["theta"] = aci_thresholds(rows, "local_thermal", static_cutoff,
                                   aci["alert_rate"], aci["gamma"]).round(SCORE_DECIMALS)
    ledger = rows[["station", "issued_at", "score", "theta", "ice", "first_ice_at"]]
    static = summarize(ledger, pd.Series(static_cutoff, index=ledger.index))
    controlled = summarize(ledger, ledger["theta"])
    return ledger, {"prior_calibration": static, "alert_rate_aci": controlled}


def build_indiana(source):
    rows = pd.read_csv(source, usecols=["station", "issued_at", "local_thermal", "ice",
                                        "first_ice_at"],
                       parse_dates=["issued_at", "first_ice_at"])
    rows = rows.loc[rows.issued_at >= HOLDOUT_START].copy()
    rows["score"] = rows["local_thermal"].round(SCORE_DECIMALS)
    # No ACI or rolling threshold was committed for the external holdout; the only
    # policy reported there is the frozen static cutoff.
    rows["theta"] = np.nan
    return rows[["station", "issued_at", "score", "theta", "ice", "first_ice_at"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path,
                        default=Path("artifacts/iem-local-thermal-transfer"))
    parser.add_argument("--budget-policy", type=Path,
                        default=Path("experiments/results/iem-causal-budget-policy"))
    parser.add_argument("--online", type=Path,
                        default=Path("experiments/results/iem-online-threshold"))
    parser.add_argument("--output", type=Path, default=Path("data/replay"))
    parser.add_argument("--model", default="local_thermal")
    args = parser.parse_args()

    budget = pd.read_csv(args.budget_policy / "policy-metrics.csv")
    online_run = json.loads((args.online / "run.json").read_text(encoding="utf-8"))
    static_row = budget.loc[budget.policy.eq("prior_calibration")
                            & budget.model.eq(args.model)].iloc[0]
    static_cutoff = float(static_row["cutoff"])
    aci = online_run["settings"][args.model]["aci"]

    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "model": args.model,
        "holdout": {"start_utc": HOLDOUT_START, "end_utc": HOLDOUT_END},
        "score_decimals": SCORE_DECIMALS,
        "policies": {
            "prior_calibration": {
                "label": "静态固定阈值",
                "cutoff": static_cutoff,
                "rule": "Score above a cutoff frozen from verified calibration negatives; "
                        "one verification per station per 30 minutes.",
            },
            "alert_rate_aci": {
                "label": "在线速率控制（ACI）",
                "theta_start": static_cutoff,
                "gamma": aci["gamma"],
                "target_alert_rate": aci["alert_rate"],
                "cooldown_minutes": 30,
                "rule": "theta <- clip(theta + gamma * ((score > theta) - target_alert_rate), 0, 1) "
                        "after every issuance; the per-issuance theta is stored in the ledger.",
            },
        },
        "datasets": {},
    }

    mi_ledger, measured = build_michigan(
        args.experiment / "predictions.csv.gz", static_cutoff, aci)
    mismatched = {name: {"got": list(values), "expected": list(EXPECTED[name])}
                  for name, values in measured.items() if values != EXPECTED[name]}
    if mismatched:
        raise SystemExit(f"Ledger cannot reproduce the published counts: {mismatched}")
    write_ledger(mi_ledger, args.output / "ledger-mi.csv.gz")

    in_ledger = build_indiana(args.experiment / "transfer-predictions.csv.gz")
    write_ledger(in_ledger, args.output / "ledger-in.csv.gz")

    for name, ledger, check in (("mi", mi_ledger, measured), ("in", in_ledger, None)):
        path = args.output / f"ledger-{name}.csv.gz"
        entry = {
            "file": path.name,
            "sha256": sha256_file(path),
            "rows": int(len(ledger)),
            "stations": int(ledger.station.nunique()),
            "events": int(ledger.loc[ledger.ice.eq(1),
                                     ["station", "first_ice_at"]].drop_duplicates().shape[0]),
            "window_start_utc": ledger.issued_at.min().isoformat(),
            "window_end_utc": ledger.issued_at.max().isoformat(),
        }
        if check:
            entry["replay_check"] = {k: list(v) for k, v in check.items()}
        manifest["datasets"][name] = entry
        print(f"{name}: {entry['rows']} rows, {entry['events']} events, "
              f"sha256 {entry['sha256'][:12]}", flush=True)
    print(f"mi replay check: {measured}", flush=True)

    (args.output / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.output / 'manifest.json'}", flush=True)


if __name__ == "__main__":
    main()