"""Backtest the sensitivity to unknown pavement sensor position around each RWIS."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_horizon_benchmark import MAPS, local_shortwave, make_horizon, sample_tiff
from fmi_solar_exposure import prepare_weather_windows
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


def near_station_horizons(cache, station, coordinates):
    point = coordinates.from_wgs84(*FMI_LOCATIONS[station])
    offsets = np.array([(x, y) for x in (-8, 0, 8) for y in (-8, 0, 8)])
    tile, year = MAPS[station]
    canopy = sample_tiff(
        cache / f"CHM_{tile}_{year}.tif", point.x + offsets[:, 0], point.y + offsets[:, 1],
    )
    # Exclude locations with substantial canopy returns at the observation point.
    plausible = offsets[canopy <= 1.5]
    if not len(plausible):
        raise ValueError(f"No low-canopy locations next to {station}")
    return np.stack([make_horizon(cache, station, coordinates, offset) for offset in plausible])


def variable_exposure(frame, station, horizons):
    local = FMI_LOCATIONS[station]
    estimates = [local_shortwave(frame, local, horizon) for horizon in horizons]
    forcing = np.stack([estimate.site_shortwave for estimate in estimates])
    visible = np.stack([estimate.beam_visibility for estimate in estimates])
    change = np.stack([estimate.site_shortwave_change for estimate in estimates])
    result = frame.assign(
        expected_shortwave=np.mean(forcing, axis=0),
        expected_shortwave_change=np.mean(change, axis=0),
        shortwave_position_spread=np.ptp(forcing, axis=0),
        beam_visible_fraction=np.mean(visible, axis=0),
    )
    return result


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "gis-deps"))
    from tm35fin import Coordinates

    out = Path("artifacts/fmi-horizon-position")
    out.mkdir(parents=True, exist_ok=True)
    _, frames = prepare_weather_windows(cache)
    baseline = pd.read_csv(
        "artifacts/fmi-thermal-memory/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    models = ("weather", "mapped", "position_ensemble")
    forecasts = []
    rows = []
    with threadpool_limits(limits=3):
        for station, frame in frames.items():
            horizons = near_station_horizons(cache, station, Coordinates)
            replay = variable_exposure(frame, station, horizons)
            for start, end in [("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")]:
                train = replay.loc[replay.verified_at.lt(start)]
                test = replay.loc[replay.issued_at.ge(start) & replay.issued_at.lt(end)]
                source = baseline.loc[baseline.station.eq(station) & baseline.month.eq(start[:7])]
                model = weekly_refit(train, test)
                issued = source.merge(
                    test[["issued_at", "beam_visible_fraction"]].assign(position_ensemble=model),
                    on="issued_at", validate="one_to_one",
                )
                if len(issued) != len(test):
                    raise ValueError(f"Sample mismatch for {station} and {start}")
                forecasts.append(issued)
                change = issued.observed - issued.current
                for subset, group in [
                    ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                    ("rapid_cooling", issued[change.le(-1)]), ("rapid_warming", issued[change.ge(1)]),
                ]:
                    for name in models:
                        err = group[name].sub(group.observed).abs()
                        misses = err.gt(1 + 1e-10)
                        rows.append((station, start[:7], subset, name, len(group), misses.sum(), misses.mean()))
    columns = ["station", "month", "subset", "model", "windows", "misses", "outside_1c"]
    pd.concat(forecasts, ignore_index=True).to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=columns)
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
