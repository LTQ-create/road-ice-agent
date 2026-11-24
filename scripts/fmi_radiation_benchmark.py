"""Test archived issue-time weather as a correction to the fixed-station T+30 baseline."""

import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


FEATURES = [
    "initial_shortwave", "mean_shortwave", "shortwave_change",
    "initial_net_longwave", "mean_net_longwave", "longwave_change",
    "forecast_air_gap", "forecast_air_change", "forecast_wind",
    "forecast_precipitation", "forecast_age_hours", "current", "trend_delta",
]
RADIATION_TERMS = set(FEATURES[:6])
MODEL_NAMES = (
    "weekly_refit", "weekly_weather", "radiation_linear", "radiation_tree",
    "forecast_without_radiation", "forecast_radiation_only",
)


def forecast_sections(paths, locations=FMI_LOCATIONS):
    """Read only the selected point sections, retaining the archive initialization time."""
    coordinates = {tuple(round(value, 4) for value in point): station for station, point in locations.items()}
    for path in paths:
        issue = station = section = None
        data = None
        with path.open(encoding="utf-8") as source:
            for line in source:
                cells = line.split()
                if len(cells) == 1 and len(cells[0]) == 12 and cells[0].isdigit():
                    if data is not None and section == "radiation":
                        yield issue, station, data
                    issue = pd.Timestamp(datetime.strptime(cells[0], "%Y%m%d%H%M"))
                    station = section = data = None
                elif len(cells) == 2:
                    if data is not None and section == "radiation":
                        yield issue, station, data
                    try:
                        station = coordinates.get(tuple(round(float(value), 4) for value in cells))
                    except ValueError:
                        station = None
                    section = None
                    data = {"air": [], "radiation": []} if station else None
                elif data is not None and cells:
                    if cells[0] == "date":
                        section = "air" if cells[1] == "air_temperature" else "radiation"
                    elif len(cells) >= 9 and cells[0].isdigit():
                        stamp = datetime(*(int(value) for value in cells[:6]))
                        data[section].append([stamp, *(float(value) for value in cells[6:9])])
            if data is not None and section == "radiation":
                yield issue, station, data


def forcing_features(rows, issue, section):
    if not section["air"] or not section["radiation"]:
        return pd.DataFrame()
    issued_at = pd.DatetimeIndex(rows.issued_at)
    times = [issued_at + pd.Timedelta(minutes=offset) for offset in (0, 15, 30)]
    # Interpolate archived forecasts in valid time, within one product only.
    def interpolate(key, sample_times):
        raw = section[key]
        x = pd.DatetimeIndex(item[0] for item in raw).as_unit("ns").asi8.astype(float)
        values = np.array([item[1:] for item in raw])
        return np.column_stack([
            np.interp(sample_times.as_unit("ns").asi8.astype(float), x, column, left=np.nan, right=np.nan)
            for column in values.T
        ])

    air_now, air_mid, air_end = [interpolate("air", time) for time in times]
    radiation_now, radiation_mid, radiation_end = [
        interpolate("radiation", time) for time in times
    ]
    # Road emitted longwave is approximated from the last pavement temperature.
    outgoing = 0.95 * 5.670374419e-8 * (rows.current.to_numpy() + 273.15)**4
    result = rows.copy()
    result["weather_issue"] = issue
    result["forecast_age_hours"] = (rows.issued_at - issue).dt.total_seconds() / 3600
    result["initial_shortwave"] = radiation_now[:, 0]
    result["mean_shortwave"] = (radiation_now[:, 0] + 2 * radiation_mid[:, 0] + radiation_end[:, 0]) / 4
    result["shortwave_change"] = radiation_end[:, 0] - radiation_now[:, 0]
    result["initial_net_longwave"] = radiation_now[:, 1] - outgoing
    result["mean_net_longwave"] = (
        radiation_now[:, 1] + 2 * radiation_mid[:, 1] + radiation_end[:, 1]
    ) / 4 - outgoing
    result["longwave_change"] = radiation_end[:, 1] - radiation_now[:, 1]
    result["forecast_air_gap"] = (air_now[:, 0] + 2 * air_mid[:, 0] + air_end[:, 0]) / 4 - rows.current
    result["forecast_air_change"] = air_end[:, 0] - air_now[:, 0]
    result["forecast_wind"] = air_mid[:, 2]
    result["forecast_precipitation"] = radiation_mid[:, 2]
    result["trend_delta"] = rows.two_window_trend - rows.current
    return result.dropna(subset=FEATURES)


