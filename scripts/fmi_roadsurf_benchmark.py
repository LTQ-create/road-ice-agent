"""Compare the upstream RoadSurf-Python integration loop on matched FMI windows."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_radiation_benchmark import forecast_sections
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


STEP_SECONDS = 30
INITIALIZATION_HOURS = 24
UPSTREAM = {}


def load_upstream(directory):
    source = directory / "src"
    sys.path.insert(0, str(source))
    filename = source / "main.py"
    main = filename.read_text(encoding="utf-8")
    preamble, remainder = main.split("#Define model settings", 1)
    loop = remainder.split("\ni=0\n", 1)[1].split("#Write output to csv", 1)[0]
    exec(compile(preamble, str(filename), "exec"), UPSTREAM)
    UPSTREAM["loop"] = compile("i = 0\n" + loop, str(filename), "exec")


def read_observations(path):
    data = {}
    station = None
    with path.open(encoding="utf-8") as source:
        for row in source:
            fields = row.split()
            if len(fields) == 1 and fields[0].isdigit():
                station = fields[0]
            if station not in FMI_LOCATIONS or len(fields) != 7:
                continue
            when = datetime.strptime(fields[0], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            value = float(fields[2])
            if -50 <= value <= 50:
                data.setdefault(station, []).append((when.timestamp(), value))
    return {station: np.asarray(rows) for station, rows in data.items()}


def utc_seconds(times):
    return np.asarray([value.replace(tzinfo=timezone.utc).timestamp() for value in times])


def weather_arrays(section):
    air = np.asarray([row[1:] for row in section["air"]])
    rad = np.asarray([row[1:] for row in section["radiation"]])
    air_time = utc_seconds(row[0] for row in section["air"])
    rad_time = utc_seconds(row[0] for row in section["radiation"])
    alpha = np.log(np.clip(air[:, 1], 1, 100) / 100) + 17.625 * air[:, 0] / (243.04 + air[:, 0])
    return air_time, np.column_stack([air[:, 0], 243.04 * alpha / (17.625 - alpha), air[:, 2]]), rad_time, rad


def inputs_at_origin(origin, obs, air_time, air, rad_time, rad):
    end = (origin + timedelta(minutes=30, seconds=STEP_SECONDS)).timestamp()
    start = (origin - timedelta(hours=INITIALIZATION_HOURS)).timestamp()
    issue = origin.timestamp()
    timeline = np.arange(start, end, STEP_SECONDS)
    if timeline[0] < max(air_time[0], rad_time[0]) or timeline[-1] > min(air_time[-1], rad_time[-1]):
        raise ValueError("Weather does not cover the RoadSurf run")
    meteorology = [np.interp(timeline, air_time, column) for column in air.T]
    radiation = [np.interp(timeline, rad_time, column) for column in rad.T]
    past = obs[(obs[:, 0] >= start - 900) & (obs[:, 0] <= issue)]
    if not len(past) or issue - past[-1, 0] > 900:
        raise ValueError("No recent causal road temperature for coupling")
    # Insert observed road temperature only before and at the issue.
    # Interior gaps over 15 minutes stay missing.
    measured = np.full(len(timeline), -9999.0)
    previous = np.searchsorted(past[:, 0], timeline, side="right") - 1
    valid = ((previous >= 0) & (timeline <= issue)
             & (timeline - past[np.maximum(previous, 0), 0] <= 900))
    measured[valid] = np.interp(timeline[valid], past[:, 0], past[:, 1])
    return dict(zip(
        ("timestamp", "air_temperature", "dewpoint", "windSpeed", "SW", "LW", "prec", "troad"),
        (timeline, *meteorology, *radiation, measured),
        strict=True,
    ))


def simulate(inputs, origin, station, coupled):
    latitude, longitude = FMI_LOCATIONS[station]
    start = origin - timedelta(hours=INITIALIZATION_HOURS)
    end = origin + timedelta(minutes=30, seconds=STEP_SECONDS)
    variables = UPSTREAM["Initialization"].initialize_model(
        STEP_SECONDS, coupled, 1, inputs, latitude, longitude,
        origin, start, end, INITIALIZATION_HOURS,
    )
    names = "modelInput modelOutput phy ground surf atm coupling settings condParam localParam".split()
    state = dict(zip(names, variables, strict=True))
    with redirect_stdout(StringIO()):
        exec(UPSTREAM["loop"], UPSTREAM, state)
    model, result = state["modelInput"], state["modelOutput"]
    if state["settings"].simulation_failed or model.time[-1] != origin + timedelta(minutes=30):
        raise RuntimeError("RoadSurf did not reach T+30")
    # SaveOutput runs after advancing one step. Use the state just before the
    # input labeled T+30 is applied.
    issued_index = INITIALIZATION_HOURS * 3600 // STEP_SECONDS
    return (
        float(result.TsurfOut[-2]),
        float(result.TsurfOut[issued_index - 1]),
        bool(state["coupling"].coupling_failed),
    )


def run_cycle(task):
    station, product, section, origins, obs = task
    weather = weather_arrays(section)
    rows = []
    for origin in origins:
        origin = origin.to_pydatetime().replace(tzinfo=timezone.utc)
        inputs = inputs_at_origin(origin, obs, *weather)
        with_coupling, simulated_start, coupling_failed = simulate(inputs, origin, station, True)
        without, _, _ = simulate(inputs, origin, station, False)
        observed_start = inputs["troad"][INITIALIZATION_HOURS * 3600 // STEP_SECONDS]
        anchored = observed_start + (with_coupling - simulated_start)
        rows.append((station, origin, product, with_coupling, without, anchored,
                     observed_start, simulated_start, coupling_failed))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--weather", type=Path, nargs="+", required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--matched", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--sample-per-station", type=int)
    args = parser.parse_args()
    obs = read_observations(args.observations)
    matches = pd.read_csv(args.matched, dtype={"station": str},
                          parse_dates=["weather_issue", "issued_at", "verified_at"])
    if args.sample_per_station:
        matches = pd.concat([
            block.iloc[np.linspace(0, len(block) - 1, args.sample_per_station, dtype=int)]
            for _, block in matches.groupby("station")
        ])
    groups = {(station, product): block.issued_at.tolist()
              for (station, product), block in matches.groupby(["station", "weather_issue"])}
    collected = []
    tasks = []
    for product, station, section in forecast_sections(args.weather):
        key = (station, product)
        if key in groups:
            tasks.append((station, product, section, groups.pop(key), obs[station]))
    if groups:
        raise ValueError(f"Missing {len(groups)} weather archives for matched origins")
    with ProcessPoolExecutor(max_workers=args.workers, initializer=load_upstream,
                             initargs=(args.upstream.resolve(),)) as pool:
        for count, rows in enumerate(pool.map(run_cycle, tasks), 1):
            collected.extend(rows)
            if count % 20 == 0 or count == len(tasks):
                print(f"{count}/{len(tasks)} station/forecast cycles, {len(collected)} windows", flush=True)
    result = pd.DataFrame(collected, columns=[
        "station", "issued_at", "weather_issue", "roadsurf_coupled", "roadsurf_uncoupled",
        "roadsurf_anchored", "causal_initial_observation", "roadsurf_initial", "coupling_failed",
    ])
    result["issued_at"] = result.issued_at.dt.tz_localize(None)
    result = matches[[
        "station", "issued_at", "weather_issue", "verified_at", "observed", "current",
        "weekly_refit", "radiation_linear",
    ]].merge(
        result, on=["station", "issued_at", "weather_issue"], validate="one_to_one",
    )
    models = ("weekly_refit", "radiation_linear", "roadsurf_coupled", "roadsurf_uncoupled", "roadsurf_anchored")
    if len(result) != len(matches) or not np.isfinite(result[list(models)]).all().all():
        raise ValueError("Incomplete RoadSurf results")
    rows = []
    for station, frame in result.groupby("station"):
        change = frame.observed - frame.current
        for subset, selected in [
            ("all", frame), ("near_freezing", frame.loc[frame.observed.abs() <= 2]),
            ("rapid_cooling", frame.loc[change <= -1]), ("rapid_warming", frame.loc[change >= 1]),
        ]:
            for model in models:
                error = (selected[model] - selected.observed).abs()
                rows.append({
                    "station": station, "subset": subset, "model": model, "windows": len(error),
                    "mae_c": error.mean(), "outside_1c": (error > 1 + 1e-10).mean() if len(error) else np.nan,
                })
    args.output.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.output / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows)
    metrics.to_csv(args.output / "metrics.csv", index=False)
    print(metrics.loc[metrics.subset.eq("all")].round(4).to_string(index=False))


if __name__ == "__main__":
    main()
