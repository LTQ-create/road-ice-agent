"""Compare vehicle upload settings on identical FMI T+30 forecast windows."""

from dataclasses import asdict, dataclass, replace
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_mobile_temperature_replay import BASE, KEYS, MAX_AGE, NEARBY, offsets
from fmi_regional_training_replay import read_regional_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory


@dataclass(frozen=True)
class Upload:
    seconds: int = 5
    interval_min: int = 10
    payload: str = "road_trend"
    road_noise_c: float = 0.35
    loss: float = 0.10


PAYLOADS = {
    "road_trend": ("road_gap", "trend"),
    "road_only": ("road_gap",),
    "air_only": ("air_gap",),
    "road_air_trend": ("road_gap", "air_gap", "trend"),
}
ANCHOR = Upload()
SCENARIOS = {
    **{f"delay_{sec}s": replace(ANCHOR, seconds=sec) for sec in (0, 5, 15, 30, 60, 120)},
    **{f"interval_{minute}m": replace(ANCHOR, interval_min=minute) for minute in (5, 20, 40)},
    **{field: replace(ANCHOR, payload=field) for field in PAYLOADS if field != ANCHOR.payload},
    **{f"noise_{noise:g}c": replace(ANCHOR, road_noise_c=noise) for noise in (0, 0.70)},
    **{f"loss_{loss}pct": replace(ANCHOR, loss=loss / 100) for loss in (0, 30)},
    **{f"dense_delay_{sec}s": replace(ANCHOR, interval_min=5, seconds=sec) for sec in (0, 120)},
}
COMPARATORS = {name: "interval_5m" if name.startswith("dense_") else "delay_5s" for name in SCENARIOS}
PARAMS = {
    "objective": "reg:absoluteerror", "base_score": 0, "max_depth": 4, "eta": 0.045,
    "min_child_weight": 45, "lambda": 12, "tree_method": "hist", "nthread": 4, "seed": 0,
}


def packet_pool(records, donor):
    start = pd.Timestamp("2023-01-31 22:00") + pd.Timedelta(minutes=int(donor) % 10)
    schedule = pd.DataFrame({"scheduled": pd.date_range(start, "2023-04-01", freq="5min")})
    schedule["slot"] = np.arange(len(schedule))
    # Match within a single scheduled slot. Keep the archive's original timestamp.
    pool = pd.merge_asof(
        schedule, records[["time", "road", "air"]], left_on="scheduled", right_on="time",
        direction="forward", tolerance=pd.Timedelta(minutes=5) - pd.Timedelta(seconds=1),
    )
    rng = np.random.default_rng(int(donor))
    pool["road_error_z"] = rng.standard_normal(len(pool))
    pool["air_error_z"] = rng.standard_normal(len(pool))
    pool["loss_u"] = rng.random(len(pool))
    return pool.dropna(subset=["time"]).assign(donor=donor)


