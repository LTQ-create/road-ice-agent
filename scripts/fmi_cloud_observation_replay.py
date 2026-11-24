"""Replay 10-minute FMI WFS cloud observations (n_man) against the T+30 benchmark."""

from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"
KEYS = ["station", "issued_at", "verified_at", "current", "observed"]
DELAYS = (10, 20)


def read_cloud(folder):
    locations = {}
    rows = []
    for begin in pd.date_range("2023-02-01", "2023-03-31", freq="5D"):
        path = folder / f"fmi-cloud-{begin:%Y-%m-%d}.xml"
        root = ET.parse(path).getroot()
        if not root.tag.endswith("}FeatureCollection"):
            raise ValueError(f"Unexpected response in {path}")
        for member in root.findall("{*}member"):
            site = member.find(".//{*}identifier").text
            locations[site] = tuple(map(float, member.find(".//{*}pos").text.split()))
            for point in member.findall(".//{*}MeasurementTVP"):
                cloud = float(point.find("{*}value").text)
                if 0 <= cloud <= 8:
                    rows.append((point.find("{*}time").text, site, cloud / 8))
    readings = pd.DataFrame(rows, columns=["time", "site", "cloud"])
    readings["time"] = pd.to_datetime(readings.time, utc=True).dt.tz_localize(None)
    inconsistent = readings.groupby(["time", "site"]).cloud.nunique().gt(1)
    if inconsistent.any():
        raise ValueError("Overlapping FMI cloud archive blocks disagree")
    return readings.drop_duplicates().pivot(index="time", columns="site", values="cloud"), locations


def add_cloud(frame, readings, locations):
    past_frames = []
    for site, batch in frame.groupby("station"):
        batch = batch.copy()
        latitude, longitude = FMI_LOCATIONS[site]
        remote = np.array([locations[station] for station in readings.columns])
        lat_delta, lon_delta = np.deg2rad(remote - [latitude, longitude]).T
        cos_latitudes = np.cos(np.deg2rad(latitude)) * np.cos(np.deg2rad(remote[:, 0]))
        haversine = np.sin(lat_delta / 2) ** 2 + cos_latitudes * np.sin(lon_delta / 2) ** 2
        distance = 12742 * np.arcsin(np.sqrt(haversine))
        closest = np.argsort(distance)[:3]
        neighbors = readings.iloc[:, closest]
        weights = 1 / distance[closest] ** 2
        average = neighbors.mul(weights).sum(axis=1, min_count=1).div(neighbors.notna() @ weights)
        network = pd.DataFrame({
            "local": neighbors.iloc[:, 0], "regional": average,
            "spread": neighbors.max(axis=1) - neighbors.min(axis=1),
        })
        network["cloud_time"] = network.index.where(average.notna())
        horizon = pd.DatetimeIndex(batch.issued_at)
        elevation, _, _ = solar_position(horizon + pd.Timedelta(minutes=15), latitude, longitude)
        solar = np.sin(np.deg2rad(np.asarray(elevation))).clip(min=0)
        for delay in DELAYS:
            def at(minutes):
                cutoff = horizon - pd.Timedelta(minutes=delay + minutes)
                return network.reindex(cutoff, method="ffill", tolerance=pd.Timedelta(minutes=10))

            latest, earlier = at(0), at(20)
            prefix = f"cloud{delay}_"
            batch[prefix + "time"] = latest.cloud_time.to_numpy()
            for field in ("local", "regional", "spread"):
                batch[prefix + field] = latest[field].to_numpy()
            batch[prefix + "change"] = latest.regional.to_numpy() - earlier.regional.to_numpy()
            batch[prefix + "solar_interaction"] = solar * (1 - latest.regional.to_numpy())
        past_frames.append(batch)
        print(f"{site} closest cloud stations: {list(zip(neighbors.columns, distance[closest].round(1)))}", flush=True)
    return pd.concat(past_frames).sort_values("issued_at")


def replay(data, xgb):
    excluded = set(KEYS) - {"current"} | {"month", "exposure", "weather_available", "mapped", BASE}
    common = [name for name in data if name not in excluded and not name.startswith("cloud")]
    if any(name.startswith("future_") for name in common):
        raise ValueError("Forecast inputs include future observations")
    feature_sets = {"matched_control": common}
    for delay in DELAYS:
        prefix = f"cloud{delay}_"
        feature_sets[f"cloud_delay_{delay}"] = common + [
            name for name in data if name.startswith(prefix) and name != prefix + "time"
        ]
    params = {
        "objective": "reg:absoluteerror", "tree_method": "hist", "nthread": 4,
        "base_score": 0, "eta": 0.05, "max_depth": 4, "min_child_weight": 45,
        "lambda": 12, "seed": 0,
    }
    results = []
    audit = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data[data.verified_at.lt(first)]
        stamp_columns = [f"cloud{delay}_time" for delay in DELAYS]
        prediction = batch[KEYS + ["month", BASE, *stamp_columns]].copy()
        for model, fields in feature_sets.items():
            prediction[model] = batch[BASE]
            if len(train) < 500:
                continue
            weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
            training = xgb.DMatrix(train[fields], label=train.observed - train[BASE],
                                   weight=weights, nthread=4)
            target = xgb.DMatrix(batch[fields], nthread=4)
            prediction[model] += xgb.train(params, training, num_boost_round=120).predict(target)
        results.append(prediction)
        audit.append((first, train.verified_at.max(), len(train)))
        print(f"Replayed {first.date()} with {len(train):,} verified training windows", flush=True)
    return pd.concat(results, ignore_index=True), audit, (BASE, *feature_sets)


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"], usecols=[*KEYS, "month", BASE],
    )
    material = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    data = baseline.merge(material.drop(columns="month"), on=KEYS, validate="one_to_one")
    if len(data) != len(baseline):
        raise ValueError("The original T+30 evaluation windows changed")
    readings, locations = read_cloud(cache)
    enriched = add_cloud(data, readings, locations)
    predictions, audit, models = replay(enriched, xgb)
    rows = []
    for (site, month), part in predictions.groupby(["station", "month"]):
        delta = part.observed - part.current
        for subset, group in (
            ("all", part), ("near_freezing", part[part.observed.abs().le(2)]),
            ("rapid_warming", part[delta.ge(1)]), ("rapid_cooling", part[delta.le(-1)]),
        ):
            for model in models:
                error = group[model] - group.observed
                misses = error.abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean(),
                             error.abs().mean(), np.sqrt(error.pow(2).mean())))
    out = Path("artifacts/fmi-cloud-observation")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(
        out / "training.csv", index=False,
    )
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses",
                                         "outside_1c", "mae_c", "rmse_c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
