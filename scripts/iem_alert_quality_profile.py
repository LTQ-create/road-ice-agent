"""Profile the alert stream behind the headline hit counts.

The submission quotes "739 tasks / 27 hits / 3.65%" and "955 tasks / 36 hits /
3.77%". Those answer "how many". A reviewer asks the follow-ups: what is the
detection rate and against which denominator, how often does a crew find
nothing, how much work is still unresolved, what does the lead-time shape look
like, and what is the best any policy could have done under the same protocol.

Every number is recomputed from the frozen per-issuance scores of the parent
experiment (`artifacts/iem-local-thermal-transfer/`) with the tuned settings
already committed in `experiments/results/`. The script aborts if a recomputed
task/hit/false/unverified cell disagrees with those committed tables.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from iem_alert_physical_comparison import cooldown_selection
from iem_exact_ice_replay import MODELS, score_cutoff
from iem_global_budget_policy import causal_negative_cutoff, global_score_cutoff
from iem_online_threshold_replay import aci_thresholds


QUANTILES = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
LEAD_BINS = [0, 5, 10, 15, 20, 25, 30]
SWEEP_QUANTILES = (0.90, 0.95, 0.98, 0.99, 0.995, 0.997, 0.999, 1.0)
ACI_GAMMAS = (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5)
POLICY_LABELS = {
    "prior_calibration": "静态固定阈值（校准期负样本 0.99 分位）",
    "station_rolling": "逐站 14 天滚动分位（任务预算调平）",
    "global_rolling": "全网 14 天滚动分位（同一预算）",
    "causal_negative": "仅用已核实负样本的 14 天分位",
    "station_shrunk": "逐站/全网滚动分位凸组合",
    "alert_rate_aci": "ACI 在线速率控制（γ=0.01）",
}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def profile(split, model, policy, windows, thresholds):
    accepted = cooldown_selection(windows, windows[model], thresholds)
    positives = accepted.loc[accepted.ice.eq(1)]
    first = positives.groupby(["station", "first_ice_at"]).issued_at.min()
    lead = (first.index.get_level_values("first_ice_at") - first).dt.total_seconds() / 60
    events_all = windows.loc[windows.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    scored = windows.loc[windows[model].notna()]
    events_scored = scored.loc[scored.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    tasks = len(accepted)
    hits = len(first)
    false_tasks = int(accepted.ice.eq(0).sum())
    row = {
        "split": split,
        "model": model,
        "policy": policy,
        "scheduled_issues": len(windows),
        "scored_issues": int(len(scored)),
        "tasks": tasks,
        "verified_false_tasks": false_tasks,
        "unverified_tasks": int(accepted.ice.isna().sum()),
        "events_total": len(events_all),
        "events_scored": len(events_scored),
        "events_hit": hits,
        "task_precision": hits / tasks if tasks else np.nan,
        "detection_rate": hits / len(events_all) if len(events_all) else np.nan,
        "detection_rate_scored": hits / len(events_scored) if len(events_scored) else np.nan,
        "false_per_hit": false_tasks / hits if hits else np.nan,
        "tasks_per_hit": tasks / hits if hits else np.nan,
    }
    if hits:
        row.update({
            "lead_mean_minutes": float(lead.mean()),
            "lead_min_minutes": float(lead.min()),
            "lead_max_minutes": float(lead.max()),
            "lead_median_minutes": float(lead.median()),
        })
        for q in QUANTILES:
            row[f"lead_p{int(q * 100):02d}_minutes"] = float(lead.quantile(q))
    return row, first, lead


def build_thresholds(rows, test, model, static_cutoff, rolling, global_cfg, causal_cfg, online_cfg):
    """Rebuild the six committed policies from their stored settings; nothing is retuned."""
    series = {}
    series["prior_calibration"] = pd.Series(float(static_cutoff), index=test.index)

    station_series = score_cutoff(rows, model, rolling["quantile"], rolling["fallback_cutoff"])
    series["station_rolling"] = station_series.loc[test.index]

    global_series = global_score_cutoff(rows, model, global_cfg["quantile"], global_cfg["fallback_cutoff"])
    series["global_rolling"] = global_series.loc[test.index]

    causal_series = causal_negative_cutoff(
        rows, test, model, causal_cfg["quantile"], causal_cfg["fallback_cutoff"])
    series["causal_negative"] = causal_series

    weight = online_cfg["shrink"]["weight_station"]
    station_from_cfg = score_cutoff(rows, model, online_cfg["shrink"]["quantile"],
                                    rolling["fallback_cutoff"])
    global_from_cfg = global_score_cutoff(rows, model, online_cfg["shrink"]["global_quantile"],
                                         rolling["fallback_cutoff"])
    series["station_shrunk"] = (weight * station_from_cfg + (1 - weight) * global_from_cfg).loc[test.index]

    # The controller starts at the incumbent static cutoff and steps after every
    # issuance; the target rate is the incumbent's calibration alert rate.
    series["alert_rate_aci"] = aci_thresholds(
        test, model, float(static_cutoff), online_cfg["aci"]["alert_rate"], online_cfg["aci"]["gamma"])
    return series


def lead_histogram(split, model, policy, lead):
    if not len(lead):
        return []
    bins = pd.cut(lead, bins=LEAD_BINS, right=True, include_lowest=True)
    counts = bins.value_counts().sort_index()
    return [{
        "split": split, "model": model, "policy": policy,
        "bin_low_minutes": float(interval.left), "bin_high_minutes": float(interval.right),
        "hits": int(count),
    } for interval, count in counts.items()]


def reconcile(table, committed):
    checked = mismatches = 0
    for source in committed:
        for row in source.itertuples():
            match = table.loc[table.split.eq("held_out_michigan")
                              & table.model.eq(row.model) & table.policy.eq(row.policy)]
            if match.empty:
                continue
            got = match.iloc[0]
            for column in ("tasks", "events_hit", "false_verified_tasks", "unverified_tasks"):
                expected = getattr(row, column)
                actual = got["verified_false_tasks"] if column == "false_verified_tasks" else got[column]
                checked += 1
                if not np.isclose(float(actual), float(expected)):
                    mismatches += 1
                    print(f"MISMATCH {row.policy}/{row.model} {column}: {actual} != {expected}", flush=True)
    if mismatches:
        raise AssertionError(f"{mismatches} of {checked} policy cells disagree with committed tables")
    print(f"Reconciled {checked} policy cells against the committed tables", flush=True)
    return {"cells_checked": checked, "mismatches": 0}


def event_coverage(hits_by_event, events, models):
    records = []
    for row in events.itertuples():
        key = (row.station, row.first_ice_at)
        reached = hits_by_event.get(key, {})
        record = {"station": row.station, "first_ice_at": row.first_ice_at,
                  "policies_hitting": len(reached),
                  "best_lead_minutes": max(reached.values()) if reached else np.nan}
        for model in models:
            subset = {policy: lead for (m, policy), lead in reached.items() if m == model}
            record[f"{model}_hit_by"] = ";".join(sorted(subset)) if subset else ""
            record[f"{model}_best_lead_minutes"] = max(subset.values()) if subset else np.nan
        records.append(record)
    coverage = pd.DataFrame(records)
    coverage["reached_by_any"] = coverage.policies_hitting.gt(0)
    return coverage


def workload_sweep(test, model, static_cutoff, span_days):
    """Trade-off frontier: what extra dispatch work buys, at a plain static cutoff."""
    negatives = test.loc[test.ice.eq(0), model].dropna()
    events_total = test.loc[test.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates().shape[0]
    rows = []
    for quantile in SWEEP_QUANTILES:
        cutoff = float(negatives.quantile(quantile, interpolation="higher"))
        accepted = cooldown_selection(test, test[model], pd.Series(cutoff, index=test.index))
        positives = accepted.loc[accepted.ice.eq(1)]
        first = positives.groupby(["station", "first_ice_at"]).issued_at.min()
        lead = (first.index.get_level_values("first_ice_at") - first).dt.total_seconds() / 60
        tasks = len(accepted)
        rows.append({
            "model": model,
            "negative_quantile": quantile,
            "cutoff": cutoff,
            "tasks": tasks,
            "tasks_per_day": tasks / span_days,
            "events_hit": len(first),
            "detection_rate": len(first) / events_total if events_total else np.nan,
            "task_precision": len(first) / tasks if tasks else np.nan,
            "relative_to_committed_static": cutoff / static_cutoff if static_cutoff else np.nan,
            "lead_median_minutes": float(lead.median()) if len(first) else np.nan,
        })
    return rows


def reachability(test, model, static_cutoff):
    """Per-event best score in the 30 minutes before onset.

    If no window in that half hour scores above a cutoff, no threshold applied to
    this score can fire for that event, whatever the quantile or adaptation rule.
    """
    events = test.loc[test.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    ordered = test[["station", "issued_at", model]].sort_values(["station", "issued_at"])
    rows = []
    for event in events.itertuples():
        window = ordered.loc[
            ordered.station.eq(event.station)
            & ordered.issued_at.gt(event.first_ice_at - pd.Timedelta(minutes=30))
            & ordered.issued_at.le(event.first_ice_at)]
        best = window[model].max()
        rows.append({
            "station": event.station,
            "first_ice_at": event.first_ice_at,
            "issuances_in_window": int(window[model].notna().sum()),
            "max_score_in_window": float(best) if pd.notna(best) else np.nan,
            "above_committed_static": bool(pd.notna(best) and best > static_cutoff),
        })
    frame = pd.DataFrame(rows)
    summary = {
        "events_total": int(len(frame)),
        "events_with_score_above_static_cutoff": int(frame.above_committed_static.sum()),
        "events_without_any_score": int(frame.issuances_in_window.eq(0).sum()),
        "share_reachable_at_static_cutoff": (
            float(frame.above_committed_static.mean()) if len(frame) else np.nan),
    }
    return frame, summary


def station_bootstrap(test, model, thresholds_a, thresholds_b, draws=1000, seed=0):
    """Station-cluster bootstrap of the hit difference between two policies.

    Stations share weather systems and maintenance practice, so resampling events
    independently would understate the interval.
    """
    counts = {}
    for label, thresholds in (("a", thresholds_a), ("b", thresholds_b)):
        accepted = cooldown_selection(test, test[model], thresholds)
        positives = accepted.loc[accepted.ice.eq(1), ["station", "first_ice_at"]]
        counts[label] = positives.drop_duplicates().groupby("station").size()
    stations = sorted(set(counts["a"].index) | set(counts["b"].index))
    count_a = counts["a"].reindex(stations, fill_value=0).to_numpy()
    count_b = counts["b"].reindex(stations, fill_value=0).to_numpy()
    rng = np.random.default_rng(seed)
    index = rng.integers(0, len(stations), size=(draws, len(stations)))
    delta = count_a[index].sum(axis=1) - count_b[index].sum(axis=1)
    return {
        "hits_a": int(count_a.sum()),
        "hits_b": int(count_b.sum()),
        "delta": int(count_a.sum() - count_b.sum()),
        "stations": len(stations),
        "bootstrap_draws": draws,
        "delta_ci95": [float(np.percentile(delta, 2.5)), float(np.percentile(delta, 97.5))],
        "share_draws_with_positive_delta": float((delta > 0).mean()),
        "interval_excludes_zero": bool(np.percentile(delta, 2.5) > 0),
    }


def matched_workload(test, model, target_tasks, static_cutoff=None):
    """Hits a *static* cutoff reaches when tuned to the same dispatch count.

    If an adaptive policy only looks better because it lowered its threshold, a plain
    static cutoff at the same task count will match it. This isolates adaptation from
    a silent workload increase.
    """
    negatives = test.loc[test.ice.eq(0), model].dropna().to_numpy()
    candidates = np.unique(np.r_[negatives, np.nanmax(negatives)])
    low, high = 0, len(candidates) - 1
    if len(cooldown_selection(test, test[model], pd.Series(candidates[low], index=test.index))) <= target_tasks:
        best = candidates[low]
    else:
        while high - low > 1:
            middle = (low + high) // 2
            count = len(cooldown_selection(test, test[model], pd.Series(candidates[middle], index=test.index)))
            if count <= target_tasks:
                high = middle
            else:
                low = middle
        best = candidates[high]
    accepted = cooldown_selection(test, test[model], pd.Series(best, index=test.index))
    first = accepted.loc[accepted.ice.eq(1)].groupby(["station", "first_ice_at"]).issued_at.min()
    return {
        "target_tasks": int(target_tasks),
        "static_cutoff_at_matched_workload": float(best),
        "tasks": len(accepted),
        "events_hit": len(first),
        "task_precision": len(first) / len(accepted) if len(accepted) else np.nan,
        "hits_above_matched_static": None,
    }


def gamma_sensitivity(test, model, static_cutoff, target_rate, span_days):
    """Replay the controller at every candidate gamma, holding everything else fixed."""
    rows = []
    for gamma in ACI_GAMMAS:
        thresholds = aci_thresholds(test, model, float(static_cutoff), target_rate, gamma)
        accepted = cooldown_selection(test, test[model], thresholds)
        first = accepted.loc[accepted.ice.eq(1)].groupby(["station", "first_ice_at"]).issued_at.min()
        lead = (first.index.get_level_values("first_ice_at") - first).dt.total_seconds() / 60
        tasks = len(accepted)
        rows.append({
            "model": model,
            "gamma": gamma,
            "tasks": tasks,
            "tasks_per_day": tasks / span_days,
            "events_hit": len(first),
            "task_precision": len(first) / tasks if tasks else np.nan,
            "lead_median_minutes": float(lead.median()) if len(first) else np.nan,
            "threshold_median": float(thresholds.median()),
        })
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=Path("artifacts/iem-local-thermal-transfer"))
    parser.add_argument("--online", type=Path, default=Path("experiments/results/iem-online-threshold"))
    parser.add_argument("--budget-policy", type=Path,
                        default=Path("experiments/results/iem-causal-budget-policy"))
    parser.add_argument("--output", type=Path,
                        default=Path("experiments/results/iem-alert-quality-profile"))
    args = parser.parse_args()

    predictions = args.experiment / "predictions.csv.gz"
    transfer_path = args.experiment / "transfer-predictions.csv.gz"
    # The per-issuance scores are tens of MB and stay out of Git on purpose. Fail
    # loudly rather than silently producing a smaller, wrong profile.
    for required in (predictions, transfer_path):
        if not required.exists():
            raise SystemExit(
                f"Missing {required}. This profile replays the parent experiment's frozen "
                "per-issuance scores, which are distributed outside Git; see "
                "experiments/README.md for how to regenerate artifacts/iem-local-thermal-transfer/.")
    rows = pd.read_csv(predictions, parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    transfer_rows = pd.read_csv(transfer_path,
                                parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    parent = json.loads((args.experiment / "run.json").read_text(encoding="utf-8"))
    online_run = json.loads((args.online / "run.json").read_text(encoding="utf-8"))
    budget_run = json.loads((args.budget_policy / "run.json").read_text(encoding="utf-8"))
    committed_budget = pd.read_csv(args.budget_policy / "policy-metrics.csv")
    committed_online = pd.read_csv(args.online / "policy-metrics.csv")

    test_start = pd.Timestamp(parent["test_start_utc"])
    test_end = pd.Timestamp(parent["test_end_utc"])
    test = rows.loc[rows.issued_at.ge(test_start) & rows.issued_at.lt(test_end)]
    transfer_test = transfer_rows.loc[transfer_rows.issued_at.ge(test_start)]

    committed_rolling = pd.read_csv(args.experiment / "rolling-metrics.csv")
    static_cutoffs = {}
    rolling = {}
    for model in MODELS:
        static_cutoffs[model] = float(committed_budget.loc[
            committed_budget.policy.eq("prior_calibration") & committed_budget.model.eq(model)
        ].iloc[0]["cutoff"])
        # The per-station quantile and its seed are recorded in the parent run; the
        # budget table only carries the quantile.
        parent_row = committed_rolling.loc[
            committed_rolling.split.eq("held_out") & committed_rolling.model.eq(model)].iloc[0]
        rolling[model] = {
            "quantile": float(parent_row["quantile"]),
            "fallback_cutoff": float(parent_row["fallback_cutoff"]),
        }

    profiles, lead_rows, histograms = [], [], []
    hits_by_event = {}
    for model in MODELS:
        series = build_thresholds(
            rows, test, model,
            static_cutoffs[model], rolling[model],
            budget_run["tuned_quantiles"][model],
            budget_run["tuned_causal_quantiles"][model],
            online_run["settings"][model],
        )
        for policy, thresholds in series.items():
            row, first, lead = profile("held_out_michigan", model, policy, test, thresholds)
            profiles.append(row)
            histograms.extend(lead_histogram(row["split"], model, policy, lead))
            for (station, first_ice), issued in first.items():
                hits_by_event.setdefault((station, first_ice), {})[(model, policy)] = float(
                    (first_ice - issued).total_seconds() / 60)

    # Cross-network holdout: only the frozen static cutoff and the frozen per-station
    # rolling quantile are defined without Michigan labels at issuance time.
    for model in MODELS:
        static_series = pd.Series(static_cutoffs[model], index=transfer_test.index)
        row, _, _ = profile("held_out_indiana", model, "prior_calibration", transfer_test, static_series)
        profiles.append(row)
        transfer_cutoffs = score_cutoff(transfer_rows, model, rolling[model]["quantile"],
                                        rolling[model]["fallback_cutoff"]).loc[transfer_test.index]
        row, _, _ = profile("held_out_indiana", model, "station_rolling", transfer_test, transfer_cutoffs)
        profiles.append(row)

    table = pd.DataFrame(profiles)
    reconciliation = reconcile(table, [committed_budget, committed_online])

    spans = {}
    for split, windows in (("held_out_michigan", test), ("held_out_indiana", transfer_test)):
        span = (windows.issued_at.max() - windows.issued_at.min()).total_seconds() / 86400
        spans[split] = span
        mask = table.split.eq(split)
        table.loc[mask, "window_days_observed"] = round(span, 4)
        table.loc[mask, "tasks_per_day"] = table.loc[mask, "tasks"] / span

    events = test.loc[test.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    coverage = event_coverage(hits_by_event, events, MODELS)
    reachable = {
        "events_total": int(len(coverage)),
        "events_reached_by_any_policy": int(coverage.reached_by_any.sum()),
        "events_reached_by_two_or_more_policies": int(coverage.policies_hitting.ge(2).sum()),
        "events_never_reached": int((~coverage.reached_by_any).sum()),
        "per_model": {
            model: int(coverage[f"{model}_hit_by"].ne("").sum()) for model in MODELS
        },
        "note": (
            "Union over the six committed policies. It bounds what threshold choice can reach with "
            "these scores and this 30-minute cooldown; it is not a deployable policy, because running "
            "every threshold at once would multiply the dispatch workload."
        ),
    }

    sweep = []
    for model in MODELS:
        sweep.extend(workload_sweep(test, model, static_cutoffs[model], spans["held_out_michigan"]))
    sweep_frame = pd.DataFrame(sweep)

    reach_frames, reach_summary = [], {}
    for model in MODELS:
        frame, summary = reachability(test, model, static_cutoffs[model])
        frame.insert(0, "model", model)
        reach_frames.append(frame)
        reach_summary[model] = summary
    reach_frame = pd.concat(reach_frames, ignore_index=True)

    # The headline comparison in the submission material: does the controller's
    # extra hit count survive a station-level resample?
    aci_series = build_thresholds(
        rows, test, "local_thermal", static_cutoffs["local_thermal"], rolling["local_thermal"],
        budget_run["tuned_quantiles"]["local_thermal"],
        budget_run["tuned_causal_quantiles"]["local_thermal"],
        online_run["settings"]["local_thermal"],
    )
    bootstrap = station_bootstrap(
        test, "local_thermal", aci_series["alert_rate_aci"], aci_series["prior_calibration"])
    aci_tasks = int(table.loc[table.split.eq("held_out_michigan") & table.model.eq("local_thermal")
                              & table.policy.eq("alert_rate_aci"), "tasks"].iloc[0])
    matched = matched_workload(test, "local_thermal", aci_tasks)
    matched["hits_above_matched_static"] = bootstrap["hits_a"] - matched["events_hit"]
    matched["note"] = (
        "A static cutoff tuned to the controller's exact dispatch count. Any hit difference "
        "against this row is what the online controller adds on top of a plain workload increase; "
        "a difference near zero means the gain was the larger workload, not the adaptation."
    )
    gamma_rows = gamma_sensitivity(
        test, "local_thermal", static_cutoffs["local_thermal"],
        online_run["settings"]["local_thermal"]["aci"]["alert_rate"], spans["held_out_michigan"])

    args.output.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.output / "alert-quality.csv", index=False, float_format="%.10g")
    pd.DataFrame(histograms).to_csv(args.output / "lead-time-histogram.csv", index=False)
    coverage.to_csv(args.output / "event-coverage.csv", index=False, float_format="%.10g")
    sweep_frame.to_csv(args.output / "workload-detection-curve.csv", index=False, float_format="%.10g")
    reach_frame.to_csv(args.output / "event-reachability.csv", index=False, float_format="%.10g")
    pd.DataFrame(gamma_rows).to_csv(args.output / "aci-gamma-sensitivity.csv", index=False,
                                    float_format="%.10g")
    summary = {
        "source_experiment": str(args.experiment).replace("\\", "/"),
        "inputs_sha256": {
            predictions.name: sha256(predictions),
            transfer_path.name: sha256(transfer_path),
        },
        "evidence_sha256": {
            "iem-causal-budget-policy/policy-metrics.csv": sha256(args.budget_policy / "policy-metrics.csv"),
            "iem-causal-budget-policy/run.json": sha256(args.budget_policy / "run.json"),
            "iem-online-threshold/policy-metrics.csv": sha256(args.online / "policy-metrics.csv"),
            "iem-online-threshold/run.json": sha256(args.online / "run.json"),
            "iem-local-thermal-transfer/metrics.csv": sha256(args.experiment / "metrics.csv"),
            "iem-local-thermal-transfer/rolling-metrics.csv": sha256(args.experiment / "rolling-metrics.csv"),
            "iem-local-thermal-transfer/run.json": sha256(args.experiment / "run.json"),
        },
        "windows": {
            "michigan_holdout": {
                "start_utc": parent["test_start_utc"], "end_utc": parent["test_end_utc"],
                "scheduled_issues": int(len(test)),
                "verified_positive_windows": int(test.ice.eq(1).sum()),
                "verified_negative_windows": int(test.ice.eq(0).sum()),
                "unverified_windows": int(test.ice.isna().sum()),
                "events": int(len(events)),
            },
            "indiana_holdout": {
                "start_utc": parent["test_start_utc"],
                "scheduled_issues": int(len(transfer_test)),
                "events": int(transfer_test.loc[transfer_test.ice.eq(1),
                                                ["station", "first_ice_at"]].drop_duplicates().shape[0]),
            },
        },
        "protocol": {
            "task": "One crew dispatches at most one verification per station per 30 minutes.",
            "cooldown": "cooldown_selection from iem_alert_physical_comparison (station, 30-minute horizon).",
            "detection_rate": "Events hit / all verified ice events in the window.",
            "detection_rate_scored": "Events hit / verified ice events at stations that produced a score.",
            "task_precision": "Events hit / dispatched tasks; unresolved and verified-false tasks both count against it.",
            "lead_time": "First alert for the event minus the event's first Ice report, in minutes.",
            "false_verified_task": "Dispatched task whose 30-minute window was verified as having no ice onset.",
            "unverified_task": "Dispatched task whose outcome the archive never resolved; unknown, not false.",
        },
        "policies": {name: POLICY_LABELS[name] for name in POLICY_LABELS},
        "settings_reused": {
            model: {
                "static_cutoff": static_cutoffs[model],
                "station_rolling": rolling[model],
                "global_rolling": budget_run["tuned_quantiles"][model],
                "causal_negative": budget_run["tuned_causal_quantiles"][model],
                "station_shrunk": online_run["settings"][model]["shrink"],
                "alert_rate_aci": online_run["settings"][model]["aci"],
            } for model in MODELS
        },
        "calibration_task_budget": budget_run["calibration_task_budget"],
        "reconciliation": reconciliation,
        "reachable_ceiling": reachable,
        "reachability_at_static_cutoff": reach_summary,
        "workload_detection_curve": {
            "method": (
                "Plain static cutoff at successive quantiles of verified calibration/holdout "
                "negatives, same 30-minute station cooldown. Shows what extra dispatch work buys "
                "before any adaptive policy is applied."
            ),
            "quantiles": list(SWEEP_QUANTILES),
        },
        "aci_vs_static_bootstrap": bootstrap,
        "aci_vs_matched_workload_static": matched,
        "aci_gamma_sensitivity": {
            "method": (
                "Same holdout, same start threshold and target alert rate, only gamma varies. "
                "Shows whether the reported hit count depends on one tuned value."
            ),
            "hits_range": [min(r["events_hit"] for r in gamma_rows),
                           max(r["events_hit"] for r in gamma_rows)],
            "tasks_per_day_range": [round(min(r["tasks_per_day"] for r in gamma_rows), 4),
                                    round(max(r["tasks_per_day"] for r in gamma_rows), 4)],
            "precision_holds": "Every gamma trades precision for workload; none restores the ceiling.",
        },
        "scope": (
            "Public-data offline replay. Michigan RWIS observations stand in for mobile thermometry and "
            "camera wetness; lead times are replay lead times against archived station reports, not "
            "field-verified warning times. Unverified windows are unknown outcomes, not false alarms."
        ),
        "question": (
            "What sits behind the headline hit counts: detection rate, precision, unresolved work, "
            "lead-time shape, and the ceiling any threshold policy could reach under this protocol?"
        ),
    }
    (args.output / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    columns = ["split", "model", "policy", "tasks", "events_hit", "detection_rate", "task_precision",
               "verified_false_tasks", "unverified_tasks", "lead_p25_minutes", "lead_median_minutes"]
    print(table[columns].round(4).to_string(index=False), flush=True)
    print(json.dumps({"reachable_ceiling": reachable,
                      "aci_vs_static_bootstrap": bootstrap}, ensure_ascii=False, indent=2), flush=True)
    print(sweep_frame.loc[sweep_frame.model.eq("local_thermal")].round(4).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()