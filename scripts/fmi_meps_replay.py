"""Compare radiation- and cloud-aware T+30 corrections on the same FMI windows."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from fmi_horizon_benchmark import BEARINGS
from fmi_native_timestamps import read_stations
from fmi_solar_exposure import solar_position
from fmi_tolerance_replay import prepare
from fmi_trajectory_replay import trajectory
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


PUBLISH_LAG = pd.Timedelta(hours=3)
INPUT_FIELDS = ("direct_normal", "downwelling_shortwave", "cloud", "low_cloud")
BASELINE = "multilead_blend"


def project_meps(rows, product, horizon, location):
    issued = pd.DatetimeIndex(rows.issued_at)
    # Fluxes represent means in the previous model hour. Cloud amount is instant.
    time_ns = pd.DatetimeIndex(product.valid_hour).as_unit("ns").asi8
    flux_centers = time_ns - pd.Timedelta(minutes=30).value
    view = np.square(np.cos(np.deg2rad(horizon))).mean()
    samples = []
    for lead in (0, 15, 30):
        target = issued + pd.Timedelta(minutes=lead)
        size = target.as_unit("ns").asi8
        values = np.column_stack([
            np.interp(size, flux_centers if index < 2 else time_ns, product[name], left=np.nan, right=np.nan)
            for index, name in enumerate(INPUT_FIELDS)
        ])
        elevation, east, north = solar_position(target, *location)
        elevation = np.asarray(elevation)
        azimuth = np.rad2deg(np.arctan2(east, north)) % 360
        opening = np.clip(elevation - np.interp(azimuth, BEARINGS, horizon, period=360) + 0.5, 0, 1)
        horizontal = values[:, 0] * np.maximum(np.sin(np.deg2rad(elevation)), 0)
        direct = np.minimum(horizontal, values[:, 1])
        local = direct * opening + (values[:, 1] - direct) * view
        samples.append(np.column_stack([values, local]))
    start, middle, end = samples
    mean = (start + 2 * middle + end) / 4
    result = pd.DataFrame(mean, columns=[
        "meps_dni", "meps_ghi", "meps_cloud", "meps_low_cloud", "meps_local",
    ], index=rows.index)
    result["meps_local_change"] = end[:, -1] - start[:, -1]
    result["meps_cloud_change"] = end[:, 2] - start[:, 2]
    return result


def weather_inputs(data, archive, horizons):
    matched = []
    for site, frame in data.groupby("station"):
        products = archive[archive.station.eq(site)]
        runs = pd.DatetimeIndex(products.meps_run.unique()).sort_values()
        windows = frame.sort_values("issued_at")
        # The public archive records model initialization, so delay acceptance
        # until three hours after it as a conservative publication assumption.
        eligible = pd.merge_asof(
            windows, pd.DataFrame({"meps_run": runs, "available_at": runs + PUBLISH_LAG}),
            left_on="issued_at", right_on="available_at", direction="backward",
            tolerance=pd.Timedelta(hours=6) - pd.Timedelta(seconds=1),
        )
        projected = []
        for run, group in eligible.dropna(subset=["meps_run"]).groupby("meps_run"):
            product = products[products.meps_run.eq(run)].sort_values("valid_hour")
            projected.append(project_meps(
                group, product, horizons[site].to_numpy(), FMI_LOCATIONS[site],
            ))
        fields = pd.concat(projected).sort_index()
        eligible = eligible.join(fields, validate="one_to_one")
        eligible["meps_relative_ghi"] = eligible.meps_ghi - eligible.mean_shortwave
        matched.append(eligible)
    return pd.concat(matched, ignore_index=True).sort_values("issued_at")


def replay(data, xgb):
    withheld = {
        "station", "month", "issued_at", "verified_at", "observed", "exposure",
        "weather_available", "meps_run", "available_at", "mapped", "weather",
        "thermal_memory", "position_ensemble", BASELINE,
    }
    common = [field for field in data if field not in withheld and not field.startswith("meps_")]
    enriched = common + [field for field in data if field.startswith("meps_") and field != "meps_run"]
    candidates = {"control": common, "meps_corrected": enriched}
    params = {
        "objective": "reg:absoluteerror", "base_score": 0.0, "tree_method": "hist",
        "max_depth": 4, "min_child_weight": 45, "eta": 0.045, "lambda": 12, "nthread": 3, "seed": 0,
    }
    result = []
    for _, block in data.groupby(data.issued_at.dt.to_period("W")):
        start = block.issued_at.min()
        training = data[data.verified_at.lt(start)]
        issued = block[["station", "month", "issued_at", "verified_at", "observed", "current",
                        BASELINE, "meps_run", "available_at", "mean_shortwave", "meps_ghi",
                        "meps_dni", "meps_cloud", "meps_local"]].copy()
        for model, features in candidates.items():
            issued[model] = block[BASELINE]
            if len(training) < 500:
                continue
            days = (start - training.verified_at).dt.total_seconds() / 86400
            matrix = xgb.DMatrix(training[features], label=training.observed - training[BASELINE],
                                 weight=0.5 + np.exp(-days / 18), nthread=3)
            fit = xgb.train(params, matrix, num_boost_round=95)
            issued[model] += fit.predict(xgb.DMatrix(block[features], nthread=3))
        result.append(issued)
    return pd.concat(result, ignore_index=True)


def shortwave_diagnostic(issued):
    # Satellite flux is used here as a retrospective comparison only. It
    # never appears in the train or forecast input columns.
    satellite = pd.read_csv(
        "artifacts/fmi-satellite-diagnostic/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"],
        usecols=["station", "issued_at", "satellite_shortwave"],
    )
    data = issued.merge(satellite, on=["station", "issued_at"], validate="one_to_one")
    usable = data.month.eq("2023-03") & data.satellite_shortwave.gt(50)
    data = data.loc[usable].dropna(subset=["mean_shortwave", "meps_ghi"])
    rows = []
    for site, group in data.groupby("station"):
        for model in ("mean_shortwave", "meps_ghi"):
            error = group[model] - group.satellite_shortwave
            rows.append((site, model, len(error), error.abs().mean(), error.mean()))
    return pd.DataFrame(rows, columns=["station", "source", "windows", "mae_w_m2", "bias_w_m2"])


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "model-deps"))
    import xgboost as xgb

    archive = pd.read_csv(cache / "meps-feb19-march-2023.csv", dtype={"station": str},
                          parse_dates=["meps_run", "valid_hour"])
    reference = pd.read_csv(
        "artifacts/fmi-multihorizon/predictions.csv", dtype={"station": str},
        parse_dates=["issued_at", "verified_at"],
        usecols=["station", "issued_at", "verified_at", "observed", "current", BASELINE],
    )
    original = trajectory(prepare(), read_stations(cache / "RWS_first8MiB.txt.part"), diagnostic_leads=())
    keys = ["station", "issued_at", "verified_at", "observed", "current"]
    data = original.merge(reference, on=keys, validate="one_to_one")
    if len(data) != len(reference):
        raise ValueError("Modified input no longer matches historical windows")
    horizons = pd.read_csv("artifacts/fmi-horizon-benchmark/horizons.csv")
    issued = replay(weather_inputs(data, archive, horizons), xgb)
    out = Path("artifacts/fmi-meps-replay")
    out.mkdir(parents=True, exist_ok=True)
    issued.to_csv(out / "predictions.csv", index=False)
    rows = []
    for (site, month), frame in issued.groupby(["station", "month"]):
        change = frame.observed - frame.current
        for subset, group in [
            ("all", frame), ("near_freezing", frame[frame.observed.abs().le(2)]),
            ("rapid_cooling", frame[change.le(-1)]), ("rapid_warming", frame[change.ge(1)]),
        ]:
            for model in (BASELINE, "control", "meps_corrected"):
                misses = group[model].sub(group.observed).abs().gt(1 + 1e-10)
                rows.append((site, month, subset, model, len(group), misses.sum(), misses.mean()))
    metrics = pd.DataFrame(rows, columns=[
        "station", "month", "subset", "model", "windows", "misses", "outside_1c",
    ])
    metrics.to_csv(out / "metrics.csv", index=False)
    shortwave_diagnostic(issued).to_csv(out / "shortwave-diagnostic.csv", index=False)
    print(metrics[metrics.month.eq("2023-03")].pivot(
        index=["station", "subset"], columns="model", values="outside_1c",
    ).mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
