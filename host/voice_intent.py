#!/usr/bin/env python3
"""voice_intent.py — make the ZOTH lattice bot change its UI based on what it hears.

Pipeline:
    audio  ->  STT (faster-whisper, local)  ->  intent  ->  /api/face on the board

Audio sources
    device : pull PCM from the bot's own mic      (GET /api/mic?ms=...)
    host   : the workstation's mic                (ffmpeg/arecord)
    file   : a WAV/any-ffmpeg-readable file       (for tests, fully offline)

The board applies field / ramp / tube / sobel / react / paused via /api/face.
Nothing here needs the internet: the model is local and the board is on the LAN.
Wi-Fi and IPs are the user's to supply (--device-url); this script never reads
or prints credentials.

Examples
    python3 voice_intent.py --source file --input say-torus.wav --dry-run
    python3 voice_intent.py --source device --device-url http://192.168.1.50
    python3 voice_intent.py --source host --loop
    python3 voice_intent.py --level-monitor --device-url http://192.168.1.50
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SAMPLE_RATE = 16000

# ----------------------------------------------------------------- intent map -
# Canonical ids MUST match LatticeCore.h (fields::FIELD_IDS, RAMPS[], TUBES[]).
FIELD_ALIASES = {
    "sigil": ["sigil", "sijil", "siggle", "sigil field"],
    "radar": ["radar", "raider", "radar sweep"],
    "torus4d": ["torus4d", "torus four d", "torus 4d", "torus for d", "torus four",
                "torus", "four d torus"],
    "merkaba": ["merkaba", "merkabah", "mer ka ba", "merkava", "star tetrahedron"],
    "liquidChrome": ["liquidchrome", "liquid chrome", "chrome", "liquid metal",
                     "liquid crome"],
    "datamosh": ["datamosh", "data mosh", "data mush", "glitch"],
    "cyberBust": ["cyberbust", "cyber bust", "cyberbus", "bust"],
    "audioReactive": ["audioreactive", "audio reactive", "audio re active",
                      "reactive field", "sound field"],
}
RAMP_ALIASES = {
    "ascii": ["ascii", "asky", "ass key"],
    "braille": ["braille", "bray", "brail", "braille dots"],
    "atkinson": ["atkinson", "atkinsons"],
    "floyd": ["floyd", "floyd steinberg", "floyd steinburg"],
    "bayer4": ["bayer4", "bayer four", "bayer 4"],
    "bayer8": ["bayer8", "bayer eight", "bayer 8"],
    "blocks": ["blocks", "block", "solid blocks"],
    "katakana": ["katakana", "katakana glyphs", "japanese"],
    "newsprint": ["newsprint", "news print", "newspaper"],
    "hex": ["hex", "hexadecimal", "hex glyphs"],
}
TUBE_ALIASES = {
    "gold": ["gold", "golden", "golds"],
    "amber": ["amber", "ambers"],
    "emerald": ["emerald", "emeralds", "greenish"],
    "cyan": ["cyan", "cyanne", "sci fi blue", "sigh an"],
    "crimson": ["crimson", "red", "crimson red"],
    "neon": ["neon", "neon pink", "pink"],
}

# words that mean "change the field/ramp/tube", used only to disambiguate logs
_VERBS = ("show", "switch", "change", "use", "give", "make", "set", "put",
          "display", "render", "turn", "go", "load", "bring")

_SOBEL_TOKENS = r"\b(sobel|edges?|outlines?|contours?)\b"
_REACT_TOKENS = r"\b(react\w*|reactive|listening|listen|ears)\b"
_OFF_WORDS = ("off", "down", "disable", "disabled", "stop", "quit",
              "mute", "muted", "quiet", "flat", "no", "not", "without")
_ON_WORDS = ("on", "up", "enable", "enabled", "back", "again", "start",
             "begin", "resume", "yes", "with")
_PAUSE = re.compile(r"\b(pause|freeze|hold|stop animating|hush)\b")
_RESUME = re.compile(r"\b(resume|play|unpause|un pause|continue|go again)\b")


def _polarity(hay: str, tokens: str):
    """Find a feature token and infer on/off from the polarity word NEAREST it.

    Nearest-neighbour rather than first-match-wins: a stray off-word elsewhere
    in the sentence ('the end of the amber tube ... make it react') must not
    flip a phrase that is clearly an ON.  'stop reacting' and 'reacting off'
    both resolve off; 'make it react' with no polarity defaults to on.
    Returns (start, "0"/"1") or None.
    """
    m = re.search(tokens, hay)
    if not m:
        return None
    best = None  # (distance, "0"/"1")
    for words, bit in ((_OFF_WORDS, "0"), (_ON_WORDS, "1")):
        for w in words:
            for om in re.finditer(r"\b" + re.escape(w) + r"\b", hay):
                d = abs(om.start() - m.start())
                if best is None or d < best[0]:
                    best = (d, bit)
    return (m.start(), best[1] if best else "1")


def _find(hay: str, aliases: dict[str, list[str]]):
    """Return (start, canonical_id) of the earliest alias match, or None."""
    best = None
    for canonical, names in aliases.items():
        for name in names:
            m = re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", hay)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), canonical)
    return best


def parse_intents(text: str) -> list[dict]:
    """Transcript -> ordered list of {param, value} for /api/face."""
    hay = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    hay = re.sub(r"\s+", " ", hay).strip()
    if not hay:
        return []

    found: list[tuple[int, dict]] = []
    for param, table in (("field", FIELD_ALIASES), ("ramp", RAMP_ALIASES),
                         ("tube", TUBE_ALIASES)):
        hit = _find(hay, table)
        # a bare field name may legitimately be the whole utterance
        if hit:
            found.append((hit[0], {"param": param, "value": hit[1]}))

    hit = _polarity(hay, _SOBEL_TOKENS)
    if hit:
        found.append((hit[0], {"param": "sobel", "value": hit[1]}))

    hit = _polarity(hay, _REACT_TOKENS)
    if hit:
        found.append((hit[0], {"param": "react", "value": hit[1]}))

    m = _PAUSE.search(hay)
    if m:
        found.append((m.start(), {"param": "paused", "value": "1"}))
    else:
        m = _RESUME.search(hay)
        if m:
            found.append((m.start(), {"param": "paused", "value": "0"}))

    found.sort(key=lambda t: t[0])

    # collapse to one value per param, last mention wins (natural speech)
    out: dict[str, dict] = {}
    order: list[str] = []
    for _, item in found:
        p = item["param"]
        if p not in out:
            order.append(p)
        out[p] = item
    return [out[p] for p in order]


# --------------------------------------------------------------------- audio --
def _run(cmd: list[str]) -> bytes:
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr.decode(errors='replace')[:400]}")
    return p.stdout


def audio_from_device(base: str, ms: int) -> bytes:
    """Raw PCM16 mono @16k straight off the bot's ES8311 ADC."""
    url = f"{base.rstrip('/')}/api/mic?ms={ms}"
    with urllib.request.urlopen(url, timeout=ms / 1000 + 10) as r:
        return r.read()


