"""Calibrate how far ahead nearby temperature changes lead a target road sensor."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_close_station_replay import NEARBY
from fmi_native_timestamps import read_stations, sample_at
from fmi_regional_training_replay import read_regional_stations
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import replay, trajectory


BASE = "multilead_blend"
LAGS = np.arange(0, 26, 5)


def donor_pulse(records, issued):
    # Estimate how much the road-air gap changed in the latest ten minutes.
    # Every neighbor reading has at least a minute for ingestion.
    spans = np.arange(0, 36, 5)
    traces = []
    for minutes in spans:
        known = sample_at(records, issued - pd.Timedelta(minutes=int(minutes) + 1), backward=True)
        traces.append((known.road - known.air).to_numpy())
    traces = np.column_stack(traces)
    return traces[:, :-2] - traces[:, 2:]


def target_changes(raw, frame, issue):
    measured = [frame.current.to_numpy()]
    for minutes in LAGS[1:]:
        measured.append(sample_at(raw, issue + pd.Timedelta(minutes=int(minutes))).road.to_numpy())
    measured.append(frame.observed.to_numpy())
    planned = (frame[BASE] - frame.current).to_numpy() / len(LAGS)
    return np.diff(np.column_stack(measured), axis=1) - planned[:, None]


def best_lead(pulse, change):
    # Positive correlation is required for propagation of the same signed
    # warming or cooling tendency.
    score = np.full(len(LAGS), -1.0)
    for number, response in enumerate(change.T):
        valid = np.isfinite(pulse) & np.isfinite(response)
        x, y = pulse[valid], response[valid]
        if len(x) >= 200 and x.std() > 0 and y.std() > 0:
            score[number] = np.corrcoef(x, y)[0, 1]
    position = int(score.argmax())
    return position, score[position]


def lead_features(data, regional):
    forecasts = []
    audit = []
    for station, base in data.groupby("station"):
        frame = base.sort_values("issued_at").reset_index(drop=True)
        when = pd.DatetimeIndex(frame.issued_at)
        y = target_changes(regional[station], frame, when)
        sunny = frame.mean_shortwave.ge(100)
        for donor in NEARBY[station]:
            pulse = donor_pulse(regional[donor], when)
            frame[f"synchronous_{donor}"] = pulse[:, 0]
            frame[f"lead_adjusted_{donor}"] = np.nan
            # For an estimated lead j, signals at ages j..0 correspond
            # to the part of the future interval already seen upstream.
            for (_, daylight), batch in frame.groupby([frame.issued_at.dt.to_period("W"), sunny]):
                issue = batch.issued_at.min()
                known = frame.verified_at.lt(issue) & sunny.eq(daylight)
                lead, strength = best_lead(pulse[known, 0], y[known, :])
                if strength < 0.05:
                    continue
                signals = pulse[batch.index, :lead + 1]
                weighted = pd.DataFrame(signals).sum(axis=1, min_count=lead + 1).to_numpy()
                frame.loc[batch.index, f"lead_adjusted_{donor}"] = weighted * strength
                audit.append((station, donor, issue, bool(daylight), int(LAGS[lead]), strength,
                              int(known.sum()), frame.loc[known, "verified_at"].max()))
        forecasts.append(frame)
    return pd.concat(forecasts, ignore_index=True).sort_values("issued_at"), audit


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    initial = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    base = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASE],
    )
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    matched = initial.merge(base, on=keys, validate="one_to_one").sort_values("issued_at")
    if len(matched) != len(base):
        raise ValueError("Different forecast windows in the temporal alignment trial")
    enriched, audit = lead_features(matched, read_regional_stations(cache))
    synchronous = enriched.drop(columns=[c for c in enriched if c.startswith("lead_adjusted_")])
    predictions = matched[keys + ["month", BASE]].copy()
    models = {"control": matched, "synchronous": synchronous, "lead_adjusted": enriched}
    for name, inputs in models.items():
        issued = replay(inputs, xgb, diagnostic_leads=(), baseline=BASE)
        predictions = predictions.merge(
            issued[keys + ["causal_trajectory"]].rename(columns={"causal_trajectory": name}),
            on=keys, validate="one_to_one",
        )
    out = Path("artifacts/fmi-neighbor-lead")
    out.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out / "predictions.csv", index=False)
    pd.DataFrame(audit, columns=[
        "station", "donor", "first_issue", "high_shortwave", "lead_minutes", "correlation",
        "training_windows", "last_verified",
    ]).to_csv(out / "lead-calibration.csv", index=False)
    rows = []
    for (site, month), group in predictions.groupby(["station", "month"]):
        change = group.observed - group.current
        for subset, frame in [
            ("all", group), ("near_freezing", group[group.observed.abs().le(2)]),
            ("rapid_warming", group[change.ge(1)]), ("rapid_cooling", group[change.le(-1)]),
        ]:
            for model in (BASE, *models):
                misses = frame[model].sub(frame.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(frame), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
