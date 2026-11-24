"""Select an Ice Warning stack by ranking at the same low false-alert workload."""

import argparse
import json
from pathlib import Path

import pandas as pd
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from iem_icing_coverage_replay import VARIANTS, relative_scores
from iem_prospective_ice_replay import DATES, QUANTILE
from iem_sensor_score_stacking import event_weights, features, fit_stack


def compare(part, score, prior_cutoff=None):
    positive = part.ice.eq(1)
    negative = score.loc[~positive]
    rank_cutoff = negative.quantile(QUANTILE, interpolation="higher")
    thresholds = {"equal_false_windows": rank_cutoff}
    if prior_cutoff is not None:
        thresholds["prior_winter"] = prior_cutoff
    events = part.loc[positive, ["station", "first_ice_at"]].drop_duplicates().shape[0]
    for stage, cutoff in thresholds.items():
        alerted = score.gt(cutoff)
        yield {
            "threshold": stage,
            "events": events,
            "hits": part.loc[alerted & positive, ["station", "first_ice_at"]].drop_duplicates().shape[0],
            "negative_windows": len(negative),
            "false_windows": int((alerted & ~positive).sum()),
            "ap": average_precision_score(positive, score),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run = json.loads((args.replay / "run.json").read_text(encoding="utf-8"))
    if run["target_status"] != "Ice Warning":
        raise ValueError("Expected the Ice Warning replay")
    dates = [*DATES, "mobile_at", "surface_at"]
    dtypes = {"temp_update": float, "local_wet": float}
    previous = pd.read_csv(args.replay / "calibration-predictions.csv", parse_dates=dates, dtype=dtypes)
    boundary = pd.Timestamp(f"{run['test_winter'] - 1}-12-01")
    future = pd.Timestamp(f"{run['test_winter']}-12-01")
    train = previous.loc[previous.label_available_at.lt(boundary)]
    valid = previous.loc[previous.issued_at.ge(boundary) & previous.label_available_at.lt(future)]
    if train.ice.nunique() != 2 or valid.ice.nunique() != 2:
        raise ValueError("Training and validation each need both outcome classes")
    negatives = train.ice.eq(0)
    intensity = relative_scores(train)[list(VARIANTS)].max(axis=1)
    hard_negative = negatives & intensity.ge(intensity.loc[negatives].quantile(0.90))
    weights = event_weights(train)
    models, results, cutoffs = {}, [], {}
    validation_features = features(valid)
    with threadpool_limits(limits=3):
        for multiplier in (1, 2, 4, 8):
            model = fit_stack(train, weights.where(~hard_negative, weights * multiplier))
            models[multiplier] = model
            predicted = pd.Series(model.predict_proba(validation_features)[:, 1], index=valid.index)
            cutoffs[multiplier] = predicted.loc[valid.ice.eq(0)].quantile(QUANTILE, interpolation="higher")
            results.append({"negative_weight": multiplier, **next(compare(valid, predicted))})
    development = pd.DataFrame(results)
    chosen = int(development.sort_values(["hits", "ap", "negative_weight"], ascending=[False, False, True])
                 .iloc[0].negative_weight)
    testing = pd.read_csv(args.replay / "predictions.csv", parse_dates=dates, dtype=dtypes)
    if not testing.issued_at.ge(future).all() or testing.ice.nunique() != 2:
        raise ValueError("Expected both classes in the held-out winter")
    inputs = features(testing)
    comparison = []
    for multiplier in sorted({1, chosen}):
        with threadpool_limits(limits=3):
            predicted = pd.Series(models[multiplier].predict_proba(inputs)[:, 1], index=testing.index)
        comparison.extend({"negative_weight": multiplier, **row}
                          for row in compare(testing, predicted, cutoffs[multiplier]))
    result = pd.DataFrame(comparison)
    args.output.mkdir(parents=True, exist_ok=True)
    development.to_csv(args.output / "development.csv", index=False)
    result.to_csv(args.output / "metrics.csv", index=False)
    (args.output / "run.json").write_text(json.dumps({
        "selected_negative_weight": chosen,
        "target": run["target_status"],
        "train_latest_verification": train.label_available_at.max().isoformat(),
        "selection_latest_verification": valid.label_available_at.max().isoformat(),
        "test_earliest_issue": testing.issued_at.min().isoformat(),
        "selection": "Highest event hits at 1% false windows, then average precision, on the earlier winter only.",
        "test_note": "These held-out model predictions were also used in earlier project experiments.",
    }, indent=2) + "\n", encoding="utf-8")
    print(development.round(5).to_string(index=False), flush=True)
    print(result.round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
