"""Test pooled residual calibration against the project's one-degree tolerance."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd
from scipy.special import expit

from fmi_horizon_benchmark import local_shortwave
from fmi_solar_exposure import prepare_weather_windows
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


TOLERANCE = 1.0
SMOOTHING = 0.25
HIGH_RISK = 0.10
BASELINE = "mapped"
AUXILIARY_FORECASTS = ["weather", "thermal_memory", "position_ensemble"]


def tolerance_loss(predicted, batch):
    error = predicted - batch.get_label()
    high = expit((error - TOLERANCE) / SMOOTHING)
    low = expit((-error - TOLERANCE) / SMOOTHING)
    weight = batch.get_weight()
    return (high - low) * weight, (high * (1 - high) + low * (1 - low)) * weight / SMOOTHING


def prepare():
    cache = Path(".cache/finland-reference")
    baseline = pd.read_csv(
        "artifacts/fmi-horizon-position/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    _, frames = prepare_weather_windows(cache)
    return assemble(baseline, frames, horizons)


def assemble(baseline, frames, horizons):
    material = pd.concat([
        local_shortwave(frame, FMI_LOCATIONS[site], horizons[site].to_numpy()).assign(station=site)
        for site, frame in frames.items()
    ], ignore_index=True)
    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    data = baseline.merge(material, on=keys, validate="one_to_one")
    if len(data) != len(baseline) or data.duplicated(["station", "issued_at"]).any():
        raise ValueError("Native observation and forecast windows do not agree")
    data["site"] = data.station.astype(int) - 100002
    data["sun_gap"] = data.mean_shortwave - data.site_shortwave
    data["predicted_change"] = data[BASELINE] - data.current
    for forecast in AUXILIARY_FORECASTS:
        data[f"{forecast}_difference"] = data[forecast] - data[BASELINE]
    data["acceleration"] = data.road_change_5 - data.road_change_15 / 3
    return data


def replay(data, xgb):
    exclusions = {
        "station", "month", "issued_at", "verified_at", "weather_available",
        "exposure", "observed", BASELINE, *AUXILIARY_FORECASTS,
    }
    features = [field for field in data if field not in exclusions]
    params = {
        "booster": "gbtree", "tree_method": "hist", "nthread": 3, "eta": 0.045,
        "max_depth": 4, "min_child_weight": 35, "lambda": 12, "seed": 0,
    }
    residual = data.observed - data[BASELINE]
    missed = residual.abs().gt(TOLERANCE + 1e-10)
    ordered = data.sort_values("issued_at")
    results = []
    for _, batch in ordered.groupby(ordered.issued_at.dt.to_period("W")):
        latest = batch.issued_at.min()
        train = ordered.loc[ordered.verified_at.lt(latest)]
        issued = batch[["station", "month", "issued_at", "verified_at", "observed", "current", BASELINE]].copy()
        for name in ("pooled_mae", "tolerance", "risk_gated_tolerance"):
            issued[name] = batch[BASELINE]
        issued["miss_risk"] = np.nan
        if missed.loc[train.index].sum() >= 40:
            age_days = (latest - train.verified_at).dt.total_seconds() / 86400
            weights = 0.5 + np.exp(-age_days / 21)
            training = xgb.DMatrix(train[features], label=residual.loc[train.index], weight=weights, nthread=3)
            target = xgb.DMatrix(batch[features], nthread=3)
            absolute = xgb.train({**params, "objective": "reg:absoluteerror", "base_score": 0.0},
                                 training, num_boost_round=90)
            tolerant = xgb.train({**params, "base_score": 0.0},
                                 training, num_boost_round=90, obj=tolerance_loss)
            training.set_label(missed.loc[train.index].astype(float))
            risk = xgb.train({**params, "objective": "binary:logistic"},
                             training, num_boost_round=90).predict(target)
            correction = tolerant.predict(target)
            issued["pooled_mae"] += absolute.predict(target)
            issued["tolerance"] += correction
            issued["risk_gated_tolerance"] += np.where(risk >= HIGH_RISK, correction, 0)
            issued["miss_risk"] = risk
        results.append(issued)
    return pd.concat(results, ignore_index=True)


def main():
    sys.path.insert(0, str(Path(".cache/finland-reference/model-deps")))
    import xgboost as xgb

    predictions = replay(prepare(), xgb)
    out = Path("artifacts/fmi-tolerance-replay")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    rows = []
    risk_rows = []
    for (station, month), frame in predictions.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in (BASELINE, "pooled_mae", "tolerance", "risk_gated_tolerance"):
                error = group[model].sub(group.observed).abs()
                miss = error.gt(TOLERANCE + 1e-10)
                rows.append((station, month, subset, model, len(group), miss.sum(), miss.mean(), error.mean()))
        scorable = frame[frame.miss_risk.notna()]
        high = scorable[scorable.miss_risk.ge(HIGH_RISK)]
        missed = scorable[BASELINE].sub(scorable.observed).abs().gt(TOLERANCE + 1e-10)
        risk_rows.append((station, month, len(scorable), missed.sum(), len(high), missed.loc[high.index].sum()))
    columns = ["station", "month", "subset", "model", "windows", "misses", "outside_1c", "mae_c"]
    metrics = pd.DataFrame(rows, columns=columns)
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(risk_rows, columns=[
        "station", "month", "scored_windows", "baseline_misses", "high_risk_windows", "high_risk_misses",
    ]).to_csv(out / "risk.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
