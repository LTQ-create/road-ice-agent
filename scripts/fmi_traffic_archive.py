"""Read the public Digitraffic counts nearest the Myllylampi validation site."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd


STATIONS = (105, 193)  # same road at 8.6 km; nearby motorway at 1.43 km
TIMEZONE = "Europe/Helsinki"
FIELDS = {0: "site", 1: "year", 2: "day", 3: "hour", 4: "minute", 5: "second",
          10: "vehicle_class", 11: "speed", 12: "faulty"}


def aggregate(path, station, day):
    raw = pd.read_csv(path, sep=";", header=None, usecols=list(FIELDS)).rename(columns=FIELDS)
    valid = raw.faulty.eq(0) & raw.site.eq(station) & raw.year.eq(day.year % 100) & raw.day.eq(day.dayofyear)
    raw = raw.loc[valid].copy()
    if len(raw) < 50:
        raise ValueError(f"Too few valid traffic records in {path}")
    local_time = day + pd.to_timedelta(raw.hour * 3600 + raw.minute * 60 + raw.second, unit="s")
    utc = local_time.dt.tz_localize(TIMEZONE, nonexistent="NaT").dt.tz_convert("UTC").dt.tz_localize(None)
    raw["time"] = utc.dt.floor("min")
    raw["heavy"] = raw.vehicle_class.isin([2, 3, 4, 5, 9]).astype(int)
    activity = raw.groupby("time").agg(count=("vehicle_class", "size"), heavy=("heavy", "sum"), speed_sum=("speed", "sum"))
    clock = pd.date_range(day.tz_localize(TIMEZONE), (day + pd.Timedelta(days=1)).tz_localize(TIMEZONE),
                          freq="min", inclusive="left").tz_convert("UTC").tz_localize(None)
    return activity.reindex(clock, fill_value=0).rename_axis("minute").assign(station=station)


def load_day(cache, station, day):
    csv = cache / f"{station}-{day:%Y-%j}.csv"
    sample = cache.parent / f"tms-{station}-{day:%Y-%j}.csv"
    if sample.exists():
        return aggregate(sample, station, day)
    if not csv.exists():
        url = (f"https://tie.digitraffic.fi/api/tms/v1/history/raw/"
               f"lamraw_{station}_{day.year % 100}_{day.dayofyear}.csv")
        partial = csv.with_suffix(".part")
        subprocess.run([
            "curl.exe", "-fsSL", "--compressed", "-H", "Digitraffic-User: LuguanBingshao/research",
            "--retry", "1", "--connect-timeout", "12", "--max-time", "45", "--output", str(partial), url,
        ], check=True)
        parsed = aggregate(partial, station, day)
        partial.replace(csv)
        return parsed
    return aggregate(csv, station, day)


def main():
    folder = Path(".cache/finland-reference/traffic-days")
    folder.mkdir(parents=True, exist_ok=True)
    items = [(site, day) for day in pd.date_range("2023-02-01", "2023-04-02", inclusive="left")
             for site in STATIONS]
    parts = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i, part in enumerate(pool.map(lambda item: load_day(folder, *item), items), start=1):
            parts.append(part)
            if i % 10 == 0:
                print(f"{i}/{len(items)} traffic files parsed", flush=True)
    archive = pd.concat(parts).reset_index()
    if archive.duplicated(["station", "minute"]).any() or not np.isfinite(archive.speed_sum).all():
        raise ValueError("Invalid traffic minute archive")
    archive.to_csv(folder.parent / "traffic-minute-2023-feb-march.csv", index=False)


if __name__ == "__main__":
    main()
