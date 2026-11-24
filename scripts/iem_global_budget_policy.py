"""Compare a network-wide causal threshold policy with per-station rolling and fixed cutoffs.

Reads the frozen per-window scores written by iem_exact_ice_replay.py and replays threshold
policies that share one calibration task budget:

* prior_calibration - static cutoffs from verified calibration negatives (uses labels).
* station_rolling - a 14-day per-station score quantile tuned to the budget (scores only).
* global_rolling - a 14-day network-wide score quantile tuned to the same budget.
* causal_negative - a 14-day quantile over negatives whose verification finished before
  each issuance, so labels join calibration only once they are actually available.

Rolling windows close on the left, so every cutoff only sees scores issued strictly before
the window it governs. Per-station quantiles drift upward when one station's score
distribution rises; pooling the whole network keeps the workload matched without pricing
individual stations out of verification.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from iem_alert_physical_comparison import cooldown_selection
from iem_exact_ice_replay import MODELS, REFERENCE, ROLLING_DAYS, measure


WARM_UP_DAYS = 7
MIN_GLOBAL_SCORES = 1500
MIN_CAUSAL_NEGATIVES = 500
BASELINE_QUANTILE = 0.99


def global_score_cutoff(windows, model, quantile, seed):
    scores = pd.Series(windows[model].to_numpy(), index=pd.DatetimeIndex(windows.issued_at))
    scores = scores.dropna().sort_index()
    rolled = scores.rolling(
        f"{ROLLING_DAYS}D", closed="left", min_periods=MIN_GLOBAL_SCORES,
    ).quantile(quantile, interpolation="higher")
    lookup = rolled.groupby(level=0).first()
    return windows.issued_at.map(lookup).fillna(seed)


def causal_negative_cutoff(windows, targets, model, quantile, seed):
    negatives = windows.loc[windows.ice.eq(0), ["label_available_at", model]].dropna()
    ledger = pd.Series(np.nan, index=pd.DatetimeIndex(targets.issued_at))
    available = pd.Series(negatives[model].to_numpy(), index=pd.DatetimeIndex(negatives.label_available_at))
    combined = pd.concat([available, ledger]).sort_index()
    rolled = combined.rolling(f"{ROLLING_DAYS}D", closed="both", min_periods=MIN_CAUSAL_NEGATIVES).quantile(
        quantile, interpolation="higher")
    looked_up = targets.issued_at.map(rolled.groupby(level=0).first())
    return looked_up.fillna(seed)


def tune_quantile(tuning, warm_up, model, budget):
    def thresholds(quantile):
        seed = warm_up[model].quantile(quantile, interpolation="higher")
        return global_score_cutoff(tuning, model, quantile, seed)

    low, high = 0.90, 1.0
    if len(cooldown_selection(tuning, tuning[model], thresholds(high))) > budget:
        raise ValueError(f"{model} exceeds the calibration task budget at its most selective threshold")
    for _ in range(12):
        middle = (low + high) / 2
        count = len(cooldown_selection(tuning, tuning[model], thresholds(middle)))
        if count <= budget:
            high = middle
        else:
            low = middle
    return high


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=Path("artifacts/iem-local-thermal-transfer"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/iem-causal-budget-policy"))
    args = parser.parse_args()

    rows = pd.read_csv(args.experiment / "predictions.csv.gz",
                       parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    fixed = pd.read_csv(args.experiment / "metrics.csv")
    station = pd.read_csv(args.experiment / "rolling-metrics.csv")
    parent = json.loads((args.experiment / "run.json").read_text(encoding="utf-8"))
    calibration_start = pd.Timestamp(parent["calibration_start_utc"])
    calibration_end = pd.Timestamp(parent["calibration_end_utc"])
    test_start = pd.Timestamp(parent["test_start_utc"])
    calibration = rows.loc[rows.issued_at.lt(calibration_end)]
    warm_up_end = calibration_start + pd.Timedelta(days=WARM_UP_DAYS)
    warm_up = calibration.loc[calibration.issued_at.lt(warm_up_end)]
    tuning = calibration.loc[calibration.issued_at.ge(warm_up_end)]
    test = rows.loc[rows.issued_at.ge(test_start)]
    if warm_up.empty or tuning.empty or test.empty:
        raise ValueError("Calibration warm-up, tuning and test windows must all be populated")

    baseline = calibration.loc[calibration.ice.eq(0), REFERENCE].quantile(
        BASELINE_QUANTILE, interpolation="higher")
    budget = measure(tuning, REFERENCE, baseline)["tasks"]
    print(f"Calibration task budget (reference fixed policy): {budget}", flush=True)

    comparison = []
    held_out_fixed = fixed.loc[fixed.split.eq("held_out") & fixed.threshold_method.eq("prior_calibration")]
    for row in held_out_fixed.itertuples():
        comparison.append({"policy": "prior_calibration", "model": row.model, "cutoff": row.cutoff,
                           "tasks": row.tasks, "false_verified_tasks": row.false_verified_tasks,
                           "unverified_tasks": row.unverified_tasks, "events_hit": row.events_hit,
                           "median_lead_minutes": row.median_lead_minutes})
    held_out_rolling = station.loc[station.split.eq("held_out")]
    for row in held_out_rolling.itertuples():
        comparison.append({"policy": "station_rolling", "model": row.model, "quantile": row.quantile,
                           "tasks": row.tasks, "false_verified_tasks": row.false_verified_tasks,
                           "unverified_tasks": row.unverified_tasks, "events_hit": row.events_hit,
                           "median_lead_minutes": row.median_lead_minutes})

    tuned = {}
    causal_tuned = {}
    warm_negatives = warm_up.loc[warm_up.ice.eq(0)]
    calibration_negatives = calibration.loc[calibration.ice.eq(0)]
    for model in MODELS:
        quantile = tune_quantile(tuning, warm_up, model, budget)
        final_seed = calibration[model].quantile(quantile, interpolation="higher")
        test_cutoffs = global_score_cutoff(rows, model, quantile, final_seed).loc[test.index]
        tuned[model] = {"quantile": quantile, "fallback_cutoff": final_seed}
        result = measure(test, model, test_cutoffs)
        comparison.append({"policy": "global_rolling", "model": model, **tuned[model], **result})

        def causal_thresholds(trial_quantile):
            seed = warm_negatives[model].quantile(trial_quantile, interpolation="higher")
            return causal_negative_cutoff(calibration, tuning, model, trial_quantile, seed)

        low, high = 0.90, 1.0
        if len(cooldown_selection(tuning, tuning[model], causal_thresholds(high))) > budget:
            print(f"{model}: causal negative policy cannot meet the budget; recording the most selective quantile",
                  flush=True)
        else:
            for _ in range(12):
                middle = (low + high) / 2
                count = len(cooldown_selection(tuning, tuning[model], causal_thresholds(middle)))
                if count <= budget:
                    high = middle
                else:
                    low = middle
        causal_quantile = high
        causal_seed = calibration_negatives[model].quantile(causal_quantile, interpolation="higher")
        causal_test = causal_negative_cutoff(rows, test, model, causal_quantile, causal_seed)
        causal_tuned[model] = {"quantile": causal_quantile, "fallback_cutoff": causal_seed}
        result = measure(test, model, causal_test)
        comparison.append({"policy": "causal_negative", "model": model, **causal_tuned[model], **result})

    metrics = pd.DataFrame(comparison)
    transfer_path = args.experiment / "transfer-predictions.csv.gz"
    if transfer_path.exists():
        transfer = pd.read_csv(transfer_path, parse_dates=["issued_at", "label_available_at", "first_ice_at"])
        transfer_test = transfer.loc[transfer.issued_at.ge(test_start)]
        for model in MODELS:
            if model not in tuned:
                continue
            config = tuned[model]
            cutoffs = global_score_cutoff(transfer, model, config["quantile"], config["fallback_cutoff"])
            result = measure(transfer_test, model, cutoffs.loc[transfer_test.index])
            comparison.append({"policy": "global_rolling_transfer", "model": model, **config, **result})
            causal_config = causal_tuned[model]
            causal_cutoffs = causal_negative_cutoff(
                transfer, transfer_test, model, causal_config["quantile"], causal_config["fallback_cutoff"])
            result = measure(transfer_test, model, causal_cutoffs)
            comparison.append({"policy": "causal_negative_transfer", "model": model, **causal_config, **result})
        metrics = pd.DataFrame(comparison)
    args.output.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(args.output / "policy-metrics.csv", index=False)
    summary = {
        "source_experiment": str(args.experiment),
        "inputs_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (args.experiment / "predictions.csv.gz", args.experiment / "metrics.csv",
                         args.experiment / "rolling-metrics.csv")
        },
        "calibration_task_budget": budget,
        "policies": {
            "prior_calibration": "Static cutoffs from the parent run; negatives of the reference model set the workload.",
            "station_rolling": "Per-station 14-day score quantile from the parent run, tuned to the same budget.",
            "global_rolling": (
                f"Network-wide {ROLLING_DAYS}-day score quantile, left-closed so cutoffs only use earlier "
                f"issuances, tuned on the calibration tuning window to the same task budget "
                f"(warm-up {WARM_UP_DAYS} days, minimum {MIN_GLOBAL_SCORES} pooled scores)."
            ),
        },
        "tuned_quantiles": tuned,
        "tuned_causal_quantiles": causal_tuned,
        "transfer": "Michigan-tuned quantiles replayed on the Indiana external holdout without retuning.",
        "question": "Does pooling stations stop the rolling threshold from drifting past fixable ice events?",
    }
    (args.output / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(metrics.round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
