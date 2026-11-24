"""Compare inferred pavement heat storage against a measured depth channel and T+30 outcomes."""

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from scipy.special import erfc

from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory


STEP_SECONDS = 300
MEMORY_STEPS = 144
DIFFUSIVITY = 0.6e-6  # m²/s, assumed homogeneous asphalt
DEPTHS_CM = (3, 5, 10)


def diffused_temp(surface, depth_cm):
    step_age = STEP_SECONDS * np.arange(1, MEMORY_STEPS + 1)
    response = erfc((depth_cm / 100) / (2 * np.sqrt(DIFFUSIVITY * step_age)))
    weights = np.diff(np.r_[0., response])
    # Approximate the tail of the semi-infinite response by the oldest
    # observed surface temperature in the 12-hour history.
    weights[-1] += 1 - response[-1]
    valid = np.isfinite(surface)
    numerator = np.convolve(np.where(valid, surface, 0), np.r_[0, weights], mode="full")[:len(surface)]
    mass = np.convolve(valid, np.r_[0, weights], mode="full")[:len(surface)]
    return np.divide(numerator, mass, out=np.full(len(surface), np.nan), where=mass >= 0.85)


def storage_features(road):
    # Five-minute grid uses only readings already present at each tick.
    grid = pd.date_range(road.index[0].ceil("5min"), road.index[-1].floor("5min"), freq="5min")
    surface = road.reindex(grid, method="ffill", tolerance=pd.Timedelta(minutes=8))
    return pd.DataFrame({
        f"depth_{depth}cm": diffused_temp(surface.to_numpy(), depth) for depth in DEPTHS_CM
    }, index=grid)


def live_depth_comparison(cache):
    rows = []
    for live_id in (1001, 1002, 1003, 1004):
        data = json.loads((cache / f"digitraffic-24h-{live_id}.json").read_text())
        table = pd.DataFrame(data["values"])
        table["measuredTime"] = pd.to_datetime(table.measuredTime, utc=True).dt.tz_localize(None)
        channels = table.pivot_table(index="measuredTime", columns="id", values="value").sort_index()
        surface = channels[3].dropna()
        sub = channels[7].dropna()
        storage = storage_features(surface)
        aligned = pd.DataFrame({
            "modeled_5cm": storage.depth_5cm.reindex(sub.index, method="ffill"),
            "measured_depth": sub,
            "surface_as_depth": surface.reindex(sub.index, method="ffill"),
        })
        # Give both estimates a full 12-hour spin-up and score identical readings.
        aligned = aligned.loc[aligned.index >= surface.index[0] + pd.Timedelta(hours=12)].dropna()
        for field in ("modeled_5cm", "surface_as_depth"):
            error = aligned[field] - aligned.measured_depth
            rows.append((live_id, field, len(error), error.abs().mean(), error.mean()))
    return pd.DataFrame(rows, columns=["station", "model", "samples", "mae_c", "bias_c"])


def add_storage(data, stations):
    data = data.copy()
    for site, frame in data.groupby("station"):
        road = stations[site].set_index("time").road
        storage = storage_features(road).reindex(pd.DatetimeIndex(frame.issued_at), method="ffill")
        for depth in DEPTHS_CM:
            data.loc[frame.index, f"storage_gradient_{depth}cm"] = (
                storage[f"depth_{depth}cm"].to_numpy() - frame.current.to_numpy()
            )
    return data


def main():
    cache = Path(".cache/finland-reference")
    out = Path("artifacts/fmi-conduction")
    out.mkdir(parents=True, exist_ok=True)
    live = live_depth_comparison(cache)
    live.to_csv(out / "live-depth.csv", index=False)
    print(live.round(3).to_string(index=False), flush=True)

    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    data = add_storage(trajectory(prepare(), stations, diagnostic_leads=()), stations)
    forecasts = replay(data, xgb, diagnostic_leads=()).rename(columns={"causal_trajectory": "conductive"})
    baseline = pd.read_csv(
        "artifacts/fmi-trajectory-replay/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "current", "observed", "causal_trajectory"],
    )
    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    forecasts = forecasts.merge(baseline, on=keys, validate="one_to_one")
    if len(forecasts) != len(data):
        raise ValueError("Conduction replay did not retain the original windows")
    forecasts.to_csv(out / "predictions.csv", index=False)
    rows = []
    for (site, month), frame in forecasts.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[delta.le(-1)]), ("rapid_warming", frame[delta.ge(1)]),
        ]:
            for name in ("mapped", "causal_trajectory", "conductive"):
                misses = group[name].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, name, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
