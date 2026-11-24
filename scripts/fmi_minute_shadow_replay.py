"""Test minute-by-minute geometric shadow timing in the T+30 correction."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_horizon_benchmark import BEARINGS
from fmi_native_timestamps import read_stations
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"


def minute_features(data, horizons):
    parts = []
    minute = np.arange(31)
    for station, frame in data.groupby("station"):
        frame = frame.copy()
        issue = pd.DatetimeIndex(frame.issued_at).to_numpy()
        times = pd.DatetimeIndex((issue[:, None] + minute * np.timedelta64(1, "m")).ravel())
        elevation, east, north = solar_position(times, *FMI_LOCATIONS[station])
        azimuth = np.rad2deg(np.arctan2(east, north)) % 360
        horizon = horizons[station].to_numpy()
        obstruction = np.interp(azimuth, BEARINGS, horizon, period=360)
        clear = np.clip(np.asarray(elevation) - obstruction + 0.5, 0, 1).reshape(len(frame), 31)
        elevation = np.asarray(elevation).reshape(len(frame), 31)
        start = frame.initial_shortwave.to_numpy()
        end = start + frame.shortwave_change.to_numpy()
        middle = (4 * frame.mean_shortwave.to_numpy() - start - end) / 2
        incoming = np.column_stack([
            start + (middle - start) * (offset / 15) if offset <= 15
            else middle + (end - middle) * ((offset - 15) / 15)
            for offset in minute
        ]).clip(min=0)
        extraterrestrial = 1367 * np.sin(np.deg2rad(np.maximum(elevation, 3)))
        clearness = (incoming / extraterrestrial).clip(0, 1)
        diffuse = np.select(
            [clearness <= 0.22, clearness <= 0.80],
            [1 - 0.09 * clearness,
             0.9511 - 0.1604 * clearness + 4.388 * clearness**2 - 16.638 * clearness**3 + 12.336 * clearness**4],
            default=0.165,
        )
        direct = incoming * (1 - diffuse) * clear
        visible = clear > 0.5
        frame["direct_early_10m"] = direct[:, :10].mean(axis=1)
        frame["direct_late_10m"] = direct[:, -10:].mean(axis=1)
        frame["direct_5m_ramp_max"] = np.max(direct[:, 5:] - direct[:, :-5], axis=1)
        frame["direct_5m_ramp_min"] = np.min(direct[:, 5:] - direct[:, :-5], axis=1)
        enabling = visible.any(axis=1) & frame.mean_shortwave.ge(50)
        frame["first_direct_minute"] = np.where(enabling, visible.argmax(axis=1), 31)
        frame["sunlight_flips"] = np.where(
            frame.mean_shortwave.ge(50), np.count_nonzero(np.diff(visible, axis=1), axis=1), 0,
        )
        parts.append(frame)
    return pd.concat(parts).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    controls = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASE],
    )
    keys = ["station", "month", "issued_at", "verified_at", "observed", "current"]
    controls = controls.merge(baseline, on=[key for key in keys if key != "month"], validate="one_to_one")
    if len(controls) != len(baseline):
        raise ValueError("Exact original samples could not be matched")
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    rows = controls[keys + [BASE]].copy()
    for name, source in [("control", controls), ("minute_shadow", minute_features(controls, horizons))]:
        result = replay(source.sort_values("issued_at"), xgb, diagnostic_leads=(), baseline=BASE)
        rows = rows.merge(result[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
                          on=keys, validate="one_to_one")
    out = Path("artifacts/fmi-minute-shadow")
    out.mkdir(parents=True, exist_ok=True)
    rows.to_csv(out / "predictions.csv", index=False)
    scores = []
    for (station, month), frame in rows.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in (BASE, "control", "minute_shadow"):
                outside = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                scores.append((station, month, subset, model, len(group), outside.sum(), outside.mean()))
    report = pd.DataFrame(scores, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    report.to_csv(out / "metrics.csv", index=False)
    print(report[report.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
