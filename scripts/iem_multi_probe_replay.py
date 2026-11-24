"""Validate the added value of a second pavement sensor on independent RWIS records."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_solar_exposure import solar_position
from jiangsu_road_temperature_benchmark import weekly_refit


def matched_windows(rows, location):
    rows = rows.drop_duplicates("obtime").sort_values("obtime").set_index("obtime")
    for field in ("tmpf", "dwpf", "tfs0", "tfs1"):
        converted = (rows[field] - 32) * 5 / 9
        rows[field] = converted.where(converted.between(-50, 60))
    stamps = rows.index
    verifying = stamps + pd.Timedelta(minutes=30)
    future = rows.tfs0.reindex(verifying).to_numpy()
    windows = pd.DataFrame({
        "issued_at": stamps, "verified_at": verifying,
        "current": rows.tfs0, "observed": future,
        "air_gap": rows.tmpf - rows.tfs0, "dewpoint_gap": rows.dwpf - rows.tfs0,
        "wind": rows.sknt * 0.514444, "humidity": rows.relh,
        "secondary_gap": rows.tfs1 - rows.tfs0,
    }, index=stamps)
    for minutes in (5, 10, 15, 20, 30, 45, 60):
        target = stamps - pd.Timedelta(minutes=minutes)
        previous = rows.reindex(target, method="ffill", tolerance=pd.Timedelta(minutes=15))
        primary_delta = (rows.tfs0 - previous.tfs0.to_numpy()).to_numpy()
        if minutes in (5, 15):
            windows[f"road_change_{minutes}"] = np.nan_to_num(primary_delta, nan=0)
            windows[f"primary_lag_{minutes}_available"] = np.isfinite(primary_delta).astype(int)
        else:
            windows[f"road_change_{minutes}"] = primary_delta
        if minutes in (5, 15, 30):
            windows[f"secondary_change_{minutes}"] = rows.tfs1 - previous.tfs1.to_numpy()
    elevation, east, north = solar_position(stamps, *location)
    return windows.assign(solar_elevation=elevation, solar_east=east, solar_north=north
                          ).dropna(subset=["current", "observed"])


def main():
    cache = Path(".cache/finland-reference")
    positions = json.loads((cache / "iem-ia-rwis.geojson").read_text())
    coords = {item["id"]: tuple(item["geometry"]["coordinates"][:2][::-1]) for item in positions["features"]}
    data = pd.read_csv(cache / "iem-rwis-2022-12-to-2023-04.csv", parse_dates=["obtime"])
    result = []
    rows = []
    with threadpool_limits(limits=3):
        for station, trace in data.groupby("station"):
            if trace.tfs1.nunique() < 100:
                raise ValueError(f"No variable second-sensor series at {station}")
            available = matched_windows(trace, coords[station])
            core = [name for name in available if not name.startswith("secondary_")]
            for start, end in (("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")):
                training = available[available.verified_at.lt(start)]
                testing = available[available.issued_at.ge(start) & available.issued_at.lt(end)]
                issued = testing[["issued_at", "verified_at", "current", "observed"]].assign(
                    station=station, month=start[:7], secondary_available=testing.secondary_gap.notna(),
                    primary=weekly_refit(training[core], testing[core]),
                    two_probes=weekly_refit(training, testing),
                )
                result.append(issued)
                delta = issued.observed - issued.current
                for subset, group in [
                    ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                    ("rapid_warming", issued[delta.ge(1)]), ("rapid_cooling", issued[delta.le(-1)]),
                ]:
                    for model in ("primary", "two_probes"):
                        error = group[model].sub(group.observed).abs()
                        misses = error.gt(1 + 1e-10)
                        rows.append((station, start[:7], subset, model, len(group), misses.sum(), misses.mean()))
    destination = Path("artifacts/iem-multi-probe")
    destination.mkdir(parents=True, exist_ok=True)
    pd.concat(result, ignore_index=True).to_csv(destination / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(destination / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
