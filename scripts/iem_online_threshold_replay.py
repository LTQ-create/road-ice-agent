"""Replay online threshold policies that keep an absolute risk scale under drift.

The per-station rolling quantile failed because station-relative normalization
cancels the absolute signal carried by local road-temperature features. This
replay compares policies that adapt without per-station normalization, all
tuned on the earlier calibration window to the same task budget:

* static_calibration - the incumbent cutoff frozen from calibration negatives.
* alert_rate_aci - an Adaptive Conformal Inference style controller that steps
  the global threshold after every issuance to hold the calibration alert rate.
* covariate_negative - a quantile regression of verified-negative scores on
  physics covariates (road temperature, trend, dew gap, fused temperature,
  diurnal and annual phase), refit on a fixed cadence using only negatives
  whose verification finished before the refit time.
* station_shrunk - a convex blend of the per-station and network-wide rolling
  quantiles, mixing station adaptivity back in a controlled dose.

All thresholds only use scores issued earlier and labels verified earlier than
the moment they govern; the comparison metric is ice events hit at the task
budget inherited from the parent experiment.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from iem_alert_physical_comparison import cooldown_selection
from iem_exact_ice_replay import MODELS, measure, score_cutoff
from iem_global_budget_policy import (
    BASELINE_QUANTILE, MIN_CAUSAL_NEGATIVES, WARM_UP_DAYS, global_score_cutoff, tune_quantile,
)


REFIT_DAYS = 14
MAX_NEGATIVES = 100_000
ACI_GAMMAS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5)
SHRINK_WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
COVARIATES = ["local_temp", "local_change30", "local_dew_gap", "fused_temp"]


def covariate_frame(windows):
    issued = pd.DatetimeIndex(windows.issued_at)
    minute_of_day = issued.hour * 60 + issued.minute
    day_of_year = issued.dayofyear
    frame = windows[COVARIATES].copy()
    frame["hour_sin"] = np.sin(2 * np.pi * minute_of_day / 1440)
    frame["hour_cos"] = np.cos(2 * np.pi * minute_of_day / 1440)
    frame["year_sin"] = np.sin(2 * np.pi * day_of_year / 365.25)
    frame["year_cos"] = np.cos(2 * np.pi * day_of_year / 365.25)
    return frame


def covariate_thresholds(windows, targets, model, quantile, seed):
    cutoffs = pd.Series(seed, index=targets.index)
    negatives = windows.loc[windows.ice.eq(0) & windows[model].notna()].sort_values("label_available_at")
    features = covariate_frame(windows)
    cadence = pd.Timedelta(days=REFIT_DAYS)
    first = windows.issued_at.min() + pd.Timedelta(days=WARM_UP_DAYS)
    horizon = targets.issued_at.max()
    with threadpool_limits(limits=3):
        for refit in pd.date_range(first, horizon, freq=f"{REFIT_DAYS}D"):
            training = negatives.loc[negatives.label_available_at.le(refit)]
            if len(training) > MAX_NEGATIVES:
                training = training.iloc[-MAX_NEGATIVES:]
            if len(training) < MIN_CAUSAL_NEGATIVES:
                continue
            serving = targets.loc[targets.issued_at.ge(refit) & targets.issued_at.lt(refit + cadence)]
            if serving.empty:
                continue
            regressor = HistGradientBoostingRegressor(
                loss="quantile", quantile=quantile, max_iter=100, max_leaf_nodes=15,
                min_samples_leaf=200, learning_rate=0.06, l2_regularization=2.0,
                early_stopping=False, random_state=0,
            )
            regressor.fit(features.loc[training.index], training[model])
            cutoffs.loc[serving.index] = regressor.predict(features.loc[serving.index])
    return cutoffs


def aci_thresholds(windows, model, theta_start, alert_rate, gamma):
    order = windows.sort_values("issued_at")
    thetas = []
    theta = theta_start
    for score in order[model].to_numpy():
        thetas.append(theta)
        if np.isfinite(score):
            # Step down after a quiet issuance and up after a fired one, so the
            # realized alert rate tracks the calibration target under drift.
            theta = min(1.0, max(0.0, theta + gamma * ((score > theta) - alert_rate)))
    return pd.Series(thetas, index=order.index).reindex(windows.index)


def bisect(parameter_lo, parameter_hi, tasks_for, budget, iterations=8):
    low, high = parameter_lo, parameter_hi
    for _ in range(iterations):
        middle = (low + high) / 2
        if tasks_for(middle) <= budget:
            high = middle
        else:
            low = middle
    return high


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=Path("artifacts/iem-local-thermal-transfer"))
    parser.add_argument("--prior-policies", type=Path, default=Path("artifacts/iem-causal-budget-policy/policy-metrics.csv"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/iem-online-threshold"))
    args = parser.parse_args()

    rows = pd.read_csv(args.experiment / "predictions.csv.gz",
                       parse_dates=["issued_at", "label_available_at", "first_ice_at"])
    parent = json.loads((args.experiment / "run.json").read_text(encoding="utf-8"))
    fixed = pd.read_csv(args.experiment / "metrics.csv")
    rolling = pd.read_csv(args.experiment / "rolling-metrics.csv")
    calibration_start = pd.Timestamp(parent["calibration_start_utc"])
    calibration_end = pd.Timestamp(parent["calibration_end_utc"])
    test_start = pd.Timestamp(parent["test_start_utc"])

    calibration = rows.loc[rows.issued_at.lt(calibration_end)]
    warm_up_end = calibration_start + pd.Timedelta(days=WARM_UP_DAYS)
    warm_up = calibration.loc[calibration.issued_at.lt(warm_up_end)]
    tuning = calibration.loc[calibration.issued_at.ge(warm_up_end)]
    test = rows.loc[rows.issued_at.ge(test_start)]
    reference_cutoff = calibration.loc[calibration.ice.eq(0), "both"].quantile(
        BASELINE_QUANTILE, interpolation="higher")
    budget = measure(tuning, "both", reference_cutoff)["tasks"]
    print(f"Calibration task budget: {budget}", flush=True)

    comparison = []
    if args.prior_policies.exists():
        prior = pd.read_csv(args.prior_policies)
        keep = prior.loc[prior.policy.isin(["prior_calibration", "global_rolling", "causal_negative"])]
        comparison.extend(keep.to_dict("records"))
        print(f"Loaded {len(keep)} incumbent policy rows from {args.prior_policies}", flush=True)

    settings = {}
    for model in MODELS:
        incumbent = fixed.loc[fixed.split.eq("held_out") & fixed.model.eq(model)
                              & fixed.threshold_method.eq("prior_calibration")].iloc[0]["cutoff"]
        warm_negatives = warm_up.loc[warm_up.ice.eq(0), model].dropna()
        warm_seed = warm_negatives.quantile(BASELINE_QUANTILE, interpolation="higher")

        alert_rate = float((calibration[model] > incumbent).mean())
        tuning_rate = float((tuning[model] > incumbent).mean())
        chosen = min(
            ACI_GAMMAS,
            key=lambda gamma: abs(measure(tuning, model, aci_thresholds(
                tuning, model, warm_seed, tuning_rate, gamma))["tasks"] - budget),
        )
        test_aci = aci_thresholds(test, model, incumbent, alert_rate, chosen)
        settings.setdefault(model, {})["aci"] = {"gamma": chosen, "alert_rate": alert_rate}
        comparison.append({"policy": "alert_rate_aci", "model": model, **settings[model]["aci"],
                           **measure(test, model, test_aci)})

        quantile = rolling.loc[rolling.split.eq("held_out") & rolling.model.eq(model)].iloc[0]["quantile"]
        station_seed = rolling.loc[rolling.split.eq("held_out") & rolling.model.eq(model)].iloc[0]["fallback_cutoff"]
        station_series = score_cutoff(rows, model, quantile, station_seed)
        # The global branch needs its own budget-tuned quantile; reusing the station
        # quantile would make every blend weight match the budget trivially.
        global_quantile = tune_quantile(tuning, warm_up, model, budget)
        global_seed = calibration[model].quantile(global_quantile, interpolation="higher")
        global_series = global_score_cutoff(rows, model, global_quantile, global_seed)

        def shrunk_selection(weight):
            blended = (weight * station_series + (1 - weight) * global_series).loc[tuning.index]
            outcome = measure(tuning, model, blended)
            return (abs(outcome["tasks"] - budget), -outcome["events_hit"])

        weight = min(SHRINK_WEIGHTS, key=shrunk_selection)
        blended = weight * station_series + (1 - weight) * global_series
        settings[model]["shrink"] = {"weight_station": weight, "quantile": quantile,
                                     "global_quantile": global_quantile}
        comparison.append({"policy": "station_shrunk", "model": model, **settings[model]["shrink"],
                           **measure(test, model, blended.loc[test.index])})

        seed = calibration.loc[calibration.ice.eq(0), model].dropna().quantile(
            BASELINE_QUANTILE, interpolation="higher")

        def covariate_tasks(trial_quantile):
            tuning_cutoffs = covariate_thresholds(calibration, tuning, model, trial_quantile, seed)
            return measure(tuning, model, tuning_cutoffs)["tasks"]

        ceiling = 0.9995
        if covariate_tasks(ceiling) > budget:
            print(f"{model}: covariate policy cannot meet the budget; recording the most selective quantile",
                  flush=True)
            covariate_quantile = ceiling
        else:
            covariate_quantile = bisect(0.90, ceiling, covariate_tasks, budget, iterations=6)
        test_cutoffs = covariate_thresholds(rows, test, model, covariate_quantile, seed)
        settings[model]["covariate"] = {"quantile": covariate_quantile, "refit_days": REFIT_DAYS}
        comparison.append({"policy": "covariate_negative", "model": model, **settings[model]["covariate"],
                           **measure(test, model, test_cutoffs)})
        print(f"{model}: aci gamma={chosen}, shrink w={weight}, covariate q={covariate_quantile:.4f}", flush=True)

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
            "alert_rate_aci": (
                "Global threshold stepped after every issuance by gamma*(target alert rate - fired), "
                "in the spirit of adaptive conformal inference; target rate is the incumbent policy's "
                "calibration alert rate and gamma is chosen on the tuning window at the task budget."
            ),
            "covariate_negative": (
                f"Quantile regression of verified-negative scores on {COVARIATES} plus diurnal and annual "
                f"phase, refitted every {REFIT_DAYS} days on negatives verified before each refit; "
                "the quantile level is tuned on the tuning window at the task budget."
            ),
            "station_shrunk": (
                "Convex blend of the per-station and network-wide rolling quantiles at the parent "
                "quantiles; the station weight is chosen on the tuning window at the task budget."
            ),
        },
        "settings": settings,
        "question": (
            "Can online adaptation keep the workload matched without the per-station normalization "
            "that cancelled the absolute signal of local road-temperature features?"
        ),
    }
    (args.output / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    columns = ["policy", "model", "tasks", "events_hit", "false_verified_tasks", "median_lead_minutes"]
    print(metrics[columns].round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
