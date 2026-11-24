"""Verify mapped exposure by month and test the effect of recent heat storage."""

from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_horizon_benchmark import BEARINGS, local_shortwave
from fmi_solar_exposure import prepare_weather_windows, solar_position
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


def thermal_memory(frame, observations):
    time = pd.DatetimeIndex(frame.issued_at)
    radiance = frame.site_shortwave_now.clip(lower=0)
    output = frame.copy()
    for minutes in (10, 45, 120):
        half_life = pd.Timedelta(minutes=minutes)
        # Filter the observed pavement temperature through the issue time and
        # use it as a proxy for the temperature of the underlying road layer.
        recent_road = observations.road.ewm(times=observations.time, halflife=half_life).mean()
        recent_road.index = observations.time
        storage = recent_road.reindex(time).to_numpy()
        output[f"road_storage_gradient_{minutes}m"] = storage - frame.current
        # Archived radiation is from a forecast that was already available
        # at each sample, without incorporating future observations.
        recent_sw = radiance.ewm(times=time, halflife=half_life).mean()
        output[f"shortwave_gradient_{minutes}m"] = (frame.site_shortwave - recent_sw).where(radiance.notna())
    return output.drop(columns="site_shortwave_now")


def exposure_group(frame, location, horizon):
    time = pd.DatetimeIndex(frame.issued_at)
    seen = []
    for lead in range(0, 31, 5):
        elevation, east, north = solar_position(time + pd.Timedelta(minutes=lead), *location)
        azimuth = np.rad2deg(np.arctan2(east, north)) % 360
        seen.append(elevation > np.interp(azimuth, BEARINGS, horizon, period=360))
    visible = np.asarray(seen)
    return np.select(
        [frame.mean_shortwave.lt(100), visible.all(axis=0), ~visible.any(axis=0)],
        ["shortwave_below_100", "direct_beam_visible", "direct_beam_screened"],
        default="changing_beam_visibility",
    )


def main():
    out = Path("artifacts/fmi-thermal-memory")
    out.mkdir(parents=True, exist_ok=True)
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    stations, frames = prepare_weather_windows(Path(".cache/finland-reference"))
    predictions = []
    with threadpool_limits(limits=3):
        for site, weather in frames.items():
            location = FMI_LOCATIONS[site]
            horizon = horizons[site].to_numpy()
            mapped = local_shortwave(weather, location, horizon)
            extended = thermal_memory(mapped, stations[site])
            model_inputs = {
                "weather": weather,
                "mapped": mapped.drop(columns="site_shortwave_now"),
                "thermal_memory": extended,
            }
            for first, end in [("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")]:
                selected = weather.issued_at.ge(first) & weather.issued_at.lt(end)
                comparison = weather.loc[selected, ["issued_at", "verified_at", "observed", "current"]].assign(
                    station=site, month=first[:7], weather_available=weather.loc[selected].mean_shortwave.notna(),
                    exposure=exposure_group(weather.loc[selected], location, horizon),
                )
                for model, inputs in model_inputs.items():
                    train = inputs.loc[inputs.verified_at.lt(first)]
                    comparison[model] = weekly_refit(train, inputs.loc[selected])
                predictions.append(comparison)

    result = pd.concat(predictions, ignore_index=True)
    result.to_csv(out / "predictions.csv", index=False)
    rows = []
    regimes = []
    for (site, month), windows in result.groupby(["station", "month"]):
        change = windows.observed - windows.current
        for model in ("weather", "mapped", "thermal_memory"):
            for subset, table in [
                ("all", windows), ("near_freezing", windows[windows.observed.abs().le(2)]),
                ("rapid_cooling", windows[change.le(-1)]), ("rapid_warming", windows[change.ge(1)]),
            ]:
                error = table[model].sub(table.observed).abs()
                outside = error.gt(1 + 1e-10)
                rows.append((site, month, model, subset, len(table), outside.sum(), outside.mean(), error.mean()))
            for regime, table in windows[windows.weather_available].groupby("exposure"):
                error = table[model] - table.observed
                outside = error.abs().gt(1 + 1e-10)
                regimes.append((site, month, model, regime, len(table), outside.sum(), outside.mean(), error.mean()))

    columns = ["station", "month", "model", "subset", "windows", "misses", "outside_1c"]
    metrics = pd.DataFrame(rows, columns=columns + ["mae_c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(regimes, columns=columns + ["bias_c"]).to_csv(out / "exposure.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
