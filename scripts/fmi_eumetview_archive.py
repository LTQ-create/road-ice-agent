"""Download and decode audited Meteosat RSS batches for the fixed Finland replay."""

import argparse
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import subprocess
import sys
from time import sleep
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from fmi_eumetview_sample import ENDPOINT, LAYER
from jiangsu_road_temperature_benchmark import FMI_LOCATIONS


BBOX = (23.8, 59.95, 25.35, 60.62)
WIDTH, HEIGHT = 128, 96
CACHE = Path(".cache/finland-reference/eumetview-rss-batches")


def requested_slots(day):
    return pd.date_range(day + pd.Timedelta(hours=8), day + pd.Timedelta(hours=15, minutes=30), freq="5min")


def animation_request(slots):
    time = ",".join(stamp.strftime("%Y-%m-%dT%H:%M:%SZ") for stamp in slots)
    return f'''<wps:Execute xmlns:wps="http://www.opengis.net/wps/1.0.0"
      xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:dwn="http://geoserver.org/wps/download"
      version="1.0.0" service="WPS">
      <ows:Identifier>gs:DownloadAnimation</ows:Identifier>
      <wps:DataInputs>
        <wps:Input><ows:Identifier>bbox</ows:Identifier><wps:Data><wps:BoundingBoxData crs="EPSG:4326">
          <ows:LowerCorner>{BBOX[0]} {BBOX[1]}</ows:LowerCorner>
          <ows:UpperCorner>{BBOX[2]} {BBOX[3]}</ows:UpperCorner>
        </wps:BoundingBoxData></wps:Data></wps:Input>
        <wps:Input><ows:Identifier>time</ows:Identifier><wps:Data><wps:LiteralData>{time}</wps:LiteralData></wps:Data></wps:Input>
        <wps:Input><ows:Identifier>width</ows:Identifier><wps:Data><wps:LiteralData>{WIDTH}</wps:LiteralData></wps:Data></wps:Input>
        <wps:Input><ows:Identifier>height</ows:Identifier><wps:Data><wps:LiteralData>{HEIGHT}</wps:LiteralData></wps:Data></wps:Input>
        <wps:Input><ows:Identifier>layer</ows:Identifier><wps:Data><wps:ComplexData mimeType="text/xml">
          <dwn:Layer><dwn:Name>{LAYER}</dwn:Name></dwn:Layer>
        </wps:ComplexData></wps:Data></wps:Input>
      </wps:DataInputs>
      <wps:ResponseForm><wps:ResponseDocument storeExecuteResponse="false" status="false">
        <wps:Output asReference="false" mimeType="video/mp4" encoding="base64"><ows:Identifier>result</ows:Identifier></wps:Output>
        <wps:Output asReference="false" mimeType="text/xml"><ows:Identifier>metadata</ows:Identifier></wps:Output>
      </wps:ResponseDocument></wps:ResponseForm>
    </wps:Execute>'''.encode()


def unpack_animation(raw):
    root = ET.fromstring(raw)
    result = {node.find("{*}Identifier").text: node.find(".//{*}ComplexData")
              for node in root.findall(".//{*}ProcessOutputs/{*}Output")}
    if set(result) != {"result", "metadata"}:
        message = root.find(".//{*}ExceptionText")
        raise ValueError(message.text if message is not None else "Missing EUMETView outputs")
    metadata = result["metadata"]
    summary = metadata.find(".//{*}WarningsFound")
    if summary is None:
        raise ValueError("Missing satellite time-matching report")
    warnings = {int(frame.find("{*}Frame").text) for frame in metadata.findall(".//{*}FrameWarning")}
    if (summary.text == "true") != bool(warnings):
        raise ValueError("The time-matching report does not identify each warned frame")
    # GeoServer independently encodes successive 4096-byte blocks, using
    # base64 padding between blocks even when the XML has no separators.
    encoded = "".join(result["result"].text.split())
    video = b"".join(b64decode(encoded[start:start + 5464], validate=True)
                     for start in range(0, len(encoded), 5464))
    return video, warnings


