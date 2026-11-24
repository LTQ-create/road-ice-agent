"""Evaluate structured historical sensor sequences in the T+30 neural forecast."""

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from fmi_multihorizon_replay import BATCH, EPOCHS, LEADS, TRAIN_DAYS, normalize, targets
from fmi_native_timestamps import sample_at
from fmi_regional_training_replay import material, read_regional_stations


STEPS = np.arange(60, -1, -5)
CHANNELS = 6


def sensor_history(data, stations):
    history = np.empty((len(data), len(STEPS), CHANNELS), dtype=np.float32)
    for station, frame in data.groupby("station"):
        when = pd.DatetimeIndex(frame.issued_at)
        origin = frame.current.to_numpy()
        for number, minutes in enumerate(STEPS):
            time = when - pd.Timedelta(minutes=int(minutes))
            read = sample_at(stations[station], time, backward=True)
            age = (time - pd.DatetimeIndex(read.time)).total_seconds().to_numpy()
            valid = read.time.notna()
            values = np.column_stack([
                (read.road - origin) / 2.0, (read.air - read.road) / 4.0,
                (read.humidity - 75) / 20.0, read.wind / 4.0, np.log1p(read.rain),
                age / 300,
            ])
            history[frame.index, number] = np.where(valid.to_numpy()[:, None], values, np.nan)
    return history


def as_tensor(history):
    valid = np.isfinite(history)
    data = np.where(valid, np.clip(history, -8, 8), 0)
    return torch.from_numpy(np.concatenate([data, valid.astype(np.float32)], axis=2))


class TemperatureNetwork(nn.Module):
    def __init__(self, dimensions, structured):
        super().__init__()
        self.temporal = nn.Linear(3 * (2 * CHANNELS), 16) if structured else None
        extra = 64 if structured else len(STEPS) * 2 * CHANNELS
        self.regression = nn.Sequential(
            nn.Linear(dimensions + extra, 96), nn.SiLU(), nn.Linear(96, 64), nn.SiLU(),
            nn.Linear(64, 48), nn.SiLU(), nn.Linear(48, len(LEADS)),
        )

    def forward(self, material, records):
        if self.temporal is not None:
            windows = records.unfold(1, 3, 1).flatten(2)
            encoded = nn.functional.silu(self.temporal(windows))
            summary = torch.cat([
                encoded[:, :4].mean(dim=1), encoded[:, 4:8].mean(dim=1),
                encoded[:, 8:].mean(dim=1), encoded[:, -1],
            ], dim=1)
        else:
            summary = records.flatten(1)
        return self.regression(torch.cat([material, summary], dim=1))


def fit(context, history, targets, weights, test_context, test_history, structured):
    torch.manual_seed(7)
    model = TemperatureNetwork(context.shape[1], structured)
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.002, weight_decay=0.006)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS, eta_min=0.0004)
    observed = torch.isfinite(targets)
    targets = torch.nan_to_num(targets)
    for _ in range(EPOCHS):
        for index in torch.randperm(len(context)).split(BATCH):
            estimate = model(context[index], history[index])
            loss = nn.functional.smooth_l1_loss(estimate, targets[index], reduction="none", beta=0.6)
            valid = observed[index, :-1]
            auxiliary = (loss[:, :-1] * valid).sum(dim=1) / valid.sum(dim=1).clamp(min=1)
            total = weights[index] * (0.65 * loss[:, -1] + 0.35 * auxiliary)
            optimizer.zero_grad()
            total.mean().backward()
            optimizer.step()
        schedule.step()
    with torch.inference_mode():
        return model(test_context, test_history)[:, -1].numpy()


def replay(data, records, outcomes, baseline):
    key = ["station", "issued_at", "verified_at", "observed", "current"]
    selected = baseline.merge(data.assign(row_id=data.index)[key + ["row_id"]], on=key, validate="one_to_one")
    if len(selected) != len(baseline):
        raise ValueError("Original forecast samples did not align")
    features = data.drop(columns=[field for field in key if field != "current"]).to_numpy(dtype=np.float32)
    result = []
    audit = []
    for _, block in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first = block.issued_at.min()
        known = data.verified_at.lt(first) & data.verified_at.ge(first - pd.Timedelta(days=TRAIN_DAYS))
        training, testing = normalize(features[known], features[block.row_id])
        before = as_tensor(records[known])
        at_issue = as_tensor(records[block.row_id])
        observed = torch.from_numpy(outcomes[known])
        ages = (first - data.loc[known, "verified_at"]).dt.total_seconds() / 86400
        weight = torch.from_numpy((0.5 + np.exp(-ages / 25)).to_numpy(dtype=np.float32))
        issued = block.drop(columns="row_id").copy()
        for name, structured in [("flat_history", False), ("temporal", True)]:
            point = issued.current + fit(training, before, observed, weight, testing, at_issue, structured)
            issued[f"{name}_blend"] = (point + issued.conductive) / 2
        result.append(issued)
        audit.append((first, data.loc[known, "verified_at"].max(), int(known.sum())))
        print(f"Sequence forecast week {first.date()} complete", flush=True)
    return pd.concat(result, ignore_index=True), audit


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = read_regional_stations(cache)
    data = material(cache, stations)
    reference = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", "month", "conductive", "multilead_blend"],
    )
    output, audit = replay(data, sensor_history(data, stations), targets(data, stations), reference)
    where = Path("artifacts/fmi-sequence-replay")
    where.mkdir(parents=True, exist_ok=True)
    output.to_csv(where / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(
        where / "training.csv", index=False,
    )
    rows = []
    for (station, month), frame in output.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, block in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[delta.ge(1)]), ("rapid_cooling", frame[delta.le(-1)]),
        ]:
            for model in ("multilead_blend", "flat_history_blend", "temporal_blend"):
                misses = block[model].sub(block.observed).abs().gt(1 + 1e-10)
                rows.append((station, month, subset, model, len(block), misses.sum(), misses.mean()))
    results = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    results.to_csv(where / "metrics.csv", index=False)
    print(results[results.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
