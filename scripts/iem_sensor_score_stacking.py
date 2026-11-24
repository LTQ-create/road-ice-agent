"""Combine existing sensor scores with a temporal meta-model and fixed calibration."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from iem_icing_coverage_replay import VARIANTS, relative_scores
from iem_prospective_ice_replay import DATES, QUANTILE, adaptive_threshold


MODEL = "sensor_score_stack"


def features(predictions):
    matrix = np.log1p(relative_scores(predictions)[list(VARIANTS)])
    ages = predictions.issued_at.to_numpy()[:, None] - predictions[["mobile_at", "surface_at"]].to_numpy()
    matrix["mobile_age_min"], matrix["surface_age_min"] = (ages / np.timedelta64(1, "m")).T
    matrix["local_wet"] = predictions.local_wet
    matrix["temperature_update"] = predictions.temp_update
    return matrix


def event_weights(training):
    weight = pd.Series(1.0, index=training.index)
    positive = training.loc[training.ice.eq(1)]
    windows_per_event = positive.groupby(["station", "first_ice_at"]).ice.transform("size")
    events = positive[["station", "first_ice_at"]].drop_duplicates().shape[0]
    weight.loc[positive.index] = len(positive) / (events * windows_per_event)
    return weight


def fit_stack(training, weights=None, *, predictors=None):
    monotonic = {column: 1 for column in VARIANTS}
    fit = HistGradientBoostingClassifier(
        max_iter=100, max_leaf_nodes=15, min_samples_leaf=120, learning_rate=0.06,
        l2_regularization=2.0, monotonic_cst=monotonic, early_stopping=False, random_state=0,
    )
    fit.fit(features(training) if predictors is None else predictors, training.ice,
            sample_weight=event_weights(training) if weights is None else weights)
    return fit


def analyze(training, calibration, testing):
    if training.ice.nunique() != 2 or calibration.ice.nunique() != 2 or testing.ice.nunique() != 2:
        raise ValueError("Meta-training, threshold calibration and testing each need both outcome classes")
    with threadpool_limits(limits=3):
        fit = fit_stack(training)
        calibration_scores = relative_scores(calibration).assign(**{
            MODEL: fit.predict_proba(features(calibration))[:, 1],
        })
        test_scores = relative_scores(testing).assign(**{MODEL: fit.predict_proba(features(testing))[:, 1]})
    positives = testing.ice.eq(1)
    events = testing.loc[positives, ["station", "first_ice_at"]].drop_duplicates().shape[0]
    negatives = int((~positives).sum())
    observations = []
    for name, scores in test_scores.items():
        fixed_cutoff = calibration_scores.loc[calibration.ice.eq(0), name].quantile(QUANTILE, interpolation="higher")
        rank_cutoff = scores.loc[~positives].quantile(QUANTILE, interpolation="higher")
        rolling_cutoff = adaptive_threshold(scores, testing, fixed_cutoff)
        ap = average_precision_score(positives, scores)
        for threshold, cutoff in [
            ("prior_winter_threshold", fixed_cutoff),
            ("rolling_verified", rolling_cutoff),
            ("retrospective_rank", rank_cutoff),
        ]:
            alerts = scores.gt(cutoff)
            hits = testing.loc[alerts & positives].groupby(["station", "first_ice_at"]).issued_at.min()
            lead = (hits.index.get_level_values("first_ice_at") - hits).dt.total_seconds() / 60
            false_windows = int((alerts & ~positives).sum())
            observations.append((name, threshold, events, len(hits), negatives, false_windows,
                                 false_windows / negatives, lead.median(), ap))
    return pd.DataFrame(observations, columns=[
        "model", "threshold", "events", "events_alerted", "negative_windows", "false_alert_windows",
        "false_alert_rate", "median_lead_min", "average_precision",
    ]), test_scores[MODEL]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = json.loads((args.replay / "run.json").read_text(encoding="utf-8"))
    if source["target_status"] != "Ice Warning":
        raise ValueError("This experiment targets Ice Warning sensor transitions only")
    target_winter = source["test_winter"]
    dates = [*DATES, "mobile_at", "surface_at"]
    earlier = pd.read_csv(args.replay / "calibration-predictions.csv", parse_dates=dates,
                          dtype={"temp_update": float, "local_wet": float})
    testing = pd.read_csv(args.replay / "predictions.csv", parse_dates=dates,
                          dtype={"temp_update": float, "local_wet": float})
    boundary = pd.Timestamp(f"{target_winter - 1}-12-01")
    training = earlier.loc[earlier.label_available_at.lt(boundary)]
    calibration = earlier.loc[
        earlier.issued_at.ge(boundary) & earlier.label_available_at.lt(testing.issued_at.min()),
    ]
    if not testing.issued_at.ge(pd.Timestamp(f"{target_winter}-12-01")).all():
        raise ValueError("Unexpected windows outside the test winter")
    metrics, scores = analyze(training, calibration, testing)
    args.output.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    testing[["station", *DATES, "ice"]].assign(**{MODEL: scores}).to_csv(
        args.output / "stacked-predictions.csv", index=False,
    )
    (args.output / "run.json").write_text(json.dumps({
        "target_status": source["target_status"],
        "test_winter": target_winter,
        "meta_train_windows": len(training),
        "meta_train_last_verification": training.label_available_at.max().isoformat(),
        "calibration_windows": len(calibration),
        "calibration_last_verification": calibration.label_available_at.max().isoformat(),
        "first_test_issue": testing.issued_at.min().isoformat(),
        "comparison": "Temporal holdout for meta-model and threshold. Earlier seasons may include the same stations.",
        "prior_winter_threshold": "Calibrated on earlier negative windows. Actual test workload may differ.",
        "rolling_verified": "Uses the same prior threshold as a fallback, then earlier verified windows only.",
        "retrospective_rank": "Test negative windows set the allowed load for ranking comparison only.",
    }, indent=2) + "\n", encoding="utf-8")
    print(metrics.round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
