"""Issue a Jiangsu T+30 pavement forecast using only records through the requested time."""

import argparse
import json
from pathlib import Path

import pandas as pd
from threadpoolctl import threadpool_limits

from jiangsu_road_temperature_benchmark import refit_batch
from jiangsu_thermal_baseline import WARMUP, load_archive
from jiangsu_thermal_refinement import fixed_blocks
from jiangsu_weather_refit import ARCHIVE, CANDIDATES, load_weather, prepare_windows


def forecast_at(observations, weather, station, issue, fit_at):
    past = []
    for key, trace in observations.items():
        if key[0] != station:
            continue
        observed = trace.loc[:issue]
        if fixed_blocks(observed, min_rows=WARMUP + 1):
            _, inputs = prepare_windows(observed, weather[key].loc[:issue], include_unverified=True)
            past.append(inputs)
    if not past:
        raise ValueError(f"No usable station history through {issue} for {station}")
    history = pd.concat(past, ignore_index=True)
    batch = history.loc[history.issued_at.eq(issue)]
    if len(batch) != 1 or batch.observed.notna().any():
        raise ValueError("The issue requires one complete history window and no observations after issue")
    training = history.loc[history.verified_at.lt(fit_at) & history.observed.notna()]
    if training.empty:
        raise ValueError(f"No verified training windows strictly before {issue} for {station}")
    with threadpool_limits(limits=3):
        forecast = refit_batch(training, batch, fit_at=fit_at).item()
    return batch.current.item(), forecast, training


def archive_time(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("Forecast times must be valid timestamps")
    return stamp.tz_localize("Asia/Shanghai") if stamp.tzinfo is None else stamp.tz_convert("Asia/Shanghai")


def build_request(archive, station, road_id, issue, wetness=None, *, fit_at=None):
    local = archive_time(issue)
    fitted = local if fit_at is None else archive_time(fit_at)
    if fitted > local:
        raise ValueError("Fit time cannot be after issue")
    observations, _ = load_archive(archive)
    weather = load_weather(archive)
    current, forecast, training = forecast_at(
        observations, weather, station, local.tz_localize(None), fitted.tz_localize(None),
    )
    source = f"江苏历史路温回放 {station}"
    return {
        "evaluate_request": {
            "as_of": local.isoformat(),
            "observations": [{
                "road_id": road_id, "observed_at": local.isoformat(), "surface_temperature_c": current,
                "surface_wet": wetness, "source_kind": "fixed", "source_label": source, "simulated": True,
            }],
            "surface_forecasts": [{
                "road_id": road_id, "issued_at": local.isoformat(),
                "target_at": (local + pd.Timedelta(minutes=30)).isoformat(),
                "surface_temperature_c": forecast, "model_id": f"{CANDIDATES[-1]}:{station}", "simulated": True,
            }],
        },
        "audit": {
            "station": station,
            "fit_at": fitted.isoformat(),
            "training_windows": len(training),
            "last_training_verification": training.verified_at.max().tz_localize("Asia/Shanghai").isoformat(),
            "latest_observation_used": local.isoformat(),
            "wetness": "Scenario input" if wetness is not None else "Unspecified by the temperature archive",
            "schedule": "Use only outcomes verified before fit_at.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--station", required=True)
    parser.add_argument("--road-id", required=True, help="Road identifier to use in the replay")
    parser.add_argument("--as-of", required=True, help="Archive local time or an offset-aware timestamp")
    parser.add_argument("--fit-at", help="Training cutoff, defaults to the issue time")
    parser.add_argument("--simulated-wetness", choices=["wet", "dry"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    wetness = {"wet": True, "dry": False}.get(args.simulated_wetness)
    report = build_request(args.archive, args.station, args.road_id, args.as_of, wetness, fit_at=args.fit_at)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output, flush=True)


if __name__ == "__main__":
    main()
