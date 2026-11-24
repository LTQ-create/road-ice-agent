"""Test causal heat-flux features inferred from observed pavement histories."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_close_station_replay import NEARBY
from fmi_native_timestamps import read_stations
from fmi_regional_training_replay import read_regional_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory


BASELINE = "multilead_blend"
EFFUSIVITY = 1300.0  # J/(m² K sqrt(s)), an assumed asphalt property


def conduction_flux(temperature, time_seconds):
    """Approximate -k*dT/dz, positive when heat enters a semi-infinite pavement."""
    n = len(temperature)
    flux = np.zeros(n)
    valid_count = np.zeros(n, dtype=int)
    delta_seconds = np.diff(time_seconds)
    delta_temperature = np.diff(temperature)
    rate = delta_temperature / delta_seconds
    for lag in range(min(72, n - 1)):
        current = time_seconds[lag + 1:]
        interval = slice(0, n - 1 - lag)
        age_start = current - time_seconds[:-1][interval]
        age_end = current - time_seconds[1:][interval]
        valid = (delta_seconds[interval] <= 900) & (age_start <= 12 * 3600)
        integral = 2 * (np.sqrt(age_start) - np.sqrt(age_end))
        flux[lag + 1:] += np.where(valid, rate[interval] * integral, 0)
        valid_count[lag + 1:] += valid
    flux[valid_count < 12] = np.nan
    return EFFUSIVITY / np.sqrt(np.pi) * flux


def heat_history(stations):
    results = {}
    for site, readings in stations.items():
        raw = readings.set_index("time").sort_index()
        q = conduction_flux(raw.road.to_numpy(), raw.index.as_unit("s").asi8)
        # Sensible loss approximation from screen-level wind speed. The
        # forcing needed to explain the observation also contains latent
        # and radiative exchange, which are not measured by these sensors.
        h = (5.7 + 3.8 * raw.wind.clip(lower=0, upper=20)) * (raw.road - raw.air)
        demand = q + h
        valid = raw.index.to_series().diff().le(pd.Timedelta(minutes=15))
        demand = demand.where(valid)
        results[site] = pd.DataFrame({"conductive_flux": q, "sensible_flux": h, "flux_demand": demand},
                                     index=raw.index)
    return results


def add_heat_inputs(data, stations):
    histories = heat_history(stations)
    local_rows = []
    neighbor_rows = []
    for site, frame in data.groupby("station"):
        time = pd.DatetimeIndex(frame.issued_at)
        history = histories[site]
        flux = history.reindex(time)
        prior = history.flux_demand.reindex(
            time - pd.Timedelta(minutes=15), method="ffill", tolerance=pd.Timedelta(minutes=6),
        ).to_numpy()
        apparent_solar = flux.flux_demand.to_numpy() - frame.initial_net_longwave.to_numpy()
        local = frame.assign(
            flux_into_pavement=flux.conductive_flux.to_numpy(),
            flux_sensible_loss=flux.sensible_flux.to_numpy(),
            flux_demand=flux.flux_demand.to_numpy(),
            flux_change_15m=flux.flux_demand.to_numpy() - prior,
            flux_balance_residual=apparent_solar - 0.9 * frame.site_shortwave_now,
        )
        local_rows.append(local)

        # Nearby probes are permitted only after a one-minute ingestion delay.
        issued = time - pd.Timedelta(minutes=1)
        remote = []
        differences = []
        for neighbor in NEARBY[site]:
            values = histories[neighbor].flux_demand
            now = values.reindex(issued, method="ffill", tolerance=pd.Timedelta(minutes=6)).to_numpy()
            past = values.reindex(
                issued - pd.Timedelta(minutes=15), method="ffill", tolerance=pd.Timedelta(minutes=6),
            ).to_numpy()
            remote.append(now)
            differences.append(now - past)
        median_remote = pd.DataFrame(np.array(remote).T).median(axis=1).to_numpy()
        neighbor_rows.append(local.assign(
            remote_flux_demand=median_remote,
            road_to_remote_flux=local.flux_demand - median_remote,
            remote_flux_change_15m=pd.DataFrame(np.array(differences).T).median(axis=1).to_numpy(),
        ))
    return pd.concat(local_rows).sort_values("issued_at"), pd.concat(neighbor_rows).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    original = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    frozen = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASELINE],
    )
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    controls = original.merge(frozen, on=keys, validate="one_to_one").sort_values("issued_at")
    if len(controls) != len(frozen):
        raise ValueError("Forecast samples differ from the original replay")
    local, regional = add_heat_inputs(controls, read_regional_stations(cache))
    outputs = regional[keys + ["month", BASELINE, "flux_demand", "remote_flux_demand"]].copy()
    for name, inputs in (("control", controls), ("local_flux", local), ("regional_flux", regional)):
        predictor = replay(inputs, xgb, diagnostic_leads=(), baseline=BASELINE)
        outputs = outputs.merge(predictor[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
                                on=keys, validate="one_to_one")
    out = Path("artifacts/fmi-inverse-heat")
    out.mkdir(parents=True, exist_ok=True)
    outputs.to_csv(out / "predictions.csv", index=False)
    rows = []
    for (site, month), frame in outputs.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in (BASELINE, "control", "local_flux", "regional_flux"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
