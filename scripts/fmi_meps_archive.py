"""Acquire and decode small spatial subsets of the public MEPS archive."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

import numpy as np
import pandas as pd


ROOT = "https://thredds.met.no/thredds/dodsC/meps25epsarchive"
# Nearest cell from each station's coordinate in the archive Lambert grid.
CELLS = {"100002": (412, 635), "100003": (410, 643), "100004": (415, 627), "100005": (415, 646)}
Y_MIN = 410
X_MIN = 627
FIELDS = {
    "dni_accum": "integral_of_surface_direct_normal_irradiance_wrt_time",
    "ghi_accum": "integral_of_surface_downwelling_shortwave_flux_in_air_wrt_time",
    "cloud": "cloud_area_fraction",
    "low_cloud": "low_type_cloud_area_fraction",
}
CELLS_QUERY = "[0:1:10][0][410:1:415][627:1:646]"
QUERY = quote(",".join(["time[0:1:10]"] + [f"{v}.{v}{CELLS_QUERY}" for v in FIELDS.values()]), safe="")


def decode_cycle(path, run):
    body = path.read_text(encoding="utf-8").split("---------------------------------------------", 1)[1]
    raw = re.search(r"\btime\[11\]\s*\n([^\n]+)", body)
    if raw is None:
        raise ValueError(f"Missing hourly coordinates in {path}")
    stamps = pd.to_datetime(np.fromstring(raw.group(1), sep=","), unit="s")
    if not stamps.equals(pd.date_range(run, periods=11, freq="h")):
        raise ValueError(f"Unexpected MEPS time axis in {path}")
    series = {}
    for label, variable in FIELDS.items():
        block = re.search(rf"(?m)^{variable}\[11\]\[1\]\[6\]\[20\]\n((?:\[[^\n]+\n){{66}})", body)
        if block is None:
            raise ValueError(f"Missing grid rows for {variable} in {path}")
        values = np.empty((11, 6, 20))
        for row in block.group(1).splitlines():
            header, csv = row.split(",", 1)
            hour, level, north = (int(value) for value in re.findall(r"\d+", header))
            if level != 0:
                raise ValueError(f"Unexpected height index in {path}")
            values[hour, north] = np.fromstring(csv, sep=",")
        series[label] = np.where(np.abs(values) < 1e20, values, np.nan)
    parts = []
    for station, (north, east) in CELLS.items():
        point = {key: value[:, north - Y_MIN, east - X_MIN] for key, value in series.items()}
        dni = np.diff(point["dni_accum"]) / 3600
        ghi = np.diff(point["ghi_accum"]) / 3600
        parts.append(pd.DataFrame({
            "station": station, "meps_run": run, "valid_hour": stamps[1:],
            "direct_normal": np.maximum(dni, 0), "downwelling_shortwave": np.maximum(ghi, 0),
            "cloud": point["cloud"][1:], "low_cloud": point["low_cloud"][1:],
        }))
    return pd.concat(parts, ignore_index=True)


def download_one(cache, run):
    name = f"meps_det_2_5km_{run:%Y%m%dT%HZ}.nc"
    path = cache / f"{run:%Y%m%dT%HZ}.txt"
    if not path.exists():
        temporary = path.with_suffix(".part")
        url = f"{ROOT}/{run:%Y/%m/%d}/{name}.ascii?{QUERY}"
        subprocess.run(
            ["curl.exe", "-fsSL", "--retry", "1", "--connect-timeout", "10", "--max-time", "55",
             "--output", str(temporary), url],
            check=True,
        )
        decoded = decode_cycle(temporary, run)
        temporary.replace(path)
        return decoded
    return decode_cycle(path, run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=datetime.fromisoformat, required=True)
    parser.add_argument("--end", type=datetime.fromisoformat, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cache = args.output.parent / "meps-cycles"
    cache.mkdir(parents=True, exist_ok=True)
    runs = pd.date_range(args.start, args.end, freq="6h", inclusive="left")
    output = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for number, response in enumerate(pool.map(lambda run: download_one(cache, run), runs), 1):
            output.append(response)
            if number % 10 == 0 or number == len(runs):
                print(f"{number}/{len(runs)} MEPS cycles decoded", flush=True)
    table = pd.concat(output, ignore_index=True)
    table.to_csv(args.output, index=False)


if __name__ == "__main__":
    main()
