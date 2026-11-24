"""Compare causal weather-aware forecasts with the archived Jiangsu weekly refit."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from jiangsu_road_temperature_benchmark import make_windows, scores, weekly_refit
from jiangsu_thermal_baseline import LEAD, RAW_FILE, WARMUP, load_archive
from jiangsu_thermal_refinement import fixed_blocks


KEYS = ["station", "winter", "issued_at", "verified_at"]
BASELINE = "weekly_refit"
CANDIDATES = ("weather_refit", "weather_history_refit")
SWAPPED_WEATHER = ("M9393", "2112-2202")
ARCHIVE = Path(".cache/road-ice-jiangsu-20794320.zip")
BASELINE_PREDICTIONS = Path("artifacts/jiangsu-road-temperature-benchmark/predictions.csv")


def weather_inputs(raw, swapped=False):
    """Normalize the two raw schemas without filling from later measurements."""
    aliases = {"Visibility": "V", "Humidity": "RH", "Rainfall": "P"}
    if swapped:
        aliases["Humidity"], aliases["Rainfall"] = "P", "RH"
    weather = raw.rename(columns=aliases)[["V", "RH", "P"]].apply(pd.to_numeric, errors="coerce")
    weather.index = pd.DatetimeIndex(pd.to_datetime(raw["Date_Time"], format="mixed"))

    # Visibility above the common archived cap carries little common information.
    visibility = weather.V.where(weather.V.between(1, 30_000)).clip(upper=10_000)
    humidity = weather.RH.where(weather.RH.between(0, 100))
    # Use the recorded presence of precipitation, without assuming an accumulation period.
    valid_rain = weather.P.between(0, 20)
    rain_seen = weather.P.gt(0).where(valid_rain).astype(float)
    return pd.DataFrame({
        "visibility_log": np.log1p(visibility),
        "humidity": humidity,
        "precipitation_seen": rain_seen,
    })


def load_weather(archive):
    weather = {}
    with ZipFile(archive) as bundle:
        for filename in sorted(bundle.namelist()):
            match = RAW_FILE.fullmatch(Path(filename).name)
            if match:
                key = match.groups()
                with bundle.open(filename) as source:
                    weather[key] = weather_inputs(pd.read_csv(source), key == SWAPPED_WEATHER)
    return weather


def prepare_windows(observations, weather, *, include_unverified=False):
    base = make_windows(observations, include_unverified=include_unverified)
    now = weather.reindex(base.issued_at).reset_index(drop=True)
    extended = []
    min_rows = WARMUP + 1 if include_unverified else WARMUP + LEAD + 1
    for block in fixed_blocks(observations, min_rows=min_rows):
        weather_block = weather.reindex(block.index)
        road = block.RST
        air = block.AT
        recent_road = road.diff().rolling(6, min_periods=6)
        features = pd.DataFrame({
            "road_acceleration15": road.diff(3) - road.diff(3).shift(3),
            "air_change5": air.diff(),
            "air_acceleration15": air.diff(3) - air.diff(3).shift(3),
            "road_step_min30": recent_road.min(),
            "road_step_max30": recent_road.max(),
            "air_road_gap_mean60": (air - road).rolling(13, min_periods=13).mean(),
            "humidity_change30": weather_block.humidity.diff(6),
            "visibility_change30": weather_block.visibility_log.diff(6),
            "recent_precipitation": weather_block.precipitation_seen.rolling(7, min_periods=1).max(),
        })
        extended.append(features)
    history = pd.concat(extended).reindex(base.issued_at).reset_index(drop=True)
    with_weather = base.join(now)
    return with_weather, with_weather.join(history)


def prediction_rows(prepared, baseline, folds, candidates):
    merged = []
    for station, winter in folds:
        verification_cutoff = baseline.loc[
            baseline.station.eq(station) & baseline.winter.eq(winter), "issued_at",
        ].min()
        reference = baseline.loc[baseline.station.eq(station) & baseline.winter.eq(winter)].copy()
        for name in candidates:
            index = CANDIDATES.index(name)
            test = prepared[station, winter][index]
            train = pd.concat([
                dataset[index] for (site, period), dataset in prepared.items()
                if site == station and period < winter
            ], ignore_index=True)
            if train.verified_at.max() >= verification_cutoff:
                raise ValueError(f"Training labels overlap evaluation for {station} {winter}")
            result = test[["issued_at", "verified_at", "current", "observed"]].assign(
                **{name: weekly_refit(train, test)},
            )
            match = reference.merge(result, on=["issued_at", "verified_at"], how="outer",
                                    suffixes=("", "_replayed"), validate="one_to_one", indicator=True)
            if (not match._merge.eq("both").all()
                    or not np.allclose(match.current, match.current_replayed, rtol=0, atol=1e-10)
                    or not np.allclose(match.observed, match.observed_replayed, rtol=0, atol=1e-10)
                    or not np.isfinite(match[name]).all()):
                raise ValueError(f"Reference windows or target values differ for {station} {winter}")
            reference = match.drop(columns=["_merge", "current_replayed", "observed_replayed"])
        merged.append(reference)
        print(f"{station} {winter}: {len(reference):,} matched windows", flush=True)
    return pd.concat(merged, ignore_index=True)


def write_diagnostics(predictions, candidates, destination):
    """Pair residuals by issue time and retain overlap in weekly bootstrap blocks."""
    comparisons, crossings = [], []
    models = (BASELINE, *candidates)
    sections = [
        ("all", predictions),
        ("near_freezing", predictions.loc[predictions.observed.abs().le(2)]),
        ("rapid_cooling", predictions.loc[predictions.observed.sub(predictions.current).le(-1)]),
    ]
    for subset, sample in sections:
        if sample.empty:
            continue
        week = sample.issued_at.dt.to_period("W")
        errors = sample[list(models)].sub(sample.observed, axis=0).abs()
        delta = errors[list(candidates)].sub(errors[BASELINE], axis=0)
        blocks = delta.groupby(week).sum()
        counts = delta.groupby(week).size().to_numpy()
        rng = np.random.default_rng(44)
        resampled = rng.integers(len(blocks), size=(2000, len(blocks)))
        sampled_mean = blocks.to_numpy()[resampled].sum(axis=1) / counts[resampled].sum(axis=1)[:, None]
        lower, upper = np.quantile(sampled_mean, [0.025, 0.975], axis=0)
        for index, model in enumerate(candidates):
            comparisons.append((subset, model, len(sample), len(blocks),
                                delta[model].mean(), lower[index], upper[index]))
    for station, group in [("pooled", predictions), *predictions.groupby("station")]:
        above_zero = group.loc[group.current.gt(0)]
        below_zero = above_zero.observed.le(0)
        for model in models:
            flagged = above_zero[model].le(0)
            crossings.append((station, model, len(above_zero), int(below_zero.sum()),
                              int((flagged & below_zero).sum()), int((flagged & ~below_zero).sum())))
    pd.DataFrame(comparisons, columns=[
        "subset", "model", "windows", "calendar_weeks", "mae_delta_c",
        "bootstrap_2_5_percentile_c", "bootstrap_97_5_percentile_c",
    ]).to_csv(destination / "paired-delta.csv", index=False)
    pd.DataFrame(crossings, columns=[
        "station", "model", "above_zero_at_issue", "at_or_below_zero_at_t30",
        "correctly_flagged_windows", "falsely_flagged_windows",
    ]).to_csv(destination / "zero-crossing.csv", index=False)


def evaluate(input_archive, baseline_file, destination, fold_set, candidates):
    baseline = pd.read_csv(baseline_file, dtype={"winter": str}, parse_dates=KEYS[2:],
                           usecols=[*KEYS, "observed", "current", BASELINE])
    if baseline.duplicated(KEYS).any():
        raise ValueError("Duplicate reference windows")
    horizon = pd.Timedelta(minutes=30)
    if not baseline.verified_at.sub(baseline.issued_at).eq(horizon).all():
        raise ValueError("The reference contains forecasts outside the 30-minute horizon")
    last = baseline.groupby("station").winter.transform("max")
    if fold_set == "development":
        baseline = baseline.loc[baseline.winter.ne(last)]
    elif fold_set == "latest":
        baseline = baseline.loc[baseline.winter.eq(last)]
    folds = list(baseline.groupby(["station", "winter"]).groups)

    observations, _ = load_archive(input_archive)
    weather = load_weather(input_archive)
    prepared = {key: prepare_windows(frame, weather[key]) for key, frame in observations.items()}
    with threadpool_limits(limits=3):
        predictions = prediction_rows(prepared, baseline, folds, candidates)

    columns = ["issued_at", "verified_at", "observed", BASELINE, *candidates]
    pooled = pd.DataFrame(scores(predictions[columns], predictions.current))
    by_fold = pd.DataFrame([
        {"station": station, "winter": winter, **row}
        for (station, winter), group in predictions.groupby(["station", "winter"])
        for row in scores(group[columns], group.current)
    ])
    destination.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(destination / "predictions.csv", index=False)
    by_fold.to_csv(destination / "fold-metrics.csv", index=False)
    pooled.to_csv(destination / "pooled-metrics.csv", index=False)
    write_diagnostics(predictions, candidates, destination)
    (destination / "run.json").write_text(json.dumps({
        "source": "https://doi.org/10.5281/zenodo.20794320",
        "source_sha256": hashlib.sha256(input_archive.read_bytes()).hexdigest(),
        "baseline_sha256": hashlib.sha256(baseline_file.read_bytes()).hexdigest(),
        "fold_set": fold_set,
        "scored_windows": len(predictions),
        "folds": folds,
        "candidates": candidates,
        "weather_field_repair": {
            "file": "_".join(SWAPPED_WEATHER) + ".csv",
            "reason": "Raw Rainfall values 12–100 and raw Humidity values 0–0.2 are transposed.",
        },
        "weather_features": "At-issue and past humidity, visibility, precipitation presence. Wind omitted.",
        "training": "Same-station weekly refit with labels verified strictly before the week's first issue.",
    }, indent=2) + "\n", encoding="utf-8")
    print(pooled.round(5).to_string(index=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--baseline", type=Path, default=BASELINE_PREDICTIONS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fold-set", choices=["development", "latest", "all"], required=True)
    parser.add_argument("--candidate", choices=CANDIDATES, nargs="+", default=CANDIDATES)
    args = parser.parse_args()
    evaluate(args.archive, args.baseline, args.output, args.fold_set, tuple(dict.fromkeys(args.candidate)))


if __name__ == "__main__":
    main()
