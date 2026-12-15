#!/usr/bin/env python3
"""
test_wardrive_host.py — Unit & HTTP API tests for wardrive_host,
survey_collector, and /api/wardrive/* + /api/survey in zoth_os_server.

All tests isolate filesystem state via tmp_path and mock external OS tools
(iw / Kismet) so they run fast and deterministically with zero hardware.
"""

import csv
import json
import os
import subprocess
import sys
import threading
import urllib.request
from http.server import HTTPServer

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HOST_DIR = os.path.join(REPO_ROOT, "host")
if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)

import survey_collector
import wardrive_host
import zoth_os_server


# ---------------------------------------------------------------------------
# wardrive_host unit tests
# ---------------------------------------------------------------------------

def test_norm_auth():
    assert wardrive_host.norm_auth("") == "open"
    assert wardrive_host.norm_auth("Open") == "open"
    assert wardrive_host.norm_auth("none") == "open"
    assert wardrive_host.norm_auth("WEP") == "wep"
    assert wardrive_host.norm_auth("WPA3-SAE") == "wpa3"
    assert wardrive_host.norm_auth("WPA2-PSK-AES") == "wpa2"
    assert wardrive_host.norm_auth("WPA-TKIP") == "wpa"
    assert wardrive_host.norm_auth("custom-enc") == "custom-enc"


