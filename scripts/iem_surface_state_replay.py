"""Test observed pavement moisture states on exactly matched T+30 windows."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from iem_multi_probe_replay import matched_windows
from jiangsu_road_temperature_benchmark import weekly_refit


def surface_state(rows):
    trace = rows.drop_duplicates("obtime").sort_values("obtime").set_index("obtime")
    condition = trace.tfs0_text.str.strip().str.lower()
    dry = condition.eq("dry")
    wet = condition.str.contains(r"wet|moist|damp|dew|flood", regex=True, na=False)
    frozen = condition.str.contains(r"ice|froz|frost|snow|slush", regex=True, na=False)
    known = dry | wet | frozen
    return pd.DataFrame({
        "state_reported": known.astype(float),
        "state_wet": wet.astype(float).where(known),
        "state_frozen": frozen.astype(float).where(known),
        # Minutely reports are irregular, so use an elapsed-time window
        # ending at the forecast timestamp, including the current report.
        "state_wet_fraction_90m": wet.astype(float).where(known).rolling("90min").mean(),
        "state_frozen_fraction_90m": frozen.astype(float).where(known).rolling("90min").mean(),
    }, index=trace.index)


def main():
    cache = Path(".cache/finland-reference")
    metadata = json.loads((cache / "iem-ia-rwis.geojson").read_text())
    coords = {item["id"]: tuple(item["geometry"]["coordinates"][:2][::-1]) for item in metadata["features"]}
    data = pd.read_csv(cache / "iem-surface-state-2022-12-to-2023-04.csv", parse_dates=["obtime"])
    predictions = []
    rows = []
    with threadpool_limits(limits=3):
        for station, trace in data.groupby("station"):
            windows = matched_windows(trace, coords[station])
            core = [name for name in windows if not name.startswith("secondary_")]
            inputs = windows[core].join(surface_state(trace), validate="one_to_one")
            for start, end in (("2023-02-01", "2023-03-01"), ("2023-03-01", "2023-04-01")):
                train = inputs.loc[inputs.verified_at.lt(start)]
                test = inputs.loc[inputs.issued_at.ge(start) & inputs.issued_at.lt(end)]
                issued = test[["issued_at", "verified_at", "current", "observed", "state_reported",
                               "state_wet", "state_frozen"]].assign(
                    station=station, month=start[:7],
                    primary=weekly_refit(train[core], test[core]),
                    measured_state=weekly_refit(train, test),
                )
                predictions.append(issued)
                delta = issued.observed - issued.current
                for subset, group in [
                    ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                    ("rapid_cooling", issued[delta.le(-1)]), ("rapid_warming", issued[delta.ge(1)]),
                    ("wet_at_issue", issued[issued.state_wet.eq(1)]),
                    ("dry_at_issue", issued[issued.state_wet.eq(0) & issued.state_frozen.eq(0)]),
                    ("state_unreported", issued[issued.state_reported.eq(0)]),
                ]:
                    for name in ("primary", "measured_state"):
                        error = group[name].sub(group.observed).abs()
                        misses = error.gt(1 + 1e-10)
                        rows.append((station, start[:7], subset, name, len(group), misses.sum(), misses.mean()))
    destination = Path("artifacts/iem-surface-state")
    destination.mkdir(parents=True, exist_ok=True)
    pd.concat(predictions, ignore_index=True).to_csv(destination / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(destination / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing", "wet_at_issue"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
