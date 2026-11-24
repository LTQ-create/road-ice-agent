"""Test additional observation stations as training data for fixed-point T+30 forecasts."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_close_station_replay import NEARBY
from fmi_native_timestamps import prepare, read_stations
from fmi_radiation_benchmark import FEATURES, join_forecasts
from fmi_solar_exposure import solar_position
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


def read_regional_stations(cache):
    extra = sorted({site for sites in NEARBY.values() for site in sites})
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    stations.update(read_stations(cache / "RWS-positions-8to86MiB.txt.part", extra))
    return stations


def material(cache, stations=None, forecast_paths=None):
    if stations is None:
        stations = read_regional_stations(cache)
    locations = {}
    for row in (cache / "RWS_coordinates.txt").read_text(encoding="latin1").splitlines():
        site, lon, lat, _ = row.split(",", 3)
        if site in stations:
            locations[site] = (float(lat), float(lon))
    windows = {
        site: prepare(site, stations, locations, include_neighbors=False)[0]
        for site in stations
    }
    if forecast_paths is None:
        forecast_paths = [cache / f"atm_forecast_{month}_2023.txt" for month in ("February", "March")]
    archived = join_forecasts(
        forecast_paths,
        {site: frame.assign(two_window_trend=frame.current + 2 * frame.road_change_15)
         .set_index("issued_at", drop=False) for site, frame in windows.items()},
        locations,
    )
    features = [field for field in FEATURES if field not in ("current", "trend_delta")]
    output = []
    for site, frame in windows.items():
        latitude, longitude = locations[site]
        timestamps = pd.DatetimeIndex(frame.issued_at)
        elev, east, north = solar_position(timestamps, latitude, longitude)
        frame = frame.assign(
            station=site, latitude=latitude, longitude=longitude,
            elevation=elev, sun_east=east, sun_north=north,
            short_acceleration=frame.road_change_5 - frame.road_change_15 / 3,
        )
        if site in archived:
            product = archived[site]
            if (product.issued_at - product.weather_issue).lt(pd.Timedelta(minutes=5)).any():
                raise ValueError(f"Weather for {site} was not yet issued")
            frame = frame.join(product[features], on="issued_at", validate="one_to_one")
        output.append(frame)
    return pd.concat(output, ignore_index=True)


def replay(data, reference, xgb):
    params = {
        "objective": "reg:absoluteerror", "base_score": 0, "eta": 0.05, "max_depth": 6,
        "min_child_weight": 60, "lambda": 12, "tree_method": "hist", "nthread": 6, "seed": 0,
    }
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    inputs = [field for field in data if field not in keys or field == "current"]
    selected = reference.merge(data, on=keys, validate="one_to_one")
    if len(selected) != len(reference):
        raise ValueError("Different evaluation windows in regional replay")
    result = []
    trace = []
    for _, batch in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data[data.verified_at.lt(first) & data.verified_at.ge(first - pd.Timedelta(days=90))]
        target = xgb.DMatrix(batch[inputs], nthread=6)
        issued = batch[keys + ["month", "mapped"]].copy()
        for name, fitting in [("four_sites", train[train.station.isin(FMI_LOCATIONS)]), ("regional", train)]:
            weights = 0.5 + np.exp(-(first - fitting.verified_at).dt.total_seconds() / (30 * 86400))
            training = xgb.DMatrix(
                fitting[inputs], label=fitting.observed - fitting.current, weight=weights, nthread=6,
            )
            predictor = xgb.train(params, training, num_boost_round=130)
            issued[name] = issued.current + predictor.predict(target)
            trace.append((first, name, len(fitting), fitting.station.nunique(), fitting.verified_at.max()))
        issued["regional_blend"] = (issued.regional + issued.mapped) / 2
        result.append(issued)
        print(f"Verified training cutoff for week {first.date()}: {len(train):,} candidate windows", flush=True)
    return pd.concat(result, ignore_index=True), trace


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    reference = pd.read_csv(
        "artifacts/fmi-thermal-memory/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", "month", "mapped"],
    )
    forecasts, trace = replay(material(cache), reference, xgb)
    out = Path("artifacts/fmi-regional-training")
    out.mkdir(parents=True, exist_ok=True)
    forecasts.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(trace, columns=["first_issue", "model", "train_windows", "train_stations", "last_verified"]
                 ).to_csv(out / "training.csv", index=False)
    rows = []
    for (site, month), frame in forecasts.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for name in ("mapped", "four_sites", "regional", "regional_blend"):
                misses = group[name].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, name, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
