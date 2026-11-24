"""Evaluate a causal blend of local forecasts and RoadSurf's predicted temperature change."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar


def corrected(frame):
    """Fit a convex blend using completed forecast windows only."""
    handover = frame.issued_at.dt.to_period("W")
    result = frame.copy()
    for scope in ("local", "other_stations"):
        column = f"blend_{scope}"
        result[column] = frame.weekly_refit
        for (station, _), batch in frame.groupby(["station", handover]):
            train = frame.loc[
                frame.verified_at.lt(batch.issued_at.min())
                & (frame.station.eq(station) if scope == "local" else frame.station.ne(station))
            ]
            if len(train) < 100:
                continue
            train_delta = train.roadsurf_anchored - train.weekly_refit
            residual = train.observed - train.weekly_refit
            # Fit the same one-degree tolerance used in acceptance, with a
            # linear penalty for error outside that band.
            fit = minimize_scalar(
                lambda weight: np.maximum(np.abs(residual - weight * train_delta) - 1, 0).mean(),
                bounds=(0, 1), method="bounded",
            )
            if not fit.success:
                raise RuntimeError(fit.message)
            result.loc[batch.index, column] = batch.weekly_refit + fit.x * (
                batch.roadsurf_anchored - batch.weekly_refit
            )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = pd.read_csv(args.input, dtype={"station": str}, parse_dates=["issued_at", "verified_at"])
    forecasts = corrected(data)
    result = []
    for station, frame in forecasts.groupby("station"):
        delta = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[delta.le(-1)]), ("rapid_warming", frame[delta.ge(1)]),
        ]:
            for model in ("weekly_refit", "roadsurf_anchored", "blend_local", "blend_other_stations"):
                error = (group[model] - group.observed).abs()
                result.append({
                    "station": station, "subset": subset, "model": model, "windows": len(error),
                    "mae_c": error.mean(), "outside_1c": error.gt(1 + 1e-10).mean(),
                })
    args.output.mkdir(parents=True, exist_ok=True)
    forecasts.to_csv(args.output / "predictions.csv", index=False)
    results = pd.DataFrame(result)
    results.to_csv(args.output / "metrics.csv", index=False)
    print(results[results.subset.isin(["all", "near_freezing"])].round(4).to_string(index=False))


if __name__ == "__main__":
    main()
