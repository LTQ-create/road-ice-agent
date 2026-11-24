"""Evaluate observation-constrained road temperature on the Jiangsu winter holdout."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from jiangsu_thermal_baseline import LEAD, STEP, WARMUP, evaluation, load_archive, windows


DONOR = "M9393"
TARGET = "M9474"
TEST_WINTER = "2312-2402"
TREND_STEPS = 3
DECAY = np.exp(-STEP / pd.Timedelta(minutes=30))


def fixed_blocks(frame, *, min_rows=WARMUP + LEAD + 1):
    return windows(frame.assign(issue_air=frame.AT, truth=frame.RST), min_rows=min_rows)


def recent_tendency(blocks):
    """Estimate unexplained heating/cooling using a 15-minute past window."""
    trends = []
    for block in blocks:
        temperatures = block.RST.to_numpy()
        earlier = temperatures[WARMUP - TREND_STEPS:-LEAD - TREND_STEPS]
        trends.append((temperatures[WARMUP:-LEAD] - earlier) / TREND_STEPS)
    return np.concatenate(trends)


def response(initial, air, rate, correction=0):
    """Advance a surface heat exchange model over six 5-minute steps."""
    surface = initial.copy()
    for step in range(LEAD):
        surface += rate * (air - surface) + correction * DECAY**step
    return surface


def pair_stations(data, winter):
    return data[DONOR, winter].join(
        data[TARGET, winter].rename(columns={"AT": "issue_air", "RST": "truth"}),
        how="inner",
    )


def spatial_features(frame):
    hours = frame.index.hour + frame.index.minute / 60
    phase = np.asarray(hours) * 2 * np.pi / 24
    return np.column_stack([
        np.ones(len(frame)), frame.RST - frame.AT, frame.issue_air - frame.AT,
        np.sin(phase), np.cos(phase),
    ])


def metric_rows(case, frame, names):
    rows = []
    for label, group in [
        ("all", frame),
        ("observed_within_2C_of_freezing", frame.loc[frame.observed.abs() <= 2]),
    ]:
        for model in names:
            error = group[model] - group.observed
            rows.append({
                "case": case, "subset": label, "model": model, "windows": len(group),
                "mae_c": error.abs().mean(), "bias_c": error.mean(),
            })
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--baseline-run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data, _ = load_archive(args.archive)
    old = json.loads(args.baseline_run.read_text(encoding="utf-8"))
    parameter_map = old["parameters_per_5_minutes"]
    parameters = [parameter_map[name] for name in ("air_exchange", "ground_exchange", "deep_response")]
    rate = parameters[0]
    training_winters = sorted(
        winter for station, winter in data if station == DONOR and winter < TEST_WINTER
    )
    train_blocks = [
        block for winter in training_winters for block in fixed_blocks(data[DONOR, winter])
    ]
    train = evaluation(train_blocks, parameters)

    def residual(frame, blocks, observations):
        initial = frame.persistence.to_numpy()
        air = observations.AT.reindex(frame.issued_at).to_numpy()
        forcing = recent_tendency(blocks) - rate * (air - initial)
        base = response(initial, air, rate)
        adjustment = response(initial, air, rate, forcing) - base
        return base, adjustment

    train_observations = pd.concat([data[DONOR, winter] for winter in training_winters])
    base, adjustment = residual(train, train_blocks, train_observations)
    gain = float(np.clip(np.dot(adjustment, train.observed - base) / np.dot(adjustment, adjustment), 0, 1))

    test_observations = data[DONOR, TEST_WINTER]
    test_blocks = fixed_blocks(test_observations)
    fixed = evaluation(test_blocks, parameters)
    base, adjustment = residual(fixed, test_blocks, test_observations)
    fixed["observation_constrained"] = base + gain * adjustment

    # Calibrate the target road's temperature relative to its local air, using
    # past winters only. The target pavement is withheld for the entire test.
    paired_train = pd.concat([pair_stations(data, winter) for winter in training_winters])
    coefficients, *_ = np.linalg.lstsq(
        spatial_features(paired_train), paired_train.truth - paired_train.issue_air, rcond=None,
    )
    paired_test = pair_stations(data, TEST_WINTER)
    cross = evaluation(windows(paired_test), parameters)
    origins = paired_test.loc[cross.issued_at]
    target_air = origins.issue_air.to_numpy()
    cross["calibrated_initial"] = target_air + spatial_features(origins) @ coefficients
    cross["calibrated_thermal"] = response(cross.calibrated_initial.to_numpy(), target_air, rate)

    metrics = pd.DataFrame(
        metric_rows("fixed_station", fixed, ["persistence", "thermal", "observation_constrained"])
        + metric_rows("historically_calibrated_transfer", cross,
                      ["thermal", "calibrated_initial", "calibrated_thermal"])
    )
    args.output.mkdir(parents=True, exist_ok=True)
    fixed.to_csv(args.output / "fixed-predictions.csv", index=False)
    cross.to_csv(args.output / "transfer-predictions.csv", index=False)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    run = {
        "dataset": "https://zenodo.org/records/20794320",
        "training_winters": training_winters,
        "test_winter": TEST_WINTER,
        "air_exchange_per_step": rate,
        "observed_trend_minutes": TREND_STEPS * 5,
        "excess_heat_decay_minutes": 30,
        "fitted_observation_gain": gain,
        "transfer_coefficient_names": [
            "intercept", "donor_surface_minus_air", "target_air_minus_donor_air",
            "daily_sine", "daily_cosine",
        ],
        "transfer_coefficients": coefficients.tolist(),
    }
    (args.output / "run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    print(metrics.to_string(index=False, float_format=lambda value: f"{value:.4f}"))


if __name__ == "__main__":
    main()
