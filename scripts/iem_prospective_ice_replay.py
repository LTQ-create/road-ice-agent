"""Test Iowa ice-onset alerts on a new winter using only earlier threshold data."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from iem_icing_coverage_replay import label_windows, load, relative_scores, replay, site_windows


QUANTILE = 0.99
CALIBRATION_PERIOD = "14D"
MIN_VERIFIED_WINDOWS = 500
DATES = ["issued_at", "label_available_at", "first_ice_at"]


def adaptive_threshold(scores, windows, initial_threshold, *, quantile=QUANTILE):
    """Recalculate from earlier scores once their verification windows have ended."""
    thresholds = pd.Series(initial_threshold, index=windows.index)
    for _, part in windows.groupby("station"):
        part = part.sort_values("issued_at")
        issue = pd.DatetimeIndex(part.issued_at)
        verified = pd.DatetimeIndex(part.label_available_at)
        past = pd.Series(scores.loc[part.index].to_numpy(), index=verified)
        timeline = past.reindex(issue.union(verified).sort_values())
        rolling = timeline.rolling(CALIBRATION_PERIOD, min_periods=MIN_VERIFIED_WINDOWS, closed="left")
        cutoff = rolling.quantile(quantile, interpolation="higher").reindex(issue)
        thresholds.loc[part.index] = cutoff.fillna(initial_threshold).to_numpy()
    return thresholds


def compare_thresholds(previous, later):
    first_issue = later.issued_at.min()
    calibrated = previous.loc[previous.ice.eq(0) & previous.label_available_at.lt(first_issue)]
    if calibrated.empty:
        raise ValueError("Previous verified negative windows are required for calibration")
    scores = relative_scores(later)
    initial = relative_scores(calibrated).quantile(QUANTILE, interpolation="higher")
    positive = later.ice.eq(1)
    events = later.loc[positive, ["station", "first_ice_at"]].drop_duplicates().shape[0]
    negatives = int((~positive).sum())
    records = []
    for model, model_scores in scores.items():
        cutoff = adaptive_threshold(model_scores, later, initial[model])
        for method, threshold in [("fixed_prior_winters", initial[model]), ("rolling_verified", cutoff)]:
            alerts = model_scores.gt(threshold)
            hits = later.loc[alerts & positive].groupby(["station", "first_ice_at"]).issued_at.min()
            lead = (hits.index.get_level_values("first_ice_at") - hits).dt.total_seconds() / 60
            false_windows = int((alerts & ~positive).sum())
            records.append((model, method, events, len(hits), negatives, false_windows,
                            false_windows / negatives if negatives else np.nan, lead.median(), initial[model]))
    return pd.DataFrame(records, columns=[
        "model", "threshold", "events", "events_alerted", "negative_windows", "false_alert_windows",
        "false_alert_rate", "median_lead_min", "initial_relative_threshold",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/finland-reference"))
    parser.add_argument("--archive", type=Path, required=True, help="New winter CSV, outside the historical file glob")
    parser.add_argument("--winter", type=int, default=2025, help="Year containing the start of the held-out winter")
    parser.add_argument("--previous", type=Path, help="Earlier predictions for the original Ice target")
    parser.add_argument("--target-status", choices=["Ice", "Ice Warning"], default="Ice")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    previous = None
    if args.target_status == "Ice":
        baseline = args.previous or Path("artifacts/iem-icing-coverage/predictions.csv")
        previous = pd.read_csv(baseline, parse_dates=DATES, dtype={"temp_update": float, "local_wet": float})
    elif args.previous:
        parser.error("Compute a same-target calibration set for Ice Warning without --previous")
    boundary = pd.Timestamp(f"{args.winter}-12-01")
    if previous is not None and previous.label_available_at.max() >= boundary:
        raise ValueError("Calibration predictions overlap the new winter")

    raw, locations = load(args.cache, [args.archive])
    traces = {site: trace.reset_index(drop=True) for site, trace in raw.groupby("station")}
    labels = {site: label_windows(trace, target_status=args.target_status) for site, trace in traces.items()}
    print(f"{len(raw):,} archived samples from {len(traces)} stations", flush=True)
    evaluated = []
    for site in traces:
        features = site_windows(traces, labels, site, locations, site)
        if not features.empty:
            evaluated.append(features)
    windows = pd.concat(evaluated, ignore_index=True)
    windows["winter"] = windows.issued_at.dt.year - windows.issued_at.dt.month.lt(12).astype(int)
    cohort = windows.loc[windows.winter.eq(args.winter)]
    coverage = cohort.groupby("station").agg(
        windows=("ice", "size"), positive_windows=("ice", "sum"), events=("first_ice_at", "nunique"),
    )
    args.output.mkdir(parents=True, exist_ok=True)
    coverage.to_csv(args.output / "coverage.csv")
    print(f"{len(cohort):,} labeled windows, {coverage.events.sum()} {args.target_status} transitions in the new winter", flush=True)
    winters = {args.winter}
    if previous is None:
        winters.update((args.winter - 2, args.winter - 1))
    with threadpool_limits(limits=3):
        forecasts, folds = replay(traces, labels, locations, windows, winters=winters)
    folds.to_csv(args.output / "training-folds.csv", index=False)
    if not forecasts:
        raise ValueError("No held-out station has both a usable test winter and prior training data")
    all_issued = pd.concat(forecasts, ignore_index=True)
    issued = all_issued.loc[all_issued.period.eq(f"winter_{args.winter}")].copy()
    if issued.empty:
        raise ValueError("No forecasts in the held-out winter")
    if not issued.issued_at.ge(boundary).all() or not issued.period.eq(f"winter_{args.winter}").all():
        raise ValueError("Predictions outside the prospective winter")
    if issued.duplicated(["station", "issued_at"]).any():
        raise ValueError("Duplicate test forecasts")
    if previous is None:
        previous = all_issued.loc[all_issued.label_available_at.lt(boundary)].copy()
        previous.to_csv(args.output / "calibration-predictions.csv", index=False)
    compared = compare_thresholds(previous, issued)
    issued.to_csv(args.output / "predictions.csv", index=False)
    compared.to_csv(args.output / "threshold-metrics.csv", index=False)
    (args.output / "run.json").write_text(json.dumps({
        "source": "https://mesonet.agron.iastate.edu/RWIS/",
        "archive_sha256": hashlib.sha256(args.archive.read_bytes()).hexdigest(),
        "test_winter": args.winter,
        "scored_windows": len(issued),
        "design": "Previously used station cohort, spatial holdout and strictly earlier training winters.",
        "target_status": args.target_status,
        "label": f"Clear to station-reported {args.target_status} within 30 minutes.",
        "initial_threshold_quantile": QUANTILE,
        "adaptive_threshold": f"Prior verified forecast scores from {CALIBRATION_PERIOD}, at least {MIN_VERIFIED_WINDOWS} windows.",
        "mobile_and_camera": "Historical fixed-site readings sampled as proxies under the existing replay protocol.",
        "unit": "Events are station transitions to the literal target code. False alerts are overlapping windows.",
    }, indent=2) + "\n", encoding="utf-8")
    print(compared.round(5).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
