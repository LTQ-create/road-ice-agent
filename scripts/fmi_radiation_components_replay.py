"""Test minute solar components, mapped to local topographic shading, at T+30."""

from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from fmi_horizon_benchmark import BEARINGS
from fmi_measured_radiation import RADIATION_SITES, station_distances
from fmi_native_timestamps import read_stations
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"
KEYS = ["station", "issued_at", "verified_at", "current", "observed"]
CHANNELS = {"GLOB_1MIN": "total", "DIFF_1MIN": "diffuse", "LWIN_1MIN": "longwave"}
LATEST_DELAY = 5


def read_radiation(folder):
    blocks = []
    site_ids = {tuple(location): station for station, location in RADIATION_SITES.items()}
    for start in pd.date_range("2023-02-01", "2023-03-31", freq="D"):
        file = folder / f"radiation-components-{start:%Y-%m-%d}.xml"
        root = ET.parse(file).getroot()
        fields = [CHANNELS[node.attrib["name"]] for node in root.findall(".//{*}DataRecord/{*}field")]
        coordinates = np.fromstring(root.find(".//{*}positions").text, sep=" ").reshape(-1, 3)
        raw = np.fromstring(root.find(".//{*}doubleOrNilReasonTupleList").text, sep=" ")
        if set(fields) != set(CHANNELS.values()) or len(raw) != len(coordinates) * len(fields):
            raise ValueError(f"FMI channels or coordinate list did not match {file}")
        block = pd.DataFrame(raw.reshape(-1, len(fields)), columns=fields)
        block["station"] = [site_ids[tuple(position)] for position in coordinates[:, :2]]
        block["timestamp"] = pd.to_datetime(coordinates[:, 2].astype("int64"), unit="s")
        blocks.append(block)
    raw = pd.concat(blocks).drop_duplicates()
    if raw.duplicated(["timestamp", "station"]).any():
        raise ValueError("Overlapping radiation archive blocks disagree")
    data = raw.pivot(index="timestamp", columns="station", values=list(CHANNELS.values()))
    expected = pd.date_range("2023-02-01", "2023-04-01", freq="min")
    if not data.index.equals(expected):
        raise ValueError("The FMI archive does not contain the complete minute grid")
    for field in ("total", "diffuse"):
        values = data[field]
        data[field] = values.where(values.ge(-15) & values.le(1450)).clip(lower=0)
    longwave = data["longwave"]
    data["longwave"] = longwave.where(longwave.ge(100) & longwave.le(600))
    return data


def colocate_radiation(radiation, location, horizon):
    elevation, east, north = solar_position(radiation.index, *location)
    azimuth = np.rad2deg(np.arctan2(east, north)) % 360
    obstruction = np.interp(azimuth, BEARINGS, horizon, period=360)
    opening = (np.asarray(elevation) - obstruction + 0.5).clip(0, 1)
    sky_view = np.square(np.cos(np.deg2rad(horizon))).mean()
    total = radiation["total"]
    diffuse = radiation["diffuse"].clip(upper=total, axis=None)
    direct = (total - diffuse).clip(lower=0)
    local = direct.mul(opening, axis=0) + diffuse * sky_view
    longwave = radiation["longwave"]
    # Keep observed longwave separate from the shortwave shadow correction.
    channels = {"total": total, "direct": direct, "mapped": local, "longwave": longwave}
    distance = station_distances(location, total.columns)
    weights = 1 / distance ** 2
    return pd.DataFrame({
        name: values.mul(weights).sum(axis=1, min_count=1).div(values.notna() @ weights)
        for name, values in channels.items()
    })


def radiation_inputs(data, readings, horizons):
    parts = []
    for site, batch in data.groupby("station"):
        batch = batch.copy()
        regional = colocate_radiation(readings, FMI_LOCATIONS[site], horizons[site].to_numpy())
        mean_three = regional.rolling(3, min_periods=2).mean()
        issue = pd.DatetimeIndex(batch.issued_at)
        cutoff = (issue - pd.Timedelta(minutes=LATEST_DELAY)).floor("min")
        newer = mean_three.reindex(cutoff)
        older = mean_three.reindex(cutoff - pd.Timedelta(minutes=10))
        batch["radiation_cutoff"] = cutoff
        for field in mean_three:
            group = "total" if field == "total" else "component"
            batch[f"rad_{group}_{field}"] = newer[field].to_numpy()
            batch[f"rad_{group}_{field}_change"] = newer[field].to_numpy() - older[field].to_numpy()
        batch["rad_total_forecast_gap"] = batch.rad_total_total - batch.initial_shortwave
        batch["rad_component_local_gap"] = batch.rad_component_mapped - batch.site_shortwave_now
        parts.append(batch)
    return pd.concat(parts).sort_values("issued_at")


def replay(data, xgb, extra_groups=None, audit_fields=()):
    excluded = {"station", "month", "issued_at", "verified_at", "observed", "weather_available", "exposure",
                BASE, "radiation_cutoff", *audit_fields}
    if extra_groups:
        excluded.update(field for fields in extra_groups.values() for field in fields)
    standard = [field for field in data if field not in excluded and not field.startswith("rad_")]
    if any(field.startswith("future_") for field in standard):
        raise ValueError("Forecast inputs contain future observations")
    total = [field for field in data if field.startswith("rad_total_")]
    components = [field for field in data if field.startswith("rad_component_")]
    settings = {"matched_control": standard, "observed_total": standard + total,
                "observed_components": standard + total + components}
    if extra_groups:
        settings = {name: standard + total + components + fields for name, fields in extra_groups.items()}
    params = {
        "objective": "reg:absoluteerror", "tree_method": "hist", "nthread": 4,
        "base_score": 0, "eta": 0.045, "max_depth": 4, "min_child_weight": 45,
        "lambda": 12, "seed": 0,
    }
    results = []
    audit = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data[data.verified_at.lt(first)]
        prediction = batch[KEYS + ["month", BASE, "radiation_cutoff", *total, *components, *audit_fields]].copy()
        for model, fields in settings.items():
            prediction[model] = batch[BASE]
            if len(train) < 500:
                continue
            weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
            training = xgb.DMatrix(train[fields], label=train.observed - train[BASE], weight=weights, nthread=4)
            target = xgb.DMatrix(batch[fields], nthread=4)
            prediction[model] += xgb.train(params, training, num_boost_round=110).predict(target)
        results.append(prediction)
        audit.append((first, train.verified_at.max(), len(train)))
        print(f"Replayed {first.date()} with {len(train):,} verified training windows", flush=True)
    return pd.concat(results, ignore_index=True), audit, (BASE, *settings)


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    readings = read_radiation(cache)
    print(f"Loaded {len(readings):,} observation minutes", flush=True)
    base = pd.read_csv("artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
                       parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE])
    local = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    data = base.merge(local.drop(columns="month"), on=KEYS, validate="one_to_one")
    if len(data) != len(base):
        raise ValueError("The original T+30 windows changed")
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    forecasts, audit, models = replay(radiation_inputs(data, readings, horizons), xgb)
    rows = []
    for (site, month), group in forecasts.groupby(["station", "month"]):
        delta = group.observed - group.current
        for subset, part in (
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("rapid_warming", group[delta.ge(1)]), ("rapid_cooling", group[delta.le(-1)]),
        ):
            for model in models:
                misses = part[model].sub(part.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(part), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    out = Path("artifacts/fmi-radiation-components")
    out.mkdir(parents=True, exist_ok=True)
    forecasts.to_csv(out / "predictions.csv", index=False)
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(out / "training.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
