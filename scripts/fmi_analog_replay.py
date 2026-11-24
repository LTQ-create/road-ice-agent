"""Use verified historical analogs to correct the fixed T+30 blend."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BASE = "multilead_blend"
SCALES = {
    "road_change_5": 0.45, "road_change_15": 0.85, "road_change_30": 1.4,
    "current": 9.0, "air_gap": 3.0, "elevation": 8.0, "sun_east": 0.45,
    "mean_shortwave": 100.0, "shortwave_change": 45.0,
    "site_shortwave": 95.0, "beam_visibility_change": 0.7, "base_change": 0.9,
}


def prepared_inputs():
    raw = prepare()
    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASE],
    )
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    combined = raw.merge(baseline, on=keys, validate="one_to_one")
    if len(combined) != len(baseline):
        raise ValueError("Analog replay differs from original verification windows")
    combined["base_change"] = combined[BASE] - combined.current
    for site, group in combined.groupby("station"):
        time = pd.DatetimeIndex(group.issued_at)
        elevation, east, _ = solar_position(time, *FMI_LOCATIONS[site])
        combined.loc[group.index, "elevation"] = elevation
        combined.loc[group.index, "sun_east"] = east
    return combined.sort_values("issued_at").reset_index(drop=True)


def corrections(residual, weights):
    order = np.argsort(residual)
    values = residual[order]
    mass = weights[order]
    cdf = np.cumsum(mass)
    median = values[np.searchsorted(cdf, 0.5 * cdf[-1])]
    # The optimum of empirical P(|error| <= 1) is at an interval endpoint.
    candidates = np.r_[values - 1, values + 1, 0.0, median]
    left = np.searchsorted(values, candidates - 1 - 1e-10, side="left")
    right = np.searchsorted(values, candidates + 1 + 1e-10, side="right")
    step = np.r_[0.0, cdf]
    efficiency = (step[right] - step[left]) / step[-1]
    # Mild stabilization against corrections unsupported by the analogs.
    objective = efficiency - 0.025 * np.minimum(np.abs(candidates), 4)
    return median, candidates[np.argmax(objective)]


def replay(data, refresh="W"):
    output = data[["station", "month", "issued_at", "verified_at", "current", "observed", BASE]].copy()
    output["analog_median"] = data[BASE]
    output["analog_interval"] = data[BASE]
    output["analog_count"] = 0
    predictors = data[list(SCALES)].div(pd.Series(SCALES)).to_numpy()
    present = np.isfinite(predictors).all(axis=1)
    residual = data.observed - data[BASE]
    # Keep only one independent-ish analog per station and half-hour.
    block_ids = pd.factorize(pd.MultiIndex.from_arrays([data.station, data.issued_at.dt.floor("30min")]))[0]
    for (station, _), batch in data.groupby(["station", data.issued_at.dt.to_period(refresh)]):
        first = batch.issued_at.min()
        known = data.index[data.verified_at.lt(first) & present]
        test = batch.index[present[batch.index]]
        if len(known) < 500 or not len(test):
            continue
        # A site mismatch is a fixed distance in addition to feature distance.
        geography = (~data.loc[known, "station"].eq(station)).to_numpy(dtype=float) * 0.85
        tree = cKDTree(np.column_stack([predictors[known], geography]))
        distances, positions = tree.query(
            np.column_stack([predictors[test], np.zeros(len(test))]), k=96, workers=2,
        )
        for window, distance, indices in zip(test, distances, positions, strict=True):
            matches = known[indices]
            _, unique = np.unique(block_ids[matches], return_index=True)
            keep = np.sort(unique)[:24]
            good = distance[keep] <= 3.0
            if good.sum() < 8:
                continue
            matches = matches[keep[good]]
            age = (first - data.loc[matches, "verified_at"]).dt.total_seconds().to_numpy() / 86400
            weights = np.exp(-np.square(distance[keep[good]]) / 5 - age / 40)
            median, center = corrections(residual.loc[matches].to_numpy(), weights)
            output.loc[window, ["analog_median", "analog_interval"]] = data.at[window, BASE] + np.clip(
                [median, center], -1.5, 1.5,
            ) * 0.7
            output.at[window, "analog_count"] = len(matches)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily", action="store_true", help="Refresh the analog library each day")
    args = parser.parse_args()
    output = replay(prepared_inputs(), "D" if args.daily else "W")
    rows = []
    for (station, month), frame in output.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
            ("nonrapid", frame[change.abs().lt(1)]),
        ]:
            for model in (BASE, "analog_median", "analog_interval"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((station, month, subset, model, len(group), misses.sum(), misses.mean()))
    destination = Path("artifacts/fmi-analog-daily" if args.daily else "artifacts/fmi-analog-replay")
    destination.mkdir(parents=True, exist_ok=True)
    output.to_csv(destination / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(destination / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
