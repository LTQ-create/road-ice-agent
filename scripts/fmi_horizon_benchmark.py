"""Test whether mapped terrain and canopy improve native FMI T+30 forecasts."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd
from PIL import Image
from threadpoolctl import threadpool_limits

from fmi_solar_exposure import prepare_weather_windows, solar_position
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS, weekly_refit


MAPS = {
    "100002": ("L4132C", 2020),
    "100003": ("L4133A", 2020),
    "100004": ("L4114F", 2021),
    "100005": ("L4134E", 2020),
}
BEARINGS = np.arange(360)


def sample_tiff(path, eastings, northings):
    with Image.open(path) as image:
        x_scale, y_scale, _ = image.tag_v2[33550]
        _, _, _, left, top, _ = image.tag_v2[33922]
        column = np.floor((eastings - left) / x_scale).astype(int)
        row = np.floor((top - northings) / y_scale).astype(int)
        if column.min() < 0 or row.min() < 0 or column.max() >= image.width or row.max() >= image.height:
            raise ValueError(f"Sampling crosses the edge of {path}")
        x0, y0 = column.min(), row.min()
        crop = np.asarray(image.crop((x0, y0, column.max() + 1, row.max() + 1)))
    values = crop[row - y0, column - x0]
    if not np.isfinite(values).all() or (values == -9999).any():
        raise ValueError(f"Missing elevation pixels in {path}")
    return values


def make_horizon(cache, site, coordinates, offset=(0, 0)):
    latitude, longitude = FMI_LOCATIONS[site]
    # Estimate meridian convergence by projecting a point due north.
    origin = coordinates.from_wgs84(latitude, longitude)
    true_north = coordinates.from_wgs84(latitude + 0.01, longitude)
    convergence = np.arctan2(true_north.x - origin.x, true_north.y - origin.y)
    x, y = origin.x + offset[0], origin.y + offset[1]
    # The same search radius fits within each available map tile.
    distance = np.arange(5, 121)[None, :]
    rays = np.deg2rad(BEARINGS)[:, None] + convergence
    east = x + np.sin(rays) * distance
    north = y + np.cos(rays) * distance
    tile, year = MAPS[site]
    dtm = cache / f"DTM_{tile}.tif"
    pavement_height = sample_tiff(dtm, np.array(x), np.array(y))
    surface = sample_tiff(dtm, east, north) + sample_tiff(cache / f"CHM_{tile}_{year}.tif", east, north)
    return np.rad2deg(np.arctan2(surface - pavement_height, distance)).max(axis=1).clip(min=0)


def local_shortwave(frame, location, horizon):
    issue = pd.DatetimeIndex(frame.issued_at)
    start = frame.initial_shortwave.to_numpy().clip(min=0)
    end = (frame.initial_shortwave + frame.shortwave_change).to_numpy().clip(min=0)
    middle = ((4 * frame.mean_shortwave.to_numpy() - start - end) / 2).clip(min=0)
    visible = []
    beam_fraction = []
    sky_view = np.square(np.cos(np.deg2rad(horizon))).mean()
    for minutes, ghi in zip((0, 15, 30), (start, middle, end), strict=True):
        time = issue + pd.Timedelta(minutes=minutes)
        elevation, east, north = solar_position(time, *location)
        azimuth = np.rad2deg(np.arctan2(east, north)) % 360
        obstruction = np.interp(azimuth, BEARINGS, horizon, period=360)
        clear = np.clip(np.asarray(elevation) - obstruction + 0.5, 0, 1)
        # Erbs diffuse-fraction estimate from global horizontal irradiance.
        top = 1367 * (1 + 0.033 * np.cos(2 * np.pi * time.dayofyear.to_numpy() / 365))
        top *= np.sin(np.deg2rad(np.maximum(np.asarray(elevation), 3)))
        kt = (ghi / top).clip(0, 1)
        diffuse = np.select(
            [kt <= 0.22, kt <= 0.80],
            [1 - 0.09 * kt, 0.9511 - 0.1604 * kt + 4.388 * kt**2 - 16.638 * kt**3 + 12.336 * kt**4],
            default=0.165,
        )
        visible.append(ghi * (diffuse * sky_view + (1 - diffuse) * clear))
        beam_fraction.append(clear)
    return frame.assign(
        site_shortwave_now=visible[0],
        site_shortwave=(visible[0] + 2 * visible[1] + visible[2]) / 4,
        site_shortwave_change=visible[2] - visible[0],
        beam_visibility=beam_fraction[0],
        beam_visibility_change=beam_fraction[2] - beam_fraction[0],
    )


def main():
    cache = Path(".cache/finland-reference")
    sys.path.insert(0, str(cache / "gis-deps"))
    from tm35fin import Coordinates

    out = Path("artifacts/fmi-horizon-benchmark")
    out.mkdir(parents=True, exist_ok=True)
    horizons = {site: make_horizon(cache, site, Coordinates) for site in MAPS}
    pd.DataFrame({"azimuth": BEARINGS, **horizons}).to_csv(out / "horizons.csv", index=False)
    _, frames = prepare_weather_windows(cache)
    baseline = pd.read_csv(
        "artifacts/fmi-native-timestamps/predictions.csv",
        dtype={"station": str}, parse_dates=["issued_at"],
    )
    forecasts = []
    rows = []
    with threadpool_limits(limits=3):
        for site, source in frames.items():
            replay = local_shortwave(source, FMI_LOCATIONS[site], horizons[site]).drop(columns="site_shortwave_now")
            train = replay.loc[replay.verified_at < "2023-03-01"]
            test = replay.loc[replay.issued_at.between("2023-03-01", "2023-03-31 23:59:59")]
            issued = test[["issued_at", "observed", "current", "site_shortwave", "beam_visibility"]].assign(
                station=site, mapped_exposure=weekly_refit(train, test),
            ).merge(baseline.loc[baseline.station.eq(site), ["issued_at", "local_with_forecast"]],
                    on="issued_at", validate="one_to_one")
            if len(issued) != len(test):
                raise ValueError(f"Missing baseline forecasts for {site}")
            forecasts.append(issued)
            change = issued.observed - issued.current
            for subset, group in [
                ("all", issued), ("near_freezing", issued[issued.observed.abs().le(2)]),
                ("rapid_cooling", issued[change.le(-1)]), ("rapid_warming", issued[change.ge(1)]),
            ]:
                for model in ("local_with_forecast", "mapped_exposure"):
                    error = group[model].sub(group.observed).abs()
                    rows.append((site, subset, model, len(group), error.mean(), error.gt(1 + 1e-10).mean()))
    pd.concat(forecasts, ignore_index=True).to_csv(out / "predictions.csv", index=False)
    metrics = pd.DataFrame(rows, columns=["station", "subset", "model", "windows", "mae_c", "outside_1c"])
    metrics.to_csv(out / "metrics.csv", index=False)
    print(metrics.pivot(index=["station", "subset", "windows"], columns="model", values="outside_1c")
          .mul(100).round(2).to_string())


if __name__ == "__main__":
    main()
