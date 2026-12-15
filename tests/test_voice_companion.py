"""Unit and integration tests for ZOTH LATTICE v2.0 voice & USB companion stack."""
from __future__ import annotations

import importlib.util
import json
import math
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOST = REPO / "host"
FW = REPO / "firmware" / "zoth_lattice_bot"

if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import audio_codec_ul  # noqa: E402
from ai_brain import ZothBrain, clean_for_speech  # noqa: E402
from usb_bridge import USBCompanionBridge  # noqa: E402

_spec = importlib.util.spec_from_file_location("zoth_os_server_v2", HOST / "zoth_os_server.py")
srv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srv)


def test_ulaw_python_cpp_parity(tmp_path):
    """Verify Python G.711 u-law matches firmware AudioCodecUl.h bit-for-bit."""
    cpp = tmp_path / "ulaw_check.cpp"
    cpp.write_text(
        '#include <cstdio>\n#include <cstdint>\n#include "AudioCodecUl.h"\n'
        'int main() {\n'
        '  int16_t vals[] = {0, 1, -1, 128, -128, 1024, -1024, 8192, -8192, 24000, -24000, 32600, -32600};\n'
        '  for (int16_t v : vals) {\n'
        '    uint8_t u = audiocodec::ulawEncodeSample(v);\n'
        '    int16_t d = audiocodec::ulawDecodeSample(u);\n'
        '    printf("%d,%u,%d\\n", (int)v, (unsigned)u, (int)d);\n'
        '  }\n'
        '  return 0;\n'
        '}\n'
    )
    exe = tmp_path / "ulaw_check"
    subprocess.run(
        ["g++", "-O2", "-std=c++17", f"-I{FW}", str(cpp), "-o", str(exe)],
        check=True,
    )
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.strip().splitlines()
    for line in out:
        v_s, u_s, d_s = line.split(",")
        v, u_cpp, d_cpp = int(v_s), int(u_s), int(d_s)
        u_py = audio_codec_ul.ulaw_encode_sample(v)
        assert u_py == u_cpp, f"encode mismatch for {v}: py={u_py} cpp={u_cpp}"
        d_py = struct.unpack("<h", audio_codec_ul.ulaw_decode_to_pcm16(bytes([u_py])))[0]
        assert d_py == d_cpp, f"decode mismatch for {u_py}: py={d_py} cpp={d_cpp}"


def test_ulaw_sine_roundtrip_and_chunks():
    sr = 16000
    samples = [int(14000 * math.sin(2 * math.pi * 440 * i / sr)) for i in range(960)]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    ul = audio_codec_ul.ulaw_encode_pcm16(pcm)
    assert len(ul) == len(samples)
    dec = audio_codec_ul.ulaw_decode_to_pcm16(ul)
    assert len(dec) == len(pcm)
    assert abs(audio_codec_ul.pcm16_rms(dec) - audio_codec_ul.pcm16_rms(pcm)) < 0.02
    chunks = audio_codec_ul.ulaw_b64_chunks(pcm, chunk_samples=480)
    assert len(chunks) == 2
    pcm_chunks = audio_codec_ul.pcm16_b64_chunks(pcm, chunk_samples=320)
    assert len(pcm_chunks) == 3
    import base64 as _b64
    rebuilt = b"".join(_b64.b64decode(b) for _, b in pcm_chunks)
    assert rebuilt == pcm and sum(n for n, _ in pcm_chunks) == len(samples)


def test_clean_for_speech():
    raw = "<think>secret</think> **Hello** `world`! ```py\nx=1\n``` Check *this*."
    assert clean_for_speech(raw) == "Hello world! Check this."


