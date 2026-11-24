"""Replay intermittent synthetic vehicle readings from independent FMI road probes."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_close_station_replay import NEARBY
from fmi_radiation_components_replay import BASE, KEYS
from fmi_regional_training_replay import read_regional_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from fmi_wind_advection_replay import offsets


INTERVALS = (10, 20, 40)
LATENCY = pd.Timedelta(minutes=2)
MAX_AGE = pd.Timedelta(minutes=30)
LOSS_RATE = 0.10
NOISE_C = 0.35


def virtual_passes(records, donor):
    rng = np.random.default_rng(int(donor))
    first = pd.Timestamp("2023-01-31 22:00") + pd.Timedelta(minutes=int(donor) % 10)
    schedule = pd.DataFrame({"scheduled": pd.date_range(first, "2023-04-01", freq="10min")})
    # The actual crossing time is approximated by the first available archived
    # reading after the scheduled visit. Report times use that reading's stamp.
    packets = pd.merge_asof(schedule, records[["time", "road"]], left_on="scheduled", right_on="time",
                            direction="forward", tolerance=pd.Timedelta(minutes=6))
    packets["arrival"] = packets.time + LATENCY
    packets["road"] = packets.road + rng.normal(0, NOISE_C, len(packets))
    packets["received"] = rng.random(len(packets)) >= LOSS_RATE
    packets["slot"] = np.arange(len(packets))
    return packets.dropna(subset=["time", "road"])


def add_mobile(data, packets, locations, minutes):
    rows = []
    for site, frame in data.groupby("station"):
        frame = frame.sort_values("issued_at").copy()
        for position, donor in enumerate(NEARBY[site], start=1):
            source = packets[donor]
            visits = source[source.slot.mod(minutes // 10).eq(0) & source.received].copy()
            gap = visits.time.diff().dt.total_seconds().div(60)
            visits["change_15m"] = visits.road.diff().div(gap).mul(15).where(gap.between(4, 60))
            available = pd.merge_asof(frame[["issued_at"]], visits, left_on="issued_at", right_on="arrival",
                                      direction="backward", tolerance=MAX_AGE - LATENCY)
            prefix = f"mobile_{minutes}_{position}_"
            frame[prefix + "stamp"] = available.time.to_numpy()
            frame[prefix + "age"] = (available.issued_at - available.time).dt.total_seconds().to_numpy() / 60
            frame[prefix + "level_gap"] = available.road.to_numpy() - frame.current.to_numpy()
            frame[prefix + "change_15m"] = available.change_15m.to_numpy()
            distance = np.linalg.norm(offsets(locations[site], [locations[donor]])[0])
            frame[prefix + "distance_km"] = np.where(available.time.notna(), distance, np.nan)
        rows.append(frame)
    return pd.concat(rows).sort_values("issued_at")


def fit_replay(data, xgb):
    excluded = {"station", "month", "issued_at", "verified_at", "observed", "weather_available", "exposure", BASE}
    common = [name for name in data if name not in excluded and not name.startswith("mobile_")]
    if any(name.startswith("future_") for name in common):
        raise ValueError("Future readings in the replay inputs")
    params = {"objective": "reg:absoluteerror", "base_score": 0, "max_depth": 4, "eta": 0.045,
              "min_child_weight": 45, "lambda": 12, "tree_method": "hist", "nthread": 4, "seed": 0}
    results = []
    audit = []
    all_stamps = [name for name in data if name.startswith("mobile_") and name.endswith("_stamp")]
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        issued = batch[KEYS + ["month", BASE, *all_stamps]].copy()
        for interval in INTERVALS:
            prefix = f"mobile_{interval}_"
            stamps = [name for name in all_stamps if name.startswith(prefix)]
            features = [name for name in data if name.startswith(prefix) and name not in stamps]
            known = data.verified_at.lt(first) & data[stamps].notna().any(axis=1)
            eligible = batch[stamps].notna().any(axis=1)
            train = data[known]
            audit.append((first, interval, train.verified_at.max(), len(train)))
            for model, columns in ((f"control_{interval}m", common), (f"mobile_{interval}m", common + features)):
                issued[model] = issued[BASE]
                if len(train) < 500 or not eligible.any():
                    continue
                weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
                learn = xgb.DMatrix(train[columns], label=train.observed - train[BASE], weight=weights, nthread=4)
                target = xgb.DMatrix(batch.loc[eligible, columns], nthread=4)
                correction = xgb.train(params, learn, num_boost_round=110).predict(target).clip(-1.5, 1.5)
                issued.loc[eligible, model] += correction
        results.append(issued)
        print(f"Replayed {first.date()} at three vehicle frequencies", flush=True)
    return pd.concat(results, ignore_index=True), audit


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    raw = read_regional_stations(cache)
    donors = sorted({donor for values in NEARBY.values() for donor in values})
    packets = {donor: virtual_passes(raw[donor], donor) for donor in donors}
    locations = {}
    for line in (cache / "RWS_coordinates.txt").read_text(encoding="latin1").splitlines():
        station, longitude, latitude, _ = line.split(",", 3)
        locations[station] = (float(latitude), float(longitude))
    base = pd.read_csv("artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
                       parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE])
    context = trajectory(prepare(), raw, diagnostic_leads=()).drop(columns="month")
    data = base.merge(context, on=KEYS, validate="one_to_one")
    if len(data) != len(base):
        raise ValueError("Original T+30 windows differ")
    data["baseline_change"] = data[BASE] - data.current
    for minutes in INTERVALS:
        data = add_mobile(data, packets, locations, minutes)
    predictions, audit = fit_replay(data, xgb)
    models = [BASE, *(f"{variant}_{interval}m" for interval in INTERVALS for variant in ("control", "mobile"))]
    rows = []
    for (site, month), batch in predictions.groupby(["station", "month"]):
        delta = batch.observed - batch.current
        for subset, part in (("all", batch), ("near_freezing", batch[batch.observed.abs().le(2)]),
                             ("rapid_warming", batch[delta.ge(1)]), ("rapid_cooling", batch[delta.le(-1)])):
            for model in models:
                error = part[model].sub(part.observed)
                misses = error.abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(part), misses.sum(), misses.mean(), error.abs().mean()))
    out = Path("artifacts/fmi-mobile-temperature")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "interval_minutes", "last_verified", "training_windows"]).to_csv(
        out / "training.csv", index=False,
    )
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c", "mae_c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    )[models].mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
