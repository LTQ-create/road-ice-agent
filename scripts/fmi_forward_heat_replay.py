"""Forecast from an observed conductive state and the issued surface energy changes."""

from pathlib import Path

import numpy as np
import pandas as pd

from fmi_inverse_heat_replay import EFFUSIVITY, heat_history
from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare


BASELINE = "multilead_blend"
STEP = 300
HISTORY = 36


def heat_kernel(near, far):
    return 2 * (np.sqrt(far) - np.sqrt(near)) / (EFFUSIVITY * np.sqrt(np.pi))


def project_surface(frame, flux):
    origin = pd.DatetimeIndex(frame.issued_at).to_numpy()
    past_ages = np.arange(HISTORY) * STEP
    ticks = pd.DatetimeIndex((origin[:, None] - past_ages * np.timedelta64(1, "s")).ravel())
    history = flux.conductive_flux.reindex(
        ticks, method="ffill", tolerance=pd.Timedelta(minutes=8),
    ).to_numpy().reshape(len(frame), HISTORY)
    initial = history[:, 0]
    enough_history = np.isfinite(history[:, :12]).sum(axis=1) >= 10
    old = np.nan_to_num(history)
    old_at_issue = old @ heat_kernel(past_ages, past_ages + STEP)
    # Taylor-expand convective and upward longwave losses around the
    # measured starting temperature. Atmospheric inputs are issued forecasts.
    convection = 5.7 + 3.8 * frame.wind.clip(lower=0, upper=20).to_numpy()
    radiation_feedback = 4 * 0.95 * 5.670374419e-8 * (273.15 + frame.current.to_numpy()) ** 3
    forcing_change = (
        0.9 * frame.site_shortwave_change + frame.longwave_change + convection * frame.forecast_air_change
    ).to_numpy()

    change = np.zeros(len(frame))
    future = []
    for step in range(1, 7):
        speed = initial + ((step - 0.5) / 6) * forcing_change - (convection + radiation_feedback) * change
        future.append(speed)
        age = step * STEP
        past_contribution = old @ heat_kernel(past_ages + age, past_ages + STEP + age) - old_at_issue
        ages = np.arange(step - 1, -1, -1) * STEP
        forward_contribution = np.column_stack(future) @ heat_kernel(ages, ages + STEP)
        change = past_contribution + forward_contribution
    return np.where(enough_history, change, np.nan)


def main():
    cache = Path(".cache/finland-reference")
    observations = read_stations(cache / "RWS_first8MiB.txt.part")
    histories = heat_history(observations)
    frozen = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASELINE],
    )
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    inputs = prepare().merge(frozen, on=keys, validate="one_to_one")
    if len(inputs) != len(frozen):
        raise ValueError("Forward conduction samples differ from the original replay")
    parts = []
    for station, frame in inputs.groupby("station"):
        proposed = frame.current + project_surface(frame, histories[station])
        forecast = proposed.where(proposed.notna(), frame[BASELINE])
        parts.append(frame[keys + ["month", BASELINE]].assign(
            model_available=proposed.notna(), physics_only=forecast,
            physics_quarter_blend=0.75 * frame[BASELINE] + 0.25 * forecast,
        ))
    predictions = pd.concat(parts, ignore_index=True)
    rows = []
    for (station, month), frame in predictions.groupby(["station", "month"]):
        slope = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[slope.le(-1)]), ("rapid_warming", frame[slope.ge(1)]),
        ]:
            for model in (BASELINE, "physics_only", "physics_quarter_blend"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((station, month, subset, model, len(group), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-forward-heat")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