def test_cmd_tail_parses_js1_and_tags_src_host(tmp_path, monkeypatch):
    survey_dir = tmp_path / "survey"
    kismet_dir = survey_dir / "kismet"
    kismet_dir.mkdir(parents=True)

    jsonl_path = survey_dir / "sightings.jsonl"
    csv_path = survey_dir / "wigle.csv"

    # Pre-seed CSV with one existing AP to verify deduplication
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(wardrive_host.CSV_HEADER)
        w.writerow(["AA:BB:CC:DD:EE:01", "ExistingAP", "wpa2", "2026-11-13 10:00:00", "6", "-55", "", "", "", "", "WIFI"])

    js1_file = kismet_dir / "wd-01.js1"
    js1_payload = {
        "devices": [
            {
                "type": "wireless",
                "beaconinfo": {
                    "basic": {
                        "mac": "aa:bb:cc:dd:ee:01",
                        "ssid": "ExistingAP",
                        "channel": "6",
                        "rssi": -50,
                        "cryptstring": "WPA2-AES",
                        "wps": "false",
                    }
                },
                "first_time": 1700000000,
            },
            {
                "type": "wireless",
                "beaconinfo": {
                    "basic": {
                        "mac": "11:22:33:44:55:66",
                        "ssid": "CafeOpen",
                        "channel": "1",
                        "rssi": -42,
                        "cryptstring": "Open",
                        "wps": "true",
                    }
                },
                "first_time": 1700000100,
            },
            {
                # Unnamed probe should be skipped
                "type": "wireless",
                "beaconinfo": {
                    "basic": {
                        "mac": "99:88:77:66:55:44",
                        "ssid": "",
                        "channel": "11",
                        "rssi": -80,
                    }
                },
            },
        ]
    }
    js1_file.write_text(json.dumps(js1_payload) + "\n", encoding="utf-8")

    monkeypatch.setattr(wardrive_host, "SURVEY", str(survey_dir))
    monkeypatch.setattr(wardrive_host, "KISMET_DIR", str(kismet_dir))
    monkeypatch.setattr(wardrive_host, "JSONL", str(jsonl_path))
    monkeypatch.setattr(wardrive_host, "CSV_PATH", str(csv_path))

    rc = wardrive_host.cmd_tail([])
    assert rc == 0

    lines = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert all(rec["src"] == "host" for rec in lines)
    by_mac = {rec["mac"]: rec for rec in lines}
    assert by_mac["11:22:33:44:55:66"]["AuthMode"] == "open"
    assert by_mac["11:22:33:44:55:66"]["WPS"] is True

    with open(csv_path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    macs = {r["MAC"] for r in rows}
    assert macs == {"AA:BB:CC:DD:EE:01", "11:22:33:44:55:66"}


def test_get_status_safe_when_kismet_and_iw_absent(tmp_path, monkeypatch):
    survey_dir = tmp_path / "survey"
    survey_dir.mkdir()

    def fake_sh(cmd):
        return subprocess.CompletedProcess(cmd, 127, "", "iw: not found")

    monkeypatch.setattr(wardrive_host, "sh", fake_sh)
    status = wardrive_host.get_status(survey_dir=str(survey_dir))
    assert status["kismet_running"] is False
    assert status["pid"] is None
    assert status["mon_present"] is False
    assert status["js1_logs"] == 0
    assert status["state"] == "idle"


def test_get_status_running_when_pid_alive_and_mon_present(tmp_path, monkeypatch):
    survey_dir = tmp_path / "survey"
    kismet_dir = survey_dir / "kismet"
    kismet_dir.mkdir(parents=True)
    (kismet_dir / "kismet.pid").write_text("424242\n", encoding="utf-8")
    (kismet_dir / "wd-01.js1").write_text("{}\n", encoding="utf-8")

    monkeypatch.setattr(wardrive_host, "pid_alive", lambda pid: pid == 424242)
    monkeypatch.setattr(
        wardrive_host,
        "sh",
        lambda cmd: subprocess.CompletedProcess(cmd, 0, "phy#0\n\tInterface mon0\n\tInterface wlan0\n", ""),
    )

    status = wardrive_host.get_status(survey_dir=str(survey_dir))
    assert status["kismet_running"] is True
    assert status["pid"] == 424242
    assert status["mon_present"] is True
    assert status["js1_logs"] == 1
    assert status["state"] == "running"


def test_audit_report_empty_and_regenerate(tmp_path):
    survey_dir = tmp_path / "survey"
    survey_dir.mkdir()

    empty = wardrive_host.get_audit_report(survey_dir=str(survey_dir), regenerate=False)
    assert empty["exists"] is False
    assert empty["state"] == "empty"
    assert empty["markdown"] == ""

    csv_path = survey_dir / "wigle.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(wardrive_host.CSV_HEADER)
        w.writerow(["AA:AA:AA:AA:AA:01", "OpenNet", "open", "2026-11-13 12:00:00", "1", "-45", "", "", "", "", "WIFI"])
        w.writerow(["BB:BB:BB:BB:BB:02", "LegacyWEP", "wep", "2026-11-13 12:00:00", "6", "-60", "", "", "", "", "WIFI"])
        w.writerow(["CC:CC:CC:CC:CC:03", "OldWPA", "wpa", "2026-11-13 12:00:00", "11", "-70", "", "", "", "", "WIFI"])
        w.writerow(["DD:DD:DD:DD:DD:04", "ModernWPA2", "wpa2", "2026-11-13 12:00:00", "36", "-50", "", "", "", "", "WIFI"])

    jsonl_path = survey_dir / "sightings.jsonl"
    jsonl_path.write_text(
        json.dumps({"type": "sight", "fam": "wifi", "src": "host", "mac": "dd:dd:dd:dd:dd:04", "WPS": True}) + "\n",
        encoding="utf-8",
    )

    generated = wardrive_host.get_audit_report(survey_dir=str(survey_dir), regenerate=True)
    assert generated["exists"] is True
    assert generated["state"] == "ready"
    assert generated["summary"] == {
        "unique_aps": 4,
        "total_rows": 4,
        "open": 1,
        "wep": 1,
        "wpa": 1,
        "wps": 1,
    }
    assert "OpenNet" in generated["markdown"]
    assert "LegacyWEP" in generated["markdown"]
    assert "OldWPA" in generated["markdown"]
    assert "ModernWPA2" in generated["markdown"]

    # Reading back from disk without regenerate should parse the same summary
    reloaded = wardrive_host.get_audit_report(survey_dir=str(survey_dir), regenerate=False)
    assert reloaded["exists"] is True
    assert reloaded["summary"] == generated["summary"]


# ---------------------------------------------------------------------------
# SurveyCollector unit tests
# ---------------------------------------------------------------------------

def test_survey_collector_ingest_board_and_host(tmp_path):
    out_dir = tmp_path / "survey"
    col = survey_collector.SurveyCollector(serial_conn=None, out_dir=str(out_dir))

    # ESP32 board WiFi + BLE sightings
    col._ingest(json.dumps({
        "type": "sight", "fam": "wifi", "bssid": "aa:11:22:33:44:55",
        "ssid": "BoardAP", "enc": "wpa2", "channel": 6, "rssi": -58,
    }))
    col._ingest(json.dumps({
        "type": "sight", "fam": "ble", "mac": "de:ad:be:ef:00:01",
        "name": "Beacon1", "rssi": -72,
    }))
    # Host-sourced WiFi sighting
    col._ingest(json.dumps({
        "type": "sight", "fam": "wifi", "src": "host", "mac": "ff:ee:dd:cc:bb:aa",
        "SSID": "HostAP", "AuthMode": "open", "Channel": "11", "RSSI": -44,
    }))
    # Survey done bookend + invalid JSON should not crash
    col._ingest(json.dumps({"type": "survey", "state": "done", "scanned": 12, "stored": 3}))
    col._ingest("not-valid-json{{{")

    snap = col.snapshot()
    assert snap["unique_wifi"] == 2
    assert snap["unique_ble"] == 1
    assert snap["counters"]["scanned"] == 12
    assert snap["counters"]["stored"] == 3

    wifi_by_mac = {r["MAC"]: r for r in snap["devices"]["wifi"]}
    assert wifi_by_mac["AA:11:22:33:44:55"]["src"] == "board"
    assert wifi_by_mac["FF:EE:DD:CC:BB:AA"]["src"] == "host"
    assert snap["devices"]["ble"][0]["src"] == "board"

    # CSV should contain header + 3 deduped rows
    with open(out_dir / "wigle.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 3

    col.clear()
    cleared = col.snapshot()
    assert cleared["unique_wifi"] == 0
    assert cleared["unique_ble"] == 0


# ---------------------------------------------------------------------------
# zoth_os_server HTTP endpoint tests
# ---------------------------------------------------------------------------

@pytest.fixture
def ephemeral_server(tmp_path, monkeypatch):
    survey_dir = tmp_path / "survey"
    survey_dir.mkdir()

    # Seed mixed board + host sightings and WiGLE CSV
    jsonl_path = survey_dir / "sightings.jsonl"
    jsonl_rows = [
        {"type": "sight", "fam": "wifi", "bssid": "10:20:30:40:50:60", "ssid": "BoardNet", "enc": "wpa2", "channel": 6, "rssi": -61, "_t": "2026-11-13 17:00:00"},
        {"type": "sight", "fam": "wifi", "src": "host", "mac": "aa:bb:cc:11:22:33", "SSID": "HostOpen", "AuthMode": "open", "Channel": "1", "RSSI": -48, "WPS": True, "_t": "2026-11-13 17:01:00"},
        {"type": "sight", "fam": "ble", "mac": "fe:dc:ba:98:76:54", "name": "TagA", "rssi": -70, "_t": "2026-11-13 17:02:00"},
    ]
    jsonl_path.write_text("\n".join(json.dumps(r) for r in jsonl_rows) + "\n", encoding="utf-8")

    csv_path = survey_dir / "wigle.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(wardrive_host.CSV_HEADER)
        w.writerow(["10:20:30:40:50:60", "BoardNet", "wpa2", "2026-11-13 17:00:00", "6", "-61", "", "", "", "", "WIFI"])
        w.writerow(["AA:BB:CC:11:22:33", "HostOpen", "open", "2026-11-13 17:01:00", "1", "-48", "", "", "", "", "WIFI"])

    monkeypatch.setattr(
        wardrive_host,
        "sh",
        lambda cmd: subprocess.CompletedProcess(cmd, 127, "", "iw not available"),
    )

    # Isolate handler class state
    orig_serial = zoth_os_server.ZothOSHandler.serial_conn
    orig_ble = zoth_os_server.ZothOSHandler.ble
    orig_collector = zoth_os_server.ZothOSHandler.collector
    orig_survey_dir = zoth_os_server.ZothOSHandler.survey_dir

    zoth_os_server.ZothOSHandler.serial_conn = None
    zoth_os_server.ZothOSHandler.ble = None
    zoth_os_server.ZothOSHandler.collector = None
    zoth_os_server.ZothOSHandler.survey_dir = str(survey_dir)

    server = HTTPServer(("127.0.0.1", 0), zoth_os_server.ZothOSHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        yield f"http://127.0.0.1:{port}", survey_dir
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        zoth_os_server.ZothOSHandler.serial_conn = orig_serial
        zoth_os_server.ZothOSHandler.ble = orig_ble
        zoth_os_server.ZothOSHandler.collector = orig_collector
        zoth_os_server.ZothOSHandler.survey_dir = orig_survey_dir


def _get_json(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def test_http_wardrive_endpoints_and_src_tags(ephemeral_server):
    base_url, survey_dir = ephemeral_server

    # 1. Dashboard HTML includes Host Wardrive panel and Source column
    with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8")
    assert "Host Wardrive &amp; Audit Report" in html
    assert "<th>Source</th>" in html

    # 2. /api/survey merges persisted sightings with src:host and src:board tags
    survey = _get_json(f"{base_url}/api/survey")
    assert survey["unique_wifi"] == 2
    assert survey["unique_ble"] == 1
    assert survey["host_count"] == 1
    assert survey["board_count"] == 2
    wifi_by_mac = {r["MAC"]: r for r in survey["devices"]["wifi"]}
    assert wifi_by_mac["AA:BB:CC:11:22:33"]["src"] == "host"
    assert wifi_by_mac["10:20:30:40:50:60"]["src"] == "board"

    # 3. /api/wardrive/status works cleanly without Kismet
    st = _get_json(f"{base_url}/api/wardrive/status")
    assert st["kismet_running"] is False
    assert st["host_sightings"] == 1
    assert st["board_sightings"] == 2
    assert st["audit_exists"] is False
    assert st["state"] == "ready"

    # 4. /api/wardrive/audit returns safe empty state before generation
    audit_empty = _get_json(f"{base_url}/api/wardrive/audit")
    assert audit_empty["exists"] is False
    assert audit_empty["state"] == "empty"

    # 5. /api/wardrive/audit?refresh=1 generates survey/audit_report.md
    audit_ready = _get_json(f"{base_url}/api/wardrive/audit?refresh=1")
    assert audit_ready["exists"] is True
    assert audit_ready["state"] == "ready"
    assert audit_ready["summary"]["unique_aps"] == 2
    assert audit_ready["summary"]["open"] == 1
    assert audit_ready["summary"]["wps"] == 1
    assert "HostOpen" in audit_ready["markdown"]
    assert (survey_dir / "audit_report.md").exists()

    # 6. POST /api/wardrive/audit also regenerates cleanly
    req = urllib.request.Request(f"{base_url}/api/wardrive/audit", data=b"{}", method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        post_audit = json.loads(resp.read().decode("utf-8"))
    assert post_audit["exists"] is True
    assert post_audit["summary"]["unique_aps"] == 2
