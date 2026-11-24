"""Replay regional clouds and irradiance along observed upwind trajectories."""

from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from fmi_cloud_observation_replay import read_cloud
from fmi_measured_radiation import RADIATION_SITES
from fmi_native_timestamps import read_stations
from fmi_radiation_components_replay import BASE, KEYS, radiation_inputs, read_radiation, replay
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


WIND_FIELDS = ["observed_wind_east", "observed_wind_north"]
STATIC_FIELDS = ["static_cloud", "static_clearness"]
MOTION_FIELDS = ["cloud_motion_mid", "cloud_motion_end", "clearness_motion_mid", "clearness_motion_end"]
DELAY = pd.Timedelta(minutes=10)


def read_wind(cache):
    observations = []
    for day in pd.date_range("2023-02-01", "2023-03-31", freq="5D"):
        source = ET.parse(cache / f"fmi-wind-{day:%Y-%m-%d}.xml").getroot()
        names = [field.attrib["name"] for field in source.findall(".//{*}DataRecord/{*}field")]
        location_time = np.fromstring(source.find(".//{*}positions").text, sep=" ").reshape(-1, 3)
        values = np.fromstring(source.find(".//{*}doubleOrNilReasonTupleList").text, sep=" ").reshape(-1, len(names))
        if len(values) != len(location_time) or set(names) != {"ws_10min", "wd_10min"}:
            raise ValueError(f"Wind archive cells did not align on {day.date()}")
        block = pd.DataFrame(values, columns=names)
        block[["lat", "lon"]] = location_time[:, :2]
        block["stamp"] = pd.to_datetime(location_time[:, 2].astype("int64"), unit="s")
        observations.append(block)
    records = pd.concat(observations).drop_duplicates()
    if records.duplicated(["stamp", "lat", "lon"]).any():
        raise ValueError("Overlapping wind archive blocks disagree")
    speed = records.ws_10min.where(records.ws_10min.between(0, 45))
    heading = np.deg2rad(records.wd_10min.where(records.wd_10min.between(1, 360)))
    # FMI specifies where the wind comes from. Use where it is going, in km/h.
    east = (-3.6 * speed * np.sin(heading)).where(speed.ne(0), 0)
    north = (-3.6 * speed * np.cos(heading)).where(speed.ne(0), 0)
    return records.assign(east=east, north=north).pivot(index="stamp", columns=["lat", "lon"], values=["east", "north"])


def offsets(site, locations):
    latitude, longitude = site
    locations = np.asarray(locations)
    north = (locations[:, 0] - latitude) * 111.195
    east = (locations[:, 1] - longitude) * 111.195 * np.cos(np.deg2rad(latitude))
    return np.column_stack([east, north])


def weighted(values, distance_squared, scale):
    weights = np.exp(-distance_squared / (2 * scale ** 2))
    mass = np.sum(weights * np.isfinite(values), axis=1)
    return np.divide(np.nansum(weights * values, axis=1), mass,
                     out=np.full(len(values), np.nan), where=mass > 1e-8)


def clearness(readings):
    total = readings["total"]
    result = {}
    for site in total:
        elevation, _, _ = solar_position(total.index, *RADIATION_SITES[site])
        extraterrestrial = 1361 * np.sin(np.deg2rad(np.asarray(elevation)))
        result[site] = (total[site] / extraterrestrial).where(extraterrestrial > 190).clip(0, 1.4)
    return pd.DataFrame(result)


def advected_fields(data, wind, cloud, cloud_locations, radiation):
    fields = [("cloud", cloud, cloud_locations, 12), ("clearness", clearness(radiation), RADIATION_SITES, 24)]
    parts = []
    for site, batch in data.groupby("station"):
        batch = batch.copy()
        origin = FMI_LOCATIONS[site]
        issue = pd.DatetimeIndex(batch.issued_at)
        cutoff = (issue - DELAY).floor("10min")
        batch["wind_cloud_cutoff"] = cutoff
        vector = []
        for component, name in zip(("east", "north"), WIND_FIELDS, strict=True):
            channel = wind[component]
            distance = np.square(offsets(origin, list(channel.columns))).sum(axis=1)
            batch[name] = weighted(channel.reindex(cutoff).to_numpy(), distance, 18)
            vector.append(batch[name].to_numpy())
        vector = np.column_stack(vector)
        observed_age = (issue - cutoff).total_seconds().to_numpy() / 3600
        for name, readings, locations, scale in fields:
            values = readings.reindex(cutoff).to_numpy()
            relative = offsets(origin, [locations[station] for station in readings.columns])
            static_distance = np.square(relative).sum(axis=1)
            static = weighted(values, static_distance, scale)
            batch[f"static_{name}"] = static
            for suffix, lead in (("mid", 15), ("end", 30)):
                # Backtrack from the road at the future valid time to the
                # archived observation time, without fetching later frames.
                upstream = -vector * (observed_age[:, None] + lead / 60)
                distance = np.square(relative[None, :, :] - upstream[:, None, :]).sum(axis=2)
                batch[f"{name}_motion_{suffix}"] = weighted(values, distance, scale) - static
        parts.append(batch)
    return pd.concat(parts).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    base = pd.read_csv("artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
                       parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE])
    local = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    data = base.merge(local.drop(columns="month"), on=KEYS, validate="one_to_one")
    if len(data) != len(base):
        raise ValueError("Original T+30 windows differ")
    wind = read_wind(cache)
    cloud, locations = read_cloud(cache)
    radiation = read_radiation(cache)
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    static = radiation_inputs(data, radiation, horizons)
    enriched = advected_fields(static, wind, cloud, locations, radiation)
    groups = {"radiation_control": [], "wind_static_observations": WIND_FIELDS + STATIC_FIELDS,
              "advection": WIND_FIELDS + STATIC_FIELDS + MOTION_FIELDS}
    predictions, audit, models = replay(enriched, xgb, extra_groups=groups, audit_fields=["wind_cloud_cutoff"])
    predictions = predictions.merge(enriched[KEYS + WIND_FIELDS + STATIC_FIELDS + MOTION_FIELDS],
                                    on=KEYS, validate="one_to_one")
    rows = []
    for (site, month), frame in predictions.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, part in (
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[delta.ge(1)]), ("rapid_cooling", frame[delta.le(-1)]),
        ):
            for model in models:
                misses = part[model].sub(part.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(part), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-wind-advection")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(out / "training.csv", index=False)
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
