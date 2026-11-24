"""Build narration captions, original sound stems, and the 90-second review mix."""

import argparse
import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
CACHED_FFMPEG = ROOT.parent / ".cache/finland-reference/video-deps/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe"
RATE = 48000
DURATION = 90
RNG = np.random.default_rng(34)


def read_voice(path):
    with wave.open(str(path)) as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise ValueError(f"Expected 16-bit mono PCM: {path}")
        rate = source.getframerate()
        raw = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(float)
    active = np.flatnonzero(np.abs(raw) > np.max(np.abs(raw)) * 0.028)
    if active.size == 0:
        raise ValueError(f"Silent narration: {path}")
    head = max(0, active[0] - int(0.065 * rate))
    tail = min(raw.size, active[-1] + int(0.12 * rate))
    audio = raw[head:tail] / 32768
    return np.interp(np.arange(round(len(audio) * RATE / rate)) * rate / RATE,
                     np.arange(len(audio)), audio)


def write_wave(path, audio):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(np.rint(np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def timestamp(ms):
    seconds, milliseconds = divmod(ms, 1000)
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{second:02d},{milliseconds:03d}"


def add(stem, signal, start, pan=0.0):
    offset = round(start * RATE)
    count = min(len(signal), len(stem) - offset)
    trim = signal[:count]
    stem[offset:offset + count, 0] += trim * (1 - pan) ** 0.5
    stem[offset:offset + count, 1] += trim * (1 + pan) ** 0.5


def smooth(samples, window):
    padded = np.pad(samples, (window // 2, (window - 1) // 2), mode="edge")
    sums = np.cumsum(np.insert(padded, 0, 0.0))
    return (sums[window:] - sums[:-window]) / window


def narration(lines_path, audio_dir, captions_path, srt_path):
    lines = json.loads(lines_path.read_text(encoding="utf-8-sig"))
    stem = np.zeros((DURATION * RATE, 2), dtype=np.float32)
    captions = []
    for line in lines:
        voice = read_voice(audio_dir / "lines" / f"{line['id']}.wav")
        start = line["start"]
        end = start + len(voice) / RATE
        if end > line["limit"]:
            raise ValueError(f"{line['id']} overruns by {end - line['limit']:.2f} seconds")
        if line.get("channel") == "radio":
            voice = smooth(voice, 9) - smooth(voice, 140)
        fade = int(0.012 * RATE)
        voice[:fade] *= np.linspace(0, 1, fade)
        voice[-fade:] *= np.linspace(1, 0, fade)
        voice *= min(0.75, 0.38 / np.max(np.abs(voice)))
        add(stem, voice, start)
        subtitle = ("［对讲机］" if line.get("channel") == "radio" else "") + line["text"]
        captions.append({
            "text": subtitle,
            "startMs": round(start * 1000),
            "endMs": min(round(line["limit"] * 1000), round(end * 1000) + 120),
            "timestampMs": None,
            "confidence": None,
        })
        print(f"{line['id']}  {start:05.2f} - {end:05.2f} s  {subtitle}")
    write_wave(audio_dir / "narration.wav", stem)
    captions_path.write_text(json.dumps(captions, ensure_ascii=False, indent=2), encoding="utf-8")
    srt = [
        f"{i}\n{timestamp(cue['startMs'])} --> {timestamp(cue['endMs'])}\n{cue['text']}\n"
        for i, cue in enumerate(captions, 1)
    ]
    srt_path.write_text("\n".join(srt), encoding="utf-8-sig")


def pulse(seconds, amplitude, low_window, high_window, attack, release):
    t = np.arange(round(RATE * seconds)) / RATE
    noise = RNG.standard_normal(t.size)
    band = smooth(noise, low_window) - smooth(noise, high_window)
    envelope = np.minimum(np.clip(t / attack, 0, 1), np.clip((seconds - t) / release, 0, 1))
    return amplitude * band * envelope


def soundscape(audio_dir, agent=False):
    effects = np.zeros((DURATION * RATE, 2), dtype=np.float32)
    atmosphere = [(0, 9.5, 0.036), (8.9, 12, 0.044), (37.9, 9.9, 0.066),
                  (67.1, 6.2, 0.038), (83.8, 6.2, 0.043)]
    markers = [(43.4, 530), (55.2, 392), (63.65, 440), (71.35, 530)]
    if agent:
        atmosphere = [(0, 20.2, 0.036), (39.1, 5.4, 0.039),
                      (47.5, 5.6, 0.055), (75.2, 6.0, 0.036)]
        markers = [(0.45, 260), (22.34, 392), (41.84, 467), (50.8, 587),
                   (57.00, 392), (58.55, 523), (71.84, 523), (79.28, 660)]
    for start, duration, strength in atmosphere:
        add(effects, pulse(duration, strength, 25, 400, 0.5, 1.3), start, -0.18)
    if agent:
        for start in (3.15, 6.7, 17.86, 39.45, 64.4, 79.20):
            add(effects, pulse(0.31, 0.10, 7, 120, 0.025, 0.18), start, -0.14)
    else:
        for start in (0.83, 4.53, 85.38):
            add(effects, pulse(0.94, 0.11, 8, 61, 0.15, 0.31), start, 0.26)
            add(effects, pulse(0.09, 0.07, 3, 21, 0.016, 0.048), start + 0.84, 0.25)
        for start in (0.2, 65.04, 66.62):
            add(effects, pulse(0.20, 0.19, 4, 29, 0.014, 0.09), start, 0.18)
        for start in (67.58, 67.98):
            add(effects, pulse(0.21, 0.16, 7, 190, 0.028, 0.1), start, -0.22)
    for start, frequency in markers:
        t = np.arange(round(0.27 * RATE)) / RATE
        tone = np.sin(2 * np.pi * frequency * t) * np.exp(-18 * t) * np.clip(t * 80, 0, 1)
        add(effects, 0.036 * tone, start, 0.12)
    write_wave(audio_dir / "effects.wav", effects)

    score = np.zeros_like(effects)
    t = np.arange(14 * RATE) / RATE
    envelope = np.minimum(np.clip(t / 3, 0, 1), np.clip((14 - t) / 5, 0, 1)) ** 1.3
    chords = [(0, (61.74, 92.50, 146.83)), (12, (55.0, 82.41, 130.81)),
              (24, (61.74, 92.50, 146.83)), (36, (73.42, 110, 164.81)),
              (48, (61.74, 92.50, 146.83)), (60, (55, 82.41, 146.83)),
              (70, (65.41, 98, 164.81))]
    for start, chord in chords:
        for i, frequency in enumerate(chord):
            tone = (np.sin(2 * np.pi * frequency * t)
                    + 0.20 * np.sin(4 * np.pi * frequency * t + 0.4 * np.sin(0.7 * t)))
            add(score, tone * envelope * (0.010 - i * 0.0015), start, (i - 1) * 0.32)
    write_wave(audio_dir / "score.wav", score)


def mix(ffmpeg, audio_dir, mix_path, target_integrated):
    subprocess.run([
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-i", str(audio_dir / "narration.wav"), "-i", str(audio_dir / "effects.wav"),
        "-i", str(audio_dir / "score.wav"),
        "-filter_complex",
        "[0:a]asplit=2[voice][key];"
        "[1:a][2:a]amix=inputs=2:normalize=0[bed];"
        "[bed][key]sidechaincompress=threshold=0.036:ratio=2.6:attack=22:release=430[ducked];"
        f"[voice][ducked]amix=inputs=2:normalize=0,loudnorm=I={target_integrated}:LRA=8:TP=-1.5",
        "-t", str(DURATION), "-ar", str(RATE), "-c:a", "pcm_s16le", str(mix_path),
    ], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or str(CACHED_FFMPEG))
    parser.add_argument("--edition", choices=("original", "agent"), default="original")
    args = parser.parse_args()
    (ROOT / "out").mkdir(exist_ok=True)
    agent = args.edition == "agent"
    audio_dir = ROOT / ("audio/agent" if agent else "audio")
    lines_path = ROOT / ("agent-lines.json" if agent else "lines.json")
    captions_path = ROOT / ("src/agent-captions.json" if agent else "src/captions.json")
    srt_path = ROOT / ("out/路观冰哨 Agent.srt" if agent else "out/这一趟，先去哪座桥.srt")
    mix_path = ROOT / ("public/agent-mix.wav" if agent else "public/mix.wav")
    narration(lines_path, audio_dir, captions_path, srt_path)
    soundscape(audio_dir, agent=agent)
    mix(args.ffmpeg, audio_dir, mix_path, -14 if agent else -16)


if __name__ == "__main__":
    main()
