"""Test local satellite radiation retrospectively, outside the live accuracy gate."""

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_horizon_benchmark import BEARINGS
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from fmi_native_timestamps import read_stations
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


def add_satellite(data, cache):
    records = json.loads((cache / "local-satellite-feb-march.json").read_text())
    grids = {record.get("location_id", 0): record for record in records}
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    parts = []
    for number, (station, location) in enumerate(FMI_LOCATIONS.items()):
        archive = grids[number]
        if max(abs(archive[key] - value) for key, value in zip(("latitude", "longitude"), location)) > 0.05:
            raise ValueError(f"Unexpected grid location for {station}")
        frame = data[data.station.eq(station)].copy()
        issue = pd.DatetimeIndex(frame.issued_at)
        flux = pd.DataFrame(archive["hourly"])
        # Archive values are interval means labeled by the closing timestamp.
        # Align to the centers before interpolating the retrospective flux.
        centers = pd.DatetimeIndex(pd.to_datetime(flux.time)) - pd.Timedelta(minutes=15)
        if not np.all(np.diff(centers) == pd.Timedelta(minutes=30)):
            raise ValueError(f"Expected native 30-minute satellite cadence for {station}")
        inputs = {}
        skyline = horizons[station].to_numpy()
        sky_view = np.square(np.cos(np.deg2rad(skyline))).mean()
        for lead in (0, 15, 30):
            time = issue + pd.Timedelta(minutes=lead)
            elevation, east, north = solar_position(time, *location)
            azimuth = np.rad2deg(np.arctan2(east, north)) % 360
            obstruction = np.interp(azimuth, BEARINGS, skyline, period=360)
            clear = np.clip(np.asarray(elevation) - obstruction + 0.5, 0, 1)
            direct, diffuse = [
                np.interp(time.as_unit("ns").asi8, centers.as_unit("ns").asi8,
                          flux[field], left=np.nan, right=np.nan)
                for field in ("direct_radiation", "diffuse_radiation")
            ]
            inputs[lead] = (direct + diffuse, direct * clear + diffuse * sky_view)
        frame["satellite_shortwave"] = (inputs[0][0] + 2 * inputs[15][0] + inputs[30][0]) / 4
        frame["satellite_mapped"] = (inputs[0][1] + 2 * inputs[15][1] + inputs[30][1]) / 4
        frame["satellite_shortwave_change"] = inputs[30][0] - inputs[0][0]
        frame["satellite_mapped_change"] = inputs[30][1] - inputs[0][1]
        parts.append(frame)
    return pd.concat(parts).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    source = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"))
    data = add_satellite(source, cache)
    excluded = {
        "station", "month", "issued_at", "verified_at", "exposure", "weather_available",
        "observed", "mapped", "weather", "position_ensemble", "thermal_memory",
    }
    fields = [field for field in data if field not in excluded and not field.startswith("future_")]
    gate = pd.read_csv("artifacts/fmi-trajectory-replay/predictions.csv",
                       dtype={"station": str}, parse_dates=["issued_at"],
                       usecols=["station", "issued_at", "causal_trajectory", "miss_risk"])
    params = {
        "objective": "reg:absoluteerror", "base_score": 0, "max_depth": 4,
        "min_child_weight": 45, "eta": 0.045, "lambda": 12, "tree_method": "hist",
        "nthread": 3, "seed": 0,
    }
    weeks = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data[data.verified_at.lt(first)]
        issued = batch[["station", "month", "issued_at", "current", "observed", "mapped",
                        "mean_shortwave", "satellite_shortwave", "satellite_mapped"]].copy()
        issued["satellite_diagnostic"] = batch.mapped
        if len(train) >= 500:
            weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
            matrix = xgb.DMatrix(train[fields], label=train.observed - train.mapped, weight=weights, nthread=3)
            fit = xgb.train(params, matrix, num_boost_round=100)
            issued["satellite_diagnostic"] += fit.predict(xgb.DMatrix(batch[fields], nthread=3))
        weeks.append(issued)
    result = pd.concat(weeks, ignore_index=True).merge(gate, on=["station", "issued_at"], validate="one_to_one")
    if len(result) != len(data):
        raise ValueError("Sample alignment changed for the satellite experiment")
    out = Path("artifacts/fmi-satellite-diagnostic")
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / "predictions.csv", index=False)
    rows = []
    for (station, month), frame in result.groupby(["station", "month"]):
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("high_risk_at_issue", frame[frame.miss_risk.ge(0.10)]),
        ]:
            for model in ("mapped", "causal_trajectory", "satellite_diagnostic"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((station, month, subset, model, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
