#!/usr/bin/env python3
"""
zoth_os_server.py — Zoth OS v2.0 AI Voice Companion & Hardware Control Deck
---------------------------------------------------------------------------
Host-side server for the LAFVIN ESP32-S3 ZOTH Lattice Bot. Provides:
  - Single-owner USB-Serial bridge (921600 baud) with bidirectional G.711 u-law
    voice audio (Board ES8311 Mic -> local Whisper STT -> Ollama/Hermes/AGY ->
    local Kokoro v1.0 neural TTS -> ESP32 PSRAM Speaker + 320x240 display!)
  - Live ES8311 mic VU meter, audio hardware diagnostics, SFX soundboard,
    volume control, hands-free VAD toggle, and Lattice field/ramp/tube deck
  - Workstation agent dispatch (`hermes` & `agy`) synced to the board header chip
  - Passive RF Survey & Host Wardrive / Defensive Audit Report
  - Bluetooth HID bridge for keyboard/mouse input

Usage:
  python3 host/zoth_os_server.py [--port 8000] [--host 127.0.0.1] [--serial /dev/ttyUSB0]
"""

import argparse
import asyncio
import json
import logging
import os
import queue
import re
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

# Ensure sibling imports work whether launched from repo root or host/
_HOST_DIR = os.path.dirname(os.path.abspath(__file__))
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

try:
    import serial
    HAS_PYSERIAL = True
except ImportError:
    HAS_PYSERIAL = False

try:
    from bleak import BleakClient, BleakScanner
    HAS_BLEAK = True
except ImportError:
    HAS_BLEAK = False

try:
    import keyboard  # noqa: F401
    HAS_KEYBOARD = True
except ImportError:
    HAS_KEYBOARD = False

try:
    from host import wardrive_host
    from host.usb_bridge import USBCompanionBridge
except ImportError:
    import wardrive_host  # type: ignore
    from usb_bridge import USBCompanionBridge  # type: ignore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("zoth_os")

# =============================================================================
# Constants and Configuration
# =============================================================================

DEFAULT_PORT = 8000
DEFAULT_SERIAL_PORT = "/dev/ttyUSB0"
BAUD_RATE = 921600

# Legacy opcodes kept exported for unit test compatibility
CMD_PING = 0x01
CMD_RENDER = 0x02
CMD_CLEAR = 0x03
CMD_SET_FIELD = 0x04
CMD_SET_RAMP = 0x05
CMD_SET_TUBE = 0x06
CMD_SET_PARAMS = 0x07
CMD_KEY_DOWN = 0x10
CMD_KEY_UP = 0x11
CMD_TOUCH = 0x12
CMD_AGENT_START = 0x20
CMD_AGENT_STOP = 0x21
CMD_AGENT_LIST = 0x22

FIELDS = [
    "sigil", "radar", "torus4d", "merkaba", "liquidChrome", "datamosh",
    "cyberBust", "audioReactive", "1nc0gn30", "nousresearch", "ghostbyte",
    "zoth",
]

RAMPS = [
    "ascii", "braille", "atkinson", "floyd", "bayer4", "bayer8",
    "blocks", "katakana", "newsprint", "hex", "1nc0gn30", "nousresearch",
]

TUBES = ["gold", "amber", "emerald", "cyan", "crimson", "neon"]
HUD_MODES = ["lattice", "scope", "cockpit", "clock"]
SFX_NAMES = ["boot", "blip", "chirp", "listen", "think", "done", "coin", "persona", "alarm", "error", "sweep"]

AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_BODY_BYTES = 65536
MAX_VOICE_BODY_BYTES = 196608


# =============================================================================
# Serial Protocol Helpers
# =============================================================================

@dataclass
class ZothFrame:
    cmd: int
    payload: bytes = b""


def encode_frame(cmd: int, payload: bytes = b"") -> bytes:
    frame = bytes([0x7E])
    frame += bytes([cmd & 0xFF])
    frame += len(payload).to_bytes(2, "little")
    frame += payload
    frame += bytes([0x7E])
    return frame


def send_command(ser: Any, cmd: int, payload: bytes = b"") -> bool:
    if not HAS_PYSERIAL or not ser:
        return False
    try:
        frame = encode_frame(cmd, payload)
        ser.write(frame)
        ser.flush()
        return True
    except Exception as e:
        logger.error("Serial send error: %s", e)
        return False


def send_ndjson(ser: Any, obj: dict, bridge: Optional[USBCompanionBridge] = None) -> bool:
    """Send an NDJSON control line to the ESP32-S3 (thread-safe via bridge lock)."""
    if bridge is not None:
        return bridge.send_json(obj)
    if not HAS_PYSERIAL or not ser:
        return False
    try:
        line = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
        ser.write(line)
        ser.flush()
        return True
    except Exception as e:
        logger.error("Serial NDJSON send error: %s", e)
        return False


# =============================================================================
# Bluetooth HID (Optional)
# =============================================================================

class BluetoothHID:
    def __init__(self, name: str = "ZothOS Keyboard"):
        self.name = name
        self.device = None
        self.client = None

    async def discover(self) -> Optional[str]:
        if not HAS_BLEAK:
            return None
        try:
            devices = await BleakScanner.discover()
            for d in devices:
                if d.name and self.name.lower() in d.name.lower():
                    return d.address
            return None
        except Exception as e:
            logger.error("BLE discover error: %s", e)
            return None

    async def connect(self, address: str) -> bool:
        if not HAS_BLEAK or not address:
            return False
        try:
            self.client = BleakClient(address)
            await self.client.connect()
            self.device = address
            return True
        except Exception as e:
            logger.error("BLE connect error: %s", e)
            return False

    async def disconnect(self):
        if self.client:
            await self.client.disconnect()
            self.client = None
            self.device = None

    async def send_key(self, key: str, pressed: bool = True):
        if not self.client or not self.client.is_connected:
            return
        key_codes = {
            "a": 0x04, "b": 0x05, "c": 0x06, "d": 0x07, "e": 0x08, "f": 0x09,
            "g": 0x0A, "h": 0x0B, "i": 0x0C, "j": 0x0D, "k": 0x0E, "l": 0x0F,
            "m": 0x10, "n": 0x11, "o": 0x12, "p": 0x13, "q": 0x14, "r": 0x15,
            "s": 0x16, "t": 0x17, "u": 0x18, "v": 0x19, "w": 0x1A, "x": 0x1B,
            "y": 0x1C, "z": 0x1D, "1": 0x1E, "2": 0x1F, "3": 0x20, "4": 0x21,
            "5": 0x22, "6": 0x23, "7": 0x24, "8": 0x25, "9": 0x26, "0": 0x27,
            "enter": 0x28, "esc": 0x29, "backspace": 0x2A, "tab": 0x2B, " ": 0x2C,
        }
        code = key_codes.get((key or "").lower(), 0)
        if not code:
            return
        report = bytearray(8)
        if pressed:
            report[2] = code
        try:
            await self.client.write_gatt_char("0000ffe1-0000-1000-8000-00805f9b34fb", report)
        except Exception as e:
            logger.error("BLE send key error: %s", e)


# =============================================================================
# HTTP Request Handler
# =============================================================================

