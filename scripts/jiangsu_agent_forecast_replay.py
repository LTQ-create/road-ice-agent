"""Replay the archived 30-minute forecasts through the Agent inspection rules."""

import argparse
import json
import runpy
from pathlib import Path

import pandas as pd

from jiangsu_weather_refit import BASELINE, CANDIDATES, KEYS


ROOT = Path(__file__).resolve().parents[1]
PROTOTYPE = ROOT / "artifacts/路观冰哨_赛题2初赛/作品原型"
ACTIVE_MODEL = CANDIDATES[-1]


def snapshot(station, issue, target, current):
    return {
        "as_of": issue.isoformat(),
        "as_of_s": issue.timestamp(),
        "roads": [{"road_id": station}],
        "observations": [{
            "id": "heldout-temperature",
            "road_id": station,
            "observed_at": issue.isoformat(),
            "observed_at_s": issue.timestamp(),
            "surface_temperature_c": current,
            # Jiangsu measures temperature here. Wetness is a controlled replay input.
            "surface_wet": True,
            "source_kind": "fixed",
            "source_label": "历史站点路温与模拟湿润条件",
            "simulated": True,
        }],
    }, {
        "road_id": station,
        "issued_at": issue.isoformat(),
        "issued_at_s": issue.timestamp(),
        "target_at": target.isoformat(),
        "target_at_s": target.timestamp(),
        "simulated": True,
    }


def replay(predictions, evaluate):
    rows = []
    for station, issued, target, current, observed, baseline, candidate in predictions[
        ["station", "issued_at", "verified_at", "current", "observed", BASELINE, ACTIVE_MODEL]
    ].itertuples(index=False, name=None):
        payload, common_forecast = snapshot(station, issued, target, current)
        reference = evaluate(payload)
        risk_without_forecast = reference["risks"][0]["risk_level"]
        for model, temperature in [(BASELINE, baseline), (ACTIVE_MODEL, candidate)]:
            forecast = {**common_forecast, "model_id": model, "surface_temperature_c": temperature}
            assessment = evaluate({**payload, "surface_forecasts": [forecast]})
            risk = assessment["risks"][0]
            queued = any(task["kind"] == "check_before_freezing" for task in assessment["inspection_queue"])
            if risk["risk_level"] != risk_without_forecast or risk["evidence"] != reference["risks"][0]["evidence"]:
                raise ValueError("Forecast changed the measured risk or its evidence")
            if queued != risk["advance_check"] or queued != (temperature <= 0):
                raise ValueError("Advance check differs from the declared wet-road temperature rule")
            rows.append((station, model, observed <= 0, queued, assessment["rule_version"]))
    return pd.DataFrame(rows, columns=["station", "model", "reached_zero", "alert", "rule_version"])


def summarize(outcomes):
    summaries = []
    for station, frame in [("pooled", outcomes), *outcomes.groupby("station")]:
        for model, part in frame.groupby("model"):
            reached = part.reached_zero
            alert = part.alert
            summaries.append((station, model, len(part), int(reached.sum()), int((alert & reached).sum()),
                              int((alert & ~reached).sum())))
    return pd.DataFrame(summaries, columns=[
        "station", "model", "above_zero_at_issue", "at_or_below_zero_at_t30",
        "correctly_flagged_windows", "falsely_flagged_windows",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path,
                        default=ROOT / "artifacts/jiangsu-weather-refit-latest/predictions.csv")
    parser.add_argument("--rule", type=Path, default=PROTOTYPE / "backend/app/risk_engine.py")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/jiangsu-agent-forecast-replay")
    args = parser.parse_args()

    predictions = pd.read_csv(args.predictions, dtype={"winter": str}, parse_dates=KEYS[2:])
    if predictions.duplicated(KEYS).any():
        raise ValueError("Duplicate forecast windows")
    for name in ("issued_at", "verified_at"):
        predictions[name] = predictions[name].dt.tz_localize("Asia/Shanghai")
    if not predictions.verified_at.sub(predictions.issued_at).eq(pd.Timedelta(minutes=30)).all():
        raise ValueError("All forecast windows must have a 30-minute horizon")
    columns = ["current", "observed", BASELINE, ACTIVE_MODEL]
    if predictions[columns].isna().any().any():
        raise ValueError("Incomplete comparison windows")

    eligible = predictions.loc[predictions.current.gt(0)]
    if eligible.empty:
        raise ValueError("The evaluation needs windows with above-zero current road temperature")
    outcomes = replay(eligible, runpy.run_path(str(args.rule))["main"])
    result = summarize(outcomes)
    args.output.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.output / "metrics.csv", index=False)
    (args.output / "run.json").write_text(json.dumps({
        "predictions_file": str(args.predictions.resolve()),
        "rule_version": outcomes.rule_version.unique().item(),
        "target": "Measured road-surface temperature at or below 0 C after 30 minutes.",
        "wetness": "Set true in both variants to isolate the temperature trigger.",
        "workload_unit": "Overlapping forecast windows. These are neither ice-event labels nor dispatches.",
        "scored_windows_per_model": len(eligible),
    }, indent=2) + "\n", encoding="utf-8")
    print(result.to_string(index=False))


if __name__ == "__main__":
    main()
