"""Compare official RoadSurf archived temperature and simulated pavement storage as inputs."""

from datetime import datetime
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"
FIELDS = ["lead_hours", "temperature", "water", "snow", "ice", "deposit"]
COMPUTE_DELAY = pd.Timedelta(minutes=30)


def read_archive(paths):
    rows = []
    for path in paths:
        cycle = None
        station = None
        with path.open(encoding="utf-8") as source:
            for raw in source:
                tokens = raw.split()
                if len(tokens) == 1 and tokens[0].isdigit():
                    if len(tokens[0]) == 10:
                        cycle = datetime.strptime(tokens[0], "%Y%m%d%H")
                        station = None
                    elif len(tokens[0]) == 6:
                        station = tokens[0]
                elif cycle is not None and station in FMI_LOCATIONS and len(tokens) == 6:
                    rows.append((station, cycle, *(float(value) for value in tokens)))
    result = pd.DataFrame(rows, columns=["station", "run", *FIELDS])
    if set(result.station.unique()) != set(FMI_LOCATIONS) or result.duplicated(["station", "run", "lead_hours"]).any():
        raise ValueError("Official road weather archive has unexpected station or time structure")
    result["temperature"] = result.temperature.where(result.temperature.between(-50, 60))
    for column in FIELDS[2:]:
        result[column] = result[column].where(result[column].between(0, 10000))
    return result


def add_state_features(data, archive):
    parts = []
    for site, frame in data.groupby("station"):
        local = archive[archive.station.eq(site)]
        runs = pd.DatetimeIndex(local.run.unique()).sort_values()
        joined = pd.merge_asof(
            frame.sort_values("issued_at"),
            pd.DataFrame({"archive_run": runs, "archive_ready": runs + COMPUTE_DELAY}),
            left_on="issued_at", right_on="archive_ready", direction="backward",
            tolerance=pd.Timedelta(hours=6) - pd.Timedelta(seconds=1),
        )
        projections = []
        for run, group in joined.dropna(subset=["archive_run"]).groupby("archive_run"):
            times = (group.issued_at - run).dt.total_seconds().to_numpy() / 3600
            values = local[local.run.eq(run)].sort_values("lead_hours")
            series = np.column_stack([
                np.interp(times, values.lead_hours, values[name], left=np.nan, right=np.nan)
                for name in FIELDS[1:]
            ])
            future = np.column_stack([
                np.interp(times + 0.5, values.lead_hours, values[name], left=np.nan, right=np.nan)
                for name in FIELDS[1:]
            ])
            delta = future - series
            reported = pd.DataFrame({
                "archive_temp_gap": series[:, 0] - group.current, "archive_temp_change": delta[:, 0],
            }, index=group.index)
            for number, field in enumerate(FIELDS[2:], 1):
                reported[f"archive_{field}"] = series[:, number]
                reported[f"archive_{field}_change"] = delta[:, number]
            projections.append(reported)
        parts.append(joined.join(pd.concat(projections), validate="one_to_one"))
    return pd.concat(parts, ignore_index=True).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    archive = read_archive([cache / f"roadweather_forecast_{month}_2023.txt" for month in ("February", "March")])
    ref = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASE],
    )
    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    original = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    inputs = original.merge(ref, on=keys, validate="one_to_one").sort_values("issued_at")
    if len(inputs) != len(ref):
        raise ValueError("Historical samples differ from the original forecast archive")
    state = add_state_features(inputs, archive)
    outputs = state[keys + ["month", BASE, "archive_run", "archive_ready", "archive_temp_gap",
                            "archive_water", "archive_snow", "archive_ice", "archive_deposit"]].copy()
    methods = {
        "control": inputs,
        "roadsurf_temperature": state[inputs.columns.tolist() + ["archive_temp_gap", "archive_temp_change"]],
        "roadsurf_storage": state.drop(columns=["archive_run", "archive_ready"]),
    }
    for name, data in methods.items():
        comparison = replay(data, xgb, diagnostic_leads=(), baseline=BASE)
        outputs = outputs.merge(comparison[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
                                on=keys, validate="one_to_one")
    rows = []
    for (site, month), frame in outputs.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[delta.ge(1)]), ("rapid_cooling", frame[delta.le(-1)]),
        ]:
            for model in (BASE, *methods):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    where = Path("artifacts/fmi-archived-state")
    where.mkdir(parents=True, exist_ok=True)
    outputs.to_csv(where / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(where / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())
    print("Official archived lead increments (hours):",
          np.sort(archive.loc[archive.run.eq(archive.run.min()), "lead_hours"].unique())[:8])


if __name__ == "__main__":
    main()