class ZothOSHandler(BaseHTTPRequestHandler):
    serial_conn = None
    ble = None
    collector = None
    bridge: Optional[USBCompanionBridge] = None
    survey_dir = None
    http_port: int = DEFAULT_PORT
    https_port: int = 0

    def log_message(self, fmt, *args):
        logger.debug("HTTP: %s", fmt % args)

    def _get_bridge(self) -> USBCompanionBridge:
        if ZothOSHandler.bridge is None:
            ZothOSHandler.bridge = USBCompanionBridge(self.serial_conn, collector=self.collector)
        return ZothOSHandler.bridge

    def _emit_board(self, obj: Dict[str, Any]) -> bool:
        return send_ndjson(self.serial_conn, obj, bridge=ZothOSHandler.bridge)

    # ------------------------------------------------------------------ GET --
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self._harden_headers()
            self.end_headers()
            self.wfile.write(self._get_ui().encode("utf-8"))

        elif path == "/health":
            b = ZothOSHandler.bridge
            conn = b.connected() if b else (self.serial_conn is not None and bool(getattr(self.serial_conn, "is_open", False)))
            self._json_response({
                "ok": True,
                "service": "zoth-lattice-bot",
                "version": "2.0",
                "deck_version": "4.0",
                "connected": conn,
            })

        elif path == "/api/companion":
            self._json_response(self._get_bridge().snapshot())

        elif path == "/api/timers":
            self._json_response({"timers": self._get_bridge().brain.timers.list_active()})

        elif path == "/api/memories":
            self._json_response({"memories": self._get_bridge().brain.memory.list_recent(30)})

        elif path == "/api/system":
            try:
                from host import voice_tools as _vt
            except ImportError:
                import voice_tools as _vt  # type: ignore
            self._json_response(_vt.get_system_stats())

        elif path == "/api/audio/last-mic.wav":
            wav_path = "/tmp/zoth_last_mic.wav"
            if not os.path.isfile(wav_path):
                self._error_response(404, "No mic recording captured yet")
                return
            with open(wav_path, "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(raw)))
            self._harden_headers()
            self.end_headers()
            self.wfile.write(raw)

        elif path == "/api/audio/clip.wav":
            sec = int(query.get("sec", ["30"])[0]) if query.get("sec") else 30
            wav = self._get_bridge().audio_hub.get_clip_wav(seconds=sec)
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.send_header("Content-Disposition", 'attachment; filename="zoth_live_clip.wav"')
            self.send_header("Cache-Control", "no-store")
            self._harden_headers()
            self.end_headers()
            self.wfile.write(wav)

        elif path.startswith("/api/audio/bookmark/") and path.endswith(".wav"):
            raw_id = path[len("/api/audio/bookmark/"):-len(".wav")]
            if not raw_id.isdigit():
                self._error_response(400, "Invalid bookmark id")
                return
            wav = self._get_bridge().audio_hub.get_bookmark_wav(int(raw_id))
            if wav is None:
                self._error_response(404, "Bookmark clip not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.send_header("Cache-Control", "no-store")
            self._harden_headers()
            self.end_headers()
            self.wfile.write(wav)

        elif path == "/api/qr.svg":
            target = (query.get("target", ["lan"])[0] or "lan").strip().lower()
            if target not in ("lan", "tailscale", "https"):
                self._error_response(400, "target must be lan, tailscale, or https")
                return
            net = _detect_network_urls(self.http_port, self.https_port)
            if target == "tailscale" and net.get("tailscale"):
                url = f"http://{net['tailscale']}:{net['http_port']}"
            elif target == "https" and net.get("https_port"):
                ip = net.get("lan") or net.get("tailscale") or "127.0.0.1"
                url = f"https://{ip}:{net['https_port']}"
            else:
                ip = net.get("lan") or net.get("tailscale") or "127.0.0.1"
                url = f"http://{ip}:{net['http_port']}"
            try:
                res = subprocess.run(
                    ["qrencode", "-t", "SVG", "-m", "2", "-o", "-", url],
                    capture_output=True,
                    timeout=3,
                    check=True,
                )
                svg = res.stdout
            except Exception:
                self._error_response(503, "QR encoder unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg)))
            self.send_header("Cache-Control", "no-store")
            self._harden_headers()
            self.end_headers()
            self.wfile.write(svg)

        elif path in ("/api/audio/pcm", "/api/audio/live.wav"):
            is_wav = (path == "/api/audio/live.wav")
            bridge = self._get_bridge()
            cid, q = bridge.subscribe_live_audio()
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav" if is_wav else "application/octet-stream")
            self.send_header("Cache-Control", "no-store, no-cache")
            self.send_header("Connection", "close")
            self._harden_headers()
            self.end_headers()
            try:
                if is_wav:
                    wav_hdr = struct.pack(
                        "<4sI4s4sIHHIIHH4sI",
                        b"RIFF", 0x7FFFFFFF, b"WAVE", b"fmt ", 16, 1, 1,
                        16000, 32000, 2, 16, b"data", 0x7FFFFFFF,
                    )
                    self.wfile.write(wav_hdr)
                    self.wfile.flush()
                silent_ka = b"\x00" * 640
                while True:
                    try:
                        chunk = q.get(timeout=0.5)
                    except queue.Empty:
                        chunk = silent_ka
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                bridge.unsubscribe_live_audio(cid)

        elif path == "/api/screen.png":
            bridge = self._get_bridge()
            bridge.ensure_mirror_active()
            png, seq, _ = bridge.screen_hub.latest()
            if png is None and bridge.connected():
                bridge.send_json({"snap": 1})
                png, _ = bridge.screen_hub.wait_next(seq, timeout=1.2)
            if png is None:
                self._error_response(404, "No TFT frame captured yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.send_header("Cache-Control", "no-store")
            self._harden_headers()
            self.end_headers()
            self.wfile.write(png)

        elif path == "/api/screen.mjpg":
            bridge = self._get_bridge()
            bridge.ensure_mirror_active()
            bridge.screen_hub.add_stream_viewer()
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=zothframe")
            self.send_header("Cache-Control", "no-store, no-cache")
            self.send_header("Connection", "close")
            self._harden_headers()
            self.end_headers()
            try:
                last_seq = -1
                if bridge.connected():
                    bridge.send_json({"snap": 1})
                while True:
                    png, seq = bridge.screen_hub.wait_next(last_seq, timeout=1.5)
                    if png is not None and seq != last_seq:
                        last_seq = seq
                        part = (
                            b"--zothframe\r\n"
                            b"Content-Type: image/png\r\n"
                            + f"Content-Length: {len(png)}\r\n\r\n".encode("ascii")
                            + png
                            + b"\r\n"
                        )
                        self.wfile.write(part)
                        self.wfile.flush()
                    elif not bridge.connected():
                        break
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                bridge.screen_hub.remove_stream_viewer()

        elif path == "/api/network":
            self._json_response(_detect_network_urls(self.http_port, self.https_port))

        elif path == "/api/exports":
            want_refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
            exp = self._get_bridge().exporter
            self._json_response({
                "storage": exp.storage_status(force_refresh=want_refresh),
                "jobs": exp.list_jobs(),
            })

        elif path == "/api/fields":
            self._json_response({"fields": FIELDS})

        elif path == "/api/ramps":
            self._json_response({"ramps": RAMPS})

        elif path == "/api/tubes":
            self._json_response({"tubes": TUBES})

        elif path == "/api/status":
            b = ZothOSHandler.bridge
            conn = b.connected() if b else (self.serial_conn is not None and bool(getattr(self.serial_conn, "is_open", False)))
            self._json_response({
                "connected": conn,
                "fields": FIELDS,
                "ramps": RAMPS,
                "tubes": TUBES,
                "board": b.snapshot().get("board") if b else {},
            })

        elif path.startswith("/api/field/"):
            field_name = path.split("/")[-1]
            if field_name in FIELDS:
                self._emit_board({"field": field_name})
                self._json_response({"status": "ok", "field": field_name})
            else:
                self._error_response(400, f"Unknown field: {field_name}")

        elif path.startswith("/api/ramp/"):
            ramp_name = path.split("/")[-1]
            if ramp_name in RAMPS:
                self._emit_board({"ramp": ramp_name})
                self._json_response({"status": "ok", "ramp": ramp_name})
            else:
                self._error_response(400, f"Unknown ramp: {ramp_name}")

        elif path.startswith("/api/tube/"):
            tube_name = path.split("/")[-1]
            if tube_name in TUBES:
                self._emit_board({"tube": tube_name})
                self._json_response({"status": "ok", "tube": tube_name})
            else:
                self._error_response(400, f"Unknown tube: {tube_name}")

        elif path.startswith("/api/hud/"):
            hud_name = path.split("/")[-1].strip().lower()
            if hud_name in HUD_MODES:
                self._emit_board({"hud": hud_name})
                self._json_response({"status": "ok", "hud": hud_name})
            else:
                self._error_response(400, f"Unknown HUD mode: {hud_name}")

        elif path == "/api/ping":
            self._emit_board({"ping": 1})
            self._json_response({"status": "pinged"})

        elif path == "/api/clear":
            self._emit_board({"clear": 1})
            self._json_response({"status": "cleared"})

        elif path == "/api/agents/list":
            self._json_response({"agents": self._list_agents()})

        elif path.startswith("/api/agent/"):
            parts = path.split("/")
            agent_name = parts[-2]
            action = parts[-1]
            if not AGENT_NAME_RE.match(agent_name or ""):
                self._error_response(400, "Invalid agent name")
                return
            if action == "start":
                self._emit_board({"chip": f">{agent_name[:10].upper()} RUN", "chip_col": "orange"})
                self._json_response({"status": "starting", "agent": agent_name})
            elif action == "stop":
                self._emit_board({"chip": ">ZOTH USB", "chip_col": "cyan"})
                self._json_response({"status": "stopping", "agent": agent_name})
            else:
                self._error_response(400, f"Unknown agent action: {action}")

        elif path == "/api/scan":
            want_wifi = query.get("wifi", ["0"])[0] in ("1", "true", "yes")
            want_ble = query.get("ble", ["0"])[0] in ("1", "true", "yes")
            if not want_wifi and not want_ble:
                self._error_response(400, "Pass wifi=1 and/or ble=1")
                return
            kind = "all" if (want_wifi and want_ble) else ("wifi" if want_wifi else "ble")
            sent = self._emit_board({"scan": kind})
            snap = self.collector.snapshot() if self.collector else {}
            self._json_response({
                "status": "scanning" if sent else "serial-offline",
                "kind": kind,
                "survey": snap,
            })

        elif path == "/api/survey":
            self._json_response(self._merged_survey_snapshot())

        elif path == "/api/survey/clear":
            if self.collector:
                self.collector.clear()
            self._json_response({"status": "cleared", "survey": self._merged_survey_snapshot()})

        elif path == "/api/wardrive/status":
            self._json_response(wardrive_host.get_status(survey_dir=self.survey_dir))

        elif path == "/api/wardrive/audit":
            want_refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
            self._json_response(
                wardrive_host.get_audit_report(
                    survey_dir=self.survey_dir,
                    regenerate=want_refresh,
                )
            )

        else:
            self._error_response(404, "Not found")

    # ----------------------------------------------------------------- POST --
    def _read_body(self, max_bytes: int = MAX_BODY_BYTES):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (ValueError, TypeError):
            return "", 400, "Invalid Content-Length"
        if length <= 0:
            return "", None, ""
        if length > max_bytes:
            remaining = min(length, max_bytes)
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(8192, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            self._error_response(413, "Request body too large")
            self.close_connection = True
            return None, 413, "Request body too large"
        try:
            raw = self.rfile.read(length)
        except OSError:
            return "", 400, "Unreadable request body"
        try:
            return raw.decode("utf-8"), None, ""
        except UnicodeDecodeError:
            return "", 400, "Request body must be UTF-8"

    def do_POST(self):
        path = urlparse(self.path).path
        limit = MAX_VOICE_BODY_BYTES if path in ("/api/voice/browser", "/api/audio/intercom") else MAX_BODY_BYTES
        body, err_code, err_msg = self._read_body(max_bytes=limit)
        if body is None:
            return
        if err_code:
            self._error_response(err_code, err_msg)
            return

        try:
            data = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self._error_response(400, "Invalid JSON")
            return
        if not isinstance(data, dict):
            self._error_response(400, "JSON payload must be an object")
            return

        if path in ("/api/ping", "/api/clear"):
            self._emit_board({"ping": 1} if path == "/api/ping" else {"clear": 1})
            self._json_response({"status": "pinged" if path == "/api/ping" else "cleared"})
            return

        if path == "/api/chat":
            prompt = str(data.get("prompt", "")).strip()
            if not prompt:
                self._error_response(400, "Missing prompt")
                return
            model = data.get("model")
            voice = data.get("voice")
            speak = bool(data.get("speak", True))
            res = self._get_bridge().ask_and_speak(
                prompt,
                model=str(model) if model else None,
                voice=str(voice) if voice else None,
                speak=speak,
            )
            self._json_response(res)
            return

        if path == "/api/chat/clear":
            self._get_bridge().brain.clear_history()
            self._emit_board({"clear": 1})
            self._emit_board({"hist_clear": 1})
            self._json_response({"ok": True})
            return

        if path == "/api/speak":
            text = str(data.get("text", "")).strip()
            if not text:
                self._error_response(400, "Missing text")
                return
            voice = data.get("voice")
            info = self._get_bridge().speak_text(text, voice=str(voice) if voice else None)
            self._json_response({"ok": True, **info})
            return

        if path == "/api/voice/record":
            ms = int(data.get("ms", 5500))
            ms = max(1000, min(8000, ms))
            sent = self._emit_board({"rec": ms})
            self._json_response({"ok": sent, "recording": sent, "ms": ms})
            return

        if path == "/api/voice/stop":
            sent = self._emit_board({"rec_stop": 1})
            self._json_response({"ok": sent})
            return

        if path == "/api/voice/barge-in":
            res = self._get_bridge().barge_in(reason="web")
            self._json_response(res)
            return

        if path == "/api/persona":
            bridge = self._get_bridge()
            if data.get("next"):
                p = bridge.cycle_persona(announce=bool(data.get("announce", False)))
            else:
                pid = str(data.get("persona", "zoth")).strip().lower()
                p = bridge.set_persona(pid, announce=bool(data.get("announce", False)))
            self._json_response({"ok": True, "persona": p})
            return

        if path == "/api/timers":
            bridge = self._get_bridge()
            action = str(data.get("action", "add")).strip().lower()
            if action == "cancel_all":
                n = bridge.brain.timers.cancel_all()
                self._emit_board({"timer_s": 0})
                self._json_response({"ok": True, "cancelled": n, "timers": []})
                return
            if action == "cancel":
                tid = int(data.get("id", 0))
                ok = bridge.brain.timers.cancel(tid)
                nxt = bridge.brain.timers.nearest_remaining()
                self._emit_board({"timer_s": nxt["remaining_s"] if nxt else 0})
                self._json_response({"ok": ok, "timers": bridge.brain.timers.list_active()})
                return
            sec = int(data.get("seconds", 60))
            lbl = str(data.get("label", "Timer")).strip() or "Timer"
            item = bridge.brain.timers.add(sec, label=lbl)
            nxt = bridge.brain.timers.nearest_remaining()
            if nxt:
                self._emit_board({"timer_s": nxt["remaining_s"], "sfx": "coin"})
            self._json_response({"ok": True, "timer": item, "timers": bridge.brain.timers.list_active()})
            return

        if path == "/api/memories":
            bridge = self._get_bridge()
            action = str(data.get("action", "add")).strip().lower()
            if action == "delete":
                mid = int(data.get("id", 0))
                ok = bridge.brain.memory.delete(mid)
                self._json_response({"ok": ok, "memories": bridge.brain.memory.list_recent(30)})
                return
            txt = str(data.get("text", "")).strip()
            if not txt:
                self._error_response(400, "Missing memory text")
                return
            item = bridge.brain.memory.add(txt, tag="web")
            self._json_response({"ok": True, "memory": item, "memories": bridge.brain.memory.list_recent(30)})
            return

        if path == "/api/voice/browser":
            ulaw_b64 = str(data.get("ulaw_b64", "")).strip()
            if not ulaw_b64:
                self._error_response(400, "Missing ulaw_b64 audio")
                return
            sr = int(data.get("sr", 16000))
            sr = 16000 if sr not in (8000, 16000) else sr
            model = data.get("model")
            voice = data.get("voice")
            speak = bool(data.get("speak", True))
            res = self._get_bridge().process_browser_audio(
                ulaw_b64,
                sr=sr,
                model=str(model) if model else None,
                voice=str(voice) if voice else None,
                speak=speak,
            )
            self._json_response(res)
            return

        if path == "/api/audio/monitor":
            bridge = self._get_bridge()
            en = data.get("enabled") if "enabled" in data else None
            pa = data.get("passive") if "passive" in data else None
            res = bridge.set_monitor_mode(
                enabled=bool(en) if en is not None else None,
                passive=bool(pa) if pa is not None else None,
            )
            self._json_response(res)
            return

        if path == "/api/audio/captions":
            en = bool(data.get("enabled", False))
            res = self._get_bridge().set_live_captions(en)
            self._json_response(res)
            return

        if path == "/api/audio/bookmark":
            lbl = str(data.get("label", "Manual Clip")).strip() or "Manual Clip"
            sec = int(data.get("seconds", 15))
            bridge = self._get_bridge()
            bm = bridge.audio_hub.save_bookmark(label=lbl, seconds=sec)
            self._json_response({"ok": True, "bookmark": bm, "bookmarks": bridge.audio_hub.list_bookmarks()})
            return

        if path == "/api/exports":
            kind = str(data.get("kind", "bundle")).strip().lower()
            dest = str(data.get("dest", "both")).strip().lower()
            bm_id = data.get("bookmark_id")
            sec = int(data.get("seconds", 30)) if data.get("seconds") is not None else 30
            lbl = str(data.get("label", "")).strip()
            res = self._get_bridge().exporter.export_item(
                kind=kind,
                dest=dest,
                bridge=self._get_bridge(),
                bookmark_id=int(bm_id) if bm_id is not None else None,
                seconds=sec,
                label=lbl,
            )
            if not res.get("ok"):
                self._error_response(400, str(res.get("error", "Export failed")))
                return
            self._json_response(res)
            return

        if path == "/api/audio/intercom":
            ulaw_b64 = str(data.get("ulaw_b64", "")).strip()
            if not ulaw_b64:
                self._error_response(400, "Missing ulaw_b64 audio")
                return
            sr = int(data.get("sr", 16000))
            sr = 16000 if sr not in (8000, 16000) else sr
            res = self._get_bridge().stream_intercom_audio(ulaw_b64, sr=sr)
            self._json_response(res)
            return

        if path == "/api/board/button":
            btn = str(data.get("btn", "")).strip().lower()
            res = self._get_bridge().send_remote_button(btn)
            if not res.get("ok"):
                self._error_response(400, str(res.get("error", "Invalid button")))
                return
            self._json_response(res)
            return

        if path == "/api/board/profile":
            prof = str(data.get("profile", "")).strip().lower()
            res = self._get_bridge().apply_profile(prof)
            if not res.get("ok"):
                self._error_response(400, str(res.get("error", "Invalid profile")))
                return
            self._json_response(res)
            return

        if path == "/api/board/menu":
            menu = data.get("menu")
            nav = data.get("nav")
            res = self._get_bridge().menu_control(
                menu=str(menu) if menu else None,
                nav=str(nav) if nav else None,
            )
            self._json_response(res)
            return

        if path == "/api/board/wifi":
            if data.get("clear"):
                ok = self._get_bridge().clear_board_wifi()
                self._json_response({"ok": ok, "status": "cleared"})
                return
            ssid = str(data.get("ssid", "")).strip()
            pw = str(data.get("pass", ""))
            if not ssid or len(ssid) > 64 or len(pw) > 128:
                self._error_response(400, "Valid SSID (1-64 chars) required")
                return
            ok = self._get_bridge().set_board_wifi(ssid, pw)
            self._json_response({"ok": ok, "ssid": ssid, "status": "connecting" if ok else "serial-offline"})
            return

        if path == "/api/board/control":
            cmd: Dict[str, Any] = {}
            for bool_k in ("sobel", "react", "paused", "vad", "hd", "stealth", "mute"):
                if bool_k in data:
                    cmd[bool_k] = 1 if data[bool_k] else 0
            if "vol" in data:
                cmd["vol"] = max(0, min(100, int(data["vol"])))
            if "bright" in data:
                cmd["bright"] = max(0, min(100, int(data["bright"])))
            if "mic_gain" in data:
                cmd["mic_gain"] = max(0, min(255, int(data["mic_gain"])))
            if "vad_thresh" in data:
                cmd["vad_thresh"] = max(6, min(40, int(data["vad_thresh"])))
            if "sfx" in data and str(data["sfx"]) in SFX_NAMES:
                cmd["sfx"] = str(data["sfx"])
            if "hud" in data and str(data["hud"]).strip().lower() in HUD_MODES:
                cmd["hud"] = str(data["hud"]).strip().lower()
            if "recal" in data and data["recal"]:
                cmd["recal"] = 1
            if "tone_hz" in data:
                cmd["tone_hz"] = max(120, min(4000, int(data["tone_hz"])))
                if "tone_ms" in data:
                    cmd["tone_ms"] = max(20, min(1200, int(data["tone_ms"])))
            if "diag" in data:
                cmd["diag"] = "audio"
            if "snap" in data:
                cmd["snap"] = 1
            if "mirror" in data:
                cmd["mirror"] = 1 if data["mirror"] else 0
            if "status" in data:
                cmd["status"] = 1
            if "model" in data and isinstance(data["model"], str) and data["model"].strip():
                self._get_bridge().brain.model = data["model"].strip()
                self._get_bridge()._save_prefs()
            if "voice" in data and isinstance(data["voice"], str) and data["voice"].strip():
                self._get_bridge()._voice_name = data["voice"].strip()
                self._get_bridge()._save_prefs()
            if "voice_speed" in data:
                self._get_bridge().set_voice_speed(float(data["voice_speed"]))
            if "persona" in data and isinstance(data["persona"], str) and data["persona"].strip():
                self._get_bridge().set_persona(data["persona"].strip(), announce=False)
            if "voice_mode" in data and isinstance(data["voice_mode"], str):
                self._get_bridge().set_voice_mode(data["voice_mode"])
            sent = self._emit_board(cmd) if cmd else True
            self._json_response({"ok": True, "sent": sent, "cmd": cmd})
            return

        if path == "/api/agents/spawn":
            agent = str(data.get("agent", "hermes")).strip().lower()
            task = str(data.get("task", "")).strip()
            if not AGENT_NAME_RE.match(agent) or not task:
                self._error_response(400, "Valid agent and non-empty task required")
                return
            res = self._get_bridge()._spawn_agent_job(agent, task)
            self._json_response(res)
            return

        if path == "/api/agent/run":
            agent_name = data.get("agent")
            params = data.get("params", {})
            if not isinstance(agent_name, str) or not AGENT_NAME_RE.match(agent_name):
                self._error_response(400, "Invalid agent name")
                return
            if not isinstance(params, dict):
                self._error_response(400, "Params must be a JSON object")
                return
            self._emit_board({"chip": f">{agent_name[:10].upper()} RUN", "chip_col": "orange"})
            self._json_response({"status": "running", "agent": agent_name})
            return

        elif path == "/api/bluetooth/connect":
            if not self.ble or not HAS_BLEAK:
                self._json_response({"status": "failed", "reason": "ble_unavailable"})
                return
            address = data.get("address")
            loop = asyncio.new_event_loop()
            if not address:
                async def _d():
                    addr = await self.ble.discover()
                    return await self.ble.connect(addr) if addr else False
                result = loop.run_until_complete(_d())
            else:
                result = loop.run_until_complete(self.ble.connect(address))
            self._json_response({"status": "connected" if result else "failed"})

        elif path == "/api/bluetooth/disconnect":
            if self.ble:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(self.ble.disconnect())
            self._json_response({"status": "disconnected"})

        elif path == "/api/keyboard/press":
            key = data.get("key")
            if self.ble:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(self.ble.send_key(key, pressed=True))
                self._json_response({"status": "pressed", "key": key})
            else:
                self._error_response(400, "Bluetooth not connected")

        elif path == "/api/wardrive/audit":
            self._json_response(
                wardrive_host.get_audit_report(
                    survey_dir=self.survey_dir,
                    regenerate=True,
                )
            )

        else:
            self._error_response(404, "Not found")

    # --------------------------------------------------------------- Helpers --
    def _harden_headers(self):
        # No X-Frame-Options by fleet rule (breaks :3000 iframe embed).
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json_response(self, data: Dict[str, Any]):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self._harden_headers()
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _error_response(self, code: int, message: str):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self._harden_headers()
        self.end_headers()
        self.wfile.write(json.dumps({"error": message}).encode("utf-8"))

    def _merged_survey_snapshot(self) -> Dict[str, Any]:
        persisted = wardrive_host.load_sightings(survey_dir=self.survey_dir)
        wifi_by_mac: Dict[str, Dict[str, Any]] = {}
        ble_by_mac: Dict[str, Dict[str, Any]] = {}

        for row in persisted["wifi"]:
            mac = (row.get("MAC") or "").upper()
            if mac:
                wifi_by_mac[mac] = dict(row)
        for row in persisted["ble"]:
            mac = (row.get("MAC") or "").upper()
            if mac:
                ble_by_mac[mac] = dict(row)

        if self.collector:
            snap = self.collector.snapshot()
            for row in snap.get("devices", {}).get("wifi", []):
                mac = (row.get("MAC") or "").upper()
                if mac:
                    item = dict(row)
                    item["src"] = "host" if item.get("src") == "host" else "board"
                    wifi_by_mac[mac] = item
            for row in snap.get("devices", {}).get("ble", []):
                mac = (row.get("MAC") or "").upper()
                if mac:
                    item = dict(row)
                    item["src"] = "host" if item.get("src") == "host" else "board"
                    ble_by_mac[mac] = item
            counters = dict(snap.get("counters", {}))
            jsonl_path = snap.get("jsonl", "")
            csv_path = snap.get("csv", "")
            running = bool(snap.get("running", False))
        else:
            paths = wardrive_host._paths_for(self.survey_dir)
            counters = {
                "wifi": persisted["counts"]["wifi"],
                "ble": persisted["counts"]["ble"],
                "lines": persisted["counts"]["lines"],
                "scanned": None,
                "stored": None,
            }
            jsonl_path = os.path.abspath(paths["jsonl"])
            csv_path = os.path.abspath(paths["csv"])
            running = False

        wifi_rows = list(wifi_by_mac.values())
        ble_rows = list(ble_by_mac.values())
        all_rows = wifi_rows + ble_rows
        host_count = sum(1 for r in all_rows if r.get("src") == "host")
        board_count = sum(1 for r in all_rows if r.get("src") != "host")

        return {
            "counters": counters,
            "unique_wifi": len(wifi_rows),
            "unique_ble": len(ble_rows),
            "host_count": host_count,
            "board_count": board_count,
            "devices": {"wifi": wifi_rows, "ble": ble_rows},
            "jsonl": jsonl_path,
            "csv": csv_path,
            "running": running,
        }

    def _list_agents(self) -> List[str]:
        return ["hermes", "agy", "zoth_agent"]

    # --------------------------------------------------------------- Web UI --
    def _get_ui(self) -> str:
        ui_path = os.path.join(_HOST_DIR, "web_ui.html")
        if os.path.isfile(ui_path):
            with open(ui_path, "r", encoding="utf-8") as f:
                return f.read()
        return "<!DOCTYPE html><html><body><script>function escHtml(s){return String(s);}</script>Missing host/web_ui.html</body></html>"

    def _legacy_ui_unused(self) -> str:
        field_opts = "".join(f'<option value="{f}">{f}</option>' for f in FIELDS)
        ramp_opts = "".join(f'<option value="{r}">{r}</option>' for r in RAMPS)
        tube_opts = "".join(f'<option value="{t}">{t}</option>' for t in TUBES)
        sfx_btns = "".join(f'<button class="btn-chip sfx-btn" data-sfx="{s}">{s}</button>' for s in SFX_NAMES)
        return f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>ZOTH OS v2.5 — ESP32-S3 AI Voice &amp; Lattice Deck</title>
  <style>
    :root {{
      --bg: #07080d;
      --surface: #0e111a;
      --surface-2: #151926;
      --gold: #d4af37;
      --amber: #f59e0b;
      --cyan: #00e5ff;
      --green: #3cdc82;
      --red: #f0505a;
      --text: #e8edf6;
      --muted: #8c97ac;
      --border: #232a3e;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, SFMono-Regular, Menlo, monospace;
      background: radial-gradient(circle at 12% -10%, rgba(212,175,55,0.07), transparent 42%),
                  radial-gradient(circle at 88% 0%, rgba(0,229,255,0.06), transparent 38%),
                  var(--bg);
      color: var(--text);
      min-height: 100vh;
      display: flex;
      flex-direction: column;
      line-height: 1.45;
      overflow-x: hidden;
    }}
    header {{
      position: sticky;
      top: 0;
      z-index: 20;
      background: rgba(14, 17, 26, 0.94);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border);
      padding: 12px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }}
    .brand {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .brand h1 {{
      color: var(--gold);
      font-size: 1.12rem;
      letter-spacing: 0.16em;
      font-weight: 800;
    }}
    .pill {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.72rem;
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--muted);
      white-space: nowrap;
    }}
    .dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #485168;
      display: inline-block;
      flex-shrink: 0;
    }}
    .dot.ok {{ background: var(--green); box-shadow: 0 0 8px var(--green); }}
    .dot.warn {{ background: var(--amber); box-shadow: 0 0 8px var(--amber); }}
    .dot.err {{ background: var(--red); box-shadow: 0 0 8px var(--red); }}
    .status-bar {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
    main {{
      flex: 1;
      width: 100%;
      max-width: 1360px;
      margin: 0 auto;
      padding: 16px 20px 32px;
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 16px;
    }}
    .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 14px;
      min-width: 0;
    }}
    .span-7 {{ grid-column: span 7; }}
    .span-5 {{ grid-column: span 5; }}
    .span-6 {{ grid-column: span 6; }}
    .span-12 {{ grid-column: span 12; }}
    .panel-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      border-bottom: 1px solid var(--border);
      padding-bottom: 10px;
    }}
    .panel h2 {{
      font-size: 0.84rem;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      color: var(--gold);
    }}
    .row {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .col {{ display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 130px; }}
    label {{ font-size: 0.72rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; }}
    select, input[type="text"], input[type="password"], textarea {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      color: var(--text);
      padding: 8px 10px;
      min-height: 40px;
      font-family: inherit;
      font-size: 0.84rem;
      width: 100%;
    }}
    select:focus-visible, input:focus-visible, textarea:focus-visible, button:focus-visible {{
      outline: 2px solid var(--cyan);
      outline-offset: 1px;
    }}
    button {{
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 6px;
      color: var(--text);
      padding: 8px 12px;
      min-height: 40px;
      cursor: pointer;
      font-family: inherit;
      font-size: 0.79rem;
      line-height: 1.1;
      transition: border-color 0.15s, background 0.15s, color 0.15s;
      white-space: nowrap;
    }}
    button:hover {{ border-color: var(--gold); color: var(--gold); }}
    button.primary {{
      background: linear-gradient(135deg, #d4af37, #f59e0b);
      color: #07080d;
      border-color: transparent;
      font-weight: 700;
    }}
    button.primary:hover {{ filter: brightness(1.08); color: #07080d; }}
    button.cyan {{
      border-color: rgba(0,229,255,0.45);
      color: var(--cyan);
      background: rgba(0,229,255,0.08);
    }}
    button.cyan.active {{
      background: var(--cyan);
      color: #07080d;
      font-weight: 700;
    }}
    button.active {{
      background: var(--gold);
      color: #07080d;
      border-color: var(--gold);
      font-weight: 700;
    }}
    .btn-chip {{ padding: 6px 10px; min-height: 36px; font-size: 0.74rem; }}
    button.danger {{
      border-color: rgba(240,80,90,0.48);
      color: var(--red);
      background: rgba(240,80,90,0.1);
    }}
    button.danger:hover {{ background: var(--red); color: #07080d; border-color: var(--red); }}
    .persona-bar {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      align-items: center;
    }}
    .persona-bar button {{ flex: 1 1 112px; text-align: center; }}
    .latency-strip {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      align-items: center;
      font-size: 0.72rem;
      color: var(--muted);
    }}
    .vault-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
    }}
    .list-box {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      min-height: 92px;
      max-height: 190px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 6px;
      font-size: 0.78rem;
    }}
    .list-item {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 6px 8px;
      border-radius: 5px;
      background: var(--surface-2);
      border: 1px solid var(--border);
    }}
    .list-item span {{ word-break: break-word; }}
    .list-item button {{ min-height: 28px; padding: 3px 8px; font-size: 0.7rem; flex-shrink: 0; }}
    @media (max-width: 760px) {{
      .vault-grid {{ grid-template-columns: 1fr; }}
    }}
    .vu-wrap {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .vu-bars {{
      display: grid;
      grid-template-columns: repeat(28, 1fr);
      gap: 3px;
      height: 12px;
    }}
    .vu-seg {{ background: #1c2233; border-radius: 2px; transition: background 0.08s; }}
    .vu-seg.low {{ background: var(--cyan); }}
    .vu-seg.mid {{ background: var(--green); }}
    .vu-seg.hi {{ background: var(--amber); }}
    .vu-seg.hot {{ background: #fff5e1; }}
    #audio-scope {{
      width: 100%;
      height: 54px;
      display: block;
      border-radius: 4px;
      background: #06080e;
      border: 1px solid #181e2e;
    }}
    .vu-meta {{
      display: flex;
      justify-content: space-between;
      font-size: 0.74rem;
      color: var(--muted);
      flex-wrap: wrap;
      gap: 6px;
    }}
    .mirror-frame {{
      background: #030407;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
    }}
    #shield-mirror {{
      width: 100%;
      max-width: 344px;
      aspect-ratio: 4 / 3;
      image-rendering: pixelated;
      background: #000;
      border-radius: 6px;
      border: 1px solid #263046;
      box-shadow: inset 0 0 0 1px rgba(255,255,255,0.03);
      display: block;
    }}
    .mirror-hint {{
      width: 100%;
      font-size: 0.7rem;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .quick-bar {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 6px;
    }}
    .quick-bar button {{
      width: 100%;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .chat-box {{
      flex: 1;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      min-height: 240px;
      max-height: 460px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
      font-size: 0.82rem;
    }}
    .msg {{
      padding: 8px 11px;
      border-radius: 6px;
      border: 1px solid var(--border);
      max-width: 92%;
      word-break: break-word;
    }}
    .msg.user {{ align-self: flex-end; background: rgba(0,229,255,0.08); border-color: rgba(0,229,255,0.28); }}
    .msg.assistant {{ align-self: flex-start; background: rgba(212,175,55,0.07); border-color: rgba(212,175,55,0.28); }}
    .msg-role {{ font-size: 0.68rem; color: var(--muted); margin-bottom: 3px; text-transform: uppercase; letter-spacing: 0.06em; }}
    .stat-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(100px, 1fr));
      gap: 8px;
    }}
    .stat-card {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
    }}
    .stat-label {{ font-size: 0.68rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }}
    .stat-value {{ font-size: 1rem; color: var(--gold); margin-top: 2px; font-weight: 700; }}
    .table-wrap {{ width: 100%; overflow-x: auto; }}
    .survey-table {{ width: 100%; border-collapse: collapse; font-size: 0.79rem; min-width: 480px; }}
    .survey-table th, .survey-table td {{
      padding: 6px 8px;
      border-bottom: 1px solid #1e2436;
      text-align: left;
      white-space: nowrap;
    }}
    .badge {{
      display: inline-block;
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 0.72rem;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
    }}
    .badge-host {{ border-color: var(--gold); color: var(--gold); }}
    .badge-board {{ border-color: #2f7d8f; color: var(--cyan); }}
    .badge-ok {{ border-color: #2d7a46; color: var(--green); }}
    .badge-warn {{ border-color: #9e6b1a; color: var(--amber); }}
    .audit-box {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 10px 12px;
      font-size: 0.75rem;
      line-height: 1.45;
      color: var(--text);
      white-space: pre-wrap;
      word-break: break-word;
      max-height: 220px;
      overflow-y: auto;
    }}
    .slider-row {{ display: flex; align-items: center; gap: 10px; width: 100%; }}
    input[type="range"] {{ flex: 1; accent-color: var(--gold); min-height: 28px; }}
    details.drawer {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
    }}
    details.drawer summary {{
      cursor: pointer;
      font-size: 0.74rem;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.08em;
      user-select: none;
    }}
    details.drawer[open] summary {{ margin-bottom: 10px; color: var(--gold); }}
    footer {{
      border-top: 1px solid var(--border);
      background: var(--surface);
      padding: 12px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      font-size: 0.75rem;
      color: var(--muted);
    }}
    footer a {{ color: var(--gold); text-decoration: none; }}
    @media (max-width: 980px) {{
      .span-7, .span-5, .span-6 {{ grid-column: span 12; }}
    }}
    @media (max-width: 600px) {{
      header {{ padding: 10px 12px; }}
      main {{ padding: 12px 12px 24px; gap: 12px; }}
      .panel {{ padding: 12px; }}
      .col {{ min-width: 100%; }}
      .quick-bar {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      button, .btn-chip {{ min-height: 44px; }}
      .row > button {{ flex: 1 1 auto; }}
    }}
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>ZOTH OS</h1>
      <span class="pill">LAFVIN ESP32-S3 &middot; v2.5</span>
      <span class="pill">1nc0gn30 &middot; NousResearch</span>
    </div>
    <div class="status-bar">
      <span class="pill"><span class="dot" id="status-esp32"></span><span id="lbl-esp32">ESP32</span></span>
      <span class="pill"><span class="dot" id="status-audio"></span><span id="lbl-audio">ES8311+ES7210</span></span>
      <span class="pill"><span class="dot" id="status-tts"></span><span id="lbl-tts">Kokoro</span></span>
      <span class="pill"><span class="dot" id="status-stt"></span><span id="lbl-stt">Whisper</span></span>
    </div>
  </header>

  <main>
    <!-- AI Voice & Chat Companion -->
    <section class="panel span-7">
      <div class="panel-head">
        <h2>AI Voice Companion</h2>
        <div class="row">
          <button id="btn-mic-rec" class="btn-chip cyan">Listen Shield Mic</button>
          <button id="btn-browser-mic" class="btn-chip">Talk (Browser Mic)</button>
          <button id="btn-barge-in" class="btn-chip danger">Stop / Barge-In</button>
          <button id="btn-vad-toggle" class="btn-chip active">VAD: ON</button>
          <button id="btn-play-last" class="btn-chip">Last WAV</button>
        </div>
      </div>

      <div class="persona-bar" id="persona-bar" aria-label="AI Personas synced with hardware double-tap UP">
        <button class="btn-chip persona-btn active" data-persona="zoth">ZOTH Core</button>
        <button class="btn-chip persona-btn" data-persona="architect">Architect</button>
        <button class="btn-chip persona-btn" data-persona="concierge">Concierge</button>
        <button class="btn-chip persona-btn" data-persona="coach">Coach</button>
        <button class="btn-chip persona-btn" data-persona="brief">Brief</button>
      </div>

      <div class="vu-wrap">
        <div class="vu-bars" id="vu-bars"></div>
        <canvas id="audio-scope" width="600" height="54" aria-label="Live ES7210 microphone RMS oscilloscope"></canvas>
        <div class="vu-meta">
          <span id="vu-state">EARS: SILENT &middot; RMS 0.0000 &middot; FLOOR 0.0040</span>
          <span id="vu-diag">ES8311 + ES7210: waiting for telemetry</span>
        </div>
        <div class="latency-strip">
          <span class="badge" id="lat-route">Route: idle</span>
          <span class="badge" id="lat-stt">STT: -- ms</span>
          <span class="badge" id="lat-ttfa">TTFA: -- ms</span>
          <span class="badge" id="lat-tts">TTS: -- ms</span>
          <span class="badge" id="lat-pcm">PCM16: --</span>
        </div>
      </div>

      <div class="row">
        <div class="col">
          <label for="voice-mode-select">Voice Trigger</label>
          <select id="voice-mode-select">
            <option value="open">Hands-Free Open</option>
            <option value="wake">Wake Word: Zoth</option>
            <option value="ptt">Push-to-Talk Only</option>
          </select>
        </div>
        <div class="col">
          <label for="model-select">Ollama Model</label>
          <select id="model-select"><option value="zoth-fast:latest">zoth-fast:latest</option></select>
        </div>
        <div class="col">
          <label for="voice-select">Kokoro Voice</label>
          <select id="voice-select">
            <option value="af_heart">af_heart</option>
            <option value="af_bella">af_bella</option>
            <option value="af_nova">af_nova</option>
            <option value="am_adam">am_adam</option>
            <option value="am_fenrir">am_fenrir</option>
            <option value="bf_emma">bf_emma</option>
            <option value="bm_george">bm_george</option>
          </select>
        </div>
      </div>

      <div class="quick-bar" aria-label="Quick voice and hardware actions">
        <button class="btn-chip quick-prompt" data-prompt="check system stats">System Stats</button>
        <button class="btn-chip quick-prompt" data-prompt="set a timer for 1 minute for coffee">Timer 1m</button>
        <button class="btn-chip quick-prompt" data-prompt="recall my notes">Recall Notes</button>
        <button class="btn-chip quick-prompt" data-prompt="switch to merkaba in gold">Merkaba Gold</button>
        <button class="btn-chip quick-prompt" data-prompt="scan wifi">Scan WiFi</button>
        <button class="btn-chip quick-prompt" data-prompt="ask hermes report uptime in one line">Ask Hermes</button>
      </div>

      <div class="chat-box" id="chat-box">
        <div class="msg assistant">
          <div class="msg-role">ZOTH</div>
          <div>Hold UP on the shield to talk, click Talk (Browser Mic), or type below. Local Whisper STT &rarr; Ollama &rarr; Kokoro neural voice plays directly from the shield speaker.</div>
        </div>
      </div>

      <div class="row">
        <input type="text" id="chat-input" placeholder="Ask ZOTH, issue a face command, or 'ask hermes ...'" style="flex:1; min-width:190px;">
        <button id="btn-chat-send" class="primary">Ask &amp; Speak</button>
        <button id="btn-say-raw">Speak Text</button>
        <button id="btn-chat-clear">Clear</button>
      </div>
    </section>

    <!-- Live 320x240 Shield Mirror & Hardware Deck -->
    <section class="panel span-5">
      <div class="panel-head">
        <h2>320x240 Shield Deck</h2>
        <span class="badge" id="board-fps-badge">-- FPS</span>
      </div>

      <div class="mirror-frame">
        <canvas id="shield-mirror" width="320" height="240" aria-label="Live 320x240 ESP32-S3 display HUD mirror"></canvas>
        <div class="mirror-hint">
          <span>Hold DN: Open Menu &middot; Hold UP: PTT &middot; UP x2: Persona</span>
          <span>Menu: UP/DN move &middot; Hold UP select &middot; Hold DN back</span>
        </div>
      </div>

      <div class="col" style="min-width:100%;">
        <label>On-Device TFT Menu Remote &middot; <span id="menu-state-lbl" style="color:var(--cyan);">LIVE LATTICE</span></label>
        <div class="row">
          <button class="btn-chip cyan menu-go" data-menu="toggle" id="btn-menu-toggle">Menu</button>
          <button class="btn-chip menu-go" data-menu="modes">Modes</button>
          <button class="btn-chip menu-go" data-menu="history">History</button>
          <button class="btn-chip menu-go" data-menu="wardrive">Wardrive</button>
          <button class="btn-chip menu-go" data-menu="wifi">Wi-Fi</button>
          <button class="btn-chip menu-go" data-menu="settings">Settings</button>
          <button class="btn-chip menu-go" data-menu="system">System</button>
        </div>
        <div class="row">
          <button class="btn-chip menu-nav" data-nav="up">&uarr; Up</button>
          <button class="btn-chip menu-nav" data-nav="down">&darr; Down</button>
          <button class="btn-chip cyan menu-nav" data-nav="select">Select / Set</button>
          <button class="btn-chip menu-nav" data-nav="back">Back / Exit</button>
        </div>
      </div>

      <div class="row">
        <div class="col">
          <label for="field-select">Field</label>
          <select id="field-select">{field_opts}</select>
        </div>
        <div class="col">
          <label for="ramp-select">Ramp</label>
          <select id="ramp-select">{ramp_opts}</select>
        </div>
        <div class="col">
          <label for="tube-select">Tube</label>
          <select id="tube-select">{tube_opts}</select>
        </div>
      </div>

      <div class="row">
        <button id="btn-sobel" class="btn-chip active">Sobel</button>
        <button id="btn-react" class="btn-chip active">Reactive</button>
        <button id="btn-pause" class="btn-chip">Pause</button>
        <button id="btn-ping" class="btn-chip">Ping</button>
        <button id="btn-clear" class="btn-chip">Clear</button>
        <button id="btn-diag" class="btn-chip">Audio Diag</button>
      </div>

      <div class="row">
        <div class="col">
          <label>Speaker Volume: <span id="vol-val">75</span>%</label>
          <div class="slider-row">
            <input type="range" id="vol-slider" min="0" max="100" value="75">
          </div>
        </div>
        <div class="col">
          <label>VAD Trigger: <span id="vad-sens-val">0.011</span></label>
          <div class="slider-row">
            <input type="range" id="vad-sens-slider" min="6" max="40" value="11">
          </div>
        </div>
        <div class="col">
          <label>Voice Speed: <span id="speed-val">1.08</span>x</label>
          <div class="slider-row">
            <input type="range" id="speed-slider" min="85" max="135" value="108">
          </div>
        </div>
      </div>

      <div class="col" style="min-width:100%;">
        <label>Synthesized SFX Soundboard</label>
        <div class="row">{sfx_btns}</div>
      </div>

      <div class="col" style="min-width:100%;">
        <label>Agent Dispatch (Header Chip Sync)</label>
        <div class="row">
          <select id="agent-select" style="width:auto; min-width:100px;">
            <option value="hermes">hermes</option>
            <option value="agy">agy</option>
          </select>
          <input type="text" id="agent-task" placeholder="One-shot agent task..." style="flex:1; min-width:120px;">
          <button id="btn-agent-spawn" class="cyan">Spawn</button>
        </div>
        <div id="agent-jobs" style="font-size:0.74rem; color:var(--muted);">No agent jobs yet.</div>
      </div>

      <details class="drawer" id="wifi-drawer">
        <summary>Optional Shield Wi-Fi (NVS) &middot; <span id="wifi-status-lbl">USB mode</span></summary>
        <div class="row" style="margin-bottom:8px;">
          <input type="text" id="wifi-ssid" placeholder="2.4 GHz Wi-Fi SSID" style="flex:1; min-width:120px;">
          <input type="password" id="wifi-pass" placeholder="Password (never logged)" style="flex:1; min-width:120px;">
        </div>
        <div class="row">
          <button id="btn-wifi-save" class="btn-chip cyan">Save &amp; Connect</button>
          <button id="btn-wifi-clear" class="btn-chip">USB-Only (Clear)</button>
        </div>
      </details>
    </section>

    <!-- Live Timers & Voice Memory Vault -->
    <section class="panel span-12">
      <div class="panel-head">
        <h2>Voice Timers &amp; Persistent Memory Vault</h2>
        <span class="badge" id="sys-stats-badge">Host: loading...</span>
      </div>
      <div class="vault-grid">
        <div class="col" style="gap:8px;">
          <label>Live Countdown Timers (Synced to Shield TFT + Alarm Chime)</label>
          <div class="row">
            <button class="btn-chip timer-quick" data-sec="60" data-lbl="1 Min">+1m</button>
            <button class="btn-chip timer-quick" data-sec="300" data-lbl="5 Min">+5m</button>
            <button class="btn-chip timer-quick" data-sec="900" data-lbl="Focus">+15m</button>
            <input type="text" id="timer-label" placeholder="Label (e.g. Coffee)" style="flex:1; min-width:110px;">
            <input type="text" id="timer-secs" placeholder="Sec" value="120" style="width:68px; flex:0 0 68px;">
            <button id="btn-timer-add" class="btn-chip cyan">Start</button>
            <button id="btn-timer-clear" class="btn-chip">Clear</button>
          </div>
          <div class="list-box" id="timers-list"><span style="color:var(--muted);">No active timers. Say "set a 2 minute timer for coffee" or start one above.</span></div>
        </div>
        <div class="col" style="gap:8px;">
          <label>Persistent Voice Memory Vault (Say "remember that..." or "recall...")</label>
          <div class="row">
            <input type="text" id="mem-input" placeholder="Save a desk note for ZOTH to recall..." style="flex:1; min-width:150px;">
            <button id="btn-mem-add" class="btn-chip cyan">Save Note</button>
          </div>
          <div class="list-box" id="memories-list"><span style="color:var(--muted);">No saved voice memories yet.</span></div>
        </div>
      </div>
    </section>

    <!-- RF Survey · Wardriving -->
    <section class="panel span-6">
      <div class="panel-head">
        <h2>RF Survey &middot; Wardriving</h2>
        <div class="row">
          <button id="btn-scan-wifi" class="btn-chip">Scan WiFi</button>
          <button id="btn-scan-ble" class="btn-chip">Scan BLE</button>
          <button id="btn-scan-all" class="btn-chip">Both</button>
          <button id="btn-survey-clear" class="btn-chip">Clear</button>
        </div>
      </div>
      <div id="survey-summary" style="font-size:0.79rem; color:var(--muted);">No scan yet.</div>
      <div class="table-wrap">
        <table class="survey-table">
          <thead>
            <tr style="border-bottom:1px solid var(--border); color:var(--amber);">
              <th>Type</th><th>Source</th><th>SSID / Name</th><th>MAC</th><th>Ch</th><th>RSSI</th>
            </tr>
          </thead>
          <tbody id="survey-tbody"></tbody>
        </table>
      </div>
    </section>

    <!-- Host Wardrive & Audit Report -->
    <section class="panel span-6" id="wardrive-panel">
      <div class="panel-head">
        <h2>Host Wardrive &amp; Audit Report</h2>
        <div class="row">
          <button id="btn-wardrive-status" class="btn-chip">Refresh</button>
          <button id="btn-wardrive-audit" class="btn-chip">Audit</button>
        </div>
      </div>
      <div class="row">
        <span class="badge" id="wd-badge-kismet">Kismet: &mdash;</span>
        <span class="badge" id="wd-badge-mon">mon0: &mdash;</span>
        <span class="badge" id="wd-badge-logs">JS1: 0</span>
      </div>
      <div class="stat-grid">
        <div class="stat-card"><div class="stat-label">Unique APs</div><div class="stat-value" id="wd-stat-aps">0</div></div>
        <div class="stat-card"><div class="stat-label">Open</div><div class="stat-value" id="wd-stat-open">0</div></div>
        <div class="stat-card"><div class="stat-label">WEP</div><div class="stat-value" id="wd-stat-wep">0</div></div>
        <div class="stat-card"><div class="stat-label">WPA/TKIP</div><div class="stat-value" id="wd-stat-wpa">0</div></div>
        <div class="stat-card"><div class="stat-label">WPS On</div><div class="stat-value" id="wd-stat-wps">0</div></div>
      </div>
      <div id="wardrive-audit-meta" style="font-size:0.75rem; color:var(--muted);">Loading host wardrive status&hellip;</div>
      <pre class="audit-box" id="wardrive-audit-md">No audit report generated yet.</pre>
    </section>

    <!-- Live Serial Telemetry Tail -->
    <section class="panel span-12">
      <div class="panel-head">
        <h2>Live ESP32-S3 Serial Telemetry</h2>
        <span class="badge" id="board-mem-badge">Heap: -- &middot; PSRAM: --</span>
      </div>
      <pre class="audit-box" id="serial-tail" style="max-height:140px;">Waiting for ESP32-S3 telemetry...</pre>
    </section>
  </main>

  <footer>
    <span>Engineered by Neal Frazier Tech (<a href="https://github.com/1nc0gn30" target="_blank" rel="noreferrer">@1nc0gn30</a>) &bull; <a href="https://nullai.tech" target="_blank" rel="noreferrer">NullAI Platform</a></span>
    <span><a href="https://buy.stripe.com/3cIfZg27PdKo2D64Ocfw40X" target="_blank" rel="noreferrer">Buy Us a Coffee</a></span>
  </footer>

  <script>
    const vuBarsEl = document.getElementById('vu-bars');
    for (let i = 0; i < 28; i++) {{
      const d = document.createElement('div');
      d.className = 'vu-seg';
      vuBarsEl.appendChild(d);
    }}
    const vuSegs = Array.from(vuBarsEl.children);

    const TUBE_HEX = {{
      gold: '#e0bc4a', amber: '#f5a623', emerald: '#3cdc82',
      cyan: '#00e5ff', crimson: '#f0505a', neon: '#b967ff'
    }};

    let lastState = {{
      sobel: true, react: true, paused: false, vad: true, vadThresh: 11, recording: false,
      field: 'sigil', ramp: 'ascii', tube: 'gold', fps: 12, mode: 0,
      ip: 'USB', level: 0, rms: 0, floor: 0.004, state: 'silence',
      speaking: false, caption: '', captionIsReply: true, chip: '>ZOTH CORE',
      persona: 'zoth', timerSec: 0
    }};
    let levelHistory = [];
    let modelsLoaded = false;
    let lastWifiPickTs = 0;

    function escHtml(s) {{
      return String(s == null ? '' : s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    }}

    function renderVU(level, rms, floor, state, speaking) {{
      const lit = Math.max(0, Math.min(28, Math.round((Number(level) || 0) * 28)));
      for (let i = 0; i < 28; i++) {{
        let cls = 'vu-seg';
        if (i < lit) {{
          const f = i / 27;
          cls += f > 0.88 ? ' hot' : f > 0.70 ? ' hi' : speaking ? ' mid' : ' low';
        }}
        vuSegs[i].className = cls;
      }}
      const tag = speaking ? 'SPEAKING' : String(state || 'silence').toUpperCase();
      document.getElementById('vu-state').textContent =
        'EARS: ' + tag + ' · RMS ' + (Number(rms) || 0).toFixed(4) +
        ' · FLOOR ' + (Number(floor) || 0.008).toFixed(4);
    }}

    function drawScope() {{
      const c = document.getElementById('audio-scope');
      const ctx = c.getContext('2d');
      const w = c.width, h = c.height;
      ctx.fillStyle = '#06080e';
      ctx.fillRect(0, 0, w, h);

      // Subtle grid lines
      ctx.strokeStyle = '#141a29';
      ctx.lineWidth = 1;
      for (let y = 14; y < h; y += 14) {{
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
      }}
      if (!levelHistory.length) return;

      const maxRms = 0.05;
      // Adaptive noise-floor line (gold)
      const floorVal = levelHistory[levelHistory.length - 1].floor || 0.004;
      const fy = h - Math.min(0.92, floorVal / maxRms) * (h - 6) - 3;
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = 'rgba(212,175,55,0.55)';
      ctx.beginPath(); ctx.moveTo(0, fy); ctx.lineTo(w, fy); ctx.stroke();
      // Live VAD trigger threshold line (cyan dashed)
      if (lastState.vad) {{
        const vadCut = Math.max((lastState.vadThresh || 11) * 0.001, floorVal * 3.1);
        const vy = h - Math.min(0.94, vadCut / maxRms) * (h - 6) - 3;
        ctx.strokeStyle = 'rgba(0,229,255,0.45)';
        ctx.beginPath(); ctx.moveTo(0, vy); ctx.lineTo(w, vy); ctx.stroke();
      }}
      ctx.restore();

      // RMS trace
      ctx.beginPath();
      const step = w / Math.max(1, levelHistory.length - 1);
      levelHistory.forEach((p, idx) => {{
        const x = idx * step;
        const val = p.speaking ? Math.max(p.rms, p.level * 0.06) : p.rms;
        const y = h - Math.min(0.95, val / maxRms) * (h - 6) - 3;
        if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }});
      ctx.strokeStyle = lastState.speaking ? '#3cdc82' : '#00e5ff';
      ctx.lineWidth = 1.8;
      ctx.stroke();
    }}

    // Live 320x240 Hardware HUD Mirror (lightweight phosphor simulation)
    function drawMirror(ts) {{
      const c = document.getElementById('shield-mirror');
      if (!c) return;
      const ctx = c.getContext('2d');
      const t = (ts || 0) * 0.001;
      const col = TUBE_HEX[lastState.tube] || '#e0bc4a';
      ctx.fillStyle = '#000';
      ctx.fillRect(0, 0, 320, 240);

      // Header bar
      ctx.font = 'bold 9px monospace';
      ctx.fillStyle = col;
      ctx.fillText(String(lastState.field || 'sigil').toUpperCase(), 4, 10);
      ctx.fillStyle = '#78808c';
      ctx.fillText(String(lastState.ramp || 'ascii').toUpperCase(), 92, 10);
      const modeChip = lastState.mode === 1 ? '*LISTEN' : lastState.mode === 2 ? '*THINK'
                     : lastState.mode === 3 ? '*SPEAK' : lastState.mode === 4 ? '*RFSCAN'
                     : (lastState.chip || '>ZOTH USB');
      ctx.fillStyle = lastState.mode === 1 ? '#00ebff' : lastState.mode === 2 ? '#f5a528'
                    : lastState.mode === 3 ? '#3cdc82' : '#00ebff';
      ctx.fillText(modeChip.slice(0, 14), 192, 10);
      ctx.fillStyle = '#5a6270';
      ctx.fillText(Math.round(lastState.fps || 30) + 'FPS', 284, 10);
      ctx.fillStyle = '#3a404a';
      ctx.fillRect(0, 12, 320, 1);

      // Animated glyph lattice inside viewport (13..204)
      const energy = lastState.speaking ? 0.85 : (lastState.react ? lastState.level : 0.15);
      const glyphs = lastState.ramp === 'braille' ? '⠀⠄⠆⠇⠏⠟⠿⣿' : ' .:-=+*#%@';
      ctx.font = '8px monospace';
      const speed = lastState.mode === 2 ? 2.1 : 1.0;
      for (let r = 0; r < 18; r++) {{
        const ny = (r - 8.5) / 8.5;
        for (let cc = 0; cc < 40; cc++) {{
          const nx = (cc - 19.5) / 14.0;
          const rad = Math.hypot(nx, ny);
          const ang = Math.atan2(ny, nx);
          let v = 0;
          if (lastState.field === 'radar') {{
            const sweep = ((ang - t * 2.2 * speed) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2);
            v = Math.max(0, 1 - sweep / 1.4) * (rad < 1.1 ? 1 : 0) + (Math.abs((rad * 4) % 1) < 0.08 ? 0.35 : 0);
          }} else if (lastState.field === 'merkaba') {{
            const a1 = Math.sin(ang * 3 + t * speed) * 0.45 + 0.55;
            const a2 = Math.sin(ang * 3 - t * speed + 1.04) * 0.45 + 0.55;
            v = Math.exp(-Math.pow((rad - a1 * 0.85) * 4.5, 2)) + Math.exp(-Math.pow((rad - a2 * 0.85) * 4.5, 2));
          }} else {{
            const wave = Math.sin(rad * 7.5 - t * 3.0 * speed + Math.cos(ang * 4 + t)) * 0.5 + 0.5;
            v = wave * Math.exp(-rad * (0.95 - energy * 0.35));
          }}
          v = Math.max(0, Math.min(1, v * (0.75 + energy * 0.7)));
          const gi = Math.floor(v * (glyphs.length - 1));
          if (gi <= 0) continue;
          ctx.globalAlpha = 0.25 + v * 0.75;
          ctx.fillStyle = v > 0.86 ? '#fff5e1' : col;
          ctx.fillText(glyphs[gi], 4 + cc * 7.8, 23 + r * 10.2);
        }}
      }}
      ctx.globalAlpha = 1;

      // Rules & VU bar (clean breathing room matching PanelDraw.h)
      ctx.fillStyle = lastState.mode === 1 ? '#00ebff' : lastState.mode === 3 ? '#3cdc82' : '#3a404a';
      ctx.fillRect(0, 203, 320, 1);
      const lit = Math.round(Math.min(1, Math.max(0, lastState.level || 0)) * 38);
      for (let i = 0; i < 38; i++) {{
        ctx.fillStyle = i < lit ? (i > 33 ? '#fff5e1' : i > 26 ? '#f5a528' : col) : '#2a303c';
        ctx.fillRect(6 + i * 8, 205, 7, 4);
      }}
      ctx.font = '8px monospace';
      ctx.fillStyle = '#a0aab8';
      ctx.fillText('EARS ' + String(lastState.speaking ? 'SPEAKING' : lastState.state).toUpperCase() +
                   ' RMS' + (Number(lastState.rms) || 0).toFixed(3) + (lastState.vad ? ' VAD' : ''), 4, 218);
      let rightTag = String(lastState.ip || 'USB');
      let rightCol = '#5a6270';
      if (lastState.timerSec > 0) {{
        const mm = String(Math.floor(lastState.timerSec / 60)).padStart(2, '0');
        const ss = String(lastState.timerSec % 60).padStart(2, '0');
        rightTag = 'T' + mm + ':' + ss;
        rightCol = '#f5a528';
      }}
      ctx.fillStyle = rightCol;
      ctx.fillText(rightTag, 314 - rightTag.length * 5, 218);
      ctx.fillStyle = '#3a404a';
      ctx.fillRect(0, 221, 320, 1);
      ctx.fillStyle = lastState.captionIsReply ? '#ffffff' : '#c6ced8';
      const cap = (lastState.caption ? ((lastState.captionIsReply ? 'ZOTH> ' : 'HEARD> ') + lastState.caption) : 'READY · HOLD UP TO TALK').toUpperCase();
      ctx.fillText(cap.slice(0, 50), 4, 230);
      if (cap.length > 50) ctx.fillText(cap.slice(50, 100), 4, 238);
      requestAnimationFrame(drawMirror);
    }}
    requestAnimationFrame(drawMirror);

    function renderChat(items) {{
      if (!items || !items.length) return;
      const box = document.getElementById('chat-box');
      const atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 40;
      box.innerHTML = items.map(m =>
        '<div class="msg ' + (m.role === 'user' ? 'user' : 'assistant') + '">' +
        '<div class="msg-role">' + escHtml(m.role === 'user' ? 'YOU' : 'ZOTH') +
        (m.meta && m.meta.model ? ' · ' + escHtml(m.meta.model) : '') +
        (m.meta && m.meta.route === 'intent' ? ' · HARDWARE' : '') + '</div>' +
        '<div>' + escHtml(m.text) + '</div></div>'
      ).join('');
      if (atBottom) box.scrollTop = box.scrollHeight;
    }}

    async function pollCompanion() {{
      try {{
        const r = await fetch('/api/companion');
        const d = await r.json();
        const b = d.board || {{}};
        const lv = d.level || {{}};
        const diag = d.audio_diag || {{}};

        document.getElementById('status-esp32').className = 'dot ' + (d.connected ? 'ok' : 'err');
        document.getElementById('lbl-esp32').textContent = d.connected ? (d.port || 'USB') : 'OFFLINE';

        document.getElementById('status-audio').className = 'dot ' + (b.audio ? 'ok' : 'warn');
        document.getElementById('status-tts').className = 'dot ' + (d.tts && d.tts.kokoro_available ? 'ok' : 'warn');
        document.getElementById('status-stt').className = 'dot ' + (d.stt && (d.stt.ready || d.stt.venv_present) ? 'ok' : 'warn');

        if (Array.isArray(d.level_history)) levelHistory = d.level_history;
        lastState.level = Number(lv.level || 0);
        lastState.rms = Number(lv.rms || 0);
        lastState.floor = Number(lv.floor || b.floor || 0.008);
        lastState.state = lv.state || 'silence';
        lastState.speaking = !!lv.speaking;
        lastState.mode = Number(lv.mode != null ? lv.mode : (b.mode || 0));
        lastState.ip = b.ip || 'USB';
        lastState.fps = Number(b.fps || 30);
        lastState.caption = b.caption || '';
        lastState.captionIsReply = b.caption_is_reply !== false;
        lastState.chip = b.chip || '>ZOTH USB';
        if (b.field) lastState.field = b.field;
        if (b.ramp) lastState.ramp = b.ramp;
        if (b.tube) lastState.tube = b.tube;

        renderVU(lastState.level, lastState.rms, lastState.floor, lastState.state, lastState.speaking);
        drawScope();

        if (diag.es8311_id) {{
          document.getElementById('vu-diag').textContent =
            'ES8311 0x' + diag.es8311_id +
            (diag.es7210_id ? ' · ES7210 0x' + diag.es7210_id : '') +
            ' · L=' + Number(diag.l_rms || 0).toFixed(4) +
            ' (' + (diag.slot || 'L') + ')';
        }}

        if (b.menu_open != null) {{
          const ml = document.getElementById('menu-state-lbl');
          ml.textContent = b.menu_open ? ('MENU: ' + String(b.menu_page || 'main').toUpperCase()) : 'LIVE LATTICE';
          document.getElementById('btn-menu-toggle').classList.toggle('active', !!b.menu_open);
        }}
        if (b.wifi_pick && b.wifi_pick.ssid && b.wifi_pick.ts !== lastWifiPickTs) {{
          lastWifiPickTs = b.wifi_pick.ts;
          const wd = document.getElementById('wifi-drawer');
          if (wd) wd.open = true;
          document.getElementById('wifi-ssid').value = b.wifi_pick.ssid;
          document.getElementById('wifi-pass').focus();
        }}

        document.getElementById('wifi-status-lbl').textContent =
          (b.ip && b.ip !== 'USB') ? (b.ip + (b.ssid ? ' (' + b.ssid + ')' : '')) : 'USB mode';

        if (b.field && document.activeElement !== document.getElementById('field-select'))
          document.getElementById('field-select').value = b.field;
        if (b.ramp && document.activeElement !== document.getElementById('ramp-select'))
          document.getElementById('ramp-select').value = b.ramp;
        if (b.tube && document.activeElement !== document.getElementById('tube-select'))
          document.getElementById('tube-select').value = b.tube;

        lastState.sobel = !!b.sobel;
        lastState.react = !!b.react;
        lastState.paused = !!b.paused;
        lastState.vad = !!b.vad;
        lastState.recording = !!d.recording;

        document.getElementById('btn-sobel').classList.toggle('active', lastState.sobel);
        document.getElementById('btn-react').classList.toggle('active', lastState.react);
        document.getElementById('btn-pause').classList.toggle('active', lastState.paused);
        const vadBtn = document.getElementById('btn-vad-toggle');
        vadBtn.textContent = 'VAD: ' + (lastState.vad ? 'ON' : 'OFF');
        vadBtn.classList.toggle('active', lastState.vad);

        const recBtn = document.getElementById('btn-mic-rec');
        recBtn.textContent = lastState.recording ? 'Stop Shield Mic' : 'Listen Shield Mic';
        recBtn.classList.toggle('active', lastState.recording);

        if (typeof b.vol === 'number' && document.activeElement !== document.getElementById('vol-slider')) {{
          document.getElementById('vol-slider').value = b.vol;
          document.getElementById('vol-val').textContent = b.vol;
        }}
        if (typeof b.vad_thresh === 'number') {{
          lastState.vadThresh = b.vad_thresh;
          if (document.activeElement !== document.getElementById('vad-sens-slider')) {{
            document.getElementById('vad-sens-slider').value = b.vad_thresh;
            document.getElementById('vad-sens-val').textContent = (b.vad_thresh * 0.001).toFixed(3);
          }}
        }}
        if (d.voice_mode && document.activeElement !== document.getElementById('voice-mode-select')) {{
          document.getElementById('voice-mode-select').value = d.voice_mode;
        }}
        if (d.voice && document.activeElement !== document.getElementById('voice-select')) {{
          document.getElementById('voice-select').value = d.voice;
        }}
        if (typeof d.voice_speed === 'number' && document.activeElement !== document.getElementById('speed-slider')) {{
          document.getElementById('speed-slider').value = Math.round(d.voice_speed * 100);
          document.getElementById('speed-val').textContent = d.voice_speed.toFixed(2);
        }}
        if (d.persona) {{
          lastState.persona = d.persona;
          document.querySelectorAll('.persona-btn').forEach(btn => {{
            btn.classList.toggle('active', btn.dataset.persona === d.persona);
          }});
        }}
        const met = d.metrics || {{}};
        document.getElementById('lat-route').textContent = 'Route: ' + (met.route || 'idle');
        document.getElementById('lat-stt').textContent = 'STT: ' + (met.stt_ms ? met.stt_ms + ' ms' : '--');
        document.getElementById('lat-ttfa').textContent = 'TTFA: ' + (met.ttfa_ms ? met.ttfa_ms + ' ms' : '--');
        document.getElementById('lat-tts').textContent = 'TTS: ' + (met.tts_ms ? met.tts_ms + ' ms' : '--');
        const spk = b.last_spk_stats;
        if (spk) {{
          document.getElementById('lat-pcm').textContent =
            'PCM16: ' + (spk.rx_chunks || 0) + 'ch · bad=' + (spk.rx_bad || 0) + ' · und=' + (spk.underruns || 0);
        }}
        renderTimers(d.timers || []);
        renderMemories(d.memories || []);

        document.getElementById('board-fps-badge').textContent =
          (b.fps ? Number(b.fps).toFixed(0) : '--') + ' FPS';
        document.getElementById('board-mem-badge').textContent =
          'Heap: ' + (b.heap ? Math.round(b.heap / 1024) + ' KB' : '--') +
          ' · PSRAM: ' + (b.psram ? (b.psram / 1048576).toFixed(1) + ' MB' : '--');

        if (!modelsLoaded && d.ollama_models && d.ollama_models.length) {{
          const ms = document.getElementById('model-select');
          ms.innerHTML = d.ollama_models.map(m =>
            '<option value="' + escHtml(m) + '"' + (m === d.model ? ' selected' : '') + '>' + escHtml(m) + '</option>'
          ).join('');
          modelsLoaded = true;
        }}

        if (d.chat && d.chat.length) renderChat(d.chat);
        if (d.serial_log && d.serial_log.length) {{
          document.getElementById('serial-tail').textContent = d.serial_log.join('\\n');
        }}
        if (d.agents && d.agents.length) {{
          document.getElementById('agent-jobs').innerHTML = d.agents.map(j =>
            '<span class="badge">' + escHtml(j.name) + ' #' + j.id + ' ' + escHtml(j.state) + ' (' + j.elapsed + 's)</span>'
          ).join(' ');
        }}
      }} catch (e) {{}}
    }}

    async function postJson(url, body) {{
      const r = await fetch(url, {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(body || {{}})
      }});
      return r.json();
    }}

    // Browser Mic -> 16 kHz ITU-T G.711 u-law -> /api/voice/browser -> Shield Speaker!
    function ulawEncodeSample(s) {{
      const BIAS = 0x84, CLIP = 32635;
      let sign = 0;
      if (s < 0) {{ sign = 0x80; s = -s; }}
      if (s > CLIP) s = CLIP;
      s += BIAS;
      let exp = 7;
      for (let mask = 0x4000; (s & mask) === 0 && exp > 0; exp--, mask >>= 1) {{}}
      const mant = (s >> (exp + 3)) & 0x0F;
      return (~(sign | (exp << 4) | mant)) & 0xFF;
    }}
    let browserRec = null;
    async function toggleBrowserMic() {{
      const btn = document.getElementById('btn-browser-mic');
      if (browserRec) {{
        const rec = browserRec;
        browserRec = null;
        btn.classList.remove('active');
        btn.textContent = 'Transcribing...';
        rec.stop();
        const totalLen = rec.chunks.reduce((a, b) => a + b.length, 0);
        const merged = new Float32Array(totalLen);
        let off = 0;
        rec.chunks.forEach(ch => {{ merged.set(ch, off); off += ch.length; }});
        const ratio = rec.sr / 16000;
        const outLen = Math.min(128000, Math.floor(merged.length / ratio));
        const ulaw = new Uint8Array(outLen);
        for (let i = 0; i < outLen; i++) {{
          const v = Math.max(-1, Math.min(1, merged[Math.floor(i * ratio)] || 0));
          ulaw[i] = ulawEncodeSample(Math.round(v * 32767));
        }}
        let bin = '';
        for (let i = 0; i < ulaw.length; i += 4096) {{
          bin += String.fromCharCode.apply(null, ulaw.subarray(i, i + 4096));
        }}
        await postJson('/api/voice/browser', {{
          ulaw_b64: btoa(bin),
          sr: 16000,
          model: document.getElementById('model-select').value,
          voice: document.getElementById('voice-select').value,
          speak: true
        }});
        btn.textContent = 'Talk (Browser Mic)';
        pollCompanion();
        return;
      }}
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {{
        btn.textContent = 'Mic Unavailable';
        return;
      }}
      try {{
        const stream = await navigator.mediaDevices.getUserMedia({{ audio: true }});
        const ac = new (window.AudioContext || window.webkitAudioContext)();
        const src = ac.createMediaStreamSource(stream);
        const proc = ac.createScriptProcessor(4096, 1, 1);
        const chunks = [];
        proc.onaudioprocess = e => chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
        src.connect(proc);
        proc.connect(ac.destination);
        browserRec = {{
          sr: ac.sampleRate,
          chunks,
          stop: () => {{
            proc.disconnect(); src.disconnect();
            stream.getTracks().forEach(t => t.stop());
            ac.close().catch(() => {{}});
          }}
        }};
        btn.classList.add('active');
        btn.textContent = 'Stop & Send Voice';
      }} catch (e) {{
        btn.textContent = 'Mic Denied';
      }}
    }}
    document.getElementById('btn-browser-mic').addEventListener('click', toggleBrowserMic);

    function renderTimers(items) {{
      const el = document.getElementById('timers-list');
      lastState.timerSec = (items && items.length) ? Number(items[0].remaining_s || 0) : 0;
      if (!items || !items.length) {{
        el.innerHTML = '<span style="color:var(--muted);">No active timers. Say "set a 2 minute timer for coffee" or start one above.</span>';
        return;
      }}
      el.innerHTML = items.map(t => {{
        const mm = String(Math.floor(t.remaining_s / 60)).padStart(2, '0');
        const ss = String(t.remaining_s % 60).padStart(2, '0');
        return '<div class="list-item"><span><strong style="color:var(--amber);">' + mm + ':' + ss + '</strong> &middot; ' +
          escHtml(t.label) + '</span><button class="timer-cancel" data-id="' + t.id + '">Cancel</button></div>';
      }}).join('');
      el.querySelectorAll('.timer-cancel').forEach(btn => {{
        btn.addEventListener('click', () => postJson('/api/timers', {{ action: 'cancel', id: Number(btn.dataset.id) }}).then(pollCompanion));
      }});
    }}

    function renderMemories(items) {{
      const el = document.getElementById('memories-list');
      if (!items || !items.length) {{
        el.innerHTML = '<span style="color:var(--muted);">No saved voice memories yet.</span>';
        return;
      }}
      el.innerHTML = items.map(m =>
        '<div class="list-item"><span><span class="badge">' + escHtml(m.tag || 'note') + '</span> ' +
        escHtml(m.text) + '</span><button class="mem-del" data-id="' + m.id + '">Delete</button></div>'
      ).join('');
      el.querySelectorAll('.mem-del').forEach(btn => {{
        btn.addEventListener('click', () => postJson('/api/memories', {{ action: 'delete', id: Number(btn.dataset.id) }}).then(pollCompanion));
      }});
    }}

    async function refreshSystemStats() {{
      try {{
        const s = await (await fetch('/api/system')).json();
        const parts = [];
        if (s.load_1m != null) parts.push('Load ' + s.load_1m);
        if (s.ram_used_gb != null) parts.push('RAM ' + s.ram_used_gb + '/' + s.ram_total_gb + 'G');
        if (s.disk_free_gb != null) parts.push('Disk ' + s.disk_free_gb + 'G free');
        if (s.battery_pct != null) parts.push('Bat ' + s.battery_pct + '%');
        document.getElementById('sys-stats-badge').textContent = parts.length ? parts.join(' · ') : 'Host nominal';
      }} catch (e) {{}}
    }}

    // Voice & Chat actions
    async function sendChat(overridePrompt) {{
      const inp = document.getElementById('chat-input');
      const prompt = (overridePrompt != null ? overridePrompt : inp.value).trim();
      if (!prompt) return;
      if (overridePrompt == null) inp.value = '';
      await postJson('/api/chat', {{
        prompt,
        model: document.getElementById('model-select').value,
        voice: document.getElementById('voice-select').value,
        speak: true
      }});
      pollCompanion();
    }}
    document.getElementById('btn-chat-send').addEventListener('click', () => sendChat(null));
    document.getElementById('chat-input').addEventListener('keydown', e => {{
      if (e.key === 'Enter') sendChat(null);
    }});
    document.querySelectorAll('.quick-prompt').forEach(btn => {{
      btn.addEventListener('click', () => sendChat(btn.dataset.prompt));
    }});
    document.getElementById('btn-say-raw').addEventListener('click', async () => {{
      const inp = document.getElementById('chat-input');
      const text = inp.value.trim();
      if (!text) return;
      inp.value = '';
      await postJson('/api/speak', {{ text, voice: document.getElementById('voice-select').value }});
    }});
    document.getElementById('btn-chat-clear').addEventListener('click', async () => {{
      await postJson('/api/chat/clear', {{}});
      document.getElementById('chat-box').innerHTML = '';
    }});
    document.getElementById('btn-mic-rec').addEventListener('click', async () => {{
      if (lastState.recording) await postJson('/api/voice/stop', {{}});
      else await postJson('/api/voice/record', {{ ms: 5500 }});
      pollCompanion();
    }});
    document.getElementById('btn-vad-toggle').addEventListener('click', async () => {{
      await postJson('/api/board/control', {{ vad: !lastState.vad }});
      pollCompanion();
    }});
    document.getElementById('btn-barge-in').addEventListener('click', async () => {{
      await postJson('/api/voice/barge-in', {{}});
      pollCompanion();
    }});
    document.querySelectorAll('.persona-btn').forEach(btn => {{
      btn.addEventListener('click', async () => {{
        await postJson('/api/persona', {{ persona: btn.dataset.persona, announce: false }});
        pollCompanion();
      }});
    }});
    const speedSlider = document.getElementById('speed-slider');
    speedSlider.addEventListener('input', () => {{
      document.getElementById('speed-val').textContent = (Number(speedSlider.value) / 100).toFixed(2);
    }});
    speedSlider.addEventListener('change', () => postJson('/api/board/control', {{ voice_speed: Number(speedSlider.value) / 100 }}));

    document.querySelectorAll('.timer-quick').forEach(btn => {{
      btn.addEventListener('click', async () => {{
        await postJson('/api/timers', {{ action: 'add', seconds: Number(btn.dataset.sec), label: btn.dataset.lbl }});
        pollCompanion();
      }});
    }});
    document.getElementById('btn-timer-add').addEventListener('click', async () => {{
      const secs = Math.max(1, parseInt(document.getElementById('timer-secs').value, 10) || 60);
      const label = document.getElementById('timer-label').value.trim() || 'Timer';
      document.getElementById('timer-label').value = '';
      await postJson('/api/timers', {{ action: 'add', seconds: secs, label }});
      pollCompanion();
    }});
    document.getElementById('btn-timer-clear').addEventListener('click', async () => {{
      await postJson('/api/timers', {{ action: 'cancel_all' }});
      pollCompanion();
    }});
    document.getElementById('btn-mem-add').addEventListener('click', async () => {{
      const inp = document.getElementById('mem-input');
      const text = inp.value.trim();
      if (!text) return;
      inp.value = '';
      await postJson('/api/memories', {{ action: 'add', text }});
      pollCompanion();
    }});
    document.getElementById('mem-input').addEventListener('keydown', e => {{
      if (e.key === 'Enter') document.getElementById('btn-mem-add').click();
    }});
    document.getElementById('btn-play-last').addEventListener('click', () => {{
      const a = new Audio('/api/audio/last-mic.wav?t=' + Date.now());
      a.play().catch(() => {{}});
    }});

    // Visual & Hardware controls
    document.getElementById('field-select').addEventListener('change', e => fetch('/api/field/' + e.target.value));
    document.getElementById('ramp-select').addEventListener('change', e => fetch('/api/ramp/' + e.target.value));
    document.getElementById('tube-select').addEventListener('change', e => fetch('/api/tube/' + e.target.value));
    document.getElementById('model-select').addEventListener('change', e => postJson('/api/board/control', {{ model: e.target.value }}));
    document.getElementById('voice-select').addEventListener('change', e => postJson('/api/board/control', {{ voice: e.target.value }}));
    document.getElementById('voice-mode-select').addEventListener('change', e => postJson('/api/board/control', {{ voice_mode: e.target.value }}));
    const vadSlider = document.getElementById('vad-sens-slider');
    vadSlider.addEventListener('input', () => {{ document.getElementById('vad-sens-val').textContent = (Number(vadSlider.value) * 0.001).toFixed(3); }});
    vadSlider.addEventListener('change', () => postJson('/api/board/control', {{ vad_thresh: Number(vadSlider.value) }}));
    document.getElementById('btn-sobel').addEventListener('click', () => postJson('/api/board/control', {{ sobel: !lastState.sobel }}));
    document.getElementById('btn-react').addEventListener('click', () => postJson('/api/board/control', {{ react: !lastState.react }}));
    document.getElementById('btn-pause').addEventListener('click', () => postJson('/api/board/control', {{ paused: !lastState.paused }}));
    document.getElementById('btn-ping').addEventListener('click', () => fetch('/api/ping'));
    document.getElementById('btn-clear').addEventListener('click', () => fetch('/api/clear', {{ method: 'POST' }}));
    document.getElementById('btn-diag').addEventListener('click', () => postJson('/api/board/control', {{ diag: 1 }}));

    document.querySelectorAll('.menu-go').forEach(btn => {{
      btn.addEventListener('click', () => postJson('/api/board/menu', {{ menu: btn.dataset.menu }}).then(pollCompanion));
    }});
    document.querySelectorAll('.menu-nav').forEach(btn => {{
      btn.addEventListener('click', () => postJson('/api/board/menu', {{ nav: btn.dataset.nav }}).then(pollCompanion));
    }});

    document.getElementById('btn-wifi-save').addEventListener('click', async () => {{
      const ssid = document.getElementById('wifi-ssid').value.trim();
      const pass = document.getElementById('wifi-pass').value;
      if (!ssid) return;
      await postJson('/api/board/wifi', {{ ssid, pass }});
      document.getElementById('wifi-pass').value = '';
      pollCompanion();
    }});
    document.getElementById('btn-wifi-clear').addEventListener('click', async () => {{
      await postJson('/api/board/wifi', {{ clear: true }});
      pollCompanion();
    }});

    const volSlider = document.getElementById('vol-slider');
    volSlider.addEventListener('input', () => {{ document.getElementById('vol-val').textContent = volSlider.value; }});
    volSlider.addEventListener('change', () => postJson('/api/board/control', {{ vol: Number(volSlider.value) }}));

    document.querySelectorAll('.sfx-btn').forEach(btn => {{
      btn.addEventListener('click', () => postJson('/api/board/control', {{ sfx: btn.dataset.sfx }}));
    }});

    document.getElementById('btn-agent-spawn').addEventListener('click', async () => {{
      const task = document.getElementById('agent-task').value.trim();
      const agent = document.getElementById('agent-select').value;
      if (!task) return;
      document.getElementById('agent-task').value = '';
      await postJson('/api/agents/spawn', {{ agent, task }});
      pollCompanion();
    }});

    // RF Survey + Host Wardrive
    function surveyAction(kind) {{
      document.getElementById('survey-summary').textContent = 'Scanning ' + kind.toUpperCase() + '...';
      const q = kind === 'all' ? 'wifi=1&ble=1' : (kind === 'wifi' ? 'wifi=1' : 'ble=1');
      fetch('/api/scan?' + q).then(() => setTimeout(refreshSurvey, 2500));
    }}
    function refreshSurvey() {{
      fetch('/api/survey').then(r => r.json()).then(d => {{
        document.getElementById('survey-summary').textContent =
          'Unique: ' + (d.unique_wifi || 0) + ' WiFi · ' + (d.unique_ble || 0) +
          ' BLE (src:host ' + (d.host_count || 0) + ' · src:board ' + (d.board_count || 0) + ')';
        const tbody = document.getElementById('survey-tbody');
        tbody.innerHTML = '';
        const rows = ((d.devices && d.devices.wifi) || []).concat((d.devices && d.devices.ble) || []);
        rows.sort((a, b) => (Number(b.RSSI) || -999) - (Number(a.RSSI) || -999));
        rows.slice(0, 60).forEach(r => {{
          const src = r.src === 'host' ? 'host' : 'board';
          const tr = document.createElement('tr');
          tr.innerHTML = '<td>' + (r.Type === 'WIFI' ? 'W' : 'B') + '</td>' +
            '<td><span class="badge ' + (src === 'host' ? 'badge-host' : 'badge-board') + '">src:' + src + '</span></td>' +
            '<td>' + escHtml(r.SSID || '—') + '</td><td>' + escHtml(r.MAC || '') + '</td>' +
            '<td>' + escHtml(r.Channel || '') + '</td><td>' + escHtml(r.RSSI) + '</td>';
          tbody.appendChild(tr);
        }});
      }}).catch(() => {{}});
    }}
    function refreshWardriveStatus() {{
      fetch('/api/wardrive/status').then(r => r.json()).then(d => {{
        const k = document.getElementById('wd-badge-kismet');
        k.textContent = d.kismet_running ? ('Kismet: RUNNING (pid ' + d.pid + ')') : 'Kismet: STANDBY';
        k.className = 'badge ' + (d.kismet_running ? 'badge-ok' : 'badge-warn');
        const m = document.getElementById('wd-badge-mon');
        m.textContent = (d.mon_iface || 'mon0') + ': ' + (d.mon_present ? 'present' : 'absent');
        m.className = 'badge ' + (d.mon_present ? 'badge-ok' : '');
        document.getElementById('wd-badge-logs').textContent = 'JS1: ' + (d.js1_logs || 0) + ' · src:host ' + (d.host_sightings || 0);
      }}).catch(() => {{}});
    }}
    function refreshWardriveAudit(regenerate) {{
      fetch(regenerate ? '/api/wardrive/audit?refresh=1' : '/api/wardrive/audit').then(r => r.json()).then(d => {{
        const s = d.summary || {{}};
        document.getElementById('wd-stat-aps').textContent = s.unique_aps || 0;
        document.getElementById('wd-stat-open').textContent = s.open || 0;
        document.getElementById('wd-stat-wep').textContent = s.wep || 0;
        document.getElementById('wd-stat-wpa').textContent = s.wpa || 0;
        document.getElementById('wd-stat-wps').textContent = s.wps || 0;
        const meta = document.getElementById('wardrive-audit-meta');
        const box = document.getElementById('wardrive-audit-md');
        if (d.exists && d.markdown) {{
          meta.textContent = 'Report ready · updated ' + (d.updated_at || 'unknown') + ' · ' + (s.total_rows || 0) + ' rows';
          box.textContent = d.markdown;
        }} else {{
          meta.textContent = 'No survey/audit_report.md yet (state: ' + (d.state || 'empty') + ').';
          box.textContent = 'Click Audit or run `python3 host/wardrive_host.py audit`.';
        }}
      }}).catch(() => {{}});
    }}

    document.getElementById('btn-scan-wifi').addEventListener('click', () => surveyAction('wifi'));
    document.getElementById('btn-scan-ble').addEventListener('click', () => surveyAction('ble'));
    document.getElementById('btn-scan-all').addEventListener('click', () => surveyAction('all'));
    document.getElementById('btn-survey-clear').addEventListener('click', () =>
      fetch('/api/survey/clear').then(() => refreshSurvey()));
    document.getElementById('btn-wardrive-status').addEventListener('click', refreshWardriveStatus);
    document.getElementById('btn-wardrive-audit').addEventListener('click', () => {{
      refreshWardriveAudit(true);
      refreshWardriveStatus();
    }});

    setInterval(pollCompanion, 800);
    setInterval(refreshSurvey, 5000);
    setInterval(refreshWardriveStatus, 5000);
    setInterval(refreshSystemStats, 10000);
    pollCompanion();
    refreshSurvey();
    refreshWardriveStatus();
    refreshWardriveAudit(false);
    refreshSystemStats();
  </script>
</body>
</html>'''


def _detect_network_urls(http_port: int, https_port: int = 0) -> Dict[str, Any]:
    lan_ip = ""
    ts_ip = ""
    try:
        out = subprocess.run(
            ["ip", "-4", "-o", "addr", "show"],
            capture_output=True, text=True, timeout=2,
        ).stdout
        for ln in out.splitlines():
            parts = ln.split()
            if len(parts) < 4:
                continue
            iface = parts[1]
            ip = parts[3].split("/")[0]
            if ip.startswith("127.") or iface.startswith("docker") or iface.startswith("br-"):
                continue
            if "tailscale" in iface or iface.startswith("ts"):
                ts_ip = ip
            elif not lan_ip:
                lan_ip = ip
    except Exception:
        pass
    if not lan_ip:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            lan_ip = s.getsockname()[0]
            s.close()
        except Exception:
            lan_ip = "127.0.0.1"
    return {
        "lan": lan_ip,
        "tailscale": ts_ip,
        "http_port": http_port,
        "https_port": https_port,
    }


def _ensure_self_signed_tls(cert_path: str, key_path: str, ips: List[str]) -> bool:
    san_items = ["DNS:localhost", "IP:127.0.0.1"]
    for ip in ips:
        if ip and ip not in ("127.0.0.1",):
            san_items.append(f"IP:{ip}")
    san = ",".join(dict.fromkeys(san_items))
    try:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-nodes", "-days", "365",
                "-subj", "/CN=zoth-lattice/O=NealFrazierTech",
                "-addext", f"subjectAltName={san}",
                "-keyout", key_path, "-out", cert_path,
            ],
            check=True, capture_output=True, timeout=10,
        )
        return os.path.isfile(cert_path) and os.path.isfile(key_path)
    except Exception as e:
        logger.warning("HTTPS cert generation skipped: %s", e)
        return False


def run_server(
    port: int,
    serial_conn: Optional[Any],
    ble: Optional[BluetoothHID],
    host: str = "127.0.0.1",
    watch_serial: bool = True,
    https_port: int = 0,
):
    """Run the multithreaded ZothOS HTTP (+ optional HTTPS) server + single-owner USB bridge."""
    ZothOSHandler.serial_conn = serial_conn
    ZothOSHandler.ble = ble
    ZothOSHandler.http_port = port
    ZothOSHandler.https_port = https_port

    collector = None
    if serial_conn:
        try:
            try:
                from host.survey_collector import SurveyCollector
            except ImportError:
                from survey_collector import SurveyCollector  # type: ignore
            # Do NOT call collector.start(): USBCompanionBridge is the sole
            # serial reader and dispatches sight/survey lines into collector!
            collector = SurveyCollector(serial_conn, out_dir="survey")
            ZothOSHandler.collector = collector
            print("  - Survey collector: -> survey/sightings.jsonl, survey/wigle.csv")
        except Exception as e:
            print(f"  - Survey collector: FAILED ({e})")
            ZothOSHandler.collector = None

    bridge = USBCompanionBridge(serial_conn, collector=collector, watch_serial=watch_serial)
    ZothOSHandler.bridge = bridge
    bridge.start()

    bind_host = host
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((bind_host, port), ZothOSHandler)

    https_server = None
    if https_port and https_port > 0:
        net = _detect_network_urls(port, https_port)
        cert_p = "/tmp/zoth_lattice_tls.crt"
        key_p = "/tmp/zoth_lattice_tls.key"
        if _ensure_self_signed_tls(cert_p, key_p, [net.get("lan", ""), net.get("tailscale", "")]):
            try:
                https_server = ThreadingHTTPServer((bind_host, https_port), ZothOSHandler)
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(certfile=cert_p, keyfile=key_p)
                https_server.socket = ctx.wrap_socket(https_server.socket, server_side=True)
                threading.Thread(target=https_server.serve_forever, name="zoth-https", daemon=True).start()
                print(f"  - HTTPS (phone mic intercom): https://{net.get('lan') or host}:{https_port}")
            except Exception as e:
                logger.warning("HTTPS bind failed on :%d: %s", https_port, e)
                ZothOSHandler.https_port = 0

    disp_host = host or "all-interfaces"
    net_info = _detect_network_urls(port, ZothOSHandler.https_port)
    print(f"ZothOS v3.0 Telepresence & Listen-In Deck running on {disp_host}:{port}")
    if net_info.get("lan"):
        print(f"  - Phone LAN URL:       http://{net_info['lan']}:{port}")
    if net_info.get("tailscale"):
        print(f"  - Phone Tailscale URL: http://{net_info['tailscale']}:{port}")
    print(f"  - ESP32 serial: {serial_conn.port if serial_conn else 'disabled'} @ {BAUD_RATE}")
    print(f"  - Ollama model: {bridge.brain.model}")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        bridge.stop()
        server.shutdown()
        if https_server:
            https_server.shutdown()


def main():
    parser = argparse.ArgumentParser(description="Zoth OS v3.0 — LAFVIN ESP32-S3 Live Telepresence Deck")
    parser.add_argument("--port", "-p", type=int, default=DEFAULT_PORT,
                        help=f"HTTP port (default: {DEFAULT_PORT})")
    parser.add_argument("--https-port", type=int, default=0,
                        help="Optional HTTPS port (e.g. 8443) for remote phone mic intercom")
    parser.add_argument("--host", type=str, default="127.0.0.1",
                        help="Bind address (default loopback; pass '' or LAN IP for phone access)")
    parser.add_argument("--lan", action="store_true",
                        help="Bind all local interfaces (LAN + Tailscale) for phone remote access")
    parser.add_argument("--serial", "-s", type=str, default=None,
                        help=f"Serial port (default: {DEFAULT_SERIAL_PORT})")
    parser.add_argument("--no-serial", action="store_true",
                        help="Start web server without opening a serial port")
    parser.add_argument("--bluetooth", "-b", action="store_true",
                        help="Enable Bluetooth HID (requires bleak)")
    args = parser.parse_args()

    serial_conn = None
    if not args.no_serial and (args.serial or HAS_PYSERIAL):
        port = args.serial or DEFAULT_SERIAL_PORT
        if HAS_PYSERIAL:
            try:
                serial_conn = serial.Serial(port, BAUD_RATE, timeout=0.5)
                print(f"Connected to {port} at {BAUD_RATE} baud")
            except Exception as e:
                print(f"Failed to open serial port {port}: {e}")
                serial_conn = None

    ble = BluetoothHID() if (args.bluetooth and HAS_BLEAK) else None
    bind_host = "" if args.lan else args.host
    run_server(
        args.port,
        serial_conn,
        ble,
        host=bind_host,
        watch_serial=(not args.no_serial),
        https_port=args.https_port,
    )


if __name__ == "__main__":
    main()
