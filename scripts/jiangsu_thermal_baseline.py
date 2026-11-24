"""Reproduce a 30-minute road-surface temperature hindcast using Zenodo 20794320.

Requires pandas, numpy, scipy and matplotlib. Results are written to --output.
"""

import argparse
import json
import re
from pathlib import Path
from zipfile import ZipFile

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.optimize import least_squares
from scipy.signal import lfilter


STEP = pd.Timedelta(minutes=5)
LEAD = 6
WARMUP = 12
RAW_FILE = re.compile(r"(M\d+)_(\d{4}-\d{4})\.csv")


def load_archive(archive):
    series = {}
    audit = []
    with ZipFile(archive) as bundle:
        for filename in sorted(bundle.namelist()):
            match = RAW_FILE.fullmatch(Path(filename).name)
            if not match:
                continue
            station, winter = match.groups()
            with bundle.open(filename) as source:
                raw = pd.read_csv(source)
            raw = raw.rename(columns={"Temperature": "AT", "TemperatureA": "RST"})
            times = pd.to_datetime(raw["Date_Time"], format="mixed")
            if times.duplicated().any():
                raise ValueError(f"Duplicate timestamps in {filename}")
            data = raw[["AT", "RST"]].apply(pd.to_numeric, errors="coerce")
            data.index = pd.DatetimeIndex(times, name="time")
            data = data.sort_index()
            valid = data.AT.between(-40, 50) & data.RST.between(-40, 50)
            accepted = data.loc[valid]
            series[station, winter] = accepted
            audit.append({
                "station": station,
                "winter": winter,
                "start": data.index.min(),
                "end": data.index.max(),
                "rows": len(data),
                "usable_rows": len(accepted),
                "five_minute_intervals": int((data.index.to_series().diff() == STEP).sum()),
                "missing_grid_slots": len(pd.date_range(data.index.min(), data.index.max(), freq=STEP)) - len(data),
            })
    return series, pd.DataFrame(audit)


def windows(data, *, min_rows=WARMUP + LEAD + 1):
    starts = data.index.to_series().diff().ne(STEP).cumsum()
    return [part for _, part in data.groupby(starts) if len(part) >= min_rows]


def predict(blocks, parameters):
    air_exchange, ground_exchange, deep_response = parameters
    for block in blocks:
        depth_driver = block.RST.to_numpy()
        deep_now, _ = lfilter(
            [deep_response], [1, -(1 - deep_response)], depth_driver,
            zi=[(1 - deep_response) * depth_driver[0]],
        )
        origins = slice(WARMUP, -LEAD)
        issue_air = block.issue_air.to_numpy()[origins]
        surface = depth_driver[origins].copy()
        deep = deep_now[origins].copy()
        for _ in range(LEAD):
            previous = surface
            surface = previous + air_exchange * (issue_air - previous) + ground_exchange * (deep - previous)
            deep = deep + deep_response * (previous - deep)
        yield surface


def fit(blocks):
    if not blocks:
        raise ValueError("No continuous 5-minute training windows")
    truth = np.concatenate([part.truth.to_numpy()[WARMUP + LEAD:] for part in blocks])

    def residuals(parameters):
        return np.concatenate(list(predict(blocks, parameters))) - truth

    # Exchange fractions apply per 5-minute step and keep surface updates stable.
    result = least_squares(residuals, [0.06, 0.08, 0.05], bounds=([0, 0, 0.001], [0.45, 0.45, 0.5]))
    if not result.success:
        raise RuntimeError(result.message)
    return result.x


def evaluation(blocks, parameters):
    rows = []
    for block, prediction in zip(blocks, predict(blocks, parameters), strict=True):
        rows.append(pd.DataFrame({
            "issued_at": block.index[WARMUP:-LEAD],
            "verified_at": block.index[WARMUP + LEAD:],
            "observed": block.truth.to_numpy()[WARMUP + LEAD:],
            "persistence": block.RST.to_numpy()[WARMUP:-LEAD],
            "thermal": prediction,
        }))
    if not rows:
        raise ValueError("No continuous 5-minute evaluation windows")
    return pd.concat(rows, ignore_index=True)


def score(case, frame):
    near = frame.observed.abs() <= 2
    rows = []
    for subset, sample in [("all", frame), ("observed_within_2C_of_freezing", frame[near])]:
        for model in ["persistence", "thermal"]:
            error = sample[model] - sample.observed
            rows.append({
                "case": case,
                "subset": subset,
                "model": model,
                "windows": len(sample),
                "mae_c": error.abs().mean(),
                "bias_c": error.mean(),
            })
    return rows


def plot(frame, destination):
    # Choose by observed freeze proximity, independent of the models' errors.
    dates = frame.verified_at.dt.normalize()
    counts = frame.observed.abs().le(2).groupby(dates).sum()
    day = counts.idxmax()
    day_frame = frame.loc[dates == day]
    fig, axis = plt.subplots(figsize=(10, 4.5), layout="constrained")
    for key, title, color in [
        ("observed", "Observed pavement", "#142534"),
        ("persistence", "30 min persistence", "#ad572b"),
        ("thermal", "30 min thermal model", "#117b73"),
    ]:
        trace = day_frame.set_index("verified_at")[key].asfreq(STEP)
        axis.plot(trace.index, trace, label=title, color=color)
    axis.axhline(0, color="#82909c", linestyle=":", linewidth=1)
    axis.set(
        title=f"M9393 | {day.date()} | held-out winter",
        ylabel="Road surface temperature (°C)",
        xlabel="Verification time (archive local clock)",
    )
    axis.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    axis.grid(axis="y", alpha=0.22)
    axis.legend(frameon=False)
    fig.savefig(destination, dpi=170)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    series, audit = load_archive(args.archive)
    audit.to_csv(args.output / "data-audit.csv", index=False)

    donor = "M9393"
    target = "M9474"
    test_winter = "2312-2402"
    training = []
    for (station, winter), frame in series.items():
        if station == donor and winter < test_winter:
            training.extend(windows(frame.assign(issue_air=frame.AT, truth=frame.RST)))
    parameters = fit(training)
    fixed = series[donor, test_winter]
    single = evaluation(windows(fixed.assign(issue_air=fixed.AT, truth=fixed.RST)), parameters)

    receiver = series[target, test_winter]
    paired = fixed[["RST"]].join(receiver[["AT", "RST"]].rename(
        columns={"AT": "issue_air", "RST": "truth"},
    ), how="inner")
    transferred = evaluation(windows(paired), parameters)
    single.to_csv(args.output / "m9393-predictions.csv", index=False)
    transferred.to_csv(args.output / "m9474-transfer-predictions.csv", index=False)
    metrics = pd.DataFrame(score("M9393_fixed", single) + score("M9393_to_M9474", transferred))
    metrics.to_csv(args.output / "metrics.csv", index=False)
    plot(single, args.output / "m9393-hindcast.png")
    manifest = {
        "source": "https://zenodo.org/records/20794320",
        "lead_minutes": LEAD * 5,
        "test_winter": test_winter,
        "parameters_per_5_minutes": dict(zip(
            ("air_exchange", "ground_exchange", "deep_response"), parameters.tolist(), strict=True,
        )),
        "temperature_forcing": "hold air temperature observed at issue time constant",
        "transfer_initial_state": "M9393 pavement history; M9474 air at issue time; no M9474 pavement in model",
        "evaluation": "continuous complete-data windows with 60 min history and 30 min follow-up",
    }
    (args.output / "run.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(metrics.to_string(index=False, float_format=lambda value: f"{value:.4f}"))


if __name__ == "__main__":
    main()