def test_brain_hardware_intents_and_agent_dispatch():
    brain = ZothBrain()
    sent_cmds = []
    spawned = []

    r1 = brain.process("switch to merkaba in cyan", on_board_cmd=sent_cmds.append)
    assert r1["ok"] and r1["route"] == "intent"
    assert any(c.get("field") == "merkaba" and c.get("tube") == "cyan" for c in sent_cmds)

    sent_cmds.clear()
    r2 = brain.process("volume 85", on_board_cmd=sent_cmds.append)
    assert r2["ok"] and sent_cmds == [{"vol": 85}]

    sent_cmds.clear()
    r3 = brain.process("scan wifi", on_board_cmd=sent_cmds.append)
    assert r3["ok"] and sent_cmds == [{"scan": "wifi"}]

    sent_cmds.clear()
    r4 = brain.process("hands-free on", on_board_cmd=sent_cmds.append)
    assert r4["ok"] and sent_cmds == [{"vad": 1}]

    r5 = brain.process(
        "ask hermes check disk space",
        on_spawn_agent=lambda a, t: (spawned.append((a, t)) or {"id": 1, "name": a, "state": "running"}),
    )
    assert r5["ok"] and r5["route"] == "agent"
    assert spawned == [("hermes", "check disk space")]

    # Direct local clock/date & stop intents
    emitted = []
    r6 = brain.process("what time is it", on_sentence=lambda s, i: emitted.append((i, s)))
    assert r6["ok"] and r6["route"] == "clock" and len(emitted) == 1
    sent_cmds.clear()
    r7 = brain.process("stop talking", on_board_cmd=sent_cmds.append)
    assert r7["ok"] and sent_cmds == [{"clear": 1}]


class _FakeSerial:
    def __init__(self):
        self.is_open = True
        self.port = "/dev/fakeUSB0"
        self.written: list[bytes] = []

    def write(self, data: bytes):
        self.written.append(data)

    def flush(self):
        pass


