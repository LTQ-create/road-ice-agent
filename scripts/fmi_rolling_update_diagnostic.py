"""Measure the value of later on-site readings without changing the T+30 target."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations, sample_at
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory


BASE = "multilead_blend"
KEYS = ["station", "issued_at", "verified_at", "current", "observed"]
CHECKPOINTS = (6, 11, 16, 21, 26)
INGESTION = pd.Timedelta(minutes=1)


def intermediate_readings(data, stations):
    parts = []
    for site, batch in data.groupby("station"):
        batch = batch.sort_values("issued_at").copy()
        issue = pd.DatetimeIndex(batch.issued_at)
        for checkpoint in CHECKPOINTS:
            update = issue + pd.Timedelta(minutes=checkpoint)
            cutoff = update - INGESTION
            past = sample_at(stations[site], cutoff, backward=True)
            available = past.time.gt(issue).to_numpy()
            batch[f"reading_{checkpoint}m"] = past.time.where(available).to_numpy()
            batch[f"future_change_{checkpoint}m"] = np.where(
                available, past.road.to_numpy() - batch.current.to_numpy(), np.nan,
            )
        parts.append(batch)
    return pd.concat(parts).sort_values("issued_at")


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    base = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE],
    )
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    causal_inputs = trajectory(prepare(), stations, diagnostic_leads=()).drop(columns="month")
    data = base.merge(causal_inputs, on=KEYS, validate="one_to_one")
    if len(data) != len(base):
        raise ValueError("Original T+30 windows cannot be paired")
    inputs = intermediate_readings(data, stations)
    reading_fields = [f"reading_{checkpoint}m" for checkpoint in CHECKPOINTS]
    result = replay(inputs.drop(columns=reading_fields), xgb, diagnostic_leads=CHECKPOINTS, baseline=BASE)
    result = result.merge(inputs[KEYS + reading_fields], on=KEYS, validate="one_to_one")
    result = result.rename(columns={f"diagnostic_t{n}": f"update_after_{n}m" for n in CHECKPOINTS})
    models = [BASE, "causal_trajectory", *(f"update_after_{n}m" for n in CHECKPOINTS)]
    rows = []
    for (site, month), part in result.groupby(["station", "month"]):
        delta = part.observed - part.current
        for subset, group in (
            ("all", part), ("near_freezing", part[part.observed.abs().le(2)]),
            ("rapid_warming", part[delta.ge(1)]), ("rapid_cooling", part[delta.le(-1)]),
        ):
            for model in models:
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-rolling-update-diagnostic")
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    )[models].mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
