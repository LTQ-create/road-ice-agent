"""Fit a causal correction using disagreements between the T+30 forecasts."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_portfolio_replay import BASE, MODELS_COLUMNS, load_candidates
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    portfolio = load_candidates()
    candidate_deviation = portfolio[list(MODELS_COLUMNS)].sub(portfolio[BASE], axis=0).drop(columns=BASE)
    candidate_deviation = candidate_deviation.rename(columns=lambda name: "difference_" + name.replace("/", "_"))
    candidate_deviation["forecast_spread"] = candidate_deviation.std(axis=1)
    candidate_deviation["forecast_median_deviation"] = candidate_deviation.median(axis=1)
    history = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    baseline = history.merge(portfolio[keys + [BASE]], on=keys, validate="one_to_one").sort_values("issued_at")
    if len(baseline) != len(portfolio):
        raise ValueError("Different windows in portfolio stacking")
    augmented = baseline.merge(portfolio[keys].join(candidate_deviation), on=keys, validate="one_to_one")
    point = baseline[keys + ["month", BASE]].copy()
    for name, inputs in (("control", baseline), ("stacked", augmented.sort_values("issued_at"))):
        output = replay(inputs, xgb, diagnostic_leads=(), baseline=BASE)
        point = point.merge(output[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
                            on=keys, validate="one_to_one")
    point["half_stacked"] = (point[BASE] + point.stacked) / 2
    scores = []
    for (site, month), group in point.groupby(["station", "month"]):
        change = group.observed - group.current
        for subset, view in [
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("rapid_cooling", group[change.le(-1)]), ("rapid_warming", group[change.ge(1)]),
        ]:
            for model in (BASE, "control", "stacked", "half_stacked"):
                misses = view[model].sub(view.observed).abs().gt(1 + 1e-10)
                scores.append((site, month, subset, model, len(view), misses.sum(), misses.mean()))
    destination = Path("artifacts/fmi-portfolio-stacking")
    destination.mkdir(parents=True, exist_ok=True)
    point.to_csv(destination / "predictions.csv", index=False)
    report = pd.DataFrame(scores, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    report.to_csv(destination / "metrics.csv", index=False)
    print(report[report.month.eq("2023-03") & report.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
