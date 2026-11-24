"""Compare historical and operational coordinates for the Myllylampi horizon."""

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_horizon_benchmark import BEARINGS, local_shortwave, make_horizon
from fmi_solar_exposure import prepare_weather_windows
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


SITE = "100004"
DIGITRAFFIC_ID = 1003


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "gis-deps"))
    from tm35fin import Coordinates

    inventory = json.loads((cache / "digitraffic-stations.json").read_text(encoding="utf8"))
    station = next(item for item in inventory["features"] if item["id"] == DIGITRAFFIC_ID)
    lon, lat, *_ = station["geometry"]["coordinates"]
    archived = Coordinates.from_wgs84(*FMI_LOCATIONS[SITE])
    operational = Coordinates.from_wgs84(lat, lon)
    offset = operational.x - archived.x, operational.y - archived.y

    out = Path("artifacts/fmi-station-coordinate")
    out.mkdir(parents=True, exist_ok=True)
    old_horizon = make_horizon(cache, SITE, Coordinates)
    new_horizon = make_horizon(cache, SITE, Coordinates, offset)
    pd.DataFrame({"azimuth": BEARINGS, "archive": old_horizon, "digitraffic": new_horizon}
                 ).to_csv(out / "horizons.csv", index=False)
    print(f"Digitraffic pin is {np.hypot(*offset):.1f} m from the archived coordinate", flush=True)

    _, data = prepare_weather_windows(cache)
    current = local_shortwave(data[SITE], (lat, lon), new_horizon).drop(columns="site_shortwave_now")
    baseline = pd.read_csv(
        "artifacts/fmi-trajectory-replay/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    results = []
    with threadpool_limits(limits=3):
        for start, end in (("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")):
            train = current[current.verified_at.lt(start)]
            test = current[current.issued_at.ge(start) & current.issued_at.lt(end)]
            reference = baseline[baseline.station.eq(SITE) & baseline.month.eq(start[:7])]
            key = ["issued_at", "verified_at", "current", "observed"]
            result = test[key + ["beam_visibility", "site_shortwave"]].assign(
                digitraffic_coordinate=weekly_refit(train, test),
            ).merge(reference[key + ["month", "mapped", "causal_trajectory", "miss_risk"]],
                    on=key, validate="one_to_one")
            if len(result) != len(test):
                raise ValueError(f"Different validation rows in {start[:7]}")
            results.append(result)
    predictions = pd.concat(results, ignore_index=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    rows = []
    for month, frame in predictions.groupby("month"):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[change.ge(1)]), ("rapid_cooling", frame[change.le(-1)]),
        ]:
            for model in ("mapped", "causal_trajectory", "digitraffic_coordinate"):
                error = group[model].sub(group.observed).abs()
                misses = error.gt(1 + 1e-10)
                rows.append((month, subset, model, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=["month", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics.pivot(index=["month", "subset"], columns="model", values="outside_1c").mul(100).round(2))


if __name__ == "__main__":
    main()
