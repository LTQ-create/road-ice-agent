"""Test forecasts chosen to maximize probability within the one-degree tolerance."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory


LEVELS = np.array([0.01, 0.025, 0.05, 0.1, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 0.95, 0.975, 0.99])
TOLERANCE = 1.0


def interval_center(quantiles):
    """Maximize covered mass under a piecewise-linear estimated CDF."""
    ordered = np.sort(quantiles)
    median = ordered[len(ordered) // 2]
    # Repeated quantiles carry point mass. For the upper endpoint include
    # the full step; for the lower endpoint exclude only mass below it.
    knots, first, count = np.unique(ordered, return_index=True, return_counts=True)
    left = LEVELS[first]
    right = LEVELS[first + count - 1]
    candidates = np.r_[knots - TOLERANCE, knots + TOLERANCE, median]

    def cdf(points, inclusive):
        # Between distinct knots, interpolate from the previous right
        # limit to the next left limit.
        low = np.searchsorted(knots, points, side="right") - 1
        high = low + 1
        li = low.clip(0, len(knots) - 1)
        hi = high.clip(0, len(knots) - 1)
        denominator = knots[hi] - knots[li]
        position = np.divide(points - knots[li], denominator,
                             out=np.zeros_like(points), where=denominator > 0)
        interpolated = right[li] + position * (left[hi] - right[li])
        exact = np.isclose(points, knots[li], atol=1e-12, rtol=0)
        limits = np.where(exact, (right if inclusive else left)[li], interpolated)
        return np.where(low < 0, 0, np.where((high == len(knots)) & ~exact, 1, limits))

    upper = cdf(candidates + TOLERANCE, True)
    lower = cdf(candidates - TOLERANCE, False)
    mass = upper - lower
    maximum = np.isclose(mass, mass.max(), atol=1e-10, rtol=0)
    admissible = candidates[maximum]
    return admissible[np.abs(admissible - median).argmin()]


def replay(data, xgb):
    exclusions = {
        "station", "month", "issued_at", "verified_at", "exposure", "weather_available",
        "observed", "mapped", "weather", "position_ensemble", "thermal_memory",
    }
    fields = [field for field in data if field not in exclusions]
    if any(field.startswith("future_") for field in fields):
        raise ValueError("Future observation columns were passed to the live replay")
    params = {
        "objective": "reg:quantileerror", "quantile_alpha": LEVELS,
        "max_depth": 4, "min_child_weight": 45, "eta": 0.045, "lambda": 12,
        "tree_method": "hist", "nthread": 6, "seed": 0,
    }
    forecasts = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        train = data[data.verified_at.lt(first)]
        forecast = batch[["station", "month", "issued_at", "verified_at", "current", "observed", "mapped"]].copy()
        forecast["quantile_median"] = batch.mapped
        forecast["interval_center"] = batch.mapped
        if len(train) >= 500:
            weights = 0.5 + np.exp(-(first - train.verified_at).dt.total_seconds() / (21 * 86400))
            tracking = xgb.QuantileDMatrix(train[fields], label=train.observed - train.mapped,
                                           weight=weights, nthread=6)
            target = xgb.QuantileDMatrix(batch[fields], ref=tracking, nthread=6)
            regressor = xgb.train(params, tracking, num_boost_round=110)
            estimated = regressor.predict(target)
            forecast["quantile_median"] += estimated[:, len(LEVELS) // 2]
            forecast["interval_center"] += np.apply_along_axis(interval_center, 1, estimated)
        forecasts.append(forecast)
        print(f"Processed forecast week starting {first.date()} with {len(train):,} verified windows", flush=True)
    return pd.concat(forecasts, ignore_index=True)


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    raw = read_stations(cache / "RWS_first8MiB.txt.part")
    forecasts = replay(trajectory(prepare(), raw, diagnostic_leads=()), xgb)
    baseline = pd.read_csv(
        "artifacts/fmi-trajectory-replay/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"],
        usecols=["station", "issued_at", "mapped", "causal_trajectory", "miss_risk"],
    )
    forecasts = forecasts.merge(baseline, on=["station", "issued_at", "mapped"], validate="one_to_one")
    if len(forecasts) != len(baseline):
        raise ValueError("Input forecasts are not identical to the trajectory replay")
    rows = []
    for (station, month), frame in forecasts.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("high_risk_at_issue", frame[frame.miss_risk.ge(0.10)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for variant in ("mapped", "causal_trajectory", "quantile_median", "interval_center"):
                err = group[variant].sub(group.observed).abs()
                misses = err.gt(TOLERANCE + 1e-10)
                rows.append((station, month, subset, variant, len(group), misses.sum(), misses.mean(), err.mean()))
    out = Path("artifacts/fmi-interval-replay")
    out.mkdir(parents=True, exist_ok=True)
    forecasts.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c", "mae_c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
