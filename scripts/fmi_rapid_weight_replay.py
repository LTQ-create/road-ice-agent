"""Test whether upweighting verified rapid changes improves the fixed T+30 blend."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from fmi_multihorizon_replay import TRAIN_DAYS, fit_network, normalize, targets
from fmi_regional_training_replay import material, read_regional_stations


def replay(data, outcomes, baseline, include_autumn=False):
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    selected = baseline.merge(
        data.assign(row_id=data.index)[keys + ["row_id"]], on=keys, validate="one_to_one",
    )
    if len(selected) != len(baseline):
        raise ValueError("Original T+30 windows did not match")
    inputs = data.drop(columns=[key for key in keys if key != "current"]).to_numpy(dtype=np.float32)
    autumn = data.issued_at.dt.month.eq(10) & data.mean_shortwave.ge(100)
    rows = []
    audit = []
    for _, batch in selected.sort_values("issued_at").groupby(selected.issued_at.dt.to_period("W")):
        first = batch.issued_at.min()
        recent = data.verified_at.ge(first - pd.Timedelta(days=TRAIN_DAYS))
        extra = autumn & ~recent if include_autumn else pd.Series(False, index=data.index)
        mask = data.verified_at.lt(first) & (recent | extra)
        train, test = normalize(inputs[mask], inputs[batch.row_id])
        observed = torch.from_numpy(outcomes[mask])
        rapid = observed[:, -1].abs().ge(1)
        age = (first - data.loc[mask, "verified_at"]).dt.total_seconds() / 86400
        weight_values = (0.5 + np.exp(-age / 25)).to_numpy(dtype=np.float32, copy=True)
        if include_autumn:
            weight_values[extra[mask].to_numpy()] = 0.65
        recency = torch.from_numpy(weight_values)
        issued = batch.drop(columns="row_id").copy()
        for factor in ((2,) if include_autumn else (2, 4)):
            weighted = recency * (1 + (factor - 1) * rapid)
            weighted *= recency.mean() / weighted.mean()
            learned = issued.current + fit_network(train, test, observed, weighted, True)
            issued[f"rapid_{factor}x_blend"] = (learned + issued.conductive) / 2
        rows.append(issued)
        audit.append((first, data.loc[mask, "verified_at"].max(), int(mask.sum()),
                      int(rapid.sum()), int((mask & extra).sum())))
        print(f"Completed forecast week {first.date()}: {int(rapid.sum()):,} verified rapid cases", flush=True)
    return pd.concat(rows, ignore_index=True), audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-autumn", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = read_regional_stations(cache)
    archives = None
    if args.include_autumn:
        archives = [cache / "atm_forecast_October_2022.txt"]
        archives += [cache / f"atm_forecast_{month}_2023.txt" for month in ("February", "March")]
    data = material(cache, stations, archives)
    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at", "verified_at"],
        usecols=["station", "month", "issued_at", "verified_at", "observed", "current",
                 "conductive", "multilead_blend"],
    )
    prediction, audit = replay(data, targets(data, stations), baseline, args.include_autumn)
    out = Path("artifacts/fmi-rapid-weight-autumn" if args.include_autumn else "artifacts/fmi-rapid-weight")
    out.mkdir(parents=True, exist_ok=True)
    prediction.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "train_windows", "rapid_training_windows",
                                "autumn_training_windows"]
                 ).to_csv(out / "training.csv", index=False)
    models = ["multilead_blend", "rapid_2x_blend"]
    if not args.include_autumn:
        models.append("rapid_4x_blend")
    results = []
    for (station, month), frame in prediction.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
            ("nonrapid", frame[change.abs().lt(1)]),
        ]:
            for model in models:
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                results.append((station, month, subset, model, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(results, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
