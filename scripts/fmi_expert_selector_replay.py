"""Predict candidate-specific T+30 tolerance success from issued features."""

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from fmi_multihorizon_replay import normalize
from fmi_native_timestamps import read_stations
from fmi_portfolio_replay import BASE, MODELS_COLUMNS, load_candidates
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory


def model_ranking(training, test, hit, weights):
    torch.manual_seed(27)
    model = nn.Sequential(
        nn.Linear(training.shape[1], 64), nn.SiLU(),
        nn.Linear(64, 48), nn.SiLU(), nn.Linear(48, len(MODELS_COLUMNS)),
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.0015, weight_decay=0.01)
    # These windows carry evidence about relative candidate performance.
    differentiated = (hit.max(dim=1).values > hit.min(dim=1).values).to(weights.dtype)
    weight = weights * (1 + 2 * differentiated)
    for _ in range(10):
        for chunk in torch.randperm(len(training)).split(1024):
            logits = model(training[chunk])
            scores = nn.functional.binary_cross_entropy_with_logits(logits, hit[chunk], reduction="none")
            loss = (scores.mean(dim=1) * weight[chunk]).mean()
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
    with torch.inference_mode():
        return model(test).sigmoid().numpy()


def replay(data):
    fields = [
        "current", "air_gap", "road_change_5", "road_change_15", "road_change_30",
        "slope_volatility_30m", "largest_warming_30m", "largest_cooling_30m", "slope_reversal",
        "humidity", "precipitation", "wind", "mean_shortwave", "shortwave_change",
        "site_shortwave", "site_shortwave_change", "beam_visibility", "beam_visibility_change",
        "hour_sin", "hour_cos", "solar_height", "forecast_air_change", "miss_risk",
    ]
    expert = data[list(MODELS_COLUMNS)].to_numpy()
    divergence = expert - data[BASE].to_numpy()[:, None]
    inputs = np.column_stack([data[fields].to_numpy(), divergence, np.ptp(expert, axis=1),
                              data[BASE] - data.current, pd.get_dummies(data.station).to_numpy()]).astype(np.float32)
    matched = (np.abs(expert - data.observed.to_numpy()[:, None]) <= 1 + 1e-10).astype(np.float32)
    output = data[["station", "issued_at", "verified_at", "current", "observed", BASE]].copy()
    for key in ("ranked", "guarded", "top_three"):
        output[key] = output[BASE]
    output["selected_expert"] = BASE
    output["predicted_gain"] = 0.0
    audit = []
    for _, batch in data.groupby(data.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        known = data.verified_at.lt(first)
        if known.sum() < 500:
            continue
        train, test = normalize(inputs[known], inputs[batch.index])
        age = (first - data.loc[known, "verified_at"]).dt.total_seconds().to_numpy() / 86400
        weights = torch.from_numpy((0.5 + np.exp(-age / 18)).astype(np.float32))
        probability = model_ranking(train, test, torch.from_numpy(matched[known]), weights)
        order = np.argsort(-probability, axis=1, kind="stable")
        best = order[:, 0]
        candidate = expert[batch.index, best]
        advantage = probability[np.arange(len(best)), best] - probability[:, 0]
        output.loc[batch.index, "ranked"] = candidate
        output.loc[batch.index, "guarded"] = np.where(advantage >= 0.03, candidate, batch[BASE])
        output.loc[batch.index, "top_three"] = np.take_along_axis(expert[batch.index], order[:, :3], axis=1).mean(axis=1)
        output.loc[batch.index, "selected_expert"] = np.array(MODELS_COLUMNS)[best]
        output.loc[batch.index, "predicted_gain"] = advantage
        audit.append((first, data.loc[known, "verified_at"].max(), int(known.sum())))
    return output, audit


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    pool = load_candidates()
    history = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    keys = ["station", "issued_at", "verified_at", "current", "observed"]
    evidence = pool.merge(history, on=keys, validate="one_to_one").sort_values("issued_at").reset_index(drop=True)
    if len(evidence) != len(pool):
        raise ValueError("Expert selector and reference windows differ")
    output, audit = replay(evidence)
    output["month"] = output.issued_at.dt.strftime("%Y-%m")
    rows = []
    for (site, month), frame in output.groupby(["station", "month"]):
        delta = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_warming", frame[delta.ge(1)]), ("rapid_cooling", frame[delta.le(-1)]),
        ]:
            for model in (BASE, "ranked", "guarded", "top_three"):
                miss = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), miss.sum(), miss.mean()))
    path = Path("artifacts/fmi-expert-selector")
    path.mkdir(parents=True, exist_ok=True)
    output.to_csv(path / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "training_windows"]).to_csv(
        path / "training.csv", index=False,
    )
    report = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    report.to_csv(path / "metrics.csv", index=False)
    print(report[report.month.eq("2023-03") & report.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
