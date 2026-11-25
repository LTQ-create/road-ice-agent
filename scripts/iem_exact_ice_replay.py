"""Test road-ice verification on a later period and on geographically held-out sites."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from iem_alert_physical_comparison import CONTEXT, cooldown_selection
from iem_icing_coverage_replay import (
    CLEAR, COMMON, HORIZON, UPLOAD_DELAY, VARIANTS, fit_base_models, label_windows, site_features,
)
from iem_sensor_score_stacking import event_weights


COMPETING = ("Ice Warning", "Snow/Ice Warning", "Snow", "Slush")
PHYSICAL_FIELDS = list(dict.fromkeys([*COMMON, *VARIANTS["both"], *CONTEXT]))
LOCAL_FIELDS = ["local_temp", "local_change30", "local_dew_gap"]
MODEL_FIELDS = {
    "fixed": COMMON,
    "both": [*COMMON, *VARIANTS["both"]],
    "physical_boosted": PHYSICAL_FIELDS,
    "local_thermal": [*PHYSICAL_FIELDS, *LOCAL_FIELDS],
}
MODELS = tuple(MODEL_FIELDS)
REFERENCE = "both"
FOLDS = 4
ROLLING_DAYS = 14
MIN_ROLLING_SCORES = 150


def read_archive(paths):
    raw = pd.concat([pd.read_csv(path, parse_dates=["obtime"]) for path in paths], ignore_index=True)
    raw = raw.drop_duplicates(["station", "obtime"]).sort_values("obtime")
    for field in ("tmpf", "dwpf", "tfs0"):
        temp = (raw[field] - 32) * (5 / 9)
        raw[field] = temp.where(temp.between(-50, 60))
    raw["wet"] = raw.tfs0_text.ne("Dry").astype(float).where(raw.tfs0_text.isin(CLEAR))
    return raw


def choose_sites(training_raw):
    usable = training_raw.dropna(subset=["latitude", "longitude", "tmpf", "tfs0"])
    coverage = usable.groupby("station").agg(
        readings=("obtime", "size"), latitude=("latitude", "first"), longitude=("longitude", "first"),
    )
    # Sites need both temperature channels before calibration. Co-located IDs need one representative.
    viable = coverage.loc[coverage.readings.ge(250)].sort_values("readings", ascending=False, kind="stable")
    cohort = viable.drop_duplicates(["latitude", "longitude"]).sort_values(["latitude", "longitude"])
    if len(cohort) < 2 * FOLDS:
        raise ValueError("Not enough pre-calibration stations with both temperature channels")
    return {site: (row.latitude, row.longitude) for site, row in cohort.iterrows()}


def status_labels(trace):
    return label_windows(trace, issue_delay=UPLOAD_DELAY, competing_states=COMPETING)


def fit_fold(history, labels, locations):
    examples = []
    for site in history:
        known = labels[site]
        if known.empty:
            continue
        inputs = site_features(history, site, locations, site, pd.DatetimeIndex(known.issued_at), local_thermal=True)
        examples.append(known.merge(inputs, on="issued_at", validate="one_to_one"))
    training = pd.concat(examples, ignore_index=True)
    if training.ice.nunique() != 2:
        raise ValueError("The geographically held-out fold needs both verified training classes")
    baseline = fit_base_models(training)
    models = {name: baseline[name] for name in ("fixed", "both")}
    weights = event_weights(training)
    for name in ("physical_boosted", "local_thermal"):
        model = HistGradientBoostingClassifier(
            max_iter=100, max_leaf_nodes=15, min_samples_leaf=100, learning_rate=0.06,
            l2_regularization=2.0, early_stopping=False, random_state=0,
        )
        model.fit(training[MODEL_FIELDS[name]], training.ice, sample_weight=weights)
        models[name] = model
    return models, training


def predict_site(site, trace, donors, locations, calibration_start, test_end, models):
    observed = trace.loc[trace.tfs0_text.isin(CLEAR), "obtime"]
    schedule = pd.DatetimeIndex(observed + UPLOAD_DELAY)
    schedule = schedule[(schedule >= calibration_start) & (schedule < test_end)]
    issued = pd.DataFrame({"station": site, "issued_at": schedule})
    if issued.empty:
        return issued.assign(**{name: np.nan for name in MODELS})
    inputs = site_features({**donors, site: trace}, site, locations, site, schedule, local_thermal=True)
    if inputs.empty:
        return issued.assign(**{name: np.nan for name in MODELS})

    scores = inputs[["station", "issued_at", "mobile_at", *LOCAL_FIELDS]].assign(
        fused_temp=inputs.fixed_temp + inputs.temp_update,
    )
    for name, model in models.items():
        scores[name] = model.predict_proba(inputs[MODEL_FIELDS[name]])[:, 1]
    return issued.merge(scores, on=["station", "issued_at"], how="left", validate="one_to_one")


def attach_outcomes(predictions, trace, calibration_end, test_end):
    truth = status_labels(trace)
    verified_by = truth.issued_at.lt(calibration_end).map({True: calibration_end, False: test_end})
    truth = truth.loc[truth.label_available_at.lt(verified_by)]
    return predictions.merge(truth, on="issued_at", how="left", validate="one_to_one")


def measure(windows, model, threshold):
    accepted = cooldown_selection(windows, windows[model], threshold)
    positives = accepted.loc[accepted.ice.eq(1)]
    events = positives.groupby(["station", "first_ice_at"]).issued_at.min()
    lead = (events.index.get_level_values("first_ice_at") - events).dt.total_seconds() / 60
    return {
        "tasks": len(accepted),
        "false_verified_tasks": int(accepted.ice.eq(0).sum()),
        "unverified_tasks": int(accepted.ice.isna().sum()),
        "events_hit": len(events),
        "median_lead_minutes": lead.median(),
    }


def budget_cutoff(windows, model, budget):
    # Earliest-first cooldown maximizes the number of non-overlapping 30-minute tasks.
    # Tightening a global cutoff therefore cannot increase the total task count.
    candidates = np.r_[-np.inf, np.unique(windows[model].dropna().to_numpy())]
    low, high = 0, len(candidates) - 1
    if len(cooldown_selection(windows, windows[model], candidates[low])) <= budget:
        return candidates[low]
    while high - low > 1:
        middle = (low + high) // 2
        count = len(cooldown_selection(windows, windows[model], candidates[middle]))
        if count <= budget:
            high = middle
        else:
            low = middle
    return candidates[high]


def evaluate(windows, calibration_end, test_start):
    calibration = windows.loc[windows.issued_at.lt(calibration_end)]
    test = windows.loc[windows.issued_at.ge(test_start)]
    if calibration.ice.nunique() != 2 or test.ice.nunique() != 2:
        raise ValueError("Calibration and holdout each need verified positives and negatives")
    prior_cutoff = calibration.loc[calibration.ice.eq(0), REFERENCE].quantile(0.99, interpolation="higher")
    if not np.isfinite(prior_cutoff):
        raise ValueError("No verified calibration negatives have baseline scores")
    budget = measure(calibration, REFERENCE, prior_cutoff)["tasks"]
    cutoffs = {model: budget_cutoff(calibration, model, budget) for model in MODELS if model != REFERENCE}
    cutoffs[REFERENCE] = prior_cutoff
    test_budget = measure(test, REFERENCE, prior_cutoff)["tasks"]

    rows = []
    for name, part in [("calibration", calibration), ("held_out", test)]:
        for model in MODELS:
            verified = part.loc[part.ice.notna() & part[model].notna()]
            if verified.ice.nunique() != 2:
                raise ValueError(f"{name} needs both outcome classes with valid prediction inputs")
            cases = part.loc[part.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
            ranking = {"split": name, "model": model, "events": len(cases), "scheduled_issues": len(part),
                       "scored_issues": int(part[model].notna().sum()), "verified_scored_issues": len(verified),
                       "average_precision": average_precision_score(verified.ice, verified[model])}
            rows.append({**ranking, "threshold_method": "prior_calibration", "cutoff": cutoffs[model],
                         **measure(part, model, cutoffs[model])})
            if name == "held_out":
                diagnostic_cutoff = prior_cutoff if model == REFERENCE else budget_cutoff(part, model, test_budget)
                rows.append({**ranking, "threshold_method": "equal_heldout_task_count", "cutoff": diagnostic_cutoff,
                             **measure(part, model, diagnostic_cutoff)})
    return pd.DataFrame(rows)


def score_cutoff(windows, model, quantile, seed):
    thresholds = pd.Series(seed, index=windows.index)
    for _, part in windows.groupby("station"):
        part = part.sort_values("issued_at")
        history = pd.Series(part[model].to_numpy(), index=pd.DatetimeIndex(part.issued_at))
        cutoffs = history.rolling(
            f"{ROLLING_DAYS}D", closed="left", min_periods=MIN_ROLLING_SCORES,
        ).quantile(quantile, interpolation="higher")
        thresholds.loc[part.index] = cutoffs.fillna(seed).to_numpy()
    return thresholds


def evaluate_rolling(windows, calibration_start, calibration_end, test_start):
    warm_up_end = calibration_start + pd.Timedelta(days=7)
    calibration = windows.loc[windows.issued_at.lt(calibration_end)]
    warm_up = calibration.loc[calibration.issued_at.lt(warm_up_end)]
    tuning = calibration.loc[calibration.issued_at.ge(warm_up_end)]
    test = windows.loc[windows.issued_at.ge(test_start)]
    baseline = calibration.loc[calibration.ice.eq(0), REFERENCE].quantile(0.99, interpolation="higher")
    budget = measure(tuning, REFERENCE, baseline)["tasks"]
    if warm_up.empty or not budget:
        raise ValueError("The rolling policy needs a warm-up period and a calibration task budget")
    rows = []
    for model in MODELS:
        def threshold_at(quantile):
            seed = warm_up[model].quantile(quantile, interpolation="higher")
            return score_cutoff(calibration, model, quantile, seed).loc[tuning.index]

        low, high = 0.90, 1.0
        if len(cooldown_selection(tuning, tuning[model], threshold_at(high))) > budget:
            raise ValueError(f"{model} exceeds the calibration task budget at its most selective threshold")
        for _ in range(12):
            middle = (low + high) / 2
            count = len(cooldown_selection(tuning, tuning[model], threshold_at(middle)))
            if count <= budget:
                high = middle
            else:
                low = middle

        quantile = high
        final_seed = calibration[model].quantile(quantile, interpolation="higher")
        test_cutoffs = score_cutoff(windows, model, quantile, final_seed).loc[test.index]
        for name, part, thresholds in [
            ("calibration", tuning, threshold_at(quantile)),
            ("held_out", test, test_cutoffs),
        ]:
            events = part.loc[part.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
            rows.append({"split": name, "model": model, "quantile": quantile, "events": len(events),
                         "fallback_cutoff": final_seed, **measure(part, model, thresholds)})
    return pd.DataFrame(rows)


def evaluate_transfer(windows, rolling, test_start):
    test = windows.loc[windows.issued_at.ge(test_start)]
    events = test.loc[test.ice.eq(1), ["station", "first_ice_at"]].drop_duplicates()
    rows = []
    for config in rolling.loc[rolling.split.eq("calibration")].itertuples():
        model = config.model
        thresholds = score_cutoff(windows, model, config.quantile, config.fallback_cutoff).loc[test.index]
        verified = test.loc[test.ice.notna() & test[model].notna()]
        if verified.ice.nunique() != 2:
            raise ValueError("The external holdout needs verified negatives and positive events with valid inputs")
        rows.append({
            "model": model,
            "events": len(events),
            "scheduled_issues": len(test),
            "scored_issues": int(test[model].notna().sum()),
            "verified_scored_issues": len(verified),
            "average_precision": average_precision_score(verified.ice, verified[model]),
            "quantile_from_michigan": config.quantile,
            **measure(test, model, thresholds),
        })
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, action="append", required=True)
    parser.add_argument("--transfer-archive", type=Path, help="Indiana archive for an external-network holdout")
    parser.add_argument("--transfer-cohort-as-of", type=pd.Timestamp,
                        help="Freeze transfer sites using observations strictly before this UTC time")
    parser.add_argument("--calibration-start", default="2026-01-16")
    parser.add_argument("--calibration-end", help="UTC calibration cutoff; defaults to test start")
    parser.add_argument("--test-start", default="2026-02-15")
    parser.add_argument("--test-end", default="2026-04-01")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    calibration_start, test_start, test_end = map(pd.Timestamp, (args.calibration_start, args.test_start, args.test_end))
    calibration_end = pd.Timestamp(args.calibration_end) if args.calibration_end else test_start
    if not calibration_start < calibration_end <= test_start < test_end:
        raise ValueError("The calibration and test periods must be ordered")
    if args.transfer_cohort_as_of is not None and args.transfer_cohort_as_of > test_start:
        parser.error("Transfer cohort must be frozen no later than the test start")

    raw = read_archive(args.archive)
    raw = raw.loc[raw.obtime.lt(test_end)]
    locations = choose_sites(raw.loc[raw.obtime.lt(calibration_start)])
    traces = {site: trace.reset_index(drop=True)
              for site, trace in raw.loc[raw.station.isin(locations)].groupby("station")}
    history = {site: trace.loc[trace.obtime.lt(calibration_start)].reset_index(drop=True)
               for site, trace in traces.items()}
    prior = {site: status_labels(trace).loc[lambda frame: frame.label_available_at.lt(calibration_start)]
             for site, trace in history.items()}
    ordered = list(locations)
    print(f"Read {len(raw):,} observations; {len(ordered)} eligible stations", flush=True)
    independent = []
    transfer_locations = {}
    if args.transfer_archive:
        external = read_archive([args.transfer_archive])
        cohort_as_of = args.transfer_cohort_as_of or test_start
        transfer_locations = choose_sites(external.loc[external.obtime.lt(cohort_as_of)])
        transfer_traces = {
            site: trace.reset_index(drop=True) for site, trace in
            external.loc[external.station.isin(transfer_locations) & external.obtime.lt(test_end)].groupby("station")
        }
        print(f"Read {len(external):,} Indiana observations; {len(transfer_locations)} independent stations",
              flush=True)
    transfer_order = list(transfer_locations)
    folds, scored = [], []
    with threadpool_limits(limits=3):
        for index in range(FOLDS):
            held = set(ordered[index::FOLDS])
            fit_source = {site: trace for site, trace in history.items() if site not in held}
            models, training = fit_fold(fit_source, prior, locations)
            donors = {site: trace for site, trace in traces.items() if site not in held}
            for site in sorted(held):
                predictions = predict_site(site, traces[site], donors, locations,
                                           calibration_start, test_end, models)
                # Outcomes are attached only after every eligible issue has been scored.
                scored.append(attach_outcomes(predictions, traces[site], calibration_end, test_end))
            for site in transfer_order[index::FOLDS]:
                predictions = predict_site(site, transfer_traces[site], transfer_traces, transfer_locations,
                                           calibration_start, test_end, models)
                independent.append(attach_outcomes(predictions, transfer_traces[site], test_start, test_end))
            folds.append({
                "fold": index + 1, "held_out_stations": sorted(held),
                "training_windows": len(training),
                "training_events": int(training.groupby("station").first_ice_at.nunique().sum()),
                "latest_training_verification": training.label_available_at.max().isoformat(),
            })
            print(f"Scored fold {index + 1}/{FOLDS} ({len(held)} stations)", flush=True)

    windows = pd.concat(scored, ignore_index=True)
    metrics = evaluate(windows, calibration_end, test_start)
    rolling = evaluate_rolling(windows, calibration_start, calibration_end, test_start)
    args.output.mkdir(parents=True, exist_ok=True)
    windows.to_csv(args.output / "predictions.csv.gz", index=False)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    rolling.to_csv(args.output / "rolling-metrics.csv", index=False)
    summary = {
        "dataset": "IEM / NOAA MADIS Michigan RWIS",
        "source": "https://mesonet.agron.iastate.edu/request/rwis/fe.phtml?network=MI_RWIS",
        "raw_rows": len(raw),
        "archive_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in args.archive},
        "target_status": "Ice",
        "horizon_minutes": HORIZON.total_seconds() / 60,
        "issuance": "Every archived clear-status packet after a five-second proxy upload delay; issued before outcomes were attached.",
        "verification": "An exact station Ice report after a recent clear record. Frost, snow, slush and mixed ice warnings are competing conditions.",
        "proxy_observations": "Archived thermometry and status from the target station stand in for mobile thermometry and camera wetness.",
        "local_thermal_inputs": {
            "local_temp": "Last eligible uploaded road temperature.",
            "local_change30": "Change estimated from the two latest passes 5–40 minutes apart, in °C per 30 minutes.",
            "local_dew_gap": "Last uploaded surface temperature minus estimated dew point from fixed donors.",
        },
        "calibration_start_utc": calibration_start.isoformat(),
        "calibration_end_utc": calibration_end.isoformat(),
        "test_start_utc": test_start.isoformat(),
        "test_end_utc": test_end.isoformat(),
        "cohort": "Stations with at least 250 pre-calibration paired air/surface temperature readings; one representative per coordinate pair.",
        "folds": folds,
        "policy": "Causal fixed cutoffs chosen on earlier calibration under the both-sensor model's workload. All alerts compete for a 30-minute station cooldown.",
        "rolling_policy": f"{ROLLING_DAYS}-day per-station quantile, fitted to the earlier task budget using scores strictly before each issuance.",
        "diagnostic": "Equal holdout task count fits the score threshold to the held-out score distribution without using holdout outcomes.",
    }
    if args.transfer_archive:
        transfer = pd.concat(independent, ignore_index=True)
        transfer_metrics = evaluate_transfer(transfer, rolling, test_start)
        transfer.to_csv(args.output / "transfer-predictions.csv.gz", index=False)
        transfer_metrics.to_csv(args.output / "transfer-metrics.csv", index=False)
        summary["external_holdout"] = {
            "source": "https://mesonet.agron.iastate.edu/request/rwis/fe.phtml?network=IN_RWIS",
            "archive_sha256": hashlib.sha256(args.transfer_archive.read_bytes()).hexdigest(),
            "cohort_stations": len(transfer_locations),
            "stations_with_issuances": int(transfer.station.nunique()),
            "stations_scored_in_holdout": int(transfer.loc[
                transfer.issued_at.ge(test_start) & transfer[REFERENCE].notna(), "station",
            ].nunique()),
            "design": "Indiana observations served as inputs only; model fitting and threshold selection used Michigan only.",
            "fold_assignment": "Interleave Indiana sites by latitude and longitude across the four Michigan fits.",
            "rolling": "Earlier Indiana scores adapt each station's threshold with the frozen Michigan quantile.",
        }
        if args.transfer_cohort_as_of is not None:
            summary["external_holdout"]["cohort_frozen_at_utc"] = cohort_as_of.isoformat()
            summary["external_holdout"]["predictions_sha256"] = hashlib.sha256(
                (args.output / "transfer-predictions.csv.gz").read_bytes()).hexdigest()
        print("Indiana transfer", flush=True)
        print(transfer_metrics.round(5).to_string(index=False), flush=True)
    (args.output / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(metrics.round(5).to_string(index=False), flush=True)
    print(rolling.round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
