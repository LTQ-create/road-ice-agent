"""Check whether observed thermal context improves the Ice Warning score stack."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from iem_alert_tail_comparison import compare
from iem_icing_coverage_replay import HORIZON, load, site_features
from iem_prospective_ice_replay import DATES, QUANTILE, adaptive_threshold
from iem_sensor_score_stacking import features, fit_stack


CONTEXT = [
    "air", "wind", "sun", "dew_gap", "fixed_wet", "fixed_temp", "fixed_min30",
    "updated_min30", "fixed_t30", "mobile_t30",
]
JOIN = ["station", "issued_at"]


def reconstruct(cache, archive, population):
    raw, locations = load(cache, [archive])
    traces = {site: trace.reset_index(drop=True) for site, trace in raw.groupby("station")}
    return join_context(traces, locations, population)


def join_context(traces, locations, population):
    rebuilt = []
    for site, group in population.groupby("station"):
        issue = pd.DatetimeIndex(group.issued_at.sort_values())
        frame = site_features(traces, site, locations, site, issue)
        matched = group[JOIN].merge(frame[[*JOIN, *CONTEXT]], on=JOIN, how="left",
                                    validate="one_to_one", indicator=True)
        if not matched._merge.eq("both").all():
            raise ValueError(f"Cannot reconstruct all prediction inputs for {site}")
        rebuilt.append(matched.drop(columns="_merge"))
    sources = pd.concat(rebuilt, ignore_index=True)
    return population.merge(sources, on=JOIN, how="left", validate="one_to_one")


def cooldown_selection(test, scores, cutoff):
    alerts = test.loc[scores.gt(cutoff)].sort_values(["station", "issued_at"])
    retained = []
    for _, group in alerts.groupby("station"):
        next_allowed = None
        for index, time in group.issued_at.items():
            if next_allowed is None or time >= next_allowed:
                retained.append(index)
                next_allowed = time + HORIZON
    return alerts.loc[retained]


def cooldown_workload(test, scores, cutoff):
    accepted = cooldown_selection(test, scores, cutoff)
    positives = accepted.loc[accepted.ice.eq(1)]
    return {
        "tasks": len(accepted),
        "false_tasks": int(accepted.ice.eq(0).sum()),
        "events_hit": positives[["station", "first_ice_at"]].drop_duplicates().shape[0],
    }


def match_task_budget(windows, scores, budget):
    negative = scores.loc[windows.ice.eq(0)]
    # With cooldown, a stricter threshold can move earlier tasks and affect later ones.
    # Compare a grid rather than assuming workload is strictly monotonic.
    candidates = negative.quantile(np.r_[np.linspace(0.90, 0.999, 121), 1.0],
                                   interpolation="higher").unique()
    attainable = []
    for cutoff in candidates:
        workload = cooldown_workload(windows, scores, cutoff)
        if workload["false_tasks"] <= budget:
            attainable.append((workload["false_tasks"], cutoff))
    # The maximum negative score always permits zero false tasks with strict >.
    return max(attainable)[1]


def rolling_budget(train, train_scores, validation, valid_scores, test, test_scores, budget):
    earlier_negative = train_scores.loc[train.ice.eq(0)]
    candidates = []
    for quantile in (0.97, 0.975, 0.98, 0.985, 0.99, 0.992, 0.994, 0.996, 0.998, 0.999, 1.0):
        seed = earlier_negative.quantile(quantile, interpolation="higher")
        threshold = adaptive_threshold(valid_scores, validation, seed, quantile=quantile)
        false_tasks = cooldown_workload(validation, valid_scores, threshold)["false_tasks"]
        candidates.append((false_tasks, quantile))
    feasible = [candidate for candidate in candidates if candidate[0] <= budget]
    false_tasks, quantile = max(feasible) if feasible else min(candidates, key=lambda pair: (pair[0], -pair[1]))
    seed = valid_scores.loc[validation.ice.eq(0)].quantile(quantile, interpolation="higher")
    threshold = adaptive_threshold(test_scores, test, seed, quantile=quantile)
    return {
        "quantile": quantile,
        "validation_false_tasks": false_tasks,
        **cooldown_workload(test, test_scores, threshold),
    }


def fit_comparison(train, valid, test):
    models = {}
    validation = []
    results = []
    workload = []
    matched = []
    rolling = []
    historical_rank = []
    validation_scores = {}
    with threadpool_limits(limits=3):
        for name, inputs in [
            ("score_stack", []),
            ("physical_context", CONTEXT),
        ]:
            predictors = features(train).join(train[inputs])
            model = fit_stack(train, predictors=predictors)
            valid_scores = pd.Series(model.predict_proba(features(valid).join(valid[inputs]))[:, 1], index=valid.index)
            validation.append({"model": name, **next(compare(valid, valid_scores))})
            validation_scores[name] = valid_scores
            cutoff = valid_scores.loc[valid.ice.eq(0)].quantile(QUANTILE, interpolation="higher")
            models[name] = model, inputs, cutoff
        # The holdout does not participate in choosing the model.
        dev = pd.DataFrame(validation).sort_values(["hits", "ap"], ascending=False)
        selected = dev.iloc[0].model
        budget = cooldown_workload(valid, validation_scores["score_stack"], models["score_stack"][2])["false_tasks"]
        for name in dict.fromkeys(["score_stack", selected]):
            model, inputs, cutoff = models[name]
            test_scores = pd.Series(model.predict_proba(features(test).join(test[inputs]))[:, 1], index=test.index)
            results.extend({"model": name, **row} for row in compare(test, test_scores, cutoff))
            workload.append({"model": name, **cooldown_workload(test, test_scores, cutoff)})
            test_budget = workload[0]["false_tasks"]
            matched_cutoff = cutoff if name == "score_stack" else match_task_budget(
                valid, validation_scores[name], budget,
            )
            matched.append({
                "model": name,
                "cutoff": matched_cutoff,
                "validation_budget": budget,
                "validation_false_tasks": cooldown_workload(valid, validation_scores[name], matched_cutoff)["false_tasks"],
                **cooldown_workload(test, test_scores, matched_cutoff),
            })
            train_scores = pd.Series(model.predict_proba(features(train).join(train[inputs]))[:, 1], index=train.index)
            rolling.append({"model": name, **rolling_budget(
                train, train_scores, valid, validation_scores[name], test, test_scores, budget,
            )})
            rank_cutoff = cutoff if name == "score_stack" else match_task_budget(test, test_scores, test_budget)
            historical_rank.append({
                "model": name, "false_task_budget": test_budget, "cutoff": rank_cutoff,
                **cooldown_workload(test, test_scores, rank_cutoff),
            })
    return dev, pd.DataFrame(results), {
        "task-workload": pd.DataFrame(workload),
        "task-budget-holdout": pd.DataFrame(matched),
        "task-budget-rolling": pd.DataFrame(rolling),
        "task-budget-retrospective": pd.DataFrame(historical_rank),
    }, selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path(".cache/finland-reference"))
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run = json.loads((args.replay / "run.json").read_text(encoding="utf-8"))
    if run["target_status"] != "Ice Warning" or run["archive_sha256"] != hashlib.sha256(args.archive.read_bytes()).hexdigest():
        raise ValueError("Context must be reconstructed from the same Ice Warning archive")
    dates = [*DATES, "mobile_at", "surface_at"]
    dtype = {"temp_update": float, "local_wet": float}
    historical = pd.read_csv(args.replay / "calibration-predictions.csv", parse_dates=dates, dtype=dtype)
    holdout = pd.read_csv(args.replay / "predictions.csv", parse_dates=dates, dtype=dtype)
    cutoff = pd.Timestamp(f"{run['test_winter'] - 1}-12-01")
    testing_start = holdout.issued_at.min()
    if historical.label_available_at.max() >= testing_start:
        raise ValueError("Historical labels must be verified before testing")
    population = reconstruct(args.cache, args.archive, pd.concat([historical, holdout], ignore_index=True))
    training = population.loc[population.label_available_at.lt(cutoff)]
    validation = population.loc[population.issued_at.ge(cutoff) & population.label_available_at.lt(testing_start)]
    testing = population.loc[population.issued_at.ge(testing_start)]
    print(f"Reconstructed {len(population):,} matching input windows", flush=True)
    dev, metrics, workloads, selected = fit_comparison(training, validation, testing)
    args.output.mkdir(parents=True, exist_ok=True)
    dev.to_csv(args.output / "development.csv", index=False)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    for name, frame in workloads.items():
        frame.to_csv(args.output / f"{name}.csv", index=False)
    (args.output / "run.json").write_text(json.dumps({
        "selected": selected,
        "context_features": CONTEXT,
        "training_latest_verification": training.label_available_at.max().isoformat(),
        "development_latest_verification": validation.label_available_at.max().isoformat(),
        "first_test_issue": testing_start.isoformat(),
        "selection": "Hits at 1% false-alert windows on the earlier development season.",
        "test_note": "Previously evaluated held-out winter; model selection excluded these labels.",
        "task_workload": "Prior-winter threshold, one simulated task per station per 30 minutes.",
        "task_budget": "Candidate threshold selected by matching false tasks on the validation winter only.",
        "task_budget_rolling": "Quantile selected in validation; only verified earlier scores enter the rolling window.",
        "task_budget_retrospective": "Test labels determine comparable task load; not an operational threshold.",
    }, indent=2) + "\n", encoding="utf-8")
    print(dev.round(5).to_string(index=False), flush=True)
    print(metrics.round(5).to_string(index=False), flush=True)
    for name, frame in workloads.items():
        print(name, flush=True)
        print(frame.to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
