"""Retrieve small five-minute Meteosat patches and retain resolved timestamps."""

import argparse
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np
import pandas as pd
from PIL import Image


ENDPOINT = "https://view.eumetsat.int/geoserver/ows"
LAYER = "msg_rss:rgb_natural_nrt"
BBOX = (23.8, 60.05, 24.7, 60.58)
WIDTH, HEIGHT = (100, 64)
SITE = (60.3122, 24.2365)
NEAREST = re.compile(r"Nearest value used: time=(\S+)")


def fetch_image(slot, bbox=BBOX, size=(WIDTH, HEIGHT), opener=urlopen):
    parameters = {
        "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "CRS": "CRS:84",
        "BBOX": ",".join(map(str, bbox)), "WIDTH": size[0], "HEIGHT": size[1],
        "LAYERS": LAYER, "STYLES": "", "FORMAT": "image/png", "TIME": slot.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with opener(f"{ENDPOINT}?{urlencode(parameters)}", timeout=25) as response:
        body = response.read()
        warnings = response.headers.get_all("Warning", [])
        if response.headers.get_content_type() != "image/png":
            raise ValueError(f"EUMETView returned {body[:300].decode(errors='replace')} for {slot}")
    dates = [pd.Timestamp(match.group(1)) for header in warnings if (match := NEAREST.search(header))]
    if len(set(dates)) > 1:
        raise ValueError(f"Ambiguous resolved scan time for {slot}")
    resolved = dates[0] if dates else slot
    return body, resolved


def fetch_frame(slot):
    body, resolved = fetch_image(slot)
    with Image.open(BytesIO(body)) as image:
        if image.size != (WIDTH, HEIGHT):
            raise ValueError(f"Unexpected image dimensions for {slot}")
        pixels = np.asarray(image.convert("RGBA"))
    latitude, longitude = SITE
    left, bottom, right, top = BBOX
    x = int((longitude - left) * WIDTH / (right - left))
    y = int((top - latitude) * HEIGHT / (top - bottom))
    patch = pixels[y - 3:y + 4, x - 3:x + 4]
    valid = patch[:, :, 3] != 0
    rgb = patch[valid][:, :3]
    means = rgb.mean(axis=0) if len(rgb) else [np.nan] * 3
    return body, (slot, resolved, resolved == slot, int(valid.sum()), *means)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2023-03-28T11:25:00Z")
    parser.add_argument("--end", default="2023-03-28T12:15:00Z")
    args = parser.parse_args()
    slots = pd.date_range(pd.to_datetime(args.start, utc=True), pd.to_datetime(args.end, utc=True), freq="5min")
    if slots.empty or not slots.equals(slots.floor("5min")):
        raise ValueError("Provide an increasing interval aligned to five minutes")
    cache = Path(".cache/finland-reference/eumetview-rss-sample")
    cache.mkdir(parents=True, exist_ok=True)
    rows = []
    for slot in slots:
        body, row = fetch_frame(slot)
        (cache / f"{slot:%Y%m%dT%H%MZ}.png").write_bytes(body)
        rows.append(row)
    manifest = pd.DataFrame(rows, columns=["requested_utc", "resolved_utc", "exact_slot", "valid_patch_pixels",
                                           "mean_red", "mean_green", "mean_blue"])
    out = Path("artifacts/fmi-rolling-update-diagnostic")
    out.mkdir(parents=True, exist_ok=True)
    manifest.to_csv(out / f"eumetview-{slots[0]:%Y%m%dT%H%MZ}.csv", index=False)
    print(f"{len(manifest)} responses, {manifest.exact_slot.sum()} exact slots")


if __name__ == "__main__":
    main()
