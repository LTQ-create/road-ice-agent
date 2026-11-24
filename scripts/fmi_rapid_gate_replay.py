"""Apply the fast-change specialist only when causal predictors support it."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory


BASE = "multilead_blend"
SPECIALIST = "rapid_4x_blend"
THRESHOLDS = (0.25, 0.40, 0.50, 0.65, 1.01)


def predict_probability(data, xgb):
    ignored = {
        "station", "issued_at", "verified_at", "observed", "month", "exposure", "weather_available",
        "mapped", "weather", "thermal_memory", "position_ensemble", "miss_risk",
        BASE, SPECIALIST, "rapid_2x_blend", "conductive",
    }
    columns = [c for c in data if c not in ignored]
    label = data.observed.sub(data.current).abs().ge(1)
    out = np.full(len(data), np.nan)
    params = {
        "objective": "binary:logistic", "tree_method": "hist", "max_depth": 4,
        "eta": 0.04, "min_child_weight": 25, "lambda": 8, "nthread": 3, "seed": 0,
    }
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        known = data.verified_at.lt(first)
        if label[known].sum() < 40:
            continue
        days = (first - data.loc[known, "verified_at"]).dt.total_seconds() / 86400
        fit = xgb.DMatrix(data.loc[known, columns], label=label[known],
                          weight=0.5 + np.exp(-days / 20), nthread=3)
        model = xgb.train(params, fit, num_boost_round=100)
        out[batch.index] = model.predict(xgb.DMatrix(batch[columns], nthread=3))
    return out


def gated_replay(data):
    observed = data.observed.to_numpy()
    base = data[BASE].to_numpy()
    fast = data[SPECIALIST].to_numpy()
    probability = data.rapid_probability.to_numpy()
    predictions = np.where(probability[:, None] >= np.array(THRESHOLDS), fast[:, None], base[:, None])
    error = np.abs(predictions - observed[:, None])
    costs = (error > 1 + 1e-10) + 0.05 * np.minimum(error, 3)
    copies = data.copy()
    copies["risk_gate"] = np.where(data.miss_risk.ge(0.10), fast, base)
    copies["probability_gate"] = np.where(probability >= 0.50, fast, base)
    copies["adaptive_gate"] = base
    copies["adaptive_threshold"] = 1.01
    for (site, _), block in data.groupby(["station", data.issued_at.dt.to_period("W")]):
        first = block.issued_at.min()
        known = data.verified_at.lt(first) & data.rapid_probability.notna()
        if known.sum() < 500:
            continue
        days = (first - data.loc[known, "verified_at"]).dt.total_seconds() / 86400
        weights = (0.5 + np.exp(-days / 20)) * np.where(data.loc[known, "station"].eq(site), 1, 0.30)
        best = np.average(costs[known], weights=weights, axis=0).argmin()
        copies.loc[block.index, "adaptive_gate"] = predictions[block.index, best]
        copies.loc[block.index, "adaptive_threshold"] = THRESHOLDS[best]
    return copies


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    forecast = pd.read_csv(
        "artifacts/fmi-rapid-weight/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    risk = pd.read_csv(
        "artifacts/fmi-tolerance-replay/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"], usecols=["station", "issued_at", "miss_risk"],
    )
    splits = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    keys = ["station", "month", "issued_at", "verified_at", "current", "observed"]
    data = splits.merge(forecast, on=keys, validate="one_to_one").merge(
        risk, on=["station", "issued_at"], validate="one_to_one",
    )
    if len(data) != len(forecast):
        raise ValueError("Rapid-change forecasts failed to align")
    data["base_change"] = data[BASE] - data.current
    data["specialist_correction"] = data[SPECIALIST] - data[BASE]
    data = data.sort_values("issued_at").reset_index(drop=True)
    data["rapid_probability"] = predict_probability(data, xgb)
    final = gated_replay(data)
    models = (BASE, SPECIALIST, "risk_gate", "probability_gate", "adaptive_gate")
    rows = []
    diagnostics = []
    for (site, month), frame in final.groupby(["station", "month"]):
        change = frame.observed - frame.current
        rapid = change.abs().ge(1)
        predicted_rapid = frame.rapid_probability.ge(0.50)
        candidates = frame[[BASE, "rapid_2x_blend", SPECIALIST]].sub(frame.observed, axis=0).abs()
        oracle_misses = candidates.gt(1 + 1e-10).all(axis=1)
        perfect_rapid_switch = frame[SPECIALIST].where(rapid, frame[BASE])
        diagnostics.append((
            site, month, len(frame), rapid.sum(), predicted_rapid.sum(), (rapid & predicted_rapid).sum(),
            oracle_misses.sum(), perfect_rapid_switch.sub(frame.observed).abs().gt(1 + 1e-10).sum(),
        ))
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
            ("nonrapid", frame[change.abs().lt(1)]),
        ]:
            for model in models:
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-rapid-gate")
    out.mkdir(parents=True, exist_ok=True)
    final[keys + list(models) + ["miss_risk", "rapid_probability", "adaptive_threshold"]
          ].to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(diagnostics, columns=[
        "station", "month", "windows", "rapid_obs", "rapid_pred", "rapid_hits",
        "all_three_models_missed", "perfect_rapid_switch_misses",
    ]).to_csv(out / "diagnostics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
