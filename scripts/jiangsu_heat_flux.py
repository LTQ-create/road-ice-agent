"""Test whether hourly reanalysis heat fluxes improve a 30-minute road-temperature replay."""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear

from jiangsu_thermal_baseline import LEAD, WARMUP, load_archive
from jiangsu_thermal_refinement import DONOR, TEST_WINTER, fixed_blocks, metric_rows, recent_tendency


FLUX_FILE = "DATA/M9393/M9393_20-24new.csv"
GRID_FIELDS = ["SSR", "STR", "ST"]
FEATURES = ["air_exchange", "soil_exchange", "net_shortwave", "net_longwave", "recent_trend"]


def samples(blocks, grid):
    frames = []
    for block in blocks:
        times = block.index[WARMUP:-LEAD]
        frames.append(pd.DataFrame({
            "issued_at": times,
            "verified_at": block.index[WARMUP + LEAD:],
            "persistence": block.RST.to_numpy()[WARMUP:-LEAD],
            "observed": block.RST.to_numpy()[WARMUP + LEAD:],
            "air": block.AT.to_numpy()[WARMUP:-LEAD],
            "last_five_change": (
                block.RST.to_numpy()[WARMUP:-LEAD] - block.RST.to_numpy()[WARMUP - 1:-LEAD - 1]
            ) * LEAD,
        }))
    table = pd.concat(frames, ignore_index=True)
    table["recent_trend"] = recent_tendency(blocks) * LEAD
    # Same-bin aggregates may encode weather after issue time. The lagged
    # experiment uses the previous labeled hour, even at exact hour boundaries.
    issue_hour = table.issued_at.dt.floor("h")
    future_hours = [
        (table.issued_at + pd.Timedelta(minutes=step * 5)).dt.floor("h")
        for step in range(1, LEAD + 1)
    ]
    fields = {
        "lagged": grid.reindex(issue_hour - pd.Timedelta(hours=1)).to_numpy(),
        "prior": grid.reindex(issue_hour - pd.Timedelta(hours=2)).to_numpy(),
        "issue_bin": grid.reindex(issue_hour).to_numpy(),
        "replay": np.mean([grid.reindex(hours).to_numpy() for hours in future_hours], axis=0),
    }
    table = table.assign(**{
        f"{mode}_{name}": values[:, index]
        for mode, values in fields.items() for index, name in enumerate(GRID_FIELDS)
    })
    return table.dropna().reset_index(drop=True)


