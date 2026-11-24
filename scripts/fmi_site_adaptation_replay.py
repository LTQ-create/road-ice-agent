"""Adapt a regional multi-horizon model with each site's verified observations."""

from pathlib import Path

import numpy as np
import pandas as pd
import torch
from threadpoolctl import threadpool_limits

from fmi_multihorizon_replay import TRAIN_DAYS, normalize, targets, train_network
from fmi_regional_training_replay import material, read_regional_stations


def local_correction(features, residual, age, target_features):
    """Robust ridge adjustment to the regional model's final layer."""
    mean = features.mean(axis=0)
    scale = features.std(axis=0).clip(min=0.05)
    design = np.column_stack([np.ones(len(features)), ((features - mean) / scale).clip(-6, 6)])
    evaluate = np.column_stack([np.ones(len(target_features)), ((target_features - mean) / scale).clip(-6, 6)])
    recent = 0.4 + np.exp(-age / 14)
    penalty = 0.025 * recent.sum() * np.eye(design.shape[1])
    penalty[0, 0] *= 0.25
    coefficient = np.zeros(design.shape[1])
    for _ in range(6):
        deviation = np.abs(residual - design @ coefficient)
        weights = recent * (0.6 / deviation.clip(min=0.6))
        scaled = design.T * weights
        coefficient = np.linalg.solve(scaled @ design + penalty, scaled @ residual)
    return (evaluate @ coefficient).clip(-1.5, 1.5)


def replay(data, outcomes, reference):
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    selected = reference.merge(data.assign(row_id=data.index)[keys + ["row_id"]], on=keys, validate="one_to_one")
    if len(selected) != len(reference):
        raise ValueError("Different verification windows for site adaptation")
    features = data.drop(columns=[key for key in keys if key != "current"]).to_numpy(dtype=np.float32)
    forecasts = []
    audit = []
    for _, batch in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        known = data.verified_at.lt(first) & data.verified_at.ge(first - pd.Timedelta(days=TRAIN_DAYS))
        train, test = normalize(features[known], features[batch.row_id])
        train_verified = pd.DatetimeIndex(data.loc[known, "verified_at"])
        days = (first - train_verified).total_seconds().to_numpy() / 86400
        site_train = data.loc[known, "station"].to_numpy()
        truth = outcomes[known]
        weights = (0.5 + np.exp(-days / 25)).astype(np.float32)
        net = train_network(train, torch.from_numpy(truth), torch.from_numpy(weights), True)
        with torch.inference_mode():
            # Hidden features are frozen. Only their linear combination is
            # adapted against the target site's already verified outcomes.
            hidden_train = net[:-1](train).numpy()
            hidden_test = net[:-1](test).numpy()
            fit_train = net[-1](torch.from_numpy(hidden_train))[:, -1].numpy()
            fit_test = net(test)[:, -1].numpy()
        offset_long = np.zeros(len(batch))
        offset_short = np.zeros(len(batch))
        offset_daily = np.zeros(len(batch))
        sites = batch.station.to_numpy()
        residual_test = batch.observed.to_numpy() - batch.current.to_numpy() - fit_test
        issued_at = pd.DatetimeIndex(batch.issued_at)
        verified_at = pd.DatetimeIndex(batch.verified_at)
        for site in np.unique(sites):
            target = sites == site
            local = site_train == site
            for days_back, adjustment in ((60, offset_long), (21, offset_short)):
                recent_local = local & (days < days_back)
                if recent_local.sum() < 200:
                    continue
                adjustment[target] = local_correction(
                    hidden_train[recent_local], truth[recent_local, -1] - fit_train[recent_local],
                    days[recent_local], hidden_test[target],
                )
                audit.append((site, first, int(recent_local.sum()), f"weekly_{days_back}",
                              train_verified[recent_local].max()))
            for day in issued_at[target].normalize().unique():
                current_day = target & (issued_at.normalize() == day)
                start = issued_at[current_day].min()
                oldest = start - pd.Timedelta(days=21)
                earlier = local & (train_verified >= oldest)
                recent = target & (verified_at < start)
                verified = train_verified[earlier].append(verified_at[recent])
                if len(verified) < 200:
                    continue
                known_inputs = np.vstack([hidden_train[earlier], hidden_test[recent]])
                known_error = np.r_[truth[earlier, -1] - fit_train[earlier], residual_test[recent]]
                offset_daily[current_day] = local_correction(
                    known_inputs, known_error, (start - verified).total_seconds().to_numpy() / 86400,
                    hidden_test[current_day],
                )
                audit.append((site, start, len(verified), "daily_21", verified.max()))
        issued = batch.drop(columns="row_id").copy()
        fitted = issued.current + fit_test
        issued["unadapted_replay"] = (fitted + issued.conductive) / 2
        issued["local_60d_blend"] = (fitted + offset_long + issued.conductive) / 2
        issued["local_21d_blend"] = (fitted + offset_short + issued.conductive) / 2
        issued["local_daily_blend"] = (fitted + offset_daily + issued.conductive) / 2
        forecasts.append(issued)
        print(f"Station adaptation complete for forecast week {first.date()}", flush=True)
    return pd.concat(forecasts, ignore_index=True), audit


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = read_regional_stations(cache)
    data = material(cache, stations)
    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "month", "issued_at", "verified_at", "current", "observed",
                 "conductive", "multilead_blend"],
    )
    with threadpool_limits(limits=4):
        predictions, audit = replay(data, targets(data, stations), baseline)
    path = Path("artifacts/fmi-site-adaptation")
    path.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(path / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["station", "first_issue", "local_training_windows", "update", "last_verified"]
                 ).to_csv(path / "training.csv", index=False)
    rows = []
    for (site, month), part in predictions.groupby(["station", "month"]):
        change = part.observed - part.current
        for subset, group in [
            ("all", part), ("near_freezing", part[part.observed.abs().le(2)]),
            ("rapid_cooling", part[change.le(-1)]), ("rapid_warming", part[change.ge(1)]),
        ]:
            for model in ("multilead_blend", "unadapted_replay", "local_60d_blend",
                          "local_21d_blend", "local_daily_blend"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    scores = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    scores.to_csv(path / "metrics.csv", index=False)
    print(scores[scores.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
