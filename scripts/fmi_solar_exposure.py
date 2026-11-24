"""Evaluate solar geometry and repeated heating patterns on native FMI windows."""

from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_native_timestamps import prepare, read_stations, sample_at
from fmi_radiation_benchmark import FEATURES, join_forecasts
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


def solar_position(times, latitude, longitude):
    """Return solar elevation and east/north components, using UTC timestamps."""
    utc_hour = times.hour + times.minute / 60 + times.second / 3600
    year_angle = 2 * np.pi / 365 * (times.dayofyear - 1 + (utc_hour - 12) / 24)
    eq_time = 229.18 * (0.000075 + 0.001868 * np.cos(year_angle)
                       - 0.032077 * np.sin(year_angle) - 0.014615 * np.cos(2 * year_angle)
                       - 0.040849 * np.sin(2 * year_angle))
    declination = (0.006918 - 0.399912 * np.cos(year_angle) + 0.070257 * np.sin(year_angle)
                   - 0.006758 * np.cos(2 * year_angle) + 0.000907 * np.sin(2 * year_angle)
                   - 0.002697 * np.cos(3 * year_angle) + 0.00148 * np.sin(3 * year_angle))
    hour_angle = np.deg2rad(15 * (utc_hour - 12) + longitude + eq_time / 4)
    latitude = np.deg2rad(latitude)
    east = -np.cos(declination) * np.sin(hour_angle)
    north = np.cos(latitude) * np.sin(declination) - np.sin(latitude) * np.cos(declination) * np.cos(hour_angle)
    up = np.sin(latitude) * np.sin(declination) + np.cos(latitude) * np.cos(declination) * np.cos(hour_angle)
    return np.rad2deg(np.arcsin(up)), east, north


def solar_inputs(frame, observed, location):
    issue = pd.DatetimeIndex(frame.issued_at)
    ahead = issue + pd.Timedelta(minutes=30)
    elevation, east, north = solar_position(issue, *location)
    end_elevation, end_east, end_north = solar_position(ahead, *location)
    frame = frame.assign(
        elevation=elevation, east=east, north=north,
        elevation_end=end_elevation, east_end=end_east, north_end=end_north,
    )
    # A past day's half-hour change is known in full at today's issue.
    # Use the median of the last three days to reduce sensitivity to clouds.
    changes = []
    for days in (1, 2, 3):
        start = issue - pd.Timedelta(days=days)
        start_road = sample_at(observed, start, backward=True).road
        end_road = sample_at(observed, start + pd.Timedelta(minutes=30), backward=True).road
        changes.append(end_road - start_road)
    frame["previous_day_change"] = changes[0].to_numpy()
    frame["recent_days_change"] = pd.concat(changes, axis=1).median(axis=1).to_numpy()
    return frame


def prepare_weather_windows(cache, forecast_paths=None):
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    frames = {station: prepare(station, stations)[0] for station in stations}
    if forecast_paths is None:
        forecast_paths = [cache / f"atm_forecast_{month}_2023.txt" for month in ("February", "March")]
    archives = join_forecasts(
        forecast_paths,
        {station: frame.assign(two_window_trend=frame.current + 2 * frame.road_change_15)
         .set_index("issued_at", drop=False) for station, frame in frames.items()},
    )
    weather = [field for field in FEATURES if field not in ("current", "trend_delta")]
    for station, frame in frames.items():
        core = [column for column in frame if not column.startswith("neighbor_")]
        product = archives[station]
        if (product.issued_at - product.weather_issue).lt(pd.Timedelta(minutes=5)).any():
            raise ValueError(f"Weather product was unavailable at issue time for {station}")
        frames[station] = frame[core].join(product[weather], on="issued_at", validate="one_to_one")
    return stations, frames


def exposure_metrics(issued):
    residual = issued.observed - issued.local_with_forecast
    bands = pd.cut(issued.mean_shortwave, [-np.inf, 25, 100, 250, np.inf])
    sun = np.select(
        [issued.elevation.le(0), issued.east.ge(0)],
        ["below_horizon", "eastern_sky"], default="western_sky",
    )
    rows = issued.assign(
        shortwave_band=bands, sun=sun, outside_1c=residual.abs().gt(1 + 1e-10),
        low_by_1c=residual.gt(1 + 1e-10), high_by_1c=residual.lt(-1 - 1e-10),
    )
    return rows.groupby(["station", "sun", "shortwave_band"], observed=True).agg(
        windows=("outside_1c", "size"), misses=("outside_1c", "sum"),
        low=("low_by_1c", "sum"), high=("high_by_1c", "sum"),
        outside_1c=("outside_1c", "mean"),
    ).reset_index()


def main():
    stations, frames = prepare_weather_windows(Path(".cache/finland-reference"))
    baseline = pd.read_csv(
        "artifacts/fmi-native-timestamps/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    rows = []
    predictions = []
    with threadpool_limits(limits=3):
        for station, frame in frames.items():
            frame = solar_inputs(frame, stations[station], FMI_LOCATIONS[station])
            train = frame.loc[frame.verified_at < "2023-03-01"]
            test = frame.loc[frame.issued_at.between("2023-03-01", "2023-03-31 23:59:59")]
            geometry = frame.columns.difference(["previous_day_change", "recent_days_change"], sort=False)
            output = test[[
                "issued_at", "verified_at", "observed", "current", "elevation", "east", "north",
                "mean_shortwave", "shortwave_change",
            ]].assign(
                station=station,
                solar_geometry=weekly_refit(train[geometry], test[geometry]),
                solar_with_history=weekly_refit(train, test),
            ).merge(
                baseline.loc[baseline.station.eq(station), ["issued_at", "local_with_forecast"]],
                on="issued_at", validate="one_to_one",
            )
            if len(output) != len(test):
                raise ValueError(f"Previous replay does not cover {station}")
            predictions.append(output)
            delta = output.observed - output.current
            for subset, group in [
                ("all", output), ("near_freezing", output[output.observed.abs().le(2)]),
                ("rapid_cooling", output[delta.le(-1)]), ("rapid_warming", output[delta.ge(1)]),
            ]:
                for model in ("local_with_forecast", "solar_geometry", "solar_with_history"):
                    error = (group[model] - group.observed).abs()
                    rows.append((station, subset, model, len(group), error.mean(), error.gt(1 + 1e-10).mean()))
    destination = Path("artifacts/fmi-solar-exposure")
    destination.mkdir(parents=True, exist_ok=True)
    issued = pd.concat(predictions, ignore_index=True)
    issued.to_csv(destination / "predictions.csv", index=False)
    exposure_metrics(issued).to_csv(destination / "regimes.csv", index=False)
    report = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "mae_c", "outside_1c"])
    report.to_csv(destination / "metrics.csv", index=False)
    print(report.pivot(index=["station", "subset", "windows"], columns="model", values="outside_1c")
          .mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
