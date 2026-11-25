"""Reproduce the published Michigan ACI replay under alternate same-time orders."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from export_replay_ledger import sha256_file, summarize
from iem_online_threshold_replay import aci_thresholds


def thresholds_in_order(frame, start, rate, gamma):
    theta = start
    thresholds = []
    for score in frame.score:
        thresholds.append(theta)
        if np.isfinite(score):
            theta = min(1.0, max(0.0, theta + gamma * ((score > theta) - rate)))
    return pd.Series(thresholds, index=frame.index)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, default=Path(
        "artifacts/iem-local-thermal-transfer/predictions.csv.gz"))
    parser.add_argument("--ledger", type=Path, default=Path("data/replay"))
    parser.add_argument("--output", type=Path, default=Path("experiments/results/iem-aci-tie-sensitivity"))
    args = parser.parse_args()

    manifest_path = args.ledger / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    policy = manifest["policies"]["alert_rate_aci"]
    settings = (policy["theta_start"], policy["target_alert_rate"], policy["gamma"])
    start, end = (manifest["holdout"][key] for key in ("start_utc", "end_utc"))
    entry = manifest["datasets"]["mi"]
    ledger_path = args.ledger / entry["file"]
    if sha256_file(ledger_path) != entry["sha256"]:
        raise ValueError("Michigan ledger does not match its manifest")

    dates = ["issued_at", "first_ice_at"]
    predictions = pd.read_csv(args.predictions, usecols=["station", *dates, "ice", "local_thermal"],
                              parse_dates=dates).rename(columns={"local_thermal": "score"})
    holdout = predictions.loc[predictions.issued_at.ge(start) & predictions.issued_at.lt(end)]
    single = holdout.sort_values("issued_at", kind="quicksort")
    pair = holdout.sort_values(["issued_at", "station"])
    stable = holdout.sort_values("issued_at", kind="stable")
    ledger = pd.read_csv(ledger_path, parse_dates=dates)
    if ledger.duplicated(["station", "issued_at"]).any():
        raise ValueError("Frozen replay needs unique station/issuance keys")
    shuffled = ledger.sample(frac=1, random_state=17)
    variants = {
        "legacy_frame": summarize(holdout, aci_thresholds(holdout, "score", *settings)),
        "issued_at_presort": summarize(single, aci_thresholds(single, "score", *settings)),
        "issued_at_station": summarize(pair, thresholds_in_order(pair, *settings)),
        "issued_at_stable": summarize(stable, thresholds_in_order(stable, *settings)),
        "frozen_theta": summarize(ledger, ledger.theta),
        "frozen_theta_shuffled": summarize(shuffled, shuffled.theta),
    }
    expected = tuple(entry["replay_check"]["alert_rate_aci"])
    if any(variants[name] != expected for name in ("legacy_frame", "frozen_theta", "frozen_theta_shuffled")):
        raise ValueError(f"Published replay did not reproduce: {variants}")

    args.output.mkdir(parents=True, exist_ok=True)
    table = args.output / "tie-order-metrics.csv"
    pd.DataFrame.from_dict(variants, orient="index", columns=[
        "tasks", "events_hit", "false_verified_tasks", "unverified_tasks",
    ]).rename_axis("variant").to_csv(table, lineterminator="\n")
    run = {
        "inputs_sha256": {path.as_posix(): sha256_file(path)
                          for path in (args.predictions, manifest_path, ledger_path)},
        "output_sha256_lf": {table.name: sha256_file(table)},
        "versions": {"pandas": pd.__version__, "numpy": np.__version__},
        "model": manifest["model"],
        "parameters": policy,
        "holdout": manifest["holdout"],
        "rows": len(holdout),
        "events": entry["events"],
        "rows_in_same_time_groups": int(holdout.issued_at.duplicated(keep=False).sum()),
        "ledger_score_and_theta_decimals": manifest["score_decimals"],
        "variants": {
            "legacy_frame": "Pass the original frame to aci_thresholds, which quicksorts by issued_at once.",
            "issued_at_presort": "Quicksort by issued_at before passing to the legacy helper, which sorts again.",
            "issued_at_station": "Sort by issued_at then station, step once in that order without a second sort.",
            "issued_at_stable": "Stable sort by issued_at against the source frame, then step once in that order.",
            "frozen_theta": "Use the ledger's per-issuance theta with no recursion.",
            "frozen_theta_shuffled": "Shuffle complete ledger rows with seed 17 and use stored theta.",
        },
    }
    (args.output / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
