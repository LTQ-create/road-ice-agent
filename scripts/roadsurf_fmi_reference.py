"""Replay FMI's first October 2022 forecast at Espoo Nupuri with RoadSurf-Python.

Inputs may be the full archive text files or their first 2 MiB.
"""

import argparse
import csv
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd


ISSUE = pd.Timestamp("2022-10-01 00:00")
STATION = "100002"
COORDINATES = "60.228 24.5964"


def forcing(path):
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip() == COORDINATES:
                break
        else:
            raise ValueError("Missing first forecast point")
        sections = {"air": [], "radiation": []}
        for line in source:
            cells = line.split()
            if cells[:2] == ["date", "air_temperature"]:
                current = "air"
                continue
            if cells[:2] == ["date", "SW"]:
                current = "radiation"
                continue
            if len(cells) < 9:
                break
            timestamp = datetime(*(int(value) for value in cells[:6]))
            sections[current].append([timestamp, *(float(value) for value in cells[6:9])])
    air = pd.DataFrame(sections["air"], columns=["time", "air", "rh", "wind"]).set_index("time")
    rad = pd.DataFrame(sections["radiation"], columns=["time", "SW", "LW", "prec"]).set_index("time")
    return air.join(rad.reindex(rad.index.union(air.index)).interpolate(method="time", limit_area="inside"))


def observations(path):
    rows = []
    with path.open(encoding="utf-8") as source:
        if [next(source).strip() for _ in range(3)] != ["----------", STATION, "----------"]:
            raise ValueError("Expected first station in the FMI observation archive")
        for line in source:
            cells = line.split()
            if len(cells) != 7:
                break
            timestamp = datetime.strptime(cells[0], "%Y%m%dT%H%M%S")
            if timestamp > ISSUE + pd.Timedelta(hours=2):
                break
            value = float(cells[2])
            if -50 <= value <= 50:
                rows.append((timestamp, value))
    return pd.DataFrame(rows, columns=["time", "observed"]).set_index("time").observed.sort_index()


def run(upstream, csv_path, work, coupling):
    source = work / "src"
    if not source.exists():
        shutil.copytree(upstream / "src", source)
        (work / "output").mkdir()
    main = (upstream / "src/main.py").read_text(encoding="utf-8")
    settings = {
        "init_length=48": "init_length=24",
        "forecast_length=60": "forecast_length=2",
        "forecast_start=datetime(2021,3,4,3,0,0)": "forecast_start=datetime(2022,10,1,0,0,0)",
        "lat=62.246": "lat=60.228",
        "lon=25.769": "lon=24.5964",
        "file_path = '../example_data/test_input.csv'": f"file_path = {str(csv_path.resolve())!r}",
        "plot.show()": "plot.close(fig)",
    }
    if not coupling:
        settings["use_coupling=True"] = "use_coupling=False"
    for original, replacement in settings.items():
        if main.count(original) != 1:
            raise ValueError(f"Unexpected upstream runner configuration: {original}")
        main = main.replace(original, replacement)
    runner = source / "fmi_replay.py"
    runner.write_text(main, encoding="utf-8")
    subprocess.run([sys.executable, str(runner)], cwd=source, check=True,
                   env={**os.environ, "MPLBACKEND": "Agg"})
    result = pd.read_csv(work / "output/testi_output.csv", dtype={"Timestamp": str})
    result["time"] = pd.to_datetime(result.Timestamp, format="%Y%m%d%H%M")
    return result.set_index("time").loc[ISSUE:, "TsurfOut"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("upstream", "atmosphere", "observations", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    weather = forcing(args.atmosphere).loc[ISSUE - pd.Timedelta(hours=24):ISSUE + pd.Timedelta(hours=2)]
    if len(weather) != 27 or weather.isna().any().any():
        raise ValueError("Incomplete 24-hour initialization or 2-hour forecast forcing")
    observed = observations(args.observations)
    past = observed.loc[:ISSUE]
    observed_hourly = past.reindex(weather.index, method="pad", tolerance=pd.Timedelta(minutes=15))
    observed_hourly.loc[observed_hourly.index > ISSUE] = np.nan
    alpha = np.log(weather.rh / 100) + 17.625 * weather.air / (243.04 + weather.air)
    dew = 243.04 * alpha / (17.625 - alpha)
    args.output.mkdir(parents=True, exist_ok=True)
    csv_path = args.output / "model-input.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["time", "air_temperature", "dewpoint", "windSpeed", "prec", "LW", "SW", "troad"])
        for timestamp, row in weather.iterrows():
            writer.writerow([timestamp.strftime("%Y%m%d%H"), row.air, dew.loc[timestamp], row.wind,
                             row.prec, row.LW, row.SW, observed_hourly.fillna(-9999).loc[timestamp]])
    with tempfile.TemporaryDirectory(prefix="fmi-roadsurf-", dir=args.output.resolve()) as folder:
        work = Path(folder)
        coupled = run(args.upstream.resolve(), csv_path, work, True)
        uncoupled = run(args.upstream.resolve(), csv_path, work, False)
    comparison = pd.DataFrame({"roadsurf": coupled, "without_coupling": uncoupled})
    comparison["observed"] = observed.reindex(
        comparison.index, method="nearest", tolerance=pd.Timedelta(minutes=5),
    )
    initial = past.reindex([ISSUE], method="pad", tolerance=pd.Timedelta(minutes=10)).iloc[0]
    earlier = past.reindex(
        [ISSUE - pd.Timedelta(minutes=15)], method="pad", tolerance=pd.Timedelta(minutes=10),
    ).iloc[0]
    if not np.isfinite([initial, earlier]).all():
        raise ValueError("Incomplete observation history for the forecast comparators")
    comparison["persistence"] = initial
    comparison["recent_trend"] = initial + (initial - earlier) * (comparison.index - ISSUE) / pd.Timedelta(minutes=15)
    comparison.to_csv(args.output / "reference.csv")
    print(comparison.head(5).round(3).to_string())


if __name__ == "__main__":
    main()
