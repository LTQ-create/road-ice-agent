"""Measure whether finer pavement trajectories can resolve hard T+30 misses."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations, sample_at
from fmi_tolerance_replay import prepare


LEADS = (5, 10, 15)


def trajectory(data, stations, diagnostic_leads=LEADS):
    parts = []
    for station, source in data.groupby("station"):
        frame = source.sort_values("issued_at").copy()
        issue = pd.DatetimeIndex(frame.issued_at)
        local = stations[station]
        changes = [frame.current.to_numpy()]
        for minute in range(5, 61, 5):
            earlier = sample_at(local, issue - pd.Timedelta(minutes=minute))
            changes.append(earlier.road.to_numpy())
            if minute not in (5, 10, 15, 20, 30, 45, 60):
                frame[f"extra_road_change_{minute}m"] = changes[0] - changes[-1]
        increments = pd.DataFrame(np.stack(changes[:-1], axis=1) - np.stack(changes[1:], axis=1))
        frame["slope_volatility_30m"] = increments.iloc[:, :6].std(axis=1).to_numpy()
        frame["largest_warming_30m"] = increments.iloc[:, :6].max(axis=1).to_numpy()
        frame["largest_cooling_30m"] = increments.iloc[:, :6].min(axis=1).to_numpy()
        frame["slope_reversal"] = (increments[0] - increments[[1, 2]].mean(axis=1)).to_numpy()
        for lead in diagnostic_leads:
            # This part is a sensitivity experiment with later observations.
            # Replays still use the original issue and original T+30 target.
            reading = sample_at(local, issue + pd.Timedelta(minutes=lead))
            frame[f"future_change_{lead}m"] = reading.road.to_numpy() - frame.current
        parts.append(frame)
    return pd.concat(parts).sort_values("issued_at")


def replay(data, xgb, diagnostic_leads=LEADS, baseline="mapped"):
    exclusions = {
        "station", "month", "issued_at", "verified_at", "exposure", "weather_available",
        "observed", "mapped", "weather", "position_ensemble", "thermal_memory", baseline,
    }
    known = [field for field in data if field not in exclusions and not field.startswith("future_")]
    model_features = {"causal_trajectory": known}
    for lead in diagnostic_leads:
        model_features[f"diagnostic_t{lead}"] = known + [f"future_change_{n}m" for n in diagnostic_leads if n <= lead]
    params = {
        "objective": "reg:absoluteerror", "base_score": 0, "max_depth": 4,
        "min_child_weight": 45, "eta": 0.045, "lambda": 12, "tree_method": "hist",
        "nthread": 3, "seed": 0,
    }
    result = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        issue = batch.issued_at.min()
        train = data.loc[data.verified_at.lt(issue)]
        metadata = ["station", "month", "issued_at", "verified_at", "observed", "current", "mapped"]
        if baseline != "mapped":
            metadata.append(baseline)
        issued = batch[metadata].copy()
        for model, features in model_features.items():
            issued[model] = issued[baseline]
            if len(train) < 500:
                continue
            weights = 0.5 + np.exp(-(issue - train.verified_at).dt.total_seconds() / (21 * 86400))
            training = xgb.DMatrix(
                train[features], label=train.observed - train[baseline], weight=weights, nthread=3,
            )
            target = xgb.DMatrix(batch[features], nthread=3)
            correction = xgb.train(params, training, num_boost_round=100).predict(target)
            issued[model] += correction
        for lead in diagnostic_leads:
            issued[f"interim_{lead}m_available"] = batch[f"future_change_{lead}m"].notna()
        result.append(issued)
    return pd.concat(result, ignore_index=True)


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    data = prepare()
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    predictions = replay(trajectory(data, stations), xgb)
    risk = pd.read_csv(
        "artifacts/fmi-tolerance-replay/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"],
        usecols=["station", "issued_at", "miss_risk"],
    )
    predictions = predictions.merge(risk, on=["station", "issued_at"], validate="one_to_one")
    if len(predictions) != len(data):
        raise ValueError("Original T+30 forecast samples were lost")
    rows = []
    for (site, month), frame in predictions.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("high_risk_at_issue", frame[frame.miss_risk.ge(0.10)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in ("mapped", "causal_trajectory", *(f"diagnostic_t{lead}" for lead in LEADS)):
                err = group[model].sub(group.observed).abs()
                outside = err.gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), outside.sum(), outside.mean()))
    out = Path("artifacts/fmi-trajectory-replay")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
