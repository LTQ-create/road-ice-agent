"""Evaluate historical Meteosat RGB features under explicit timing assumptions."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_radiation_components_replay import BASE, KEYS, radiation_inputs, read_radiation, replay
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory


DELAYS = (10, 20)
FIELDS = ["red", "green", "blue", "local_light", "local_texture", "local_minus_regional"]
STALE = pd.Timedelta(minutes=5)


def satellite_inputs(data, archive):
    features = {"regional_observations": []}
    parts = []
    for site, frame in data.groupby("station"):
        frame = frame.copy()
        scans = archive[archive.station.eq(site)].set_index("scan_time").sort_index()
        scans = scans[FIELDS].assign(scan_time=scans.index)
        issue = pd.DatetimeIndex(frame.issued_at)
        for delay in DELAYS:
            cutoff = issue - pd.Timedelta(minutes=delay)
            latest = scans.reindex(cutoff, method="ffill", tolerance=STALE)
            earlier = scans.reindex(cutoff - pd.Timedelta(minutes=10), method="ffill", tolerance=STALE)
            prefix = f"satellite{delay}_"
            frame[prefix + "scan"] = latest.scan_time.to_numpy()
            frame[prefix + "red_blue"] = (latest.red - latest.blue).to_numpy()
            frame[prefix + "green_blue"] = (latest.green - latest.blue).to_numpy()
            for field in ("local_light", "local_texture", "local_minus_regional"):
                frame[prefix + field] = latest[field].to_numpy()
            frame[prefix + "light_change"] = latest.local_light.to_numpy() - earlier.local_light.to_numpy()
            frame[prefix + "contrast_change"] = latest.local_minus_regional.to_numpy() - earlier.local_minus_regional.to_numpy()
            features[f"satellite_delay_{delay}"] = [
                name for name in frame if name.startswith(prefix) and name != prefix + "scan"
            ]
        parts.append(frame)
    return pd.concat(parts).sort_values("issued_at"), features


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    out = Path("artifacts/fmi-eumetview-replay")
    archive = pd.read_csv(out / "satellite-features.csv", dtype={"station": str})
    archive["scan_time"] = pd.to_datetime(archive.scan_time, utc=True).dt.tz_localize(None)
    if archive.duplicated(["station", "scan_time"]).any():
        raise ValueError("Satellite archive repeats a timestamp for a station")
    base = pd.read_csv("artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
                       parse_dates=["issued_at", "verified_at"], usecols=KEYS + ["month", BASE])
    inputs = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    data = base.merge(inputs.drop(columns="month"), on=KEYS, validate="one_to_one")
    if len(data) != len(base):
        raise ValueError("The original T+30 windows did not match")
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    data = radiation_inputs(data, read_radiation(cache), horizons)
    enriched, features = satellite_inputs(data, archive)
    stamp_fields = [f"satellite{delay}_scan" for delay in DELAYS]
    forecasts, audit, _ = replay(enriched, xgb, extra_groups=features, audit_fields=stamp_fields)
    models = [BASE]
    for delay, stamp in zip(DELAYS, stamp_fields, strict=True):
        adjusted = f"satellite_delay_{delay}"
        control = f"matched_control_{delay}"
        eligible = forecasts[stamp].notna()
        forecasts[control] = forecasts.regional_observations.where(eligible, forecasts[BASE])
        forecasts[adjusted] = forecasts[adjusted].where(eligible, forecasts[BASE])
        models.extend([control, adjusted])
    rows = []
    for (site, month), part in forecasts.groupby(["station", "month"]):
        change = part.observed - part.current
        for subset, batch in (
            ("all", part), ("near_freezing", part[part.observed.abs().le(2)]),
            ("rapid_cooling", part[change.le(-1)]), ("rapid_warming", part[change.ge(1)]),
        ):
            for model in models:
                misses = batch[model].sub(batch.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(batch), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses", "outside_1c"])
    forecasts.to_csv(out / "predictions.csv", index=False)
    metrics.to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(out / "training.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
