"""Test whether the recent road–air temperature excess reveals cooling transitions."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations, sample_at
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare, tolerance_loss
from fmi_trajectory_replay import trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"
KEYS = ["station", "issued_at", "verified_at", "current", "observed"]
AGES = np.arange(0, 91, 5)


def add_excess(data, stations):
    output = []
    for station, source in data.groupby("station"):
        frame = source.sort_values("issued_at").copy()
        issued = pd.DatetimeIndex(frame.issued_at)
        excess = []
        for age in AGES:
            cutoff = issued - pd.Timedelta(minutes=int(age))
            sample = sample_at(stations[station], cutoff, backward=True)
            excess.append((sample.road - sample.air).to_numpy())
        temperature = pd.DataFrame(np.column_stack(excess), index=frame.index, columns=AGES)
        first_hour = temperature.loc[:, :60]
        adequate = first_hour.notna().sum(axis=1).ge(9)
        peak = first_hour.fillna(-np.inf).idxmax(axis=1).where(adequate)
        peak_drop = (first_hour.max(axis=1) - temperature[0]).where(adequate)
        elevation, east, _ = solar_position(issued, *FMI_LOCATIONS[station])
        sun = np.sin(np.deg2rad(np.asarray(elevation))).clip(min=0)
        frame["surface_excess_peak_age"] = peak
        frame["surface_excess_peak_drop"] = peak_drop
        frame["surface_excess_recent_decline"] = temperature[15] - temperature[0]
        frame["surface_excess_recent_acceleration"] = temperature[0] - 2 * temperature[10] + temperature[20]
        frame["surface_excess_positive_memory"] = first_hour.clip(lower=0).mean(axis=1).where(adequate)
        frame["surface_excess_90m_change"] = temperature[0] - temperature[90]
        frame["surface_excess_sensible_loss"] = temperature[0] * (5.7 + 3.8 * frame.wind.clip(0, 20))
        frame["surface_excess_solar_ratio"] = temperature[0] / (0.15 + sun)
        frame["surface_excess_afternoon"] = np.maximum(-east, 0) * temperature[0].clip(lower=0)
        output.append(frame)
    return pd.concat(output).sort_values("issued_at")


def replay(data, xgb):
    excluded = {"station", "month", "issued_at", "verified_at", "observed", "weather_available", "exposure", BASE}
    features = [field for field in data if field not in excluded]
    if any(field.startswith("future_") for field in features):
        raise ValueError("Future observations in replay features")
    standard = [field for field in features if not field.startswith("surface_excess_")]
    settings = {
        "matched_control": (standard, False),
        "surface_excess": (features, False),
        "surface_excess_tolerance": (features, True),
    }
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
        prediction = batch[KEYS + ["month", BASE, "air_gap", "precipitation"]].copy()
        for model, (fields, tolerance) in settings.items():
            prediction[model] = batch[BASE]
            if len(train) < 500:
                continue
            weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
            training = xgb.DMatrix(train[fields], label=train.observed - train[BASE], weight=weights, nthread=4)
            target = xgb.DMatrix(batch[fields], nthread=4)
            regressor = xgb.train(params, training, num_boost_round=110,
                                  obj=tolerance_loss if tolerance else None)
            prediction[model] += regressor.predict(target).clip(-2, 2)
        results.append(prediction)
        audit.append((first, train.verified_at.max(), len(train)))
        print(f"Replayed {first.date()} with {len(train):,} verified training windows", flush=True)
    return pd.concat(results, ignore_index=True), audit, (BASE, *settings)


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"], usecols=[*KEYS, "month", BASE],
    )
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    context = trajectory(prepare(), stations, diagnostic_leads=()).drop(columns="month")
    data = baseline.merge(context, on=KEYS, validate="one_to_one")
    if len(data) != len(baseline):
        raise ValueError("The original T+30 windows changed")
    predictions, audit, models = replay(add_excess(data, stations), xgb)
    rows = []
    for (site, month), part in predictions.groupby(["station", "month"]):
        delta = part.observed - part.current
        for subset, group in (
            ("all", part), ("near_freezing", part[part.observed.abs().le(2)]),
            ("rapid_warming", part[delta.ge(1)]), ("rapid_cooling", part[delta.le(-1)]),
        ):
            for model in models:
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-surface-excess")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(
        out / "training.csv", index=False,
    )
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
