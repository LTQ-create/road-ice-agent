"""Issue a T+30 Ice Warning forecast from a time-limited Iowa RWIS archive."""

import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd
from threadpoolctl import threadpool_limits

from iem_alert_physical_comparison import CONTEXT, join_context
from iem_icing_coverage_replay import (
    COMMON, HORIZON, UPLOAD_DELAY, VARIANTS, donors_for, fit_base_models,
    label_windows, load, site_features, site_windows,
)
from iem_prospective_ice_replay import DATES, QUANTILE
from iem_sensor_score_stacking import features, fit_stack


TARGET = "Ice Warning"


def as_utc(value):
    time = pd.Timestamp(value)
    if pd.isna(time):
        raise ValueError("An issuance timestamp is required")
    return time if time.tzinfo is None else time.tz_convert("UTC").tz_localize(None)


def utc_string(time):
    return None if pd.isna(time) else time.tz_localize("UTC").isoformat()


def through(traces, time):
    return {site: trace.loc[trace.obtime.le(time)].reset_index(drop=True) for site, trace in traces.items()}


def fit_site(traces, locations, site, fit_at):
    history = through(traces, fit_at)
    labels = {donor: label_windows(trace, target_status=TARGET)
              for donor, trace in history.items() if donor != site}
    for donor in labels:
        labels[donor] = labels[donor].loc[labels[donor].label_available_at.lt(fit_at)].reset_index(drop=True)
    windows = pd.concat([site_windows(history, labels, donor, locations, site)
                         for donor in labels if not labels[donor].empty], ignore_index=True)
    events = int(windows.groupby("station").first_ice_at.nunique().sum())
    if events < 5 or windows.ice.nunique() != 2:
        raise ValueError("Insufficient verified training events before the issuance season")
    return fit_base_models(windows), windows.ice.mean(), windows, events


def fit_physical_stack(historical, traces, locations, winter, fit_at):
    if historical.label_available_at.ge(fit_at).any():
        raise ValueError("The calibration set overlaps the issuance season")
    prior = join_context(through(traces, fit_at), locations, historical)
    cutoff = pd.Timestamp(f"{winter - 1}-12-01")
    training = prior.loc[prior.label_available_at.lt(cutoff)]
    development = prior.loc[prior.issued_at.ge(cutoff)]
    if training.ice.nunique() != 2 or development.ice.nunique() != 2:
        raise ValueError("Stack fitting and development need both outcomes")
    model = fit_stack(training, predictors=features(training).join(training[CONTEXT]))
    scores = pd.Series(
        model.predict_proba(features(development).join(development[CONTEXT]))[:, 1],
        index=development.index,
    )
    threshold = scores.loc[development.ice.eq(0)].quantile(QUANTILE, interpolation="higher")
    return model, threshold, training.label_available_at.max(), development.label_available_at.max()


def score_inputs(inputs, models, climatology, stack):
    scored = inputs.assign(climatology=climatology)
    for name, model in models.items():
        scored[name] = model.predict_proba(inputs[COMMON + VARIANTS[name]])[:, 1]
    return scored.assign(score=stack.predict_proba(features(scored).join(scored[CONTEXT]))[:, 1])


def forecast(traces, locations, site, issue, models, climatology, stack):
    inputs = site_features(through(traces, issue), site, locations, site, pd.DatetimeIndex([issue]))
    if inputs.empty:
        raise ValueError(f"No valid fixed-station input at {issue} for {site}")
    return score_inputs(inputs, models, climatology, stack)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/finland-reference"))
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--station", required=True)
    parser.add_argument("--as-of", action="append", required=True, help="UTC or offset-aware timestamp")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    run = json.loads((args.replay / "run.json").read_text(encoding="utf-8"))
    archive_hash = hashlib.sha256(args.archive.read_bytes()).hexdigest()
    if run["target_status"] != TARGET or run["archive_sha256"] != archive_hash:
        raise ValueError("Calibration must come from the matching Ice Warning replay")
    winter = run["test_winter"]
    fit_at = pd.Timestamp(f"{winter}-12-01")
    winter_end = pd.Timestamp(f"{winter + 1}-04-01")
    issues = [as_utc(value) for value in args.as_of]
    if not all(fit_at <= issue < winter_end for issue in issues):
        raise ValueError("Issue times must lie in the archived forecast winter")

    raw, locations = load(args.cache, [args.archive])
    traces = {site: trace.reset_index(drop=True) for site, trace in raw.groupby("station")}
    if args.station not in traces or args.station not in locations:
        raise ValueError(f"Unknown RWIS station {args.station}")
    historical = pd.read_csv(args.replay / "calibration-predictions.csv",
                             parse_dates=[*DATES, "mobile_at", "surface_at"],
                             dtype={"temp_update": float, "local_wet": float})
    with threadpool_limits(limits=3):
        models, climatology, training, events = fit_site(traces, locations, args.station, fit_at)
        stack, threshold, stack_latest, threshold_latest = fit_physical_stack(
            historical, traces, locations, winter, fit_at,
        )
        records = []
        for issue in issues:
            row = forecast(traces, locations, args.station, issue, models, climatology, stack).iloc[0]
            records.append({
                "issued_at": utc_string(issue),
                "target_at": utc_string(issue + HORIZON),
                "score": float(row.score),
                "threshold": float(threshold),
                "suggest_verification": bool(row.score > threshold),
                "base_scores": {name: float(row[name]) for name in VARIANTS},
                "temperature_proxy_observed_at": utc_string(row.mobile_at),
                "surface_proxy_observed_at": utc_string(row.surface_at) if pd.notna(row.local_wet) else None,
            })
    report = {
        "station": args.station,
        "model_id": "iem-ice-warning-physical-context-v1",
        "forecast_target": "Transition to station-reported ice/water mixture within 30 minutes",
        "archive_status_code": TARGET,
        "simulated": True,
        "forecasts": records,
        "audit": {
            "source": run["source"],
            "archive_sha256": archive_hash,
            "fixed_donor_stations": list(donors_for(args.station, locations, traces, args.station)),
            "base_training_windows": len(training),
            "base_training_events": events,
            "base_training_latest_verification": utc_string(training.label_available_at.max()),
            "fit_cutoff": utc_string(fit_at),
            "stack_training_latest_verification": utc_string(stack_latest),
            "threshold_latest_verification": utc_string(threshold_latest),
            "threshold_quantile": QUANTILE,
            "threshold_method": "Fixed from verified negatives in the prior winter",
            "proxy_delay_seconds": UPLOAD_DELAY.total_seconds(),
            "proxy_source": "Archived fixed RWIS readings stand in for mobile and camera reports",
        },
    }
    rendered = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered, flush=True)


if __name__ == "__main__":
    main()