def download(day):
    filename = CACHE / f"{day:%Y-%m-%d}.xml"
    if not filename.exists():
        request = Request(ENDPOINT, data=animation_request(requested_slots(day)),
                          headers={"Content-Type": "text/xml"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=60) as response:
                    raw = response.read()
                unpack_animation(raw)
                break
            except (OSError, ET.ParseError, ValueError):
                if attempt == 2:
                    raise
                sleep(1 + attempt)
        partial = filename.with_suffix(".part")
        partial.write_bytes(raw)
        partial.replace(filename)
    return filename


def pixels_for_site(latitude, longitude):
    west, south, east, north = BBOX
    x = int((longitude - west) * WIDTH / (east - west))
    y = int((north - latitude) * HEIGHT / (north - south))
    return y, x


def summarize(frames, slots):
    # Picture colours are view-product proxies, not calibrated irradiance.
    brightness = frames.mean(axis=3)
    parts = []
    for station, location in FMI_LOCATIONS.items():
        y, x = pixels_for_site(*location)
        inner = frames[:, y - 3:y + 4, x - 3:x + 4, :]
        around = brightness[:, y - 10:y + 11, x - 10:x + 11]
        if inner.shape[1:3] != (7, 7) or around.shape[1:3] != (21, 21):
            raise ValueError(f"Satellite patch does not cover {station}")
        colours = inner.mean(axis=(1, 2))
        local_light = colours.mean(axis=1)
        parts.append(pd.DataFrame({
            "station": station, "scan_time": slots, "red": colours[:, 0], "green": colours[:, 1],
            "blue": colours[:, 2], "local_light": local_light,
            "local_texture": inner.mean(axis=3).std(axis=(1, 2)),
            "local_minus_regional": local_light - around.mean(axis=(1, 2)),
        }))
    return pd.concat(parts, ignore_index=True)


def decode(path, ffmpeg):
    day = pd.Timestamp(path.stem, tz="UTC")
    slots = requested_slots(day)
    video, warnings = unpack_animation(path.read_bytes())
    if not warnings.issubset(range(len(slots))):
        raise ValueError(f"Warning refers to an unexpected frame on {day.date()}")
    valid = ~np.isin(np.arange(len(slots)), list(warnings))
    if not valid.any():
        return None
    # Non-fragmented MP4 needs seekable input when the index is at the end.
    movie = path.with_suffix(".mp4")
    movie.write_bytes(video)
    stream = subprocess.run([ffmpeg, "-v", "info", "-i", str(movie), "-vf", "showinfo",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                            capture_output=True, check=True)
    rgb = np.frombuffer(stream.stdout, dtype=np.uint8)
    types = re.findall(rb"type:([IPB])", stream.stderr)
    if len(rgb) != len(slots) * HEIGHT * WIDTH * 3 or len(types) != len(slots):
        raise ValueError(f"Unexpected frame count or dimensions on {day.date()}")
    if b"B" in types:
        raise ValueError(f"Bidirectionally predicted frames require independent image retrieval on {day.date()}")
    return summarize(rgb.reshape(len(slots), HEIGHT, WIDTH, 3)[valid], slots[valid])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--start", default="2023-02-01")
    parser.add_argument("--end", default="2023-03-31")
    args = parser.parse_args()
    days = pd.date_range(args.start, args.end, tz="UTC")
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.download:
        failures = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            submitted = {pool.submit(download, day): day for day in days}
            for task in as_completed(submitted):
                try:
                    filename = task.result()
                    print(f"Cached {filename.stem}", flush=True)
                except (OSError, ET.ParseError, ValueError) as exc:
                    failure = f"{submitted[task].date()}: {str(exc).splitlines()[0]}"
                    print(f"Could not download {failure}", flush=True)
                    failures.append(failure)
        if failures:
            raise SystemExit(f"{len(failures)} daily batches failed after retries")
        return

    sys.path.insert(0, str(CACHE.parent / "video-deps"))
    import imageio_ffmpeg

    paths = [CACHE / f"{day:%Y-%m-%d}.xml" for day in days]
    features = []
    audit = []
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    for filename in paths:
        if not filename.exists():
            audit.append({"date": filename.stem, "reason": "no_download", "exact_frames": 0})
            continue
        result = decode(filename, ffmpeg)
        if result is None:
            audit.append({"date": filename.stem, "reason": "no_exact_frames", "exact_frames": 0})
        else:
            features.append(result)
            exact = len(result) // len(FMI_LOCATIONS)
            audit.append({"date": filename.stem, "reason": "exact_grid" if exact == 91 else "partial_grid",
                          "exact_frames": exact})
    if not features:
        raise ValueError("No audited video batches can be used")
    out = Path("artifacts/fmi-eumetview-replay")
    out.mkdir(parents=True, exist_ok=True)
    pd.concat(features, ignore_index=True).to_csv(out / "satellite-features.csv", index=False)
    (out / "archive-audit.json").write_text(json.dumps(audit, indent=2), encoding="utf-8")
    total = sum(row["exact_frames"] for row in audit)
    print(f"Decoded {total} exact scans across {len(features)} of {len(paths)} days")


if __name__ == "__main__":
    main()
