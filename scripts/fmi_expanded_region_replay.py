"""Use the same multi-horizon network with additional regional observation stations."""

from pathlib import Path
import re

import pandas as pd
import torch

from fmi_multihorizon_replay import replay, targets
from fmi_native_timestamps import read_stations
from fmi_regional_training_replay import material


def eligible_stations(cache):
    archive = cache / "RWS-positions-8to86MiB.txt.part"
    with archive.open(encoding="utf8") as source:
        ids = [line.strip() for line in source if re.fullmatch(r"100\d{3}", line.strip())]
    # Last station block may be truncated by the byte-range download.
    extended = read_stations(archive, ids[:-1])
    accepted = {
        station: frame for station, frame in extended.items()
        if not frame.empty and (frame.time < pd.Timestamp("2023-02-01")).sum() >= 5000
    }
    stations = read_stations(cache / "RWS_first8MiB.txt.part")
    stations.update(accepted)
    return stations


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = eligible_stations(cache)
    data = material(cache, stations)
    original = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    ).rename(columns={"multilead_blend": "original_blend", "multilead_net": "original_net"})
    predictions, audit = replay(data, targets(data, stations), original, include_single=False)
    predictions = predictions.rename(columns={"multilead_blend": "expanded_blend"})
    out = Path("artifacts/fmi-expanded-region")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "training_windows"]).to_csv(
        out / "training.csv", index=False,
    )
    pd.DataFrame({
        "station": list(stations), "pre_february_records": [
            int(frame.time.lt(pd.Timestamp("2023-02-01")).sum()) for frame in stations.values()
        ],
    }).to_csv(out / "stations.csv", index=False)
    rows = []
    for (station, month), group in predictions.groupby(["station", "month"]):
        change = group.observed - group.current
        for subset, frame in [
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("rapid_cooling", group[change.le(-1)]), ("rapid_warming", group[change.ge(1)]),
        ]:
            for name in ("original_blend", "expanded_blend"):
                misses = frame[name].sub(frame.observed).abs().gt(1 + 1e-10)
                rows.append((station, month, subset, name, len(frame), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(f"Expanded network used {len(stations)} eligible observation stations")
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