def join_forecasts(paths, predictions, locations=FMI_LOCATIONS):
    results = defaultdict(list)
    for issue, station, section in forecast_sections(paths, locations):
        # The road forecast archive is updated on a six-hour cycle. Allow
        # five minutes for retrieval and park the prior product in that gap.
        first = issue + pd.Timedelta(minutes=5)
        end = first + pd.Timedelta(hours=6)
        rows = predictions[station].loc[first:end - pd.Timedelta(nanoseconds=1)]
        if not rows.empty:
            results[station].append(forcing_features(rows, issue, section))
    return {station: pd.concat(parts).sort_index() for station, parts in results.items()}


def evaluate(stations):
    output = []
    for station, rows in stations.items():
        rows = rows.reset_index(drop=True)
        march = rows.loc[rows.issued_at.dt.month == 3].copy()
        for _, batch in march.groupby(march.issued_at.dt.to_period("W")):
            known = rows.loc[rows.verified_at < batch.issued_at.min()]
            if len(known) < 100:
                continue
            batch = batch.copy()
            target = known.observed - known.weekly_refit
            for name, features, fit in [
                ("radiation_linear", FEATURES, make_pipeline(StandardScaler(), Ridge(alpha=25))),
                ("forecast_without_radiation", [x for x in FEATURES if x not in RADIATION_TERMS],
                 make_pipeline(StandardScaler(), Ridge(alpha=25))),
                ("forecast_radiation_only", FEATURES[:6] + ["current", "trend_delta", "forecast_age_hours"],
                 make_pipeline(StandardScaler(), Ridge(alpha=25))),
                ("radiation_tree", FEATURES, HistGradientBoostingRegressor(
                    loss="absolute_error", max_iter=90, max_leaf_nodes=7,
                    min_samples_leaf=45, l2_regularization=3, early_stopping=False, random_state=0,
                )),
            ]:
                fit.fit(known[features], target)
                batch[name] = batch.weekly_refit + fit.predict(batch[features])
            output.append(batch.assign(station=station))
    return pd.concat(output, ignore_index=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weather", type=Path, nargs="+", required=True)
    parser.add_argument("--benchmarks", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    observed = {}
    for station in FMI_LOCATIONS:
        folder = args.benchmarks if station == "100002" else args.benchmarks / station
        data = pd.read_csv(folder / "fmi-predictions.csv", parse_dates=["issued_at", "verified_at"])
        observed[station] = data.set_index("issued_at", drop=False).sort_index()
    stations = join_forecasts(args.weather, observed)
    if set(stations) != set(observed):
        raise ValueError(f"Missing archived point sections for {set(observed) - set(stations)}")
    with threadpool_limits(limits=3):
        predictions = evaluate(stations)
    if predictions.duplicated(["station", "issued_at"]).any():
        raise ValueError("Forecast windows overlap")
    if (predictions.issued_at - predictions.weather_issue).lt(pd.Timedelta(minutes=5)).any():
        raise ValueError("An archived forecast is not yet available at issue time")
    rows = []
    for station, table in predictions.groupby("station"):
        for subset, sample in [
            ("all", table), ("near_freezing", table.loc[table.observed.abs() <= 2]),
            ("rapid_cooling", table.loc[table.observed - table.current <= -1]),
            ("rapid_warming", table.loc[table.observed - table.current >= 1]),
        ]:
            for model in MODEL_NAMES:
                error = (sample[model] - sample.observed).abs()
                rows.append({
                    "station": station, "subset": subset, "model": model, "windows": len(error),
                    "mae_c": error.mean(), "p95_c": error.quantile(0.95),
                    "outside_1c": (error > 1 + 1e-10).mean(),
                })
    args.output.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(args.output / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    print(metrics.round(4).to_string(index=False))


if __name__ == "__main__":
    main()