def align_packets(data, pools, locations, upload):
    frames = []
    delay = pd.Timedelta(seconds=upload.seconds)
    for site, batch in data.groupby("station"):
        batch = batch.sort_values("issued_at")
        mobile = pd.DataFrame(index=batch.index)
        for position, donor in enumerate(NEARBY[site], 1):
            pool = pools[donor]
            selected = pool.slot.mod(upload.interval_min // 5).eq(0) & pool.loss_u.ge(upload.loss)
            visits = pool.loc[selected, ["time", "road", "air", "road_error_z", "air_error_z"]].copy()
            visits["arrival"] = visits.time + delay
            visits["road"] += visits.road_error_z * upload.road_noise_c
            visits["air"] += visits.air_error_z * 0.35
            gap = visits.time.diff().dt.total_seconds() / 60
            visits["trend"] = (visits.road.diff() / gap * 15).where(gap.between(4, 60))
            chosen = pd.merge_asof(
                batch[["issued_at"]], visits, left_on="issued_at", right_on="arrival",
                direction="backward", tolerance=MAX_AGE - delay,
            )
            prefix = f"donor_{position}_"
            age = (chosen.issued_at - chosen.time).dt.total_seconds()
            if not age.dropna().between(upload.seconds, MAX_AGE.total_seconds()).all():
                raise ValueError("Packet used before arrival or after expiry")
            mobile[prefix + "stamp"] = chosen.time.to_numpy()
            mobile[prefix + "age_min"] = age.to_numpy() / 60
            distance = np.linalg.norm(offsets(locations[site], [locations[donor]])[0])
            mobile[prefix + "distance_km"] = np.where(age.notna(), distance, np.nan)
            mobile[prefix + "road_gap"] = chosen.road.to_numpy() - batch.current.to_numpy()
            local_air = batch.current + batch.air_gap
            mobile[prefix + "air_gap"] = chosen.air.to_numpy() - local_air.to_numpy()
            mobile[prefix + "trend"] = chosen.trend.to_numpy()
        frames.append(mobile)
    return pd.concat(frames).reindex(data.index)


def fit_scenario(data, inputs, upload, xgb, control_cache):
    stamps = inputs.filter(regex="_stamp$")
    eligible = stamps.notna().any(axis=1)
    suffixes = ("age_min", "distance_km", *PAYLOADS[upload.payload])
    columns = [field for field in inputs if field.endswith(suffixes)]
    pred = data[BASE].copy()
    matched = pred.copy()
    training = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data.index[data.verified_at.lt(first) & eligible]
        target = batch.index[eligible.loc[batch.index]]
        training.append((first, data.loc[train, "verified_at"].max(), len(train), len(target)))
        if len(train) < 500 or not len(target):
            continue
        excluded = {*KEYS, "month", "weather_available", "exposure", BASE} - {"current"}
        common = [field for field in data if field not in excluded]
        if any(field.startswith("future_") for field in common):
            raise ValueError("Future readings in replay inputs")
        weights = 0.5 + np.exp(-(first - data.loc[train, "verified_at"]).dt.total_seconds() / (21 * 86400))
        label = data.loc[train, "observed"] - data.loc[train, BASE]

        def fit(features):
            model = xgb.train(
                PARAMS, xgb.DMatrix(features.loc[train], label=label, weight=weights, nthread=4),
                num_boost_round=110,
            )
            return model.predict(xgb.DMatrix(features.loc[target], nthread=4)).clip(-1.5, 1.5)

        key = (first, train.to_numpy().tobytes(), target.to_numpy().tobytes())
        if key not in control_cache:
            control_cache[key] = fit(data[common])
        matched.loc[target] += control_cache[key]
        pred.loc[target] += fit(pd.concat([data[common], inputs[columns]], axis=1))
    return pred, matched, training


def score(part, name, has_mobile, altered):
    return {
        "windows": len(part),
        "misses": part[name + "_miss"].sum(),
        "control_misses": part[name + "_control_miss"].sum(),
        "baseline_misses": part["base_miss"].sum(),
        "outside_1c": part[name + "_miss"].mean(),
        "mae_c": part[name].sub(part.observed).abs().mean(),
        "coverage": has_mobile.loc[part.index].mean(),
        "changed_packet_windows": altered.loc[part.index].sum(),
        "newest_age_p50_s": part[name + "_newest_age_s"].quantile(0.5),
        "newest_age_p90_s": part[name + "_newest_age_s"].quantile(0.9),
    }


def paired_interval(part, name, comparison):
    days = part.issued_at.dt.normalize()
    daily = part[name + "_miss"].astype(int).sub(part[comparison + "_miss"]).groupby(days).agg(["sum", "size"])
    n = len(daily)
    if n < 2:
        return (np.nan, np.nan, np.nan)
    rng = np.random.default_rng(132)
    draws = rng.integers(n, size=(5000, n))
    weighted = daily["sum"].to_numpy()[draws].sum(axis=1) / daily["size"].to_numpy()[draws].sum(axis=1)
    return (100 * daily["sum"].sum() / len(part), *np.quantile(weighted * 100, (0.025, 0.975)))


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    data = pd.read_csv("artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
                       parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE])
    raw = read_regional_stations(cache)
    locations = {}
    for line in (cache / "RWS_coordinates.txt").read_text(encoding="latin1").splitlines():
        station, longitude, latitude, _ = line.split(",", 3)
        locations[station] = (float(latitude), float(longitude))
    donors = {donor for values in NEARBY.values() for donor in values}
    if donors & set(data.station):
        raise ValueError("Using a target station as a mobile proxy")
    pools = {donor: packet_pool(raw[donor], donor) for donor in sorted(donors)}
    original_count = len(data)
    data = data.merge(trajectory(prepare(), raw, diagnostic_leads=()).drop(columns="month"),
                      on=KEYS, validate="one_to_one").sort_values("issued_at").reset_index(drop=True)
    if len(data) != original_count:
        raise ValueError("Original forecast windows differ")
    data["baseline_change"] = data[BASE] - data.current
    print(f"Prepared {len(data):,} windows and {sum(map(len, pools.values())):,} potential packets", flush=True)

    results = data[KEYS + ["month", BASE]].copy()
    stamps_by_scenario = {}
    audit = []
    outputs = {}
    control_cache = {}
    for name, upload in SCENARIOS.items():
        mobile = align_packets(data, pools, locations, upload)
        pred, control, training = fit_scenario(data, mobile, upload, xgb, control_cache)
        stamps_by_scenario[name] = mobile.filter(regex="_stamp$")
        newest_age = mobile.filter(regex="_age_min$").min(axis=1) * 60
        outputs.update({
            name: pred,
            name + "_control": control,
            name + "_newest_age_s": newest_age,
        })
        for donor_column in stamps_by_scenario[name]:
            outputs[name + "_" + donor_column] = mobile[donor_column]
        audit.extend((name, *row) for row in training)
        print(f"Finished {name}", flush=True)

    results = pd.concat([results, pd.DataFrame(outputs)], axis=1)
    scored = pd.DataFrame({
        key + "_miss": results[column].sub(results.observed).abs().gt(1 + 1e-10)
        for key, column in [("base", BASE), *((name, name) for name in SCENARIOS),
                            *((name + "_control", name + "_control") for name in SCENARIOS)]
    })
    scored = pd.concat([results, scored], axis=1)
    metrics = []
    contrasts = []
    group_sets = [("pooled", month, frame) for month, frame in scored.groupby("month")]
    group_sets += [(site, month, frame) for (site, month), frame in scored.groupby(["station", "month"])]
    for name in SCENARIOS:
        stamps = stamps_by_scenario[name]
        reference = COMPARATORS[name]
        ref_stamps = stamps_by_scenario[reference]
        altered = (~(stamps.eq(ref_stamps) | (stamps.isna() & ref_stamps.isna()))).any(axis=1)
        for site, month, frame in group_sets:
            for subset, part in (("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)])):
                metrics.append({
                    "scenario": name, "reference": reference, "station": site, "month": month, "subset": subset,
                    **score(part, name, stamps.notna().any(axis=1), altered),
                })
                if site == "pooled":
                    for comparator in (reference, "base", name + "_control"):
                        contrasts.append((name, comparator, month, subset, *paired_interval(part, name, comparator)))
    out = Path("artifacts/fmi-mobile-upload-sensitivity")
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"scenario": name, "reference": COMPARATORS[name], **asdict(config)}
                  for name, config in SCENARIOS.items()]).to_csv(out / "scenarios.csv", index=False)
    pd.concat(pools.values(), ignore_index=True).to_csv(out / "packet-pool.csv.gz", index=False)
    results.to_csv(out / "predictions.csv.gz", index=False)
    pd.DataFrame(audit, columns=["scenario", "first_issue", "last_verified", "training_windows", "eligible_windows"]
                 ).to_csv(out / "training.csv", index=False)
    pd.DataFrame(contrasts, columns=["scenario", "comparator", "month", "subset", "delta_pp", "low95_pp", "high95_pp"]
                 ).to_csv(out / "paired.csv", index=False)
    pd.DataFrame(metrics).to_csv(out / "metrics.csv", index=False)


if __name__ == "__main__":
    main()
