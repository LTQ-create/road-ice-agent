"""Verify T+30 FMI road temperature at original sensor observation times."""

from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_radiation_benchmark import FEATURES as FORECAST_FIELDS, join_forecasts
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, solar_height, weekly_refit


def read_stations(path, stations=FMI_LOCATIONS):
    rows = {station: [] for station in stations}
    station = None
    with path.open(encoding="utf-8") as source:
        for line in source:
            fields = line.split()
            if len(fields) == 1 and fields[0].isdigit():
                station = fields[0]
            if station in rows and len(fields) == 7:
                air, road, rain, wind, humidity = map(float, fields[1:6])
                if -50 <= road <= 50 and -50 <= air <= 50:
                    rows[station].append((
                        datetime.strptime(fields[0], "%Y%m%dT%H%M%S"), road, air,
                        rain if rain >= 0 else np.nan, wind if wind >= 0 else np.nan,
                        humidity if 0 <= humidity <= 100 else np.nan,
                    ))
    return {
        station: pd.DataFrame(values, columns=["time", "road", "air", "rain", "wind", "humidity"])
        .drop_duplicates("time").sort_values("time").reset_index(drop=True)
        for station, values in rows.items()
    }


def sample_at(frame, query, backward=False):
    time = pd.DataFrame({"query": query})
    return pd.merge_asof(
        time, frame, left_on="query", right_on="time",
        direction="backward" if backward else "nearest",
        tolerance=pd.Timedelta(minutes=6 if backward else 1),
    )


def prepare(station, stations, locations=FMI_LOCATIONS, include_neighbors=True):
    local = stations[station]
    issue = pd.DatetimeIndex(local.time)
    target = issue + pd.Timedelta(minutes=30)
    verified = sample_at(local, target)
    features = pd.DataFrame({
        "issued_at": issue,
        # Keep each outcome out of training until both its observation and
        # the requested forecast horizon have passed.
        "verified_at": verified.time.where(verified.time > target, target),
        "current": local.road,
        "observed": verified.road,
        "air_gap": local.air - local.road,
        "precipitation": local.rain,
        "wind": local.wind,
        "humidity": local.humidity,
    })
    for minutes in (5, 10, 15, 20, 30, 45, 60):
        past = sample_at(local, issue - pd.Timedelta(minutes=minutes))
        features[f"road_change_{minutes}"] = local.road - past.road
        if minutes in (15, 30, 60):
            features[f"air_change_{minutes}"] = local.air - past.air
    hour_angle = (issue.hour + issue.minute / 60) * (2 * np.pi / 24)
    features["hour_sin"] = np.sin(hour_angle)
    features["hour_cos"] = np.cos(hour_angle)
    location = locations[station]
    features["solar_height"] = solar_height(issue, *location)
    features["solar_height_change"] = solar_height(target, *location) - features.solar_height
    if include_neighbors:
        neighbors = [frame for other, frame in stations.items() if other != station]
        recent = [sample_at(frame, issue, backward=True) for frame in neighbors]
        for minutes in (5, 15, 30):
            previous = [sample_at(frame, issue - pd.Timedelta(minutes=minutes), backward=True)
                        for frame in neighbors]
            changes = pd.concat([now.road - past.road for now, past in zip(recent, previous)], axis=1)
            features[f"neighbor_change_{minutes}"] = changes.median(axis=1)
        features["neighbor_count"] = sum(now.road.notna().astype(int) for now in recent)
    # The existing trend regression requires these two lags. Missing
    # optional measurements stay missing for the tree estimator.
    features = features.dropna(subset=["observed", "road_change_5", "road_change_15"])
    offsets = (verified.time - target).dt.total_seconds()
    return features, offsets.loc[features.index]


def main():
    cache = Path(".cache/finland-reference")
    out = Path("artifacts/fmi-native-timestamps")
    out.mkdir(parents=True, exist_ok=True)
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    prepared = {station: prepare(station, stations) for station in stations}
    weather_paths = [cache / f"atm_forecast_{month}_2023.txt" for month in ("February", "March")]
    weather_fields = [field for field in FORECAST_FIELDS if field not in ("current", "trend_delta")]
    # The archive reader expects a trend column for the older matched replay.
    # The native-timestamp model already has the individual observed lags.
    archived = join_forecasts(weather_paths, {
        station: frame.assign(two_window_trend=frame.current + 2 * frame.road_change_15)
        .set_index("issued_at", drop=False)
        for station, (frame, _) in prepared.items()
    })
    rows = []
    forecasts = []
    with threadpool_limits(limits=3):
        for station, (frame, offset) in prepared.items():
            product = archived[station]
            if (product.issued_at - product.weather_issue).lt(pd.Timedelta(minutes=5)).any():
                raise ValueError("The weather archive includes a product issued too late")
            frame = frame.join(product[weather_fields], on="issued_at", validate="one_to_one")
            train = frame.loc[frame.verified_at < "2023-03-01"]
            test = frame.loc[frame.issued_at.between("2023-03-01", "2023-03-31 23:59:59")].copy()
            core = [column for column in frame
                    if not column.startswith("neighbor_") and column not in weather_fields]
            neighbor_fields = [column for column in frame if column not in weather_fields]
            predictions = test[["issued_at", "verified_at", "current", "observed"]].assign(
                station=station,
                observation_offset_seconds=offset.loc[test.index],
                archive_available=test[weather_fields].notna().all(axis=1),
                local=weekly_refit(train[core], test[core]),
                local_with_neighbors=weekly_refit(train[neighbor_fields], test[neighbor_fields]),
                local_with_forecast=weekly_refit(train[core + weather_fields], test[core + weather_fields]),
            )
            forecasts.append(predictions)
            delta = test.observed - test.current
            for subset, selected in [
                ("all", test), ("near_freezing", test[test.observed.abs().le(2)]),
                ("rapid_cooling", test[delta.le(-1)]), ("rapid_warming", test[delta.ge(1)]),
            ]:
                for model in ("local", "local_with_neighbors", "local_with_forecast"):
                    error = predictions.loc[selected.index, model].sub(selected.observed).abs()
                    rows.append((station, subset, model, len(error), error.mean(), error.gt(1 + 1e-10).mean()))
    pd.concat(forecasts, ignore_index=True).to_csv(out / "predictions.csv", index=False)
    results = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "mae_c", "outside_1c"])
    results.to_csv(out / "metrics.csv", index=False)
    print(results.round(4).to_string(index=False))


if __name__ == "__main__":
    main()
