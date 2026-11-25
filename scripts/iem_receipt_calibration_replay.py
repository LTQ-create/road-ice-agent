"""Calibrate frozen Michigan scores on causal Indiana archive proxy receipts."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from export_replay_ledger import sha256_file
from iem_alert_physical_comparison import cooldown_selection
from iem_exact_ice_replay import measure
from iem_icing_coverage_replay import HORIZON


MODEL = "local_thermal"
WINDOW_DAYS = (1, 3, 7, 14, 30)
RECEIPT_CAPS = (25, 50, 100, 250, 500, None)
MIN_NEGATIVES = 25
WARMUP_ALERT_CUTOFF = 0.5
TAIL_QUANTILE = 0.99
BALANCED_QUANTILES = (0.50, 0.75, 0.90, 0.95, 0.99)
EVENT_KEY = ["station", "first_ice_at"]
DATE_FIELDS = ["issued_at", "label_available_at", "first_ice_at"]


def collection_streams(warmup):
    # Decide which checks to send before looking at any of their outcomes.
    scored = warmup.loc[np.isfinite(warmup[MODEL])].sort_values(["issued_at", "station"])
    slots = scored.assign(slot=scored.issued_at.dt.floor("6h"))
    first_in_slot = slots.drop_duplicates(["station", "slot"])
    return {
        "alert_only": cooldown_selection(scored, scored[MODEL], WARMUP_ALERT_CUTOFF),
        "control_6h": cooldown_selection(first_in_slot, first_in_slot[MODEL], -np.inf),
        "control_30min": cooldown_selection(scored, scored[MODEL], -np.inf),
    }


def receipt_prefix(checks, deadline, cap):
    available = checks.ice.isin([0, 1]) & checks.label_available_at.le(deadline)
    verified = checks.loc[available].sort_values(["label_available_at", "station", "issued_at"])
    reached = cap is not None and len(verified) >= cap
    fit_at = verified.iloc[cap - 1].label_available_at if reached else deadline
    # Stop taking new checks once the last requested receipt has arrived.
    attempted = checks.loc[checks.issued_at.lt(fit_at)]
    selected = verified.iloc[:cap] if reached else verified
    if not (selected.label_available_at.le(fit_at).all()
            and selected.issued_at.lt(fit_at).all()):
        raise ValueError("A receipt was used before it became available")
    ready = attempted.ice.isin([0, 1]) & attempted.label_available_at.le(fit_at)
    return selected, {
        "fit_at_utc": fit_at.isoformat(),
        "cap_reached": reached if cap is not None else None,
        "checks_sent": len(attempted),
        "checks_no_archive_verification": int(attempted.ice.isna().sum()),
        "checks_pending_at_fit": int((attempted.ice.notna() & ~ready).sum()),
        "verified_receipts_available_at_fit": int(ready.sum()),
        "verified_receipts_used": len(selected),
        "latest_used_label_available_at_utc": (selected.label_available_at.max().isoformat()
                                               if len(selected) else None),
    }


def fit_thresholds(samples, seed):
    negatives = samples.loc[samples.ice.eq(0), MODEL]
    positives = samples.loc[samples.ice.eq(1)].sort_values("label_available_at", kind="stable")
    positives = positives.drop_duplicates(EVENT_KEY)[MODEL]
    if len(negatives) < MIN_NEGATIVES:
        return {name: (seed, "too_few_negatives") for name in ("negative_q99", "balanced")}
    q99 = float(negatives.quantile(TAIL_QUANTILE, interpolation="higher"))
    if positives.empty:
        balanced = (seed, "no_positive_event")
    else:
        cutoffs = negatives.quantile(BALANCED_QUANTILES, interpolation="higher").unique()
        # Maximize empirical sensitivity minus false-positive rate. Each observed
        # onset contributes once, using its earliest available receipt.
        best = max(cutoffs, key=lambda cutoff: (
            positives.gt(cutoff).mean() - negatives.gt(cutoff).mean(), cutoff))
        balanced = (float(best), "fit")
    return {"negative_q99": (q99, "fit"), "balanced": balanced}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, default=Path(
        "artifacts/iem-receipt-calibration-scores/transfer-predictions.csv.gz"))
    parser.add_argument("--parent-run", type=Path, default=Path(
        "artifacts/iem-receipt-calibration-scores/run.json"))
    parser.add_argument("--manifest", type=Path, default=Path("data/replay/manifest.json"))
    parser.add_argument("--output", type=Path, default=Path("experiments/results/iem-receipt-calibration"))
    args = parser.parse_args()

    if not args.predictions.is_file():
        parser.error(f"Missing Indiana scores with label availability: {args.predictions}")
    parent = json.loads(args.parent_run.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    seed = manifest["policies"]["prior_calibration"]["cutoff"]
    start, boundary, end = (pd.Timestamp(parent[f"{part}_utc"])
                            for part in ("calibration_start", "test_start", "test_end"))
    cohort = parent["external_holdout"]
    frozen_at = cohort.get("cohort_frozen_at_utc")
    if not frozen_at or pd.Timestamp(frozen_at) > start:
        parser.error("Rebuild Indiana scores with --transfer-cohort-as-of no later than collection start")
    if any(pd.Timestamp(fold["latest_training_verification"]) >= start for fold in parent["folds"]):
        parser.error("The frozen Michigan models must be trained before collection starts")
    if sha256_file(args.predictions) != cohort["predictions_sha256"]:
        parser.error("Indiana score file does not match its source run fingerprint")
    if pd.Timestamp(manifest["holdout"]["start_utc"]) > boundary:
        parser.error("The frozen Michigan baseline must be available by the evaluation start")
    rows = pd.read_csv(args.predictions, usecols=["station", MODEL, "ice", *DATE_FIELDS],
                       parse_dates=DATE_FIELDS)
    verified = rows.loc[rows.ice.notna()]
    positive = verified.loc[verified.ice.eq(1)]
    if (rows.duplicated(["station", "issued_at"]).any()
            or not verified.ice.isin([0, 1]).all()
            or not verified.label_available_at.ge(verified.issued_at + HORIZON).all()
            or not positive.first_ice_at.gt(positive.issued_at).all()
            or not positive.first_ice_at.le(positive.issued_at + HORIZON).all()):
        raise ValueError("Expected unique Indiana issuances with verified outcomes after the 30-minute horizon")
    warmup = rows.loc[rows.issued_at.ge(start) & rows.issued_at.le(boundary - HORIZON)]
    test = rows.loc[rows.issued_at.ge(boundary) & rows.issued_at.lt(end)]
    event_scores = test.loc[test.ice.eq(1)].groupby(EVENT_KEY)[MODEL].agg(
        scored_windows="count", peak_score="max").reset_index()
    if event_scores.peak_score.notna().sum() == 0:
        raise ValueError("No Indiana holdout event had a score")

    # Reuse the project's outcome and cooldown logic for every test policy.
    outcomes = {}

    def evaluate(cutoff):
        if cutoff not in outcomes:
            outcome = measure(test, MODEL, cutoff)
            outcome["events"] = len(event_scores)
            outcome["detection_rate"] = outcome["events_hit"] / outcome["events"]
            outcome["task_precision"] = outcome["events_hit"] / outcome["tasks"] if outcome["tasks"] else None
            outcomes[cutoff] = outcome
        return outcomes[cutoff]

    metrics = [{"collection": "none", "policy": "michigan_frozen", "cutoff": seed, **evaluate(seed)}]
    # Any valid constant cutoff that hits must be below at least one known event
    # peak. Earliest-first cooldown maximizes the count of spaced tasks, so adding
    # candidates by lowering that cutoff cannot reduce total task count.
    oracle_cutoff = float(np.nextafter(event_scores.peak_score.max(), -np.inf))
    metrics.append({"collection": "none", "policy": "oracle_static_workload_bound",
                    "cutoff": oracle_cutoff, **evaluate(oracle_cutoff)})

    for collection, checks in collection_streams(warmup).items():
        for days in WINDOW_DAYS:
            deadline = min(start + pd.Timedelta(days=days), boundary)
            for cap in RECEIPT_CAPS:
                samples, audit = receipt_prefix(checks, deadline, cap)
                positive = samples.loc[samples.ice.eq(1)]
                for policy, (cutoff, status) in fit_thresholds(samples, seed).items():
                    metrics.append({
                        "collection": collection, "policy": policy, "max_days": days,
                        "receipt_cap": cap, "fit_status": status,
                        "fit_elapsed_hours": (pd.Timestamp(audit["fit_at_utc"]) - start).total_seconds() / 3600,
                        **audit, "negative_receipts_used": int(samples.ice.eq(0).sum()),
                        "positive_receipts_used": len(positive),
                        "positive_events_used": len(positive.drop_duplicates(EVENT_KEY)),
                        "first_used_positive_available_at_utc": (positive.label_available_at.min().isoformat()
                                                                  if len(positive) else None),
                        "cutoff": cutoff, **evaluate(cutoff),
                    })

    args.output.mkdir(parents=True, exist_ok=True)
    outputs = {
        "cold-start-metrics.csv": pd.DataFrame(metrics),
        "holdout-event-scores.csv": event_scores,
    }
    for name, frame in outputs.items():
        frame.to_csv(args.output / name, index=False, lineterminator="\n")
    run = {
        "inputs_sha256": {path.as_posix(): sha256_file(path)
                          for path in (args.predictions, args.parent_run, args.manifest)},
        "output_sha256_lf": {name: sha256_file(args.output / name) for name in outputs},
        "versions": {"pandas": pd.__version__, "numpy": np.__version__},
        "model": MODEL,
        "network": "Indiana RWIS, scored by frozen Michigan models",
        "source_lineage": {"external_archive_sha256": cohort["archive_sha256"],
                           "michigan_archives_sha256": parent["archive_sha256"],
                           "cohort_frozen_at_utc": frozen_at, "cohort_stations": cohort["cohort_stations"],
                           "latest_michigan_model_training_verification_utc": max(
                               fold["latest_training_verification"] for fold in parent["folds"])},
        "label_origin": "Public archive proxy T+30 window outcomes, no field inspection receipts",
        "windows_utc": {"collection_start": start.isoformat(), "holdout_start": boundary.isoformat(),
                        "holdout_end_exclusive": end.isoformat()},
        "parameters": {"window_days": WINDOW_DAYS, "receipt_caps": RECEIPT_CAPS,
                       "minimum_negatives": MIN_NEGATIVES, "negative_quantile": TAIL_QUANTILE,
                       "balanced_candidate_negative_quantiles": BALANCED_QUANTILES,
                       "cooldown_minutes": HORIZON.total_seconds() / 60, "michigan_cutoff": seed,
                       "warmup_alert_cutoff": WARMUP_ALERT_CUTOFF},
        "series": {
            "alert_only": "Collect only alerts above the prespecified 0.5 cutoff after station cooldown. "
                          "The Michigan comparison cutoff is available only from holdout start and does not select checks.",
            "control_6h": "Take the first scored issuance per station per UTC six-hour bin, then apply cooldown.",
            "control_30min": "Take the earliest scored issuance whenever the station cooldown permits.",
        },
        "policies": {
            "michigan_frozen": "Strict score > Michigan seed cutoff, no Indiana receipts.",
            "negative_q99": "Higher-interpolated 0.99 quantile of verified negatives, with seed fallback.",
            "balanced": "Choose the negative-quantile candidate maximizing sensitivity minus false-positive rate; "
                        "one earliest available positive per onset; ties choose the higher cutoff. Use seed if "
                        "no positive event or too few negatives. This policy does not enforce a workload cap.",
            "oracle_static_workload_bound": "Diagnostic only. Use the next float below the largest holdout "
                                            "positive score to bound minimum tasks for any constant cutoff that hits.",
        },
        "causality": "Freeze station cohort and source models before collection. Uses the upstream scoring "
                     "pipeline's backward-only observation joins. Collect only before holdout, with the last possible "
                     "check at least 30 minutes before it. "
                     "Fit on receipt prefixes sorted by availability, station and issuance, at the earlier of "
                     "the deadline or the cap-th receipt. Only verified labels available by fit_at enter a fit. "
                     "Freeze cutoffs through holdout. Holdout outcomes are evaluation-only except in the oracle diagnostic.",
        "collection_population": {"issuances": len(warmup), "stations": int(warmup.station.nunique()),
                                  "archive_positive_events": len(warmup.loc[warmup.ice.eq(1), EVENT_KEY]
                                                                 .drop_duplicates())},
        "holdout": {"issuances": len(test), "stations": int(test.station.nunique()),
                    "events": len(event_scores), "verified_positive_windows": int(test.ice.eq(1).sum()),
                    "verified_negative_windows": int(test.ice.eq(0).sum()),
                    "unverified_windows": int(test.ice.isna().sum())},
        "limits": "One external network and one seasonal split. Receipt caps and schedules are sensitivity "
                  "scenarios. An observed minimum is not an identified sample requirement. Archive outcome "
                  "availability does not model field crews, readiness, adjudication delay or selection bias.",
    }
    (args.output / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {len(metrics)} scenarios and {len(event_scores)} holdout events to {args.output}")


if __name__ == "__main__":
    main()
