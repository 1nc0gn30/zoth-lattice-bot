#!/usr/bin/env python3
"""
survey_collector.py — LatticeBot RF-survey ingest
-------------------------------------------------------------------
Reads streaming `{"type":"sight",...}` NDJSON off the shared serial
handle (single-writer: the server writes, this reader only reads) and
persists it two ways:

  * lossless JSONL  — every sighting line, appended verbatim (audit trail)
  * WiGLE CSV       — deduped export (one row per unique bssid / mac),
                      standalone for WiGLE.org upload

Exposes a thread-safe snapshot so the web UI can show live counts.
Never blocks the serial writer: we only read from the handle the server
already owns.

Security posture: this host-side consumption is defensive telemetry only.
The firmware never joins/attempts a credential on anything it hears; this
module just logs what the board witnessed and dedups it for reporting.
"""

import json
import os
import threading
import time
from typing import Any, Dict, Optional


WIGLE_HEADER = [
    "MAC", "SSID", "AuthMode", "FirstSeen", "Channel",
    "RSSI", "CurrentLatitude", "CurrentLongitude", "AltitudeMeters",
    "AccuracyMeters", "Type",
]


class SurveyCollector:
    """Thread that drains `sight` NDJSON from the serial handle."""

    def __init__(self, serial_conn: Any, out_dir: str = "survey"):
        self._ser = serial_conn
        self._out_dir = out_dir
        self._lock = threading.Lock()
        self._jsonl = os.path.join(out_dir, "sightings.jsonl")
        self._csv = os.path.join(out_dir, "wigle.csv")
        self._wifi_seen: Dict[str, Dict] = {}   # bssid -> latest row
        self._ble_seen: Dict[str, Dict] = {}    # mac   -> latest row
        self._counters = {"wifi": 0, "ble": 0, "lines": 0,
                          "scanned": None, "stored": None}
        self._started = False
        self._thread = None
        os.makedirs(out_dir, exist_ok=True)
        if not os.path.exists(self._jsonl):
            with open(self._jsonl, "w") as fh:
                fh.write("")
        if not os.path.exists(self._csv):
            self._write_csv_header()

    # ------------------------------------------------------------------ start
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._thread = threading.Thread(target=self._pump, daemon=True,
                                        name="survey-collector")
        self._thread.start()

    def _pump(self) -> None:
        while True:
            if not getattr(self._ser, "is_open", False):
                time.sleep(1.0)
                continue
            try:
                line = self._ser.readline()
            except Exception as e:
                print(f"[collector] read error: {e}")
                time.sleep(1.0)
                continue
            if not line:
                continue
            try:
                text = line.decode("utf-8", "replace").strip()
            except Exception:
                continue
            if not text:
                continue
            self._ingest(text)

    # ---------------------------------------------------------------- ingest
    def _ingest(self, line: str) -> None:
        try:
            obj = json.loads(line)
        except Exception:
            return
        if not isinstance(obj, dict):
            return
        if obj.get("type") == "survey" and obj.get("state") == "done":
            self.mark_done(obj.get("scanned"), obj.get("stored"))
            return
        if obj.get("type") != "sight":
            return  # not a sighting pollen line; ignore

        fam = obj.get("fam")
        ts = obj.get("_t") or time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._counters["lines"] += 1
            if fam == "wifi":
                self._counters["wifi"] += 1
                row = self._wifi_row(obj, ts)
                bssid = obj.get("bssid") or obj.get("mac") or ""
                if bssid:
                    self._wifi_seen[bssid.upper()] = row
            elif fam == "ble":
                self._counters["ble"] += 1
                row = self._ble_row(obj, ts)
                mac = obj.get("mac", "")
                if mac:
                    self._ble_seen[mac.upper()] = row
            # lossless JSONL append (audit trail)
            rec = dict(obj)
            rec["_t"] = ts
            try:
                with open(self._jsonl, "a") as fh:
                    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
            except Exception as e:
                print(f"[collector] jsonl write error: {e}")
        self._rewrite_csv()

    # ------------------------------------------------------------------ rows
    def _wifi_row(self, o: Dict, ts: str) -> Dict:
        return {
            "MAC": (o.get("bssid") or o.get("mac") or "").upper(),
            "SSID": o.get("ssid") if "ssid" in o else o.get("SSID", ""),
            "AuthMode": o.get("enc") if "enc" in o else o.get("AuthMode", "?"),
            "FirstSeen": ts,
            "Channel": o.get("channel") if "channel" in o else o.get("Channel", ""),
            "RSSI": o.get("rssi") if "rssi" in o else o.get("RSSI", ""),
            "CurrentLatitude": "",
            "CurrentLongitude": "",
            "AltitudeMeters": "",
            "AccuracyMeters": "",
            "Type": "WIFI",
            "src": "host" if o.get("src") == "host" else "board",
        }

    def _ble_row(self, o: Dict, ts: str) -> Dict:
        return {
            "MAC": (o.get("mac") or "").upper(),
            "SSID": o.get("name", ""),
            "AuthMode": "IEEE802.11",
            "FirstSeen": ts,
            "Channel": "",
            "RSSI": o.get("rssi", ""),
            "CurrentLatitude": "",
            "CurrentLongitude": "",
            "AltitudeMeters": "",
            "AccuracyMeters": "",
            "Type": "BT",
            "src": "host" if o.get("src") == "host" else "board",
        }

    # ------------------------------------------------------------------- csv
    def _write_csv_header(self) -> None:
        try:
            with open(self._csv, "w") as fh:
                fh.write(",".join(WIGLE_HEADER) + "\n")
        except Exception as e:
            print(f"[collector] csv header error: {e}")

    def _rewrite_csv(self) -> None:
        rows = list(self._wifi_seen.values()) + list(self._ble_seen.values())
        try:
            with open(self._csv, "w") as fh:
                fh.write(",".join(WIGLE_HEADER) + "\n")
                for r in rows:
                    cells = [str(r.get(h, "")) for h in WIGLE_HEADER]
                    # keep SSIDs quoted so commas don't corrupt the CSV
                    cells[1] = '"' + cells[1].replace('"', '""') + '"'
                    fh.write(",".join(cells) + "\n")
        except Exception as e:
            print(f"[collector] csv write error: {e}")

    # ------------------------------------------------------------- snapshot
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "unique_wifi": len(self._wifi_seen),
                "unique_ble": len(self._ble_seen),
                "devices": {
                    "wifi": [dict(v) for v in self._wifi_seen.values()],
                    "ble": [dict(v) for v in self._ble_seen.values()],
                },
                "jsonl": os.path.abspath(self._jsonl),
                "csv": os.path.abspath(self._csv),
                "running": self._started,
            }

    def mark_done(self, scanned: Optional[int], stored: Optional[int]) -> None:
        """Record the `{"type":"survey","state":"done",...}` bookend."""
        with self._lock:
            if scanned is not None:
                self._counters["scanned"] = scanned
            if stored is not None:
                self._counters["stored"] = stored

    def clear(self) -> None:
        """Reset the dedup set (keeps JSONL history)."""
        with self._lock:
            self._wifi_seen.clear()
            self._ble_seen.clear()
            self._counters = {"wifi": 0, "ble": 0, "lines": 0,
                              "scanned": None, "stored": None}
        self._rewrite_csv()
