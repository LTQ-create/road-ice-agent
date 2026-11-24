"""Hold out an RWIS site and test T+30 ice onset with same-site sensor proxies."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from fmi_solar_exposure import solar_position
from fmi_wind_advection_replay import offsets


CLEAR = {"Dry", "Trace Moisture", "Wet", "Chemical Wet", "Moist"}
HORIZON = pd.Timedelta(minutes=30)
MAX_GAP = pd.Timedelta(minutes=20)
FIXED_AGE = pd.Timedelta(minutes=20)
MOBILE_AGE = pd.Timedelta(minutes=30)
UPLOAD_DELAY = pd.Timedelta(seconds=5)
FIXED_DONORS = 4
COMMON = ["fixed_temp", "fixed_min30", "air", "dew_gap", "wind", "sun", "fixed_wet"]
VARIANTS = {
    "fixed": [],
    "mobile_temp": ["temp_update", "updated_min30", "mobile_age"],
    "surface_status": ["local_wet", "local_wet_age"],
    "both": ["temp_update", "updated_min30", "mobile_age", "local_wet", "local_wet_age"],
}


def load(cache, extra_paths=()):
    paths = sorted([*cache.glob("iem-surface-state-????-12-to-????-04.csv"),
                    *cache.glob("iem-icing-extra-????-12-to-????-04.csv"), *extra_paths])
    raw = pd.concat(pd.read_csv(path, parse_dates=["obtime"]) for path in paths)
    for field in ("tmpf", "dwpf", "tfs0"):
        temp = (raw[field] - 32) * 5 / 9
        raw[field] = temp.where(temp.between(-50, 60))
    raw["wet"] = raw.tfs0_text.ne("Dry").astype(float).where(raw.tfs0_text.isin(CLEAR))
    raw = raw.drop_duplicates(["station", "obtime"]).sort_values("obtime")
    geojson = json.loads((cache / "iem-ia-rwis.geojson").read_text(encoding="utf-8"))
    locations = {item["id"]: tuple(item["geometry"]["coordinates"][:2][::-1]) for item in geojson["features"]}
    return raw, locations


def sample(source, issue, fields, age, delay=pd.Timedelta(0)):
    readings = source[["obtime", *fields]].copy()
    readings["arrival"] = (readings.obtime + delay).astype("datetime64[us]")
    return pd.merge_asof(
        pd.DataFrame({"issued_at": issue.as_unit("us")}), readings, left_on="issued_at", right_on="arrival",
        direction="backward", tolerance=age - delay,
    )


def label_windows(trace, target_status="Ice", *, issue_delay=pd.Timedelta(0), competing_states=()):
    # Issue times come from assessments known to have an explicitly ice-free status.
    status = trace.tfs0_text.to_numpy(dtype=str, na_value="")
    ts = trace.obtime.to_numpy(dtype="datetime64[s]")
    clear_status = np.isin(status, list(CLEAR))
    competing = status == "Frost"
    if target_status != "Ice":
        competing |= status == "Ice"
    competing |= np.isin(status, competing_states)
    starts = np.flatnonzero(clear_status)
    issued = ts[starts] + np.timedelta64(int(issue_delay.total_seconds()), "s")
    deadlines = issued + np.timedelta64(int(HORIZON.total_seconds()), "s")
    stops = ts.searchsorted(deadlines, side="right")
    max_gap = np.timedelta64(int(MAX_GAP.total_seconds()), "s")
    rows = []
    for i, stop, as_of, deadline in zip(starts, stops, issued, deadlines):
        if stop == i + 1 or ts[i + 1] <= as_of:
            continue
        future = status[i + 1:stop]
        ice = np.flatnonzero(future == target_status)
        other = np.flatnonzero(competing[i + 1:stop])
        if len(ice):
            j = i + 1 + ice[0]
            # The observed transition needs a recent clear record. Reports such as
            # Ice Warning/Watch between the clear record and Ice remain ambiguous.
            clear = np.flatnonzero(clear_status[i:j])
            last_clear = ts[i + clear[-1]]
            if (len(other) and other[0] < ice[0]) or ts[j] - last_clear > max_gap:
                continue
            rows.append((as_of, deadline, 1, ts[j]))
        elif (clear_status[i + 1:stop].all()
              and ts[stop - 1] - as_of >= np.timedelta64(25, "m")
              and np.diff(ts[i:stop]).max() <= max_gap):
            rows.append((as_of, deadline, 0, pd.NaT))
    result = pd.DataFrame(rows, columns=["issued_at", "label_available_at", "ice", "first_ice_at"]).astype({
        "issued_at": "datetime64[s]",
        "label_available_at": "datetime64[s]",
        "ice": "int64",
        "first_ice_at": "datetime64[s]",
    })
    onsets = result.first_ice_at.dropna().drop_duplicates().sort_values()
    recurrence = onsets[onsets.diff().le(pd.Timedelta(hours=2))]
    return result.loc[~result.first_ice_at.isin(recurrence)].reset_index(drop=True)


def fixed_inputs(issue, target, donors, locations):
    distance = np.linalg.norm(offsets(locations[target], [locations[site] for site in donors]), axis=1)
    inverse = 1 / distance**2
    fields = ["tmpf", "dwpf", "sknt", "tfs0", "wet"]

    def estimates(times):
        values = np.stack([sample(trace, times, fields, FIXED_AGE)[fields].to_numpy()
                           for trace in donors.values()], axis=1)
        valid = np.isfinite(values)
        weight = inverse[None, :, None] * valid
        weight_total = weight.sum(axis=1)
        total = (np.nan_to_num(values) * weight).sum(axis=1)
        mean = np.divide(total, weight_total, out=np.full_like(total, np.nan), where=weight_total > 0)
        return pd.DataFrame(mean, columns=fields)

    now = estimates(issue)
    old = estimates(issue - HORIZON)
    # Approximate the next half hour from current thermal state, recent trend
    # and relaxation toward air temperature. No target pavement input here.
    trend = (now.tfs0 - old.tfs0).clip(-3, 3).fillna(0)
    tendency = 0.65 * trend + 0.35 * (now.tmpf - now.tfs0) * (1 - np.exp(-30 / 90))
    return now.rename(columns={"tmpf": "air", "tfs0": "fixed_temp", "wet": "fixed_wet", "sknt": "wind"}).assign(
        dew_gap=now.tmpf - now.dwpf, tendency30=tendency,
        fixed_min30=now.tfs0 + tendency.clip(upper=0),
    )


def donors_for(target, locations, traces, held_out):
    sites = [site for site in traces if site not in (target, held_out)]
    distances = np.linalg.norm(offsets(locations[target], [locations[site] for site in sites]), axis=1)
    ranked = sorted(zip(distances, sites))
    return {site: traces[site] for _, site in ranked[:FIXED_DONORS]}


def site_features(traces, target, locations, held_out, issue, *, local_thermal=False):
    """Build predictors for an explicit issue schedule without looking up outcomes."""
    trace = traces[target]
    donors = donors_for(target, locations, traces, held_out)
    fixed = fixed_inputs(issue, target, donors, locations)
    elevation, _, _ = solar_position(issue, *locations[target])
    # Deterministic reports at the first archived sample in each 15-min slot.
    # The station-provided condition proxies a camera with a 5-second delay.
    available_temp = trace.dropna(subset=["tfs0"]).copy()
    slot = available_temp.obtime.dt.floor("15min")
    passes = available_temp.loc[~slot.duplicated()].copy()
    rng = np.random.default_rng(sum(map(ord, target)))
    passes["tfs0"] += rng.normal(0, 0.35, len(passes))
    mobile_fields = ["tfs0"]
    if local_thermal:
        gap = passes.obtime.diff().dt.total_seconds() / 60
        passes["local_change30"] = (30 * passes.tfs0.diff() / gap).where(gap.between(5, 40))
        mobile_fields.append("local_change30")
    mobile = sample(passes, issue, mobile_fields, MOBILE_AGE, UPLOAD_DELAY)
    camera = sample(trace, issue, ["wet"], MOBILE_AGE, UPLOAD_DELAY)
    mobile_age = (mobile.issued_at - mobile.obtime).dt.total_seconds() / 60
    cam_age = (camera.issued_at - camera.obtime).dt.total_seconds() / 60
    # Evaluate the fixed estimate on the packet's actual sampling timestamp.
    sample_times = mobile.obtime.fillna(mobile.issued_at).sort_values(kind="stable")
    prior_at_sample = fixed_inputs(pd.DatetimeIndex(sample_times), target, donors, locations)
    prior_at_sample.index = sample_times.index
    prior_at_sample = prior_at_sample.reindex(fixed.index)
    update = 0.65 * (mobile.tfs0 - prior_at_sample.fixed_temp) * np.exp(-mobile_age / 90)
    current = fixed.fixed_temp + update
    fixed_future = fixed.fixed_temp + fixed.tendency30
    future = fixed_future + update * np.exp(-30 / 90)
    if not mobile_age.dropna().between(5 / 60, 30).all() or not cam_age.dropna().between(5 / 60, 30).all():
        raise ValueError("Observation was used before arrival or after expiry")
    inputs = fixed.drop(columns=["dwpf", "tendency30"]).assign(
        issued_at=issue, station=target, sun=elevation,
        temp_update=update, updated_min30=np.minimum(current, future), mobile_age=mobile_age,
        local_wet=camera.wet, local_wet_age=cam_age.where(camera.wet.notna()),
        mobile_at=mobile.obtime, surface_at=camera.obtime,
        fixed_t30=fixed_future, mobile_t30=future.fillna(fixed_future),
    )
    if local_thermal:
        inputs = inputs.assign(
            local_temp=mobile.tfs0,
            local_change30=mobile.local_change30,
            local_dew_gap=mobile.tfs0 - fixed.dwpf,
        )
    return inputs.dropna(subset=["fixed_temp", "air"])


def site_windows(traces, labels, target, locations, held_out):
    labeled = labels[target]
    if labeled.empty:
        return labeled
    issue = pd.DatetimeIndex(labeled.issued_at)
    predictors = site_features(traces, target, locations, held_out, issue)
    historical_temp = traces[target].set_index("obtime").tfs0
    labeled = labeled.assign(observed_t30=historical_temp.reindex(issue + HORIZON).to_numpy())
    return labeled.merge(predictors, on="issued_at", validate="one_to_one")


def fit_base_models(training):
    models = {}
    for name, extra in VARIANTS.items():
        # Each recipe sees the same forecast windows and verified outcomes.
        model = make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                              StandardScaler(), LogisticRegression(C=0.05, max_iter=1000))
        model.fit(training[COMMON + extra], training.ice)
        models[name] = model
    return models


def replay(traces, labels, locations, data, *, winters=None):
    forecasts, audit = [], []
    available = {site: frame for site, frame in data.groupby("station")}
    donors = {site: donors_for(site, locations, traces, site) for site in available}
    for site, local in data.groupby("station"):
        if winters is not None:
            local = local.loc[local.winter.isin(winters)]
            if local.empty:
                continue
        # The held-out site's series is also excluded from fixed inputs on training sites.
        others = pd.concat([
            site_windows(traces, labels, donor, locations, site) if site in donors[donor] else frame
            for donor, frame in available.items() if donor != site
        ], ignore_index=True)
        for winter, testing in local.groupby("winter"):
            if winter < 2022:
                continue
            period = f"winter_{winter}"
            training = others[others.label_available_at.lt(pd.Timestamp(f"{winter}-12-01"))]
            events = training.groupby("station").first_ice_at.nunique().sum()
            scored = events >= 5 and training.ice.nunique() == 2
            audit.append((site, period, len(training), int(events), training.label_available_at.max(),
                          len(testing), testing.first_ice_at.nunique(), testing.issued_at.min(), scored))
            if not scored:
                continue
            issued = testing[["station", "issued_at", "label_available_at", "ice", "first_ice_at",
                              "mobile_at", "surface_at", "temp_update", "local_wet"]].copy()
            issued["period"] = period
            issued["climatology"] = training.ice.mean()
            for name, model in fit_base_models(training).items():
                issued[name] = model.predict_proba(testing[COMMON + VARIANTS[name]])[:, 1]
            forecasts.append(issued)
        print(f"Finished spatial holdout {site}", flush=True)
    return forecasts, pd.DataFrame(audit, columns=[
        "station", "period", "training_windows", "training_events", "last_training_verification",
        "testing_windows", "testing_events", "first_test_issue", "scored",
    ])


def metrics(predictions):
    rows, events = [], []
    groups = [("pooled", predictions), *predictions.groupby("period")]
    for period, part in groups:
        observed = part.ice
        neg = part.loc[observed.eq(0)]
        positives = part.loc[observed.eq(1)]
        total_events = positives[["station", "first_ice_at"]].drop_duplicates().shape[0]
        if neg.empty:
            continue
        for name in VARIANTS:
            # Retrospective comparison at the same allowed false-alert window budget.
            budget = max(1, int(len(neg) * 0.01))
            cutoff = neg[name].nlargest(budget + 1).min()
            alerts = part[name].gt(cutoff)
            detected = part.loc[alerts & observed.eq(1)]
            hits = detected.groupby(["station", "first_ice_at"]).issued_at.min().rename("first_alert")
            leads = (hits.index.get_level_values("first_ice_at") - hits).dt.total_seconds() / 60
            for (site, stamp), lead in leads.items():
                events.append((period, name, site, stamp, lead))
            rows.append((period, name, len(part), int(observed.sum()), total_events, len(hits),
                         int((alerts & observed.eq(0)).sum()), len(neg), cutoff, leads.median(),
                         part[name].mean(), observed.mean(), brier_score_loss(observed, part[name]),
                         brier_score_loss(observed, part.climatology),
                         average_precision_score(observed, part[name]) if len(positives) else np.nan))
    return pd.DataFrame(rows, columns=[
        "period", "model", "windows", "positive_windows", "events", "events_alerted", "false_alert_windows",
        "negative_windows", "retrospective_threshold", "median_lead_min", "mean_probability", "event_window_rate",
        "brier", "climatology_brier", "average_precision",
    ]), pd.DataFrame(events, columns=["period", "model", "station", "first_ice_at", "lead_min"])


def relative_scores(predictions):
    scores = predictions[list(VARIANTS)].div(predictions.climatology, axis=0)
    has_temperature = predictions.temp_update.notna()
    has_status = predictions.local_wet.notna()
    scores["availability_switch"] = np.select(
        [has_temperature & has_status, has_temperature, has_status],
        [scores.both, scores.mobile_temp, scores.surface_status],
        default=scores.fixed,
    )
    if not np.isfinite(scores).all().all():
        raise ValueError("Non-finite scores after normalizing by training event rate")
    return scores


def forward_threshold_metrics(predictions):
    """Measure alert load when each threshold is fixed before the test winter."""
    scores = relative_scores(predictions)
    rows = []
    for period, testing in predictions.groupby("period"):
        first_issue = testing.issued_at.min()
        historical_negatives = predictions.ice.eq(0) & predictions.label_available_at.lt(first_issue)
        if not historical_negatives.any():
            continue
        positive = testing.ice.eq(1)
        actual_events = testing.loc[positive, ["station", "first_ice_at"]].drop_duplicates()
        for model in scores.columns:
            threshold = scores.loc[historical_negatives, model].quantile(0.99, interpolation="higher")
            test_scores = scores.loc[testing.index, model]
            alert = test_scores.gt(threshold)
            hits = testing.loc[alert & positive].groupby(["station", "first_ice_at"]).issued_at.min()
            lead_min = (hits.index.get_level_values("first_ice_at") - hits).dt.total_seconds() / 60
            rows.append((
                period, model, first_issue, int(historical_negatives.sum()), threshold, len(actual_events),
                len(hits), int((alert & ~positive).sum()), int((~positive).sum()), lead_min.median(),
                average_precision_score(positive, test_scores) if positive.any() else np.nan,
            ))
    return pd.DataFrame(rows, columns=[
        "period", "model", "threshold_frozen_before", "calibration_negative_windows",
        "threshold_relative_to_training_event_rate", "events", "events_alerted", "false_alert_windows",
        "negative_windows", "median_lead_min", "average_precision",
    ])


def temperature_diagnostic(data):
    available = data[data.winter.ge(2022)].dropna(subset=["observed_t30"])
    rows = []
    for station, part in [("pooled", available), *available.groupby("station")]:
        for label, selected in (("all", part), ("near_freezing", part[part.observed_t30.abs().le(2)])):
            base_error = (selected.fixed_t30 - selected.observed_t30).abs()
            mobile_error = (selected.mobile_t30 - selected.observed_t30).abs()
            rows.append((station, label, len(selected), selected.temp_update.notna().mean(),
                         base_error.mean(), mobile_error.mean(), base_error.gt(1).mean(), mobile_error.gt(1).mean()))
    return pd.DataFrame(rows, columns=[
        "station", "subset", "windows", "mobile_coverage", "fixed_mae_c", "mobile_mae_c",
        "fixed_outside_1c", "mobile_outside_1c",
    ])


def main():
    raw, locations = load(Path(".cache/finland-reference"))
    traces = {site: trace.reset_index(drop=True) for site, trace in raw.groupby("station")}
    labels = {site: label_windows(trace) for site, trace in traces.items()}
    frames = [site_windows(traces, labels, target, locations, target) for target in traces]
    data = pd.concat([frame for frame in frames if not frame.empty], ignore_index=True)
    data["winter"] = data.issued_at.dt.year - data.issued_at.dt.month.lt(12).astype(int)
    out = Path("artifacts/iem-icing-coverage")
    out.mkdir(parents=True, exist_ok=True)
    data.to_csv(out / "windows.csv.gz", index=False)
    coverage = data.groupby(["station", "winter"]).agg(windows=("ice", "size"), positives=("ice", "sum"),
                                                       events=("first_ice_at", "nunique"))
    print(coverage.to_string(), flush=True)
    coverage.to_csv(out / "coverage.csv")
    temperature_diagnostic(data).to_csv(out / "temperature_diagnostic.csv", index=False)
    forecasts, audit = replay(traces, labels, locations, data)
    audit.to_csv(out / "folds.csv", index=False)
    if forecasts:
        predictions = pd.concat(forecasts, ignore_index=True)
        predictions.to_csv(out / "predictions.csv", index=False)
        scores, events = metrics(predictions)
        scores.to_csv(out / "metrics.csv", index=False)
        events.to_csv(out / "alerts.csv", index=False)
        forward_threshold_metrics(predictions).to_csv(out / "forward-threshold-metrics.csv", index=False)
        print(scores.to_string(index=False), flush=True)
    else:
        print("No spatial and temporal holdout had at least five training ice events.", flush=True)


if __name__ == "__main__":
    main()
