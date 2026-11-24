"""Compare a fixed half blend with a causal risk-dependent blend."""

from pathlib import Path

import numpy as np
import pandas as pd


WEIGHTS = np.linspace(0, 1, 5)


def adaptive_weights(frame):
    corrections = frame.multilead_net - frame.conductive
    errors = frame.observed - frame.conductive
    expected_error = np.abs(errors.to_numpy()[:, None] - corrections.to_numpy()[:, None] * WEIGHTS)
    miss_cost = (expected_error > 1 + 1e-10) + 0.1 * np.minimum(expected_error, 3)
    return pd.DataFrame(miss_cost, index=frame.index)


def replay(frame):
    cost = adaptive_weights(frame)
    result = frame.copy()
    result["learned_weight"] = 0.5
    result["causal_risk_blend"] = result.multilead_blend
    grouped = frame.groupby(["station", frame.issued_at.dt.to_period("W"), "high_risk"])
    for (site, _, high_risk), block in grouped:
        first = block.issued_at.min()
        known = frame[frame.verified_at.lt(first)
                      & frame.verified_at.ge(first - pd.Timedelta(days=35))
                      & frame.high_risk.eq(high_risk)]
        if len(known) < 100:
            continue
        same_site = known.station.eq(site)
        # Pool nearby stations as regularization, with the target station
        # carrying the majority of the evidence once enough errors accrue.
        weights = np.where(same_site, 1.0, 0.20)
        average = np.average(cost.loc[known.index], weights=weights, axis=0)
        preference = 0.01 * np.square(WEIGHTS - 0.5)
        blend = WEIGHTS[(average + preference).argmin()]
        result.loc[block.index, "learned_weight"] = blend
        result.loc[block.index, "causal_risk_blend"] = block.conductive + blend * (
            block.multilead_net - block.conductive
        )
    return result


def main():
    a = Path("artifacts")
    baseline = pd.read_csv(a / "fmi-multihorizon" / "predictions.csv", parse_dates=["issued_at", "verified_at"])
    risks = pd.read_csv(a / "fmi-tolerance-replay" / "predictions.csv",
                        usecols=["station", "issued_at", "miss_risk"], parse_dates=["issued_at"])
    matched = baseline.merge(risks, on=["station", "issued_at"], validate="one_to_one")
    if len(matched) != len(baseline):
        raise ValueError("Risk labels did not align with forecasts")
    results = replay(matched.assign(
        high_risk=matched.miss_risk.ge(0.10),
        single_lead_blend=(matched.single_lead_net + matched.conductive) / 2,
    ))
    rows = []
    for (site, month), group in results.groupby(["station", "month"]):
        change = group.observed - group.current
        for subset, frame in [
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("high_risk_at_issue", group[group.high_risk]),
            ("rapid_cooling", group[change.le(-1)]), ("rapid_warming", group[change.ge(1)]),
        ]:
            for model in ("conductive", "single_lead_blend", "multilead_blend", "causal_risk_blend"):
                misses = frame[model].sub(frame.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(frame), misses.sum(), misses.mean()))
    out = a / "fmi-multihorizon-blend"
    out.mkdir(parents=True, exist_ok=True)
    results.to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.subset.isin(["all", "near_freezing"])].pivot(
        index=["station", "month", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
