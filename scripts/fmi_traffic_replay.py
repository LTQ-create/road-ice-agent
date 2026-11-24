"""Evaluate historical traffic as an extra causal feature at the Myllylampi site."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_native_timestamps import read_stations
from fmi_tolerance_replay import prepare
from fmi_traffic_archive import STATIONS, TIMEZONE
from fmi_trajectory_replay import replay, trajectory


BASE = "multilead_blend"
TARGET_SITE = "100004"


def rolling_traffic(log):
    log = log.set_index("minute").sort_index()
    recent = log[["count", "heavy", "speed_sum"]].rolling(30, min_periods=30).sum()
    count = recent["count"].replace(0, np.nan)
    features = pd.DataFrame({
        "volume_10m": log["count"].rolling(10, min_periods=10).sum(),
        "volume_30m": recent["count"],
        "heavy_fraction": recent.heavy / count,
        "speed_mean": recent.speed_sum / count,
    })
    features["volume_deviation"] = features.volume_30m - features.volume_30m.shift(1440)
    return features


def add_traffic(frame, archive):
    local = pd.DatetimeIndex(frame.issued_at).tz_localize("UTC").tz_convert(TIMEZONE)
    base = frame.assign(
        local_hour_sin=np.sin((local.hour + local.minute / 60) * np.pi / 12),
        local_hour_cos=np.cos((local.hour + local.minute / 60) * np.pi / 12),
        weekday=local.dayofweek,
    )
    data = base.copy()
    relevant = data.station.eq(TARGET_SITE)
    # Allow at least five minutes for the live sampler. Only complete
    # one-minute intervals before the delayed cutoff can contribute.
    cutoff = pd.DatetimeIndex(data.loc[relevant, "issued_at"]).floor("min") - pd.Timedelta(minutes=6)
    for station in STATIONS:
        history = rolling_traffic(archive[archive.station.eq(station)])
        aligned = history.reindex(cutoff)
        for field in aligned:
            data.loc[relevant, f"traffic_{station}_{field}"] = aligned[field].to_numpy()
    return base, data


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    forecast = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASE],
    )
    original = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    matched = original.merge(forecast, on=keys, validate="one_to_one").sort_values("issued_at")
    if len(matched) != len(forecast):
        raise ValueError("Could not match the original forecast windows with the TMS trial")
    archive = pd.read_csv(cache / "traffic-minute-2023-feb-march.csv", parse_dates=["minute"])
    for site in STATIONS:
        minutes = archive.loc[archive.station.eq(site), "minute"].sort_values()
        if not minutes.diff().iloc[1:].eq(pd.Timedelta(minutes=1)).all():
            raise ValueError(f"Count archive has missing minutes at {site}")
    calendar, traffic = add_traffic(matched, archive)
    same_road = traffic.drop(columns=[name for name in traffic if name.startswith("traffic_193_")])
    cases = {"control": matched, "calendar": calendar, "same_road": same_road, "traffic": traffic}
    output = traffic[keys + ["month", BASE, "traffic_105_volume_30m", "traffic_193_volume_30m"]].copy()
    for name, inputs in cases.items():
        result = replay(inputs, xgb, diagnostic_leads=(), baseline=BASE)
        output = output.merge(result[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
                              on=keys, validate="one_to_one")
    rows = []
    for (site, month), subset in output.groupby(["station", "month"]):
        change = subset.observed - subset.current
        for kind, view in [
            ("all", subset), ("near_freezing", subset[subset.observed.abs().le(2)]),
            ("rapid_warming", subset[change.ge(1)]), ("rapid_cooling", subset[change.le(-1)]),
        ]:
            for model in (BASE, *cases):
                misses = view[model].sub(view.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, kind, model, len(view), misses.sum(), misses.mean()))
    out = Path("artifacts/fmi-traffic-replay")
    out.mkdir(parents=True, exist_ok=True)
    output.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.station.eq(TARGET_SITE)].pivot(
        index=["month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
