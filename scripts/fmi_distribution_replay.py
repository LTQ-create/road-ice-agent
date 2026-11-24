"""Learn an ordered distribution of T+30 pavement-temperature changes."""

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from fmi_multihorizon_replay import BATCH, EPOCHS, TRAIN_DAYS, normalize
from fmi_regional_training_replay import material, read_regional_stations


STEP_C = 0.2
MAX_BIN = 50
N_CLASSES = 2 * MAX_BIN + 1
RADIUS = round(1 / STEP_C)


def interval_centers(probability):
    tensor = torch.as_tensor(probability)
    kernel = torch.ones((1, 1, 2 * RADIUS + 1), dtype=tensor.dtype)
    mass = nn.functional.conv1d(tensor[:, None, :], kernel, padding=RADIUS).squeeze(1)
    median = (tensor.cumsum(dim=1) < 0.5).sum(dim=1).clamp(max=N_CLASSES - 1)
    index = torch.arange(N_CLASSES)
    # Keep the median when several nearly equivalent intervals differ.
    score = mass - 0.0001 * (index - median[:, None]).abs()
    center = score.argmax(dim=1)
    return (
        (median - MAX_BIN).numpy() * STEP_C,
        (center - MAX_BIN).numpy() * STEP_C,
        mass.gather(1, center[:, None]).squeeze(1).numpy(),
    )


def learn(train, test, observed_change, weights):
    torch.manual_seed(7)
    predictor = nn.Sequential(
        nn.Linear(train.shape[1], 96), nn.SiLU(), nn.Linear(96, 64), nn.SiLU(),
        nn.Linear(64, 48), nn.SiLU(), nn.Linear(48, N_CLASSES),
    )
    targets = (torch.round(observed_change / STEP_C).long() + MAX_BIN).clamp(0, N_CLASSES - 1)
    optimizer = torch.optim.AdamW(predictor.parameters(), lr=0.002, weight_decay=0.006)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS, eta_min=0.0004)
    bins = torch.arange(N_CLASSES)
    for _ in range(EPOCHS):
        for batch in torch.randperm(len(train)).split(BATCH):
            logits = predictor(train[batch])
            labels = targets[batch]
            distribution = logits.softmax(dim=1)
            expected_cdf = bins >= labels[:, None]
            cdf = distribution.cumsum(dim=1)
            # The ranked probability score recognizes that nearby outcomes
            # are closer than outcomes far away in temperature.
            ordinal_loss = torch.square(cdf - expected_cdf.to(cdf.dtype)).sum(dim=1)
            likelihood = nn.functional.cross_entropy(logits, labels, reduction="none")
            loss = (weights[batch] * (likelihood + 0.25 * ordinal_loss)).mean()
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        schedule.step()
    with torch.inference_mode():
        return interval_centers(predictor(test).softmax(dim=1))


def run(data, reference):
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    selected = reference.merge(data.assign(row_id=data.index)[keys + ["row_id"]], on=keys, validate="one_to_one")
    if len(selected) != len(reference):
        raise ValueError("Exact T+30 windows did not align with the reference")
    x = data.drop(columns=[key for key in keys if key != "current"]).to_numpy(dtype=np.float32)
    target = (data.observed - data.current).to_numpy(dtype=np.float32)
    result = []
    audit = []
    for _, block in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first = block.issued_at.min()
        known = data.verified_at.lt(first) & data.verified_at.ge(first - pd.Timedelta(days=TRAIN_DAYS))
        train, test = normalize(x[known], x[block.row_id])
        train_age = (first - data.loc[known, "verified_at"]).dt.total_seconds() / 86400
        weight = (0.5 + np.exp(-train_age / 25)).to_numpy(dtype=np.float32)
        median, interval, mass = learn(train, test, torch.from_numpy(target[known]), torch.from_numpy(weight))
        part = block.drop(columns="row_id").copy()
        part["distribution_median"] = part.current + median
        part["distribution_interval"] = part.current + interval
        part["interval_blend"] = (part.distribution_interval + part.conductive) / 2
        part["median_blend"] = (part.distribution_median + part.conductive) / 2
        part["estimated_interval_mass"] = mass
        result.append(part)
        audit.append((first, data.loc[known, "verified_at"].max(), int(known.sum())))
        print(f"Distribution fit for forecast week {first.date()}, {int(known.sum()):,} verified windows", flush=True)
    return pd.concat(result, ignore_index=True), audit


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    data = material(cache, read_regional_stations(cache))
    ref = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
    )
    predictions, audit = run(data, ref)
    out = Path("artifacts/fmi-distribution-replay")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows"]).to_csv(
        out / "training.csv", index=False,
    )
    results = []
    for (site, month), frame in predictions.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[delta.ge(1)]), ("rapid_cooling", frame[delta.le(-1)]),
        ]:
            for name in ("multilead_blend", "distribution_median", "distribution_interval",
                         "median_blend", "interval_blend"):
                error = group[name].sub(group.observed).abs()
                misses = error.gt(1 + 1e-10)
                results.append((site, month, subset, name, len(group), misses.sum(), misses.mean(), error.mean()))
    metrics = pd.DataFrame(results, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c", "mae_c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
