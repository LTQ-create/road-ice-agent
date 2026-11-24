"""Compare direct and jointly learned 5–30 minute road-temperature forecasts."""

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from fmi_native_timestamps import sample_at
from fmi_regional_training_replay import material, read_regional_stations


LEADS = (5, 10, 15, 20, 25, 30)
EPOCHS = 8
BATCH = 1536
TRAIN_DAYS = 60


def targets(data, stations):
    outcomes = np.full((len(data), len(LEADS)), np.nan, dtype=np.float32)
    for site, part in data.groupby("station"):
        issue = pd.DatetimeIndex(part.issued_at)
        initial = part.current.to_numpy()
        for column, lead in enumerate(LEADS[:-1]):
            readings = sample_at(stations[site], issue + pd.Timedelta(minutes=lead))
            outcomes[part.index, column] = readings.road.to_numpy() - initial
        outcomes[part.index, -1] = part.observed - part.current
    return outcomes


def normalize(fit, test):
    valid = np.isfinite(fit)
    count = valid.sum(axis=0).clip(min=1)
    mean = np.where(valid, fit, 0).sum(axis=0) / count
    scale = np.sqrt(np.where(valid, (fit - mean) ** 2, 0).sum(axis=0) / count).clip(min=0.1)

    def transform(values):
        present = np.isfinite(values)
        normalized = np.where(present, np.clip((values - mean) / scale, -8, 8), 0)
        return torch.from_numpy(np.column_stack([normalized, present]).astype(np.float32))

    return transform(fit), transform(test)


def train_network(train, outcomes, weights, multihorizon, final_loss=None):
    torch.manual_seed(7)
    model = nn.Sequential(
        nn.Linear(train.shape[1], 96), nn.SiLU(),
        nn.Linear(96, 64), nn.SiLU(),
        nn.Linear(64, 48), nn.SiLU(),
        nn.Linear(48, len(LEADS)),
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.002, weight_decay=0.006)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS, eta_min=0.0004)
    measured = torch.isfinite(outcomes)
    values = torch.nan_to_num(outcomes)
    for _ in range(EPOCHS):
        for index in torch.randperm(len(train)).split(BATCH):
            prediction = model(train[index])
            error = nn.functional.smooth_l1_loss(prediction, values[index], beta=0.6, reduction="none")
            loss = error[:, -1]
            if final_loss is not None:
                loss = final_loss(prediction[:, -1], values[index, -1], loss)
            if multihorizon:
                available = measured[index, :-1]
                auxiliary = (error[:, :-1] * available).sum(axis=1) / available.sum(axis=1).clamp(min=1)
                loss = 0.65 * loss + 0.35 * auxiliary
            optimizer.zero_grad()
            (loss * weights[index]).mean().backward()
            optimizer.step()
        schedule.step()
    return model


def fit_network(train, test, outcomes, weights, multihorizon, final_loss=None):
    model = train_network(train, outcomes, weights, multihorizon, final_loss)
    with torch.inference_mode():
        return model(test)[:, -1].numpy()


def replay(data, outcome, reference, include_single=True, final_loss=None):
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    indexed = data.assign(row_id=data.index)
    selected = reference.merge(indexed[keys + ["row_id"]], on=keys, validate="one_to_one")
    if len(selected) != len(reference):
        raise ValueError("Different verification windows for the neural models")
    inputs = data.drop(columns=[field for field in keys if field != "current"]).to_numpy(dtype=np.float32)
    issued_rows = []
    audit = []
    for _, batch in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first_issue = batch.issued_at.min()
        training = data.verified_at.lt(first_issue) & data.verified_at.ge(first_issue - pd.Timedelta(days=TRAIN_DAYS))
        train, test = normalize(inputs[training], inputs[batch.row_id])
        observations = torch.from_numpy(outcome[training])
        age = (first_issue - data.loc[training, "verified_at"]).dt.total_seconds() / 86400
        weights = torch.from_numpy((0.5 + np.exp(-age / 25)).to_numpy(dtype=np.float32))
        issued = batch.drop(columns="row_id").copy()
        if include_single:
            issued["single_lead_net"] = issued.current + fit_network(train, test, observations, weights, False)
        issued["multilead_net"] = issued.current + fit_network(train, test, observations, weights, True, final_loss)
        issued["multilead_blend"] = (issued.multilead_net + issued.conductive) / 2
        issued_rows.append(issued)
        audit.append((first_issue, data.loc[training, "verified_at"].max(), training.sum()))
        print(f"Forecast week {first_issue.date()} trained on {training.sum():,} verified windows", flush=True)
    return pd.concat(issued_rows, ignore_index=True), audit


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = read_regional_stations(cache)
    data = material(cache, stations)
    reference = pd.read_csv(
        "artifacts/fmi-conduction/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "month", "issued_at", "verified_at", "observed", "current", "conductive"],
    )
    forecast, audit = replay(data, targets(data, stations), reference)
    rows = []
    for (station, month), frame in forecast.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in ("conductive", "single_lead_net", "multilead_net", "multilead_blend"):
                error = group[model].sub(group.observed).abs()
                misses = error.gt(1 + 1e-10)
                rows.append((station, month, subset, model, len(group), misses.sum(), misses.mean(), error.mean()))
    out = Path("artifacts/fmi-multihorizon")
    out.mkdir(parents=True, exist_ok=True)
    forecast.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "training_windows"]).to_csv(out / "training.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c", "mae_c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
