"""Replay pooled weather corrections on the matched FMI RoadSurf windows."""

from pathlib import Path

import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from fmi_radiation_benchmark import FEATURES, join_forecasts
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, solar_height


def prepare():
    benchmarks = Path("artifacts/jiangsu-road-temperature-benchmark")
    weather = Path(".cache/finland-reference")
    observed = {}
    for station in FMI_LOCATIONS:
        folder = benchmarks if station == "100002" else benchmarks / station
        data = pd.read_csv(folder / "fmi-predictions.csv", parse_dates=["issued_at", "verified_at"])
        observed[station] = data.set_index("issued_at", drop=False).sort_index()

    paths = [weather / f"atm_forecast_{month}_2023.txt" for month in ("February", "March")]
    reference = pd.read_csv(
        "artifacts/fmi-radiation-benchmark/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"],
    )
    stations = join_forecasts(paths, observed)
    frames = []
    for station, frame in stations.items():
        times = pd.DatetimeIndex(frame.issued_at)
        location = FMI_LOCATIONS[station]
        sun = solar_height(times, *location)
        frames.append(frame.assign(
            station=station,
            site=int(station) - 100002,
            local_correction=frame.weekly_weather - frame.weekly_refit,
            solar=sun,
            solar_delta=solar_height(times + pd.Timedelta(minutes=30), *location) - sun,
        ))
    data = pd.concat(frames, ignore_index=True).merge(
        reference[["station", "issued_at", "radiation_linear"]],
        on=["station", "issued_at"], how="left", validate="one_to_one",
    )
    if data.radiation_linear.notna().sum() != len(reference):
        raise ValueError("Pooled experiment is missing reference windows")
    return data


def replay(data):
    features = FEATURES + ["site", "local_correction", "solar", "solar_delta"]
    focus = data.loc[data.radiation_linear.notna()]
    predictions = []
    for _, batch in focus.groupby(focus.issued_at.dt.to_period("W")):
        train = data.loc[data.verified_at.lt(batch.issued_at.min())]
        change = train.observed - train.current
        target = train.observed - train.weekly_refit
        batch = batch.copy()
        for name, extra_weight in [("pooled", 0), ("pooled_rapid_weight", 2)]:
            estimator = HistGradientBoostingRegressor(
                loss="absolute_error", max_iter=100, max_leaf_nodes=10,
                min_samples_leaf=80, l2_regularization=3, learning_rate=0.06,
                early_stopping=False,
            )
            estimator.fit(train[features], target, sample_weight=1 + extra_weight * change.abs().ge(1))
            batch[name] = batch.weekly_refit + estimator.predict(batch[features])
        predictions.append(batch)
    return pd.concat(predictions, ignore_index=True)


def main():
    with threadpool_limits(limits=3):
        predictions = replay(prepare())
    rows = []
    models = ["weekly_refit", "radiation_linear", "pooled", "pooled_rapid_weight"]
    for station, frame in predictions.groupby("station"):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
            ("rapid", frame[change.abs().ge(1)]),
        ]:
            for model in models:
                error = (group[model] - group.observed).abs()
                rows.append((station, subset, model, len(group), error.mean(), error.gt(1 + 1e-10).mean()))
    results = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "mae_c", "outside_1c"])
    output = Path("artifacts/fmi-pooled-weather")
    output.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(output / "predictions.csv", index=False)
    results.to_csv(output / "metrics.csv", index=False)
    print(results.pivot(index=["station", "subset", "windows"], columns="model", values="outside_1c")
          .mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
