"""Recalibrate the Indiana transfer thresholds with importance-weighted conformal calibration.

The Michigan-tuned thresholds miss every verifiable Indiana ice event. Tibshirani, Barber,
Candes & Ramdas (2019, arXiv:1904.06019) show that conformal calibration survives covariate
shift when calibration scores are reweighted by the likelihood ratio between the target and
source covariate distributions, which is estimable from unlabeled target covariates alone.
This replay estimates that ratio with a domain classifier over physics covariates and derives
three weighted thresholds per model:

* weighted_same_rate - the same tail rate as the unweighted network-wide transfer.
* weighted_negatives - the label-based negative tail of the incumbent policy, reweighted.
* weighted_equal_tasks - the tail rate tuned so the Indiana task count matches the parent
  run's unweighted station-rolling transfer, isolating targeting from workload.

Only unlabeled Indiana covariates enter the ratio and the thresholds; Indiana labels are used
solely to evaluate the resulting policies. Realized alert rates and the weight distribution's
effective sample size are recorded alongside every threshold.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

from iem_alert_physical_comparison import cooldown_selection
from iem_exact_ice_replay import MODELS, measure
from iem_global_budget_policy import BASELINE_QUANTILE
from iem_online_threshold_replay import covariate_frame


WEIGHT_CLIP_QUANTILE = 0.99


def density_ratio(source, target):
    features = covariate_frame(pd.concat([source, target], ignore_index=True))
    source_features = features.iloc[:len(source)]
    target_features = features.iloc[len(source):]
    labels = np.r_[np.zeros(len(source)), np.ones(len(target))]
    classifier = HistGradientBoostingClassifier(
        max_iter=100, max_leaf_nodes=31, min_samples_leaf=100, learning_rate=0.06,
        l2_regularization=2.0, early_stopping=False, random_state=0,
    )
    with threadpool_limits(limits=3):
        classifier.fit(features, labels)
    probability = classifier.predict_proba(source_features)[:, 1]
    odds = probability / np.clip(1 - probability, 1e-9, None)
    ratio = odds * (len(source) / len(target))
    cap = np.quantile(ratio, WEIGHT_CLIP_QUANTILE)
    return np.minimum(ratio, cap), cap


def weighted_tail(scores, weights, tail_rate):
    order = np.argsort(scores.to_numpy(), kind="stable")
    ordered_scores = scores.to_numpy()[order]
    cumulative = np.cumsum(weights[order])
    position = int(np.searchsorted(cumulative, (1 - tail_rate) * cumulative[-1], side="left"))
    return ordered_scores[min(position, len(ordered_scores) - 1)]


def tail_tasks(tail_rate, scores, weights, windows, model):
    threshold = weighted_tail(scores, weights, tail_rate)
    return len(cooldown_selection(windows, windows[model], threshold))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=Path("artifacts/iem-local-thermal-transfer"))
    parser.add_argument("--prior-policies", type=Path, default=Path("artifacts/iem-causal-budget-policy/policy-metrics.csv"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/iem-weighted-transfer"))
    args = parser.parse_args()

    rows = pd.read_csv(args.experiment / "predictions.csv.gz",
                       parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    transfer = pd.read_csv(args.experiment / "transfer-predictions.csv.gz",
                           parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    parent = json.loads((args.experiment / "run.json").read_text(encoding="utf-8"))
    prior = json.loads(Path("artifacts/iem-causal-budget-policy/run.json").read_text(encoding="utf-8"))
    station_transfer = pd.read_csv(args.experiment / "transfer-metrics.csv")
    calibration_end = pd.Timestamp(parent["calibration_end_utc"])
    test_start = pd.Timestamp(parent["test_start_utc"])

    calibration = rows.loc[rows.issued_at.lt(calibration_end)]
    indiana_test = transfer.loc[transfer.issued_at.ge(test_start)]
    events = indiana_test.loc[indiana_test.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    print(f"Michigan rows: {len(rows):,} (calibration {len(calibration):,}); "
          f"Indiana rows: {len(transfer):,} (test {len(indiana_test):,}, events {len(events)})",
          flush=True)

    # The domain classifier sees covariates only; no labels enter the ratio.
    ratio, cap = density_ratio(rows, transfer)
    weights = pd.Series(ratio, index=rows.index)
    calibration_weights = weights.loc[calibration.index].to_numpy()
    effective_size = calibration_weights.sum() ** 2 / (calibration_weights ** 2).sum()
    print(f"Importance weights: cap={cap:.3f}, effective sample size "
          f"{effective_size:,.0f} of {len(calibration_weights):,}", flush=True)

    comparison = []
    for _, row in station_transfer.iterrows():
        comparison.append({"policy": "station_rolling_transfer", "model": row["model"],
                            "quantile": row["quantile_from_michigan"], "tasks": row["tasks"],
                            "false_verified_tasks": row["false_verified_tasks"],
                            "events_hit": row["events_hit"],
                            "median_lead_minutes": row["median_lead_minutes"]})
    if args.prior_policies.exists():
        policy = pd.read_csv(args.prior_policies)
        keep = policy.loc[policy.policy.str.endswith("_transfer")]
        comparison.extend(keep.to_dict("records"))

    settings = {}
    for model in MODELS:
        scores = calibration[model].dropna()
        score_weights = weights.loc[scores.index].to_numpy()
        negatives = calibration.loc[calibration.ice.eq(0), model].dropna()
        negative_weights = weights.loc[negatives.index].to_numpy()
        target_tasks = int(station_transfer.loc[station_transfer.model.eq(model), "tasks"].iloc[0])

        same_rate = 1 - prior["tuned_quantiles"][model]["quantile"]
        threshold = weighted_tail(scores, score_weights, same_rate)
        outcome = measure(indiana_test, model, threshold)
        comparison.append({"policy": "weighted_same_rate", "model": model,
                          "tail_rate": same_rate, "threshold": threshold, **outcome})

        negative_threshold = weighted_tail(negatives, negative_weights, 1 - BASELINE_QUANTILE)
        outcome = measure(indiana_test, model, negative_threshold)
        comparison.append({"policy": "weighted_negatives", "model": model,
                          "tail_rate": 1 - BASELINE_QUANTILE, "threshold": negative_threshold, **outcome})

        low, high = 1e-5, 0.5
        if tail_tasks(high, scores, score_weights, indiana_test, model) > target_tasks:
            print(f"{model}: the weighted policy cannot shrink to {target_tasks} tasks", flush=True)
            equal_rate = high
        else:
            for _ in range(20):
                middle = (low + high) / 2
                if tail_tasks(middle, scores, score_weights, indiana_test, model) <= target_tasks:
                    high = middle
                else:
                    low = middle
            equal_rate = high
        equal_threshold = weighted_tail(scores, score_weights, equal_rate)
        outcome = measure(indiana_test, model, equal_threshold)
        settings[model] = {"target_tasks": target_tasks, "equal_tasks_tail_rate": equal_rate}
        comparison.append({"policy": "weighted_equal_tasks", "model": model,
                           "tail_rate": equal_rate, "threshold": equal_threshold, **outcome})
        print(f"{model}: weighted same-rate hit {next(r['events_hit'] for r in comparison if r['policy']=='weighted_same_rate' and r['model']==model)}, "
              f"negatives hit {next(r['events_hit'] for r in comparison if r['policy']=='weighted_negatives' and r['model']==model)}, "
              f"equal-tasks hit {outcome['events_hit']} at {outcome['tasks']} tasks", flush=True)

    metrics = pd.DataFrame(comparison)
    args.output.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(args.output / "transfer-policy-metrics.csv", index=False)
    summary = {
        "source_experiment": str(args.experiment),
        "inputs_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (args.experiment / "predictions.csv.gz",
                         args.experiment / "transfer-predictions.csv.gz",
                         args.experiment / "transfer-metrics.csv")
        },
        "method": (
            "Importance-weighted conformal calibration after Tibshirani, Barber, Candes & Ramdas "
            "(2019, arXiv:1904.06019): calibration scores are reweighted by the estimated "
            "likelihood ratio between Indiana and Michigan covariates, so thresholds track the "
            "target score distribution. The ratio is fitted by a domain classifier on unlabeled "
            "covariates of both networks; Indiana labels never enter the ratio, the thresholds "
            "or the tail-rate tuning, only the final evaluation."
        ),
        "weight_clip_quantile": WEIGHT_CLIP_QUANTILE,
        "weight_cap": cap,
        "effective_sample_size": effective_size,
        "calibration_scores": len(calibration_weights),
        "settings": settings,
        "caveat": (
            "Validity assumes the score shift is covariate-driven; label-conditional or concept "
            "shift between networks is not corrected. Weights are clipped, which trades a small "
            "coverage bias for variance (see e.g. the clipping analyses in the weighted-conformal "
            "literature)."
        ),
        "question": "Does target-law recalibration recover any of the 14 verifiable Indiana events?",
    }
    (args.output / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    columns = ["policy", "model", "tasks", "events_hit", "false_verified_tasks", "median_lead_minutes", "threshold", "tail_rate"]
    print(metrics[columns].round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
