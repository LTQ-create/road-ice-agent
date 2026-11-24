"""Test causal selection among the already available T+30 model forecasts."""

from pathlib import Path

import numpy as np
import pandas as pd


# Explicit allowlist: experiments with future road or radiation observations
# are excluded, even when they share a prediction table with live variants.
MODELS = {
    "fmi-multihorizon": ["multilead_blend", "multilead_net", "single_lead_net", "conductive"],
    "fmi-multihorizon-blend": ["single_lead_blend", "causal_risk_blend"],
    "fmi-sequence-replay": ["flat_history_blend", "temporal_blend"],
    "fmi-expanded-region": ["expanded_blend", "multilead_net"],
    "fmi-site-adaptation": ["local_60d_blend", "local_21d_blend", "local_daily_blend"],
    "fmi-trajectory-replay": ["mapped", "causal_trajectory"],
    "fmi-horizon-position": ["weather", "thermal_memory", "position_ensemble"],
    "fmi-rapid-weight": ["rapid_2x_blend", "rapid_4x_blend"],
    "fmi-rapid-weight-autumn": ["rapid_2x_blend"],
    "fmi-rapid-gate": ["risk_gate", "adaptive_gate", "probability_gate"],
    "fmi-distribution-replay": ["distribution_median", "distribution_interval", "interval_blend", "median_blend"],
    "fmi-interval-replay": ["interval_center", "quantile_median"],
    "fmi-analog-replay": ["analog_median", "analog_interval"],
    "fmi-analog-daily": ["analog_median", "analog_interval"],
    "fmi-meps-replay": ["meps_corrected"],
    "fmi-minute-shadow": ["minute_shadow"],
    "fmi-inverse-heat": ["local_flux", "regional_flux"],
    "fmi-forward-heat": ["physics_only", "physics_quarter_blend"],
    "fmi-archived-state": ["roadsurf_temperature", "roadsurf_storage"],
    "fmi-traffic-replay": ["same_road", "traffic"],
    "fmi-neighbor-lead": ["synchronous", "lead_adjusted"],
    "fmi-close-station": ["nearby"],
    "fmi-tolerance-replay": ["pooled_mae", "tolerance", "risk_gated_tolerance"],
}
BASE = "fmi-multihorizon/multilead_blend"


def load_candidates():
    root = Path("artifacts")
    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    frames = []
    for name, models in MODELS.items():
        data = pd.read_csv(root / name / "predictions.csv", dtype={"station": str},
                           parse_dates=["issued_at", "verified_at"])
        data = data.set_index(keys).sort_index()
        if not data.index.is_unique or (frames and not data.index.equals(frames[0].index)):
            raise ValueError(f"Forecast rows differ in {name}")
        frames.append(data[models].add_prefix(name + "/"))
    combined = pd.concat(frames, axis=1).reset_index()
    risk = pd.read_csv(
        root / "fmi-tolerance-replay" / "predictions.csv", parse_dates=["issued_at"],
        dtype={"station": str}, usecols=["station", "issued_at", "miss_risk"],
    )
    combined = combined.merge(risk, on=["station", "issued_at"], validate="one_to_one")
    if len(combined) != len(frames[0]) or not np.isfinite(combined[list(MODELS_COLUMNS)].to_numpy()).all():
        raise ValueError("Missing model or severity estimate alignment")
    return combined.sort_values("issued_at").reset_index(drop=True)


MODELS_COLUMNS = tuple(f"{folder}/{model}" for folder, names in MODELS.items() for model in names)


def choose(data):
    result = data[["station", "issued_at", "verified_at", "current", "observed", BASE]].copy()
    result["selected"] = data[BASE]
    result["top_three_average"] = data[BASE]
    result["chosen_model"] = BASE
    prediction = data[list(MODELS_COLUMNS)].to_numpy()
    error = np.abs(prediction - data.observed.to_numpy()[:, None])
    losses = (error > 1 + 1e-10) + 0.1 * np.minimum(error, 3)
    upper = prediction.max(axis=1)
    lower = prediction.min(axis=1)
    result["all_models_missed_diagnostic"] = (error > 1 + 1e-10).all(axis=1)
    result["outside_combination_range_diagnostic"] = (
        (data.observed > upper + 1 + 1e-10) | (data.observed < lower - 1 - 1e-10)
    )
    risk = data.miss_risk.ge(0.1)
    audit = []
    cycle = data.issued_at.dt.to_period("W")
    for (site, _, high), block in data.groupby(["station", cycle, risk]):
        start = block.issued_at.min()
        training = data.verified_at.lt(start) & risk.eq(high)
        if training.sum() < 200:
            continue
        age = (start - data.loc[training, "verified_at"]).dt.total_seconds() / 86400
        weight = (0.4 + np.exp(-age / 21)) * np.where(data.loc[training, "station"].eq(site), 1.0, 0.25)
        scores = np.average(losses[training], axis=0, weights=weight)
        # Mild preference for the pre-existing model when errors are tied.
        scores[0] -= 0.003
        ranked = np.argsort(scores, kind="stable")
        result.loc[block.index, "selected"] = prediction[block.index, ranked[0]]
        result.loc[block.index, "top_three_average"] = prediction[block.index][:, ranked[:3]].mean(axis=1)
        result.loc[block.index, "chosen_model"] = MODELS_COLUMNS[ranked[0]]
        audit.append((site, start, data.loc[training, "verified_at"].max(), bool(high), MODELS_COLUMNS[ranked[0]]))
    return result, audit


def main():
    result, audit = choose(load_candidates())
    result["month"] = result.issued_at.dt.strftime("%Y-%m")
    rows = []
    bounds = []
    for (site, month), frame in result.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, cohort in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[change.ge(1)]), ("rapid_cooling", frame[change.le(-1)]),
        ]:
            for model in (BASE, "selected", "top_three_average"):
                misses = cohort[model].sub(cohort.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(cohort), misses.sum(), misses.mean()))
            bounds.append((site, month, subset, len(cohort),
                           cohort.all_models_missed_diagnostic.sum(),
                           cohort.outside_combination_range_diagnostic.sum()))
    out = Path("artifacts/fmi-portfolio")
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["station", "first_issue", "last_verified", "high_risk", "selected"]
                 ).to_csv(out / "training.csv", index=False)
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    summary = pd.DataFrame(bounds, columns=[
        "station", "month", "subset", "windows", "all_models_missed", "outside_any_convex_combination",
    ])
    summary.to_csv(out / "bounds-diagnostic.csv", index=False)
    print(f"{len(MODELS_COLUMNS)} candidate forecasts")
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.eq("all")].pivot(
        index="station", columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())
    print(summary[summary.month.eq("2023-03") & summary.subset.eq("all")].to_string(index=False))


if __name__ == "__main__":
    main()
