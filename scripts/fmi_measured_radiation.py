"""Measure the value of regional pyranometers for causal T+30 pavement forecasts."""

from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from fmi_solar_exposure import prepare_weather_windows
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


# FMI stations supplying GLOB_1MIN in the public WFS timevaluepair responses.
RADIATION_SITES = {
    "100968": (60.32937, 24.97274),
    "101004": (60.20307, 24.96131),
    "101104": (60.81397, 23.49825),
}


def read_radiation(paths):
    rows = []
    for path in paths:
        root = ET.parse(path).getroot()
        stations = set()
        for member in root.findall("{*}member"):
            station = member.find(".//{*}identifier").text
            if station not in RADIATION_SITES:
                continue
            stations.add(station)
            rows.extend(
                (station, point.find("{*}time").text, float(point.find("{*}value").text))
                for point in member.findall(".//{*}MeasurementTVP")
            )
        if stations != RADIATION_SITES.keys():
            raise ValueError(f"{path} is missing the expected radiation stations")
    values = pd.DataFrame(rows, columns=["station", "time", "shortwave"])
    values["time"] = pd.to_datetime(values.time, utc=True).dt.tz_localize(None)
    values["shortwave"] = values.shortwave.where(values.shortwave.between(-10, 1400)).clip(lower=0)
    wide = values.groupby(["time", "station"]).shortwave.first().unstack()
    expected = pd.date_range("2023-02-01", "2023-04-01", freq="5min")
    if not wide.index.equals(expected):
        raise ValueError("Radiation download does not cover the full February–March interval")
    return wide


def station_distances(location, sites):
    latitude, longitude = np.deg2rad(location)
    remote = np.deg2rad([RADIATION_SITES[site] for site in sites])
    haversine = (np.sin((remote[:, 0] - latitude) / 2) ** 2
                 + np.cos(latitude) * np.cos(remote[:, 0])
                 * np.sin((remote[:, 1] - longitude) / 2) ** 2)
    return 6371 * 2 * np.arcsin(np.sqrt(haversine))


def radiation_inputs(frame, observed, site):
    issue = pd.DatetimeIndex(frame.issued_at)
    distances = station_distances(FMI_LOCATIONS[site], observed.columns)
    weights = 1 / distances ** 2
    weighted = observed.mul(weights).sum(axis=1, min_count=1).div(observed.notna() @ weights)
    network = pd.DataFrame({
        "regional": weighted,
        "closest": observed.iloc[:, distances.argmin()],
        "spread": observed.max(axis=1) - observed.min(axis=1),
    })
    # Use at least five minutes of latency for the live observation features.
    def past(minutes):
        stamp = issue - pd.Timedelta(minutes=minutes)
        return network.reindex(stamp, method="ffill", tolerance=pd.Timedelta(minutes=5))

    latest = past(5)
    earlier = past(20)
    available = pd.DataFrame({
        "measured_shortwave": latest.regional.to_numpy(),
        "nearest_shortwave": latest.closest.to_numpy(),
        "measured_shortwave_spread": latest.spread.to_numpy(),
        "measured_shortwave_delta": latest.regional.to_numpy() - earlier.regional.to_numpy(),
    }, index=frame.index)

    # The next 30 minutes of observations are intentionally kept in a
    # separate diagnostic model. They are unavailable at forecast issue time.
    def realized(minutes):
        stamp = issue + pd.Timedelta(minutes=minutes)
        return network.regional.reindex(
            stamp, method="nearest", tolerance=pd.Timedelta(minutes=3),
        ).to_numpy()

    now, midpoint, end = (realized(minutes) for minutes in (0, 15, 30))
    diagnostic = pd.DataFrame({
        "future_regional_shortwave": (now + 2 * midpoint + end) / 4,
        "future_regional_shortwave_delta": end - now,
    }, index=frame.index)
    return available, diagnostic


def main():
    cache = Path(".cache/finland-reference")
    radiation = read_radiation(sorted(cache.glob("radiation-2023-*.xml")))
    _, frames = prepare_weather_windows(cache)
    baseline = pd.read_csv(
        "artifacts/fmi-native-timestamps/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    models = ("local_with_forecast", "measured_radiation", "future_radiation_diagnostic")
    forecasts = []
    rows = []
    with threadpool_limits(limits=3):
        for site, frame in frames.items():
            known, future = radiation_inputs(frame, radiation, site)
            replay = frame.join(known).join(future)
            train = replay.loc[replay.verified_at < "2023-03-01"]
            test = replay.loc[replay.issued_at.between("2023-03-01", "2023-03-31 23:59:59")]
            live_fields = frame.columns.append(known.columns)
            predictions = test[["issued_at", "verified_at", "current", "observed"]].assign(
                station=site,
                measured_radiation_available=test.measured_shortwave.notna(),
                measured_radiation=weekly_refit(train[live_fields], test[live_fields]),
                future_radiation_diagnostic=weekly_refit(train, test),
            ).merge(
                baseline.loc[baseline.station.eq(site), ["issued_at", "local_with_forecast"]],
                on="issued_at", validate="one_to_one",
            )
            if len(predictions) != len(test):
                raise ValueError(f"Baseline timestamps differ for {site}")
            forecasts.append(predictions)
            change = predictions.observed - predictions.current
            for subset, group in [
                ("all", predictions), ("near_freezing", predictions[predictions.observed.abs().le(2)]),
                ("rapid_cooling", predictions[change.le(-1)]), ("rapid_warming", predictions[change.ge(1)]),
            ]:
                for model in models:
                    error = group[model].sub(group.observed).abs()
                    rows.append((site, subset, model, len(group), error.mean(), error.gt(1 + 1e-10).mean()))
    destination = Path("artifacts/fmi-measured-radiation")
    destination.mkdir(parents=True, exist_ok=True)
    pd.concat(forecasts, ignore_index=True).to_csv(destination / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "mae_c", "outside_1c"])
    metrics.to_csv(destination / "metrics.csv", index=False)
    print(metrics.pivot(index=["station", "subset", "windows"], columns="model", values="outside_1c")
          .mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
