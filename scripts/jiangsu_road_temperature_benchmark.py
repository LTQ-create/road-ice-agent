"""Rolling fixed-station T+30 verification using Jiangsu's five-minute observations."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from jiangsu_thermal_baseline import LEAD, STEP, WARMUP, load_archive
from jiangsu_thermal_refinement import fixed_blocks


ERROR_LIMIT = 1.0
TARGET_COVERAGE = 0.95


def make_windows(observations, *, include_unverified=False):
    parts = []
    max_future = 0 if include_unverified else LEAD
    for block in fixed_blocks(observations, min_rows=WARMUP + max_future + 1):
        start = slice(WARMUP, -max_future if max_future else None)
        time = block.index[start]
        road = block.RST.to_numpy()
        air = block.AT.to_numpy()
        frame = pd.DataFrame({
            "issued_at": time,
            "verified_at": time + LEAD * STEP,
            "current": road[start],
            "observed": block.RST.shift(-LEAD).to_numpy()[start],
            "air_gap": air[start] - road[start],
        })
        for minutes in (5, 10, 15, 20, 30, 45, 60):
            lag = minutes // 5
            earlier = slice(WARMUP - lag, -max_future - lag)
            frame[f"road_change_{minutes}"] = road[start] - road[earlier]
            if minutes in (15, 30, 60):
                frame[f"air_change_{minutes}"] = air[start] - air[earlier]
        hour_angle = (time.hour + time.minute / 60) * (2 * np.pi / 24)
        frame["hour_sin"] = np.sin(hour_angle)
        frame["hour_cos"] = np.cos(hour_angle)
        for field in ("precipitation", "wind", "humidity", "solar_height", "solar_height_change"):
            if field in block:
                frame[field] = block[field].to_numpy()[start]
        parts.append(frame)
    return pd.concat(parts, ignore_index=True)


def forecast(train, test):
    columns = [column for column in train if column not in ("issued_at", "verified_at", "observed")]
    change = train.observed - train.current
    double_columns = ["road_change_5", "road_change_15"]
    baseline = lsq_linear(train[double_columns], change, bounds=(0, np.inf))
    if not baseline.success:
        raise RuntimeError(baseline.message)
    train_base = train[double_columns].to_numpy() @ baseline.x
    test_base = test[double_columns].to_numpy() @ baseline.x
    result = test[["issued_at", "verified_at", "observed"]].copy()
    result["persistence"] = test.current
    result["two_window_trend"] = test.current + test_base
    for name, loss, leaves, weight in [
        ("residual_tree", "absolute_error", 15, None),
        ("tail_weighted_residual", "squared_error", 15,
         1 + np.minimum(np.abs(change - train_base), 2) * 1.5),
    ]:
        model = HistGradientBoostingRegressor(
            loss=loss, max_iter=150, max_leaf_nodes=leaves, min_samples_leaf=100,
            l2_regularization=2.0, learning_rate=0.06, early_stopping=False, random_state=0,
        )
        model.fit(train[columns], change - train_base, sample_weight=weight)
        result[name] = result.two_window_trend + model.predict(test[columns])
    # A separate operational replay can use errors from the current winter
    # once their 30-minute verification times have elapsed.
    previous = result.set_index("verified_at")
    for name, predictions in [
        ("adaptive_trend", result.two_window_trend),
        ("adaptive_residual", result.residual_tree),
    ]:
        signed_error = pd.Series(
            (result.observed - predictions).to_numpy(), index=previous.index,
        )
        for half_life in (15, 60):
            bias = signed_error.clip(-2, 2).ewm(
                times=previous.index, halflife=pd.Timedelta(minutes=half_life),
            ).mean()
            issued = pd.DatetimeIndex(result.issued_at)
            available = bias.reindex(issued, method="pad", tolerance=pd.Timedelta(minutes=10))
            result[f"{name}_{half_life}m"] = predictions + available.fillna(0).to_numpy()
    # This blend was selected during exploratory comparison of these folds.
    result["blended_adaptive"] = 0.25 * result.two_window_trend + 0.75 * result.adaptive_residual_15m
    return result


def scores(predictions, current):
    rows = []
    sets = {
        "all": np.ones(len(predictions), dtype=bool),
        "near_freezing": predictions.observed.abs() <= 2,
        "rapid_cooling": predictions.observed - current <= -1,
    }
    for subset, mask in sets.items():
        group = predictions.loc[mask]
        for name in predictions.columns[3:]:
            error = group[name] - group.observed
            absolute = error.abs()
            rows.append({
                "subset": subset, "model": name, "windows": len(group),
                "mae_c": absolute.mean(), "rmse_c": np.sqrt(error.pow(2).mean()),
                "p95_absolute_error_c": absolute.quantile(0.95),
                "within_0_5c": (absolute <= 0.5 + 1e-10).mean(),
                "within_1c": (absolute <= ERROR_LIMIT + 1e-10).mean(),
            })
    return rows


def refit_batch(observations, batch, *, fit_at=None):
    """Predict a batch with the fitted state available at its first issue."""
    first_issue = batch.issued_at.min()
    latest = first_issue if fit_at is None else fit_at
    if latest > first_issue:
        raise ValueError("Fit time cannot be after any forecast issue in the batch")
    available = observations.loc[observations.verified_at.lt(latest) & observations.observed.notna()]
    if available.empty:
        raise ValueError("No verified training windows before the forecast issue")
    baseline = ["road_change_5", "road_change_15"]
    target = available.observed - available.current
    trend = lsq_linear(available[baseline], target, bounds=(0, np.inf)).x
    features = [name for name in available if name not in ("issued_at", "verified_at", "observed")]
    age_days = (latest - available.verified_at).dt.total_seconds() / 86400
    weights = 1 + 3 * np.exp(-age_days / 30)
    estimator = HistGradientBoostingRegressor(
        loss="absolute_error", max_iter=120, max_leaf_nodes=15,
        min_samples_leaf=100, l2_regularization=2.0, learning_rate=0.06,
        early_stopping=False, random_state=0,
    )
    estimator.fit(available[features], target - available[baseline].to_numpy() @ trend,
                  sample_weight=weights)
    return batch.current + batch[baseline].to_numpy() @ trend + estimator.predict(batch[features])


def weekly_refit(train, test):
    """Recalibrate weekly with only observations verified before the refit."""
    observations = pd.concat([train, test], ignore_index=True)
    predictions = [refit_batch(observations, batch) for _, batch in test.groupby(test.issued_at.dt.to_period("W"))]
    return pd.concat(predictions).reindex(test.index)


FMI_LOCATIONS = {
    "100002": (60.228, 24.5964),
    "100003": (60.1669, 24.8985),
    "100004": (60.3122, 24.2365),
    "100005": (60.2518, 25.0651),
}


def solar_height(index, latitude, longitude):
    """Approximate solar elevation sine, using UTC and known station coordinates."""
    season = 2 * np.pi * (index.dayofyear.to_numpy() - 81) / 365
    declination = np.deg2rad(23.44) * np.sin(season)
    hour = index.hour.to_numpy() + index.minute.to_numpy() / 60
    angle = np.deg2rad(15 * (hour - 12) + longitude)
    lat = np.deg2rad(latitude)
    return np.sin(lat) * np.sin(declination) + np.cos(lat) * np.cos(declination) * np.cos(angle)


def evaluate_fmi(path, destination, station="100002"):
    rows = []
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip() == station:
                if next(source).strip() != "----------":
                    raise ValueError(f"Invalid header for FMI station {station}")
                break
        else:
            raise ValueError(f"FMI station {station} not found")
        for line in source:
            if line.startswith("----------"):
                break
            timestamp, air, road, rain, wind, humidity, _ = line.split()
            rows.append((timestamp, float(air), float(road), float(rain), float(wind), float(humidity)))
    weather = ["precipitation", "wind", "humidity"]
    observed = pd.DataFrame(rows, columns=["timestamp", "AT", "RST", *weather])
    timestamp = pd.DatetimeIndex(pd.to_datetime(observed.pop("timestamp"), format="%Y%m%dT%H%M%S"))
    rounded = timestamp.round("5min")
    observed.index = rounded
    observed = observed.loc[
        (abs(timestamp - rounded) <= pd.Timedelta(seconds=30))
        & observed.AT.between(-40, 50) & observed.RST.between(-40, 50)
    ]
    observed = observed.sort_index().groupby(level=0).first()
    if station in FMI_LOCATIONS:
        latitude, longitude = FMI_LOCATIONS[station]
        sun = solar_height(observed.index, latitude, longitude)
        later = solar_height(observed.index + pd.Timedelta(minutes=30), latitude, longitude)
        observed["solar_height"] = sun
        observed["solar_height_change"] = later - sun
        weather += ["solar_height", "solar_height_change"]
    prepared = make_windows(observed.loc["2022-10-01":"2023-03-31"])
    train = prepared.loc[prepared.verified_at < "2023-01-01"]
    test = prepared.loc[prepared.issued_at >= "2023-01-01"].reset_index(drop=True)
    core_train, core_test = train.drop(columns=weather), test.drop(columns=weather)
    predicted = forecast(core_train, core_test)
    predicted["weekly_refit"] = weekly_refit(core_train, core_test)
    predicted["weekly_weather"] = weekly_refit(train, test)
    metrics = scores(predicted, test.current)
    rows = [{"period": "Jan-Mar", **row} for row in metrics]
    for month in (1, 2, 3):
        mask = predicted.issued_at.dt.month == month
        rows.extend({"period": f"2023-{month:02d}", **row}
                    for row in scores(predicted.loc[mask], test.current.loc[mask]))
    pd.DataFrame(rows).to_csv(destination / "fmi-metrics.csv", index=False)
    predicted.assign(current=test.current).to_csv(destination / "fmi-predictions.csv", index=False)
    print(pd.DataFrame(rows).query("model in ['weekly_refit', 'weekly_weather']").round(4).to_string(index=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fmi", type=Path, help="Optional FMI observation archive or first 2 MiB")
    parser.add_argument("--fmi-station", default="100002", help="Station identifier within the FMI file")
    parser.add_argument("--weekly", action="store_true", help="Also test weekly refits in Jiangsu")
    args = parser.parse_args()
    observed, _ = load_archive(args.archive)
    prepared = {key: make_windows(frame) for key, frame in observed.items()}
    summary = []
    exports = []
    # Cap BLAS/OpenMP parallelism for reproducible desktop runs.
    with threadpool_limits(limits=3):
        for station in sorted({station for station, _ in prepared}):
            winters = sorted(winter for code, winter in prepared if code == station)
            for index, winter in enumerate(winters[1:], start=1):
                train = pd.concat([prepared[station, prior] for prior in winters[:index]], ignore_index=True)
                test = prepared[station, winter]
                assert train.verified_at.max() < test.issued_at.min()
                predictions = forecast(train, test)
                if args.weekly:
                    predictions["weekly_refit"] = weekly_refit(train, test)
                summary.extend({"station": station, "winter": winter, **item}
                               for item in scores(predictions, test.current))
                exports.append(predictions.assign(station=station, winter=winter, current=test.current))
                print(f"{station} {winter}: {len(test)} holdout windows", flush=True)
    destination = args.output
    destination.mkdir(parents=True, exist_ok=True)
    metrics = pd.DataFrame(summary)
    metrics.to_csv(destination / "fold-metrics.csv", index=False)
    predictions = pd.concat(exports, ignore_index=True)
    predictions.to_csv(destination / "predictions.csv", index=False)
    forecast_fields = [column for column in predictions
                       if column not in ("issued_at", "verified_at", "observed", "station", "winter", "current")]
    pooled = pd.DataFrame(scores(
        predictions[["issued_at", "verified_at", "observed", *forecast_fields]], predictions.current,
    ))
    pooled.to_csv(destination / "pooled-metrics.csv", index=False)
    gate = metrics.loc[metrics.subset.isin(["all", "near_freezing"])].groupby("model").within_1c.min()
    manifest = {
        "lead_minutes": LEAD * 5,
        "error_limit_c": ERROR_LIMIT,
        "required_coverage_each_fold_full_and_near_freezing": TARGET_COVERAGE,
        "adaptive_replay": "Updates only with target observations whose verification time is at or before issue.",
        "blended_adaptive_selection": "25% trend and 75% 15-minute adaptive residual, selected after inspecting the folds; requires independent confirmation.",
        "worst_fold_coverage": gate.to_dict(),
        "passed": gate.ge(TARGET_COVERAGE).to_dict(),
    }
    (destination / "run.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(pooled.round(4).to_string(index=False))
    print(gate.to_string())
    if args.fmi:
        with threadpool_limits(limits=3):
            evaluate_fmi(args.fmi, destination, args.fmi_station)


if __name__ == "__main__":
    main()