def design(table, mode):
    road = table.persistence
    return np.column_stack([
        table.air - road,
        table[f"{mode}_ST"] - road,
        table[f"{mode}_SSR"] / 100,
        table[f"{mode}_STR"] / 100,
        table.recent_trend,
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data, _ = load_archive(args.archive)
    with ZipFile(args.archive) as archive, archive.open(FLUX_FILE) as source:
        grid = pd.read_csv(source, usecols=["Date_Time", *GRID_FIELDS], parse_dates=["Date_Time"])
    grid = grid.set_index("Date_Time").sort_index()
    training = [block for (station, winter), frame in data.items()
                if station == DONOR and winter < TEST_WINTER for block in fixed_blocks(frame)]
    train = samples(training, grid)
    test = samples(fixed_blocks(data[DONOR, TEST_WINTER]), grid)
    change = train.observed - train.persistence
    slope = train.recent_trend
    trend_gain = float(np.clip(np.dot(slope, change) / np.dot(slope, slope), 0, 1))
    test["trend_only"] = test.persistence + trend_gain * test.recent_trend
    parameters = {"trend_gain": trend_gain}
    for mode in ("lagged", "replay"):
        for include_trend in (False, True):
            columns = len(FEATURES) if include_trend else len(FEATURES) - 1
            model = f"{mode}_heat" + ("_and_trend" if include_trend else "")
            result = lsq_linear(design(train, mode)[:, :columns], change,
                                bounds=(0, [1, 1, np.inf, np.inf, 1][:columns]))
            if not result.success:
                raise RuntimeError(result.message)
            parameters[model] = dict(zip(FEATURES[:columns], result.x.tolist(), strict=True))
            test[model] = test.persistence + design(test, mode)[:, :columns] @ result.x

    def change_design(frame, mode):
        if mode == "lagged":
            future, starting = "lagged", "prior"
        else:
            future, starting = "replay", "issue_bin"
        return np.column_stack([
            frame.recent_trend,
            frame.air - frame.persistence,
            (frame[f"{future}_SSR"] - frame[f"{starting}_SSR"]) / 100,
            (frame[f"{future}_STR"] - frame[f"{starting}_STR"]) / 100,
        ])

    # Treat the recent observed trend as the existing heat balance. Add only
    # changes in radiation, so that already-observed heating is not counted twice.
    for model, mode, columns in [
        ("trend_and_air", "lagged", 2),
        ("lagged_flux_change", "lagged", 4),
        ("replay_flux_change", "replay", 4),
    ]:
        transform_train = change_design(train, mode)[:, :columns]
        result = lsq_linear(transform_train, change, bounds=(0, [1, 1, np.inf, np.inf][:columns]))
        if not result.success:
            raise RuntimeError(result.message)
        test[model] = test.persistence + change_design(test, mode)[:, :columns] @ result.x
        parameters[model] = dict(zip(
            ["recent_trend", "air_exchange", "shortwave_change", "longwave_change"][:columns],
            result.x.tolist(), strict=True,
        ))

    # A faster measured trend can respond to a recent turning point instead
    # of carrying the entire older 15-minute slope forward unchanged.
    for name, features in [
        ("two_observation_windows", ["recent_trend", "last_five_change"]),
        ("two_windows_and_air", ["recent_trend", "last_five_change", "air_gap"]),
    ]:
        train_design = train.assign(air_gap=train.air - train.persistence)[features]
        fitted = lsq_linear(train_design, change, bounds=(0, 1))
        if not fitted.success:
            raise RuntimeError(fitted.message)
        test_design = test.assign(air_gap=test.air - test.persistence)[features]
        test[name] = test.persistence + test_design @ fitted.x
        parameters[name] = dict(zip(features, fitted.x.tolist(), strict=True))

    actual_change = test.observed - test.persistence
    segments = {
        "all": np.ones(len(test), dtype=bool),
        "near_freezing": test.observed.abs() <= 2,
        "rapid_cooling": actual_change <= -1,
        "trend_reversal": (test.recent_trend * actual_change < 0)
                          & (test.recent_trend.abs() >= 0.4) & (actual_change.abs() >= 0.2),
    }
    models = ["persistence", "trend_only", "lagged_heat", "lagged_heat_and_trend",
              "replay_heat", "replay_heat_and_trend", "trend_and_air", "lagged_flux_change",
              "replay_flux_change", "two_observation_windows", "two_windows_and_air"]
    rows = []
    for name, mask in segments.items():
        # metric_rows also reports a freezing subset; take its whole sample
        # here because the scenario mask has already selected the subset.
        rows.extend(row for row in metric_rows(name, test.loc[mask], models) if row["subset"] == "all")
    metrics = pd.DataFrame(rows).drop(columns="subset").rename(columns={"case": "subset"})
    args.output.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    test.to_csv(args.output / "predictions.csv", index=False)
    (args.output / "run.json").write_text(json.dumps({
        "station": DONOR, "holdout_winter": TEST_WINTER, "training_windows": len(train),
        "forecast_minutes": 30, "parameters": parameters,
        "lagged": "Previous labeled ERA5-Land hour; retrospective proxy, not archived issue-time forecast.",
        "replay": "Mean of ERA5-Land clock-hour bins for the six future steps; retrospective only.",
        "flux_changes": "Latest vs preceding labeled hour, or replay bins vs issue bin.",
    }, indent=2) + "\n", encoding="utf-8")
    print(metrics.pivot(index=["subset", "windows"], columns="model", values="mae_c").round(4))


if __name__ == "__main__":
    main()