def audio_from_host(seconds: float) -> bytes:
    """Workstation mic -> PCM16 mono @16k on stdout."""
    if subprocess.run(["which", "ffmpeg"], capture_output=True).returncode == 0:
        out = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "pulse",
                    "-i", "default", "-t", str(seconds), "-ac", "1", "-ar",
                    str(SAMPLE_RATE), "-f", "s16le", "-"])
    else:
        out = _run(["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE),
                    "-c", "1", "-t", "raw", "-d", str(int(seconds))])
    return out


def audio_from_file(path: str) -> bytes:
    """Any ffmpeg-readable file -> PCM16 mono @16k."""
    return _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
                 "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"])


def pcm_to_float(pcm: bytes):
    """PCM16LE -> float32 numpy array.

    Must be an ndarray, not a list: faster-whisper only skips its internal
    PyAV decode path when the input is an ndarray, and its bundled decode_audio
    is incompatible with the installed PyAV (metadata_errors kwarg). ffmpeg has
    already decoded the audio, so hand the samples straight through.
    """
    import numpy as np
    n = len(pcm) // 2
    return np.frombuffer(pcm[: n * 2], dtype="<i2").astype(np.float32) / 32768.0


# ----------------------------------------------------------------------- STT --
class Transcriber:
    def __init__(self, model_name: str = "tiny.en"):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(model_name, device="cpu", compute_type="int8")
        self.name = model_name

    def __call__(self, pcm: bytes) -> str:
        if len(pcm) < SAMPLE_RATE:  # < 0.5 s of audio: nothing worth decoding
            return ""
        segments, _ = self.model.transcribe(pcm_to_float(pcm), language="en",
                                            beam_size=1, vad_filter=True,
                                            condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()


# ------------------------------------------------------------------ dispatch --
def send_face(base: str, params: list[dict], dry_run: bool) -> list[str]:
    qs = "&".join(f"{p['param']}={urllib.parse.quote(str(p['value']))}" for p in params)
    url = f"{base.rstrip('/')}/api/face?{qs}"
    if dry_run:
        return [f"DRY-GET {url}"]
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return [f"GET {url} -> {r.status} {r.read().decode(errors='replace').strip()}"]
    except (urllib.error.URLError, OSError) as e:
        return [f"GET {url} -> FAILED {e}"]


def send_say(base: str, text: str, dry_run: bool):
    import urllib.parse as up
    url = f"{base.rstrip('/')}/api/say?text={up.quote(text)}"
    if dry_run:
        return f"DRY-GET {url}"
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return f"GET {url} -> {r.status}"
    except (urllib.error.URLError, OSError) as e:
        return f"GET {url} -> FAILED {e}"


def level_monitor(base: str, ticks: int = 20, interval: float = 0.5, dry_run=False):
    """Watch what the board thinks it hears, without pulling audio."""
    url = f"{base.rstrip('/')}/api/level"
    for _ in range(ticks):
        if dry_run:
            print(f"DRY-GET {url}")
            return
        try:
            with urllib.request.urlopen(url, timeout=4) as r:
                d = json.loads(r.read().decode())
            bar = "#" * int(float(d.get("level", 0)) * 40)
            print(f"ears={d.get('state','?'):<7} rms={d.get('rms',0):.4f} "
                  f"level={d.get('level',0):.3f} |{bar:<40}|")
        except Exception as e:
            print(f"level poll failed: {e}")
            return
        time.sleep(interval)


# ----------------------------------------------------------------------- main -
def one_pass(src: bytes, tr: Transcriber, args) -> bool:
    text = tr(src)
    print(f"heard: {text!r}" if text else "heard: (nothing)")
    if not text:
        return False
    params = parse_intents(text)
    if not params:
        print("       -> no UI intent in that phrase")
        return False
    print("       -> " + " ".join(f"{p['param']}={p['value']}" for p in params))
    for line in send_face(args.device_url, params, args.dry_run):
        print("       " + line)
    if args.echo:
        print("       " + send_say(args.device_url, text, args.dry_run))
    return True


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["device", "host", "file"], default="file")
    ap.add_argument("--input", help="audio file for --source file")
    ap.add_argument("--device-url",
                    default=os.environ.get("ZOTH_BOT_URL", "http://zoth-lattice.local"),
                    help="board base URL (env ZOTH_BOT_URL)")
    ap.add_argument("--seconds", type=float, default=3.0, help="capture window")
    ap.add_argument("--model", default="tiny.en")
    ap.add_argument("--loop", action="store_true", help="keep listening")
    ap.add_argument("--echo", action="store_true", help="have the bot repeat what it heard")
    ap.add_argument("--dry-run", action="store_true", help="print requests, send nothing")
    ap.add_argument("--level-monitor", action="store_true",
                    help="poll /api/level instead of transcribing")
    ap.add_argument("--ticks", type=int, default=20)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.level_monitor:
        level_monitor(args.device_url, args.ticks, dry_run=args.dry_run)
        return 0

    if args.source == "file" and not args.input:
        print("--source file needs --input", file=sys.stderr)
        return 2

    tr = Transcriber(args.model)
    print(f"STT {tr.name} ready | board {args.device_url} | source {args.source}")

    # file mode: no need to load the mic path at all
    if args.source == "file":
        return 0 if one_pass(audio_from_file(args.input), tr, args) else 1

    while True:
        try:
            pcm = (audio_from_device(args.device_url, int(args.seconds * 1000))
                   if args.source == "device" else audio_from_host(args.seconds))
        except Exception as e:
            print(f"capture failed: {e}")
            return 1
        one_pass(pcm, tr, args)
        if not args.loop:
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
