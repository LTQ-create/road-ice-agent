"""Train the T+30 head against the one-degree tolerance as well as temperature error."""

from pathlib import Path

import pandas as pd
import torch

from fmi_multihorizon_replay import replay, targets
from fmi_regional_training_replay import material, read_regional_stations


BASE = "multilead_blend"
TOLERANCE = 1.0
SMOOTHING = 0.20


def tolerance_loss(predicted, observed, huber):
    residual = predicted - observed
    outside = (
        torch.sigmoid((residual - TOLERANCE) / SMOOTHING)
        + torch.sigmoid((-residual - TOLERANCE) / SMOOTHING)
    )
    # Keep a useful gradient on large misses where the coverage term saturates.
    return 0.40 * huber + outside


def main():
    torch.set_num_threads(4)
    cache = Path(".cache/finland-reference")
    stations = read_regional_stations(cache)
    data = material(cache, stations)
    observed = targets(data, stations)
    baseline = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
    ).rename(columns={BASE: "baseline_blend", "multilead_net": "baseline_net"})

    result, audit = replay(data, observed, baseline, include_single=False, final_loss=tolerance_loss)
    result = result.rename(columns={BASE: "tolerance_blend", "multilead_net": "tolerance_net"})
    out = Path("artifacts/fmi-multihorizon-tolerance")
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=["first_issue", "last_verified", "training_windows"]).to_csv(
        out / "training.csv", index=False,
    )

    rows = []
    for (site, month), batch in result.groupby(["station", "month"]):
        delta = batch.observed - batch.current
        for subset, part in (
            ("all", batch), ("near_freezing", batch[batch.observed.abs().le(2)]),
            ("rapid_warming", batch[delta.ge(1)]), ("rapid_cooling", batch[delta.le(-1)]),
        ):
            for model in ("baseline_net", "baseline_blend", "tolerance_net", "tolerance_blend"):
                error = part[model].sub(part.observed)
                misses = error.abs().gt(TOLERANCE + 1e-10)
                rows.append((site, month, subset, model, len(part), misses.sum(), misses.mean(),
                             error.abs().mean(), error.pow(2).mean() ** 0.5))
    metrics = pd.DataFrame(rows, columns=["station", "month", "subset", "model", "windows", "misses",
                                         "outside_1c", "mae_c", "rmse_c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03") & metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
