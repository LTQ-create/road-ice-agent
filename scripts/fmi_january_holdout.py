"""Replay the frozen half blend on a previously unused January archive."""

from pathlib import Path
import sys

import pandas as pd
import torch
from threadpoolctl import threadpool_limits

from fmi_conduction_replay import add_storage
from fmi_horizon_benchmark import local_shortwave
from fmi_horizon_position_replay import near_station_horizons, variable_exposure
from fmi_multihorizon_replay import replay as neural_replay, targets
from fmi_regional_training_replay import material, read_regional_stations
from fmi_solar_exposure import prepare_weather_windows
from fmi_thermal_memory_replay import thermal_memory
from fmi_tolerance_replay import assemble
from fmi_trajectory_replay import replay as correction_replay, trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


FIRST = pd.Timestamp("2023-01-01")
END = pd.Timestamp("2023-02-01")


def local_reference(cache, frames, stations, horizons, coordinate):
    parts = []
    with threadpool_limits(limits=3):
        for site, weather in frames.items():
            location = FMI_LOCATIONS[site]
            mapped = local_shortwave(weather, location, horizons[site].to_numpy())
            uncertain = near_station_horizons(cache, site, coordinate)
            configurations = {
                "weather": weather,
                "mapped": mapped.drop(columns="site_shortwave_now"),
                "thermal_memory": thermal_memory(mapped, stations[site]),
                "position_ensemble": variable_exposure(weather, site, uncertain),
            }
            in_january = weather.issued_at.ge(FIRST) & weather.issued_at.lt(END)
            issued = weather.loc[in_january, ["issued_at", "verified_at", "current", "observed"]].assign(
                station=site, month="2023-01", weather_available=weather.loc[in_january].mean_shortwave.notna(),
                beam_visible_fraction=configurations["position_ensemble"].loc[in_january, "beam_visible_fraction"],
            )
            for name, predictors in configurations.items():
                training = predictors.loc[predictors.verified_at.lt(FIRST)]
                issued[name] = weekly_refit(training, predictors.loc[in_january])
            parts.append(issued)
            print(f"January historical backtest inputs matched for {site}: {len(issued):,} windows", flush=True)
    return pd.concat(parts, ignore_index=True)


def main():
    cache = Path(".cache/finland-reference")
    sys.path[:0] = [str(cache / "gis-deps"), str(cache / "model-deps")]
    import xgboost as xgb
    from tm35fin import Coordinates

    torch.set_num_threads(4)
    archive = [cache / "atm_forecast_January_2023.txt"]
    stations, frames = prepare_weather_windows(cache, archive)
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    reference = local_reference(cache, frames, stations, horizons, Coordinates)
    known = trajectory(assemble(reference, frames, horizons), stations, diagnostic_leads=())
    conduction = correction_replay(add_storage(known, stations), xgb, diagnostic_leads=())
    conduction = conduction.rename(columns={"causal_trajectory": "conductive"})
    regional_stations = read_regional_stations(cache)
    regional = material(cache, regional_stations, archive)
    issued, audit = neural_replay(regional, targets(regional, regional_stations), conduction)

    out = Path("artifacts/fmi-january-holdout")
    out.mkdir(parents=True, exist_ok=True)
    issued.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "training_windows"]).to_csv(out / "training.csv", index=False)
    rows = []
    for site, group in issued.groupby("station"):
        observed_change = group.observed - group.current
        for subset, block in [
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("rapid_cooling", group[observed_change.le(-1)]), ("rapid_warming", group[observed_change.ge(1)]),
        ]:
            for model in ("mapped", "conductive", "single_lead_net", "multilead_net", "multilead_blend"):
                misses = block[model].sub(block.observed).abs().gt(1 + 1e-10)
                rows.append((site, subset, model, len(block), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
