"""Evaluate real near-road observations that were missing from the initial FMI subset."""

from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_horizon_benchmark import local_shortwave
from fmi_native_timestamps import read_stations, sample_at
from fmi_solar_exposure import prepare_weather_windows
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


# Closest three stations with usable road and air temperature records across
# the replay period. Some nearer blocks contain only other sensor fields.
NEARBY = {
    "100002": ("100052", "100043", "100036"),
    "100003": ("100034", "100036", "100043"),
    "100004": ("100032", "100053", "100023"),
    "100005": ("100038", "100060", "100058"),
}


def nearby_inputs(frame, probes):
    output = frame.copy()
    # Leave a minute after the remote observation for ingestion. Nearest
    # readings after the cutoff can never contribute to the forecast.
    latest_time = pd.DatetimeIndex(frame.issued_at) - pd.Timedelta(minutes=1)
    freshest = []
    for position, record in enumerate(probes, 1):
        latest = sample_at(record, latest_time, backward=True)
        freshest.append(latest.road.to_numpy())
        output[f"probe_{position}_road_gap"] = latest.road.to_numpy() - frame.current
        output[f"probe_{position}_air_gap"] = latest.air.to_numpy() - latest.road.to_numpy()
        for minutes in (5, 15, 30):
            earlier = sample_at(record, latest_time - pd.Timedelta(minutes=minutes), backward=True)
            output[f"probe_{position}_change_{minutes}m"] = latest.road.to_numpy() - earlier.road.to_numpy()
    output["nearby_available"] = np.isfinite(freshest).sum(axis=0)
    return output


def main():
    cache = Path(".cache/finland-reference")
    ids = sorted({neighbor for values in NEARBY.values() for neighbor in values})
    observations = read_stations(cache / "RWS-positions-8to86MiB.txt.part", ids)
    for site in ids:
        time = observations[site].time
        if time.empty or time.min() >= pd.Timestamp("2023-01-01") or time.max() < pd.Timestamp("2023-03-31 23:00"):
            raise ValueError(f"Incomplete archive block for {site}")

    _, frames = prepare_weather_windows(cache)
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    baseline = pd.read_csv(
        "artifacts/fmi-thermal-memory/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    predictions = []
    rows = []
    with threadpool_limits(limits=3):
        for site, weather in frames.items():
            mapped = local_shortwave(weather, FMI_LOCATIONS[site], horizons[site].to_numpy())
            mapped = mapped.drop(columns="site_shortwave_now")
            inputs = nearby_inputs(mapped, [observations[probe] for probe in NEARBY[site]])
            for start, end in [("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")]:
                train = inputs.loc[inputs.verified_at.lt(start)]
                test = inputs.loc[inputs.issued_at.ge(start) & inputs.issued_at.lt(end)]
                source = baseline.loc[baseline.station.eq(site) & baseline.month.eq(start[:7])]
                keys = ["issued_at", "verified_at", "observed", "current"]
                issued = source.merge(
                    test[keys + ["nearby_available"]].assign(nearby=weekly_refit(train, test)),
                    on=keys, validate="one_to_one",
                )
                if len(issued) != len(test):
                    raise ValueError(f"Forecast and baseline sample mismatch for {site} and {start}")
                predictions.append(issued)
                delta = issued.observed - issued.current
                for subset, group in [
                    ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                    ("rapid_cooling", issued[delta.le(-1)]), ("rapid_warming", issued[delta.ge(1)]),
                ]:
                    for model in ("mapped", "nearby"):
                        error = group[model].sub(group.observed).abs()
                        misses = error.gt(1 + 1e-10)
                        rows.append((site, start[:7], subset, model, len(group), misses.sum(), misses.mean()))

    destination = Path("artifacts/fmi-close-station")
    destination.mkdir(parents=True, exist_ok=True)
    pd.concat(predictions, ignore_index=True).to_csv(destination / "predictions.csv", index=False)
    fields = ["station", "month", "subset", "model", "windows", "misses", "outside_1c"]
    metrics = pd.DataFrame(rows, columns=fields)
    metrics.to_csv(destination / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