def test_server_v2_companion_and_control_endpoints(tmp_path):
    import voice_tools
    fake_ser = _FakeSerial()
    srv.ZothOSHandler.serial_conn = fake_ser
    srv.ZothOSHandler.ble = None
    srv.ZothOSHandler.collector = None
    iso_brain = ZothBrain(memory=voice_tools.VoiceMemoryVault(path=tmp_path / "mem.json"))
    srv.ZothOSHandler.bridge = USBCompanionBridge(
        fake_ser, brain=iso_brain, prefs=voice_tools.PrefsStore(tmp_path / "prefs.json")
    )
    srv.ZothOSHandler.survey_dir = tmp_path

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.ZothOSHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            h = json.loads(r.read())
            assert h["ok"] is True and h["version"] == "2.0"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/companion", timeout=5) as r:
            c = json.loads(r.read())
            assert c["connected"] is True
            assert "board" in c and "tts" in c and "stt" in c

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/control",
            data=json.dumps({"vol": 80, "sfx": "coin", "vad": True, "vad_thresh": 12, "voice_mode": "wake"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read())
            assert res["ok"] is True and res["sent"] is True
        joined = b"".join(fake_ser.written).decode()
        assert '"vol":80' in joined and '"sfx":"coin"' in joined and '"vad":1' in joined and '"vad_thresh":12' in joined
        assert srv.ZothOSHandler.bridge.snapshot()["voice_mode"] == "wake"

        # Chat intent route (no network/Ollama required)
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/chat",
            data=json.dumps({"prompt": "switch to torus4d in gold", "speak": False}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=5) as r:
            res2 = json.loads(r.read())
            assert res2["ok"] is True and res2["route"] == "intent"

        # Wi-Fi provisioning sends credentials to board without leaking password into serial_log
        req3 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/wifi",
            data=json.dumps({"ssid": "LabNet", "pass": "SuperSecretPass99"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req3, timeout=5) as r:
            res3 = json.loads(r.read())
            assert res3["ok"] is True and res3["ssid"] == "LabNet"
        snap_after = srv.ZothOSHandler.bridge.snapshot()
        assert all("SuperSecretPass99" not in line for line in snap_after["serial_log"])

        # Browser mic validation rejects empty/silent audio cleanly without 500
        req4 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/voice/browser",
            data=json.dumps({"ulaw_b64": "", "sr": 16000}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req4, timeout=5)
        assert exc.value.code == 400

        # v2.4: Persona switching, Timers, Memory Vault, System Stats, and Barge-In
        req_p = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/persona",
            data=json.dumps({"persona": "architect", "announce": False}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_p, timeout=5) as r:
            rp = json.loads(r.read())
            assert rp["ok"] is True and rp["persona"]["id"] == "architect"

        req_t = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/timers",
            data=json.dumps({"action": "add", "seconds": 90, "label": "Espresso"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_t, timeout=5) as r:
            rt = json.loads(r.read())
            assert rt["ok"] is True and len(rt["timers"]) == 1
        req_tc = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/timers",
            data=json.dumps({"action": "cancel_all"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_tc, timeout=5) as r:
            assert json.loads(r.read())["timers"] == []

        req_m = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/memories",
            data=json.dumps({"action": "add", "text": "Bench oscilloscope IP is 10.0.0.88"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_m, timeout=5) as r:
            rm = json.loads(r.read())
            assert rm["ok"] is True
            mid = rm["memory"]["id"]
        req_md = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/memories",
            data=json.dumps({"action": "delete", "id": mid}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_md, timeout=5) as r:
            assert json.loads(r.read())["ok"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system", timeout=5) as r:
            rs = json.loads(r.read())
            assert "summary" in rs and "disk_free_gb" in rs

        req_bi = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/voice/barge-in",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_bi, timeout=5) as r:
            assert json.loads(r.read())["interrupted"] is True
        assert '"stop_spk":1' in b"".join(fake_ser.written).decode()

        # v2.5: On-device TFT menu remote + NDJSON sync (menu_state, wifi_pick, menu_action)
        req_mn = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/menu",
            data=json.dumps({"menu": "wardrive", "nav": "down"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_mn, timeout=5) as r:
            rmn = json.loads(r.read())
            assert rmn["ok"] is True and rmn["cmd"]["menu"] == "wardrive"
        srv.ZothOSHandler.bridge._handle_ndjson('{"type":"menu_state","open":true,"page":"wardrive","cursor":2}')
        srv.ZothOSHandler.bridge._handle_ndjson('{"type":"wifi_pick","ssid":"Studio5G","enc":"wpa2"}')
        srv.ZothOSHandler.bridge._handle_ndjson('{"type":"menu_action","action":"persona","value":"concierge"}')
        snap_m = srv.ZothOSHandler.bridge.snapshot()
        assert snap_m["board"]["menu_open"] is True and snap_m["board"]["menu_page"] == "wardrive"
        assert snap_m["board"]["wifi_pick"]["ssid"] == "Studio5G"
        assert snap_m["persona"] == "concierge"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.ZothOSHandler.bridge = None


def test_v24_voice_tools_timers_memory_personas_and_calc(tmp_path):
    import voice_tools
    mem = voice_tools.VoiceMemoryVault(path=tmp_path / "memory.json")
    timers = voice_tools.TimerManager()
    brain = ZothBrain(memory=mem, timers=timers)
    cmds = []

    # Persona switch via voice
    rp = brain.process("switch persona to concierge", on_board_cmd=cmds.append)
    assert rp["ok"] and rp["route"] == "persona" and brain.persona == "concierge"

    # Voice timers
    rt1 = brain.process("set a timer for 2 minutes 30 seconds for tea", on_board_cmd=cmds.append)
    assert rt1["ok"] and rt1["route"] == "timer" and len(timers.list_active()) == 1
    assert timers.list_active()[0]["duration_s"] == 150
    rt2 = brain.process("how much time is left")
    assert rt2["ok"] and "remaining" in rt2["reply"].lower()
    rt3 = brain.process("cancel timer", on_board_cmd=cmds.append)
    assert rt3["ok"] and timers.list_active() == []

    # Voice memory vault (remember -> recall -> forget)
    rm1 = brain.process("remember that the studio gate code is 4821", on_board_cmd=cmds.append)
    assert rm1["ok"] and rm1["route"] == "memory"
    rm2 = brain.process("what do you remember about gate code")
    assert rm2["ok"] and "4821" in rm2["reply"]
    rm3 = brain.process("forget gate code")
    assert rm3["ok"] and mem.search("gate code") == []

    # Real system telemetry & safe calc
    rs = brain.process("check system stats")
    assert rs["ok"] and rs["route"] == "system" and "gigabytes" in rs["reply"].lower()
    rc1 = brain.process("what is 47 times 19")
    assert rc1["ok"] and rc1["route"] == "calc" and "893" in rc1["reply"]
    rc2 = brain.process("72 fahrenheit to celsius")
    assert rc2["ok"] and "22.2" in rc2["reply"]

    # Hardware barge_in event cancels active speech flag on bridge
    fake_ser = _FakeSerial()
    br = USBCompanionBridge(fake_ser, brain=brain, prefs=voice_tools.PrefsStore(tmp_path / "prefs.json"))
    assert not br._cancel_speak.is_set()
    br._handle_ndjson('{"type":"barge_in","btn":"up"}')
    assert br._cancel_speak.is_set()


def test_v30_live_listen_in_dvr_intercom_and_tft_mirror(tmp_path):
    """Verify v3.0 Live Audio Monitor Hub, 30s DVR clip, Intercom, Button Remote, and RLE TFT PNG mirror."""
    import base64 as _b64
    import voice_tools
    from usb_bridge import decode_rle_rgb332_to_png

    # 1) PackBits RLE RGB332 -> valid PNG decoder
    rle_raw = bytes([0x80 | 100, 0xE0, 0x80 | 100, 0x1C])  # 100 red + 100 green pixels
    png = decode_rle_rgb332_to_png(_b64.b64encode(rle_raw).decode(), w=20, h=10)
    assert png is not None and png.startswith(b"\x89PNG\r\n\x1a\n") and b"IHDR" in png and b"IEND" in png

    fake_ser = _FakeSerial()
    srv.ZothOSHandler.serial_conn = fake_ser
    srv.ZothOSHandler.ble = None
    srv.ZothOSHandler.collector = None
    iso_brain = ZothBrain(memory=voice_tools.VoiceMemoryVault(path=tmp_path / "mem3.json"))
    bridge = USBCompanionBridge(
        fake_ser, brain=iso_brain, prefs=voice_tools.PrefsStore(tmp_path / "prefs3.json")
    )
    srv.ZothOSHandler.bridge = bridge
    srv.ZothOSHandler.survey_dir = tmp_path

    # 2) Live audio subscription auto-enables {"mon":1} and ingests {"type":"m","d":"..."} into DVR ring
    cid, q = bridge.subscribe_live_audio()
    assert '"mon":1' in b"".join(fake_ser.written).decode()
    samples = [int(10000 * math.sin(2 * math.pi * 660 * i / 16000)) for i in range(640)]
    ul = audio_codec_ul.ulaw_encode_pcm16(struct.pack(f"<{len(samples)}h", *samples))
    bridge._handle_ndjson(json.dumps({"type": "m", "d": _b64.b64encode(ul).decode()}))
    chunk = q.get(timeout=1.0)
    assert len(chunk) == 640 * 2
    bridge.unsubscribe_live_audio(cid)
    assert '"mon":0' in b"".join(fake_ser.written).decode()

    # 3) Live framebuffer ingestion
    bridge._handle_ndjson(json.dumps({"type": "fb", "w": 20, "h": 16, "rle": _b64.b64encode(rle_raw).decode()}))
    assert bridge.screen_hub.stats()["has_frame"] is True

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.ZothOSHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        # GET /api/screen.png
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/screen.png", timeout=5) as r:
            body = r.read()
            assert r.headers.get("Content-Type") == "image/png"
            assert body.startswith(b"\x89PNG\r\n\x1a\n")

        # GET /api/audio/clip.wav (30s DVR)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/audio/clip.wav?sec=10", timeout=5) as r:
            wav = r.read()
            assert wav.startswith(b"RIFF") and b"WAVE" in wav[:16] and len(wav) > 44

        # GET /api/network
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/network", timeout=5) as r:
            net = json.loads(r.read())
            assert "lan" in net and "http_port" in net

        # POST /api/audio/monitor (silent listen toggle)
        req_mon = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audio/monitor",
            data=json.dumps({"enabled": True, "passive": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_mon, timeout=5) as r:
            rm = json.loads(r.read())
            assert rm["ok"] is True and rm["passive"] is True

        # POST /api/board/button (valid & rejected)
        req_btn = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/button",
            data=json.dumps({"btn": "menu"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_btn, timeout=5) as r:
            assert json.loads(r.read())["btn"] == "menu"
        req_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/button",
            data=json.dumps({"btn": "rm -rf"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req_bad, timeout=5)
        assert exc.value.code == 400

        # POST /api/audio/intercom (phone voice -> board speaker PCM16)
        fake_ser.written.clear()
        req_ic = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audio/intercom",
            data=json.dumps({"ulaw_b64": _b64.b64encode(ul).decode(), "sr": 16000}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ic, timeout=5) as r:
            ric = json.loads(r.read())
            assert ric["ok"] is True and ric["chunks"] >= 2
        ic_out = b"".join(fake_ser.written).decode()
        assert "PHONE INTERCOM LIVE" in ic_out and '"spk_end":1' in ic_out

        # v3.1: Native 320x240 HD TFT mirror frame decode + dims tracking
        hd_rle = bytes([0x80 | 120, 0xE0] * (320 * 240 // 120))
        bridge._handle_ndjson(json.dumps({
            "type": "fb", "w": 320, "h": 240,
            "rle": _b64.b64encode(hd_rle).decode(),
        }))
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/screen.png", timeout=5) as r:
            hd_png = r.read()
            assert hd_png[:8] == b"\x89PNG\r\n\x1a\n"
            w_hd, h_hd = struct.unpack(">II", hd_png[16:24])
            assert (w_hd, h_hd) == (320, 240)
        assert bridge.screen_hub.stats()["dims"] == [320, 240]

        # v3.1: Audio clip bookmarks POST + GET .wav + 400/404 validation
        req_bm = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audio/bookmark",
            data=json.dumps({"label": "Door Knock", "seconds": 5}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_bm, timeout=5) as r:
            rbm = json.loads(r.read())
            assert rbm["ok"] is True
            bm_id = rbm["bookmark"]["id"]
            assert rbm["bookmark"]["label"] == "Door Knock"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/audio/bookmark/{bm_id}.wav", timeout=5) as r:
            bm_wav = r.read()
            assert bm_wav[:4] == b"RIFF" and bm_wav[8:12] == b"WAVE"
        with pytest.raises(urllib.error.HTTPError) as exc_nf:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/audio/bookmark/9999.wav", timeout=5)
        assert exc_nf.value.code == 404

        # v3.1: Live Whisper captions toggle + HD/Stealth/Mute board controls
        req_cap = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audio/captions",
            data=json.dumps({"enabled": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_cap, timeout=5) as r:
            assert json.loads(r.read())["enabled"] is True
        req_cap_off = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audio/captions",
            data=json.dumps({"enabled": False}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_cap_off, timeout=5) as r:
            assert json.loads(r.read())["enabled"] is False

        fake_ser.written.clear()
        req_ctrl = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/control",
            data=json.dumps({"hd": True, "stealth": True, "mute": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ctrl, timeout=5) as r:
            rctrl = json.loads(r.read())
            assert rctrl["ok"] is True
            assert rctrl["cmd"] == {"hd": 1, "stealth": 1, "mute": 1}

        # v3.1: Scannable SVG QR endpoint + strict target allowlist
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/qr.svg?target=lan", timeout=5) as r:
            qr_svg = r.read()
            assert b"<svg" in qr_svg
        with pytest.raises(urllib.error.HTTPError) as exc_qr:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/qr.svg?target=evil", timeout=5)
        assert exc_qr.value.code == 400

        # v3.2: On-board HUD mode allowlist, operating profiles, recal & speaker tone controls
        fake_ser.written.clear()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hud/scope", timeout=5) as r:
            assert json.loads(r.read())["hud"] == "scope"
        with pytest.raises(urllib.error.HTTPError) as exc_hud:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hud/../../evil", timeout=5)
        assert exc_hud.value.code == 400

        req_prof = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/profile",
            data=json.dumps({"profile": "stealth"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_prof, timeout=5) as r:
            rp = json.loads(r.read())
            assert rp["ok"] is True and rp["profile"] == "stealth"
        prof_wire = b"".join(fake_ser.written).decode()
        assert '"stealth":1' in prof_wire and '"mic_gain":255' in prof_wire

        req_tone = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/board/control",
            data=json.dumps({"recal": True, "tone_hz": 880, "tone_ms": 220, "hud": "cockpit", "bright": 60}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_tone, timeout=5) as r:
            rt = json.loads(r.read())
            assert rt["cmd"] == {"hud": "cockpit", "recal": 1, "tone_hz": 880, "tone_ms": 220, "bright": 60}

        # v3.3: 1-Click archive & rclone export API (isolated temp export dir)
        bridge.exporter.passport_mount = str(tmp_path)
        bridge.exporter.passport_subdir = "recordings/lafvin"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/exports", timeout=5) as r:
            rexp = json.loads(r.read())
            assert rexp["storage"]["passport_mounted"] is True
        req_exp = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/exports",
            data=json.dumps({"kind": "bundle", "dest": "passport", "seconds": 5, "label": "qa_test"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_exp, timeout=5) as r:
            rj = json.loads(r.read())
            assert rj["ok"] is True and rj["job"]["passport_ok"] is True
            assert len(rj["job"]["files"]) == 3  # .png + .wav + .json
            for fname in rj["job"]["files"]:
                assert (tmp_path / "recordings" / "lafvin" / fname).is_file()
        req_exp_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/exports",
            data=json.dumps({"kind": "rm", "dest": "passport"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_exp:
            urllib.request.urlopen(req_exp_bad, timeout=5)
        assert exc_exp.value.code == 400
    finally:
        bridge.stop()
        httpd.shutdown()
        httpd.server_close()
        srv.ZothOSHandler.bridge = None
