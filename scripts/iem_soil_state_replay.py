"""Test measured soil temperature and surface state on common T+30 windows."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from iem_multi_probe_replay import matched_windows
from iem_surface_state_replay import surface_state
from jiangsu_road_temperature_benchmark import weekly_refit


def soil_inputs(windows, readings):
    profile = readings.drop_duplicates("obtime").sort_values("obtime").set_index("obtime")
    depths = ("tmpf_1in", "tmpf_3in", "tmpf_6in")
    profile = (profile[list(depths)] - 32) * 5 / 9
    profile = profile.where(profile.ge(-50) & profile.le(60))
    stamps = pd.DatetimeIndex(windows.issued_at)
    cutoff = stamps - pd.Timedelta(minutes=1)
    tolerance = pd.Timedelta(minutes=20)
    recent = profile.reindex(cutoff, method="ffill", tolerance=tolerance).set_axis(windows.index)
    past = profile.reindex(cutoff - pd.Timedelta(minutes=60), method="ffill", tolerance=tolerance)
    return pd.DataFrame({
        "soil_1in_gap": recent.tmpf_1in - windows.current,
        "soil_3in_gap": recent.tmpf_3in - windows.current,
        "soil_6in_gap": recent.tmpf_6in - windows.current,
        "soil_gradient_1to6in": recent.tmpf_1in - recent.tmpf_6in,
        "soil_3in_change_60m": recent.tmpf_3in - past.tmpf_3in.to_numpy(),
    }, index=windows.index)


def main():
    cache = Path(".cache/finland-reference")
    metadata = json.loads((cache / "iem-ia-rwis.geojson").read_text())
    coords = {item["id"]: tuple(item["geometry"]["coordinates"][:2][::-1]) for item in metadata["features"]}
    road = pd.read_csv(cache / "iem-measured-soil-road.csv", parse_dates=["obtime"])
    soil = pd.read_csv(cache / "iem-measured-soil-profile.csv", parse_dates=["obtime"])
    forecasts = []
    report = []
    with threadpool_limits(limits=3):
        for site, trace in road.groupby("station"):
            frames = matched_windows(trace, coords[site])
            core = [name for name in frames if not name.startswith("secondary_")]
            wet = surface_state(trace)
            deeper = soil_inputs(frames, soil[soil.station.eq(site)])
            material = frames[core].join(wet, validate="one_to_one").join(deeper, validate="one_to_one")
            configurations = {
                "primary": core,
                "surface_state": core + wet.columns.tolist(),
                "soil": core + deeper.columns.tolist(),
                "soil_and_state": material.columns.tolist(),
            }
            for start, end in (("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")):
                train = material.loc[material.verified_at.lt(start)]
                test = material.loc[material.issued_at.ge(start) & material.issued_at.lt(end)]
                issued = test[["issued_at", "verified_at", "current", "observed", "state_wet"]].assign(
                    station=site, month=start[:7], soil_available=test.soil_3in_gap.notna(),
                )
                for model, columns in configurations.items():
                    issued[model] = weekly_refit(train[columns], test[columns])
                forecasts.append(issued)
                change = issued.observed - issued.current
                for subset, group in [
                    ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                    ("rapid_cooling", issued[change.le(-1)]), ("rapid_warming", issued[change.ge(1)]),
                    ("wet_at_issue", issued[issued.state_wet.eq(1)]),
                ]:
                    for model in configurations:
                        error = group[model].sub(group.observed).abs()
                        misses = error.gt(1 + 1e-10)
                        report.append((site, start[:7], subset, model, len(group), misses.sum(), misses.mean()))
    out = Path("artifacts/iem-soil-state")
    out.mkdir(parents=True, exist_ok=True)
    pd.concat(forecasts, ignore_index=True).to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(report, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing", "wet_at_issue"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
