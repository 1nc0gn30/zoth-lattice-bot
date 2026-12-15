#!/usr/bin/env python3
"""wardrive_host.py — passive host-side wardriving companion (Kismet).

While you're out scanning, this turns the laptop's own WiFi card into a
second, independent passive sensor alongside the ESP32 board:

  start   Create a dedicated monitor interface (mon0) from phy0 WITHOUT
          touching wlan0 (your uplink + Tailscale bridge stay alive), then
          run Kismet on it with JSON logging into survey/kismet/.
          Kismet channel-hops and reads only what APs broadcast.
  tail    Convert Kismet's js1 sighting log into the SAME schema the ESP32
          collector writes (survey/sightings.jsonl + survey/wigle.csv),
          tagged "src":"host" so board vs laptop stays distinguishable.
  stop    Kill Kismet and delete mon0 (leaves no half-configured radio).
  audit   Defensive security-policy report over all sightings to date:
          open / WEP / WPA-tkip / WPS-on / stale-crypto APs, ranked by
          signal — a report artifact, not an attack queue.
  status  Live/pid check.

Everything here is read-only RF: the tool never transmits probe/assoc
frames, never deauths, never injects, never joins anything. Captures are
observations for defensive survey reporting.

Usage:
  python3 host/wardrive_host.py start [--seconds N]   # N=run bounded, auto-stops
  python3 host/wardrive_host.py tail
  python3 host/wardrive_host.py stop
  python3 host/wardrive_host.py audit
  python3 host/wardrive_host.py status
"""
import csv
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SURVEY = os.path.join(ROOT, "survey")
KISMET_DIR = os.path.join(SURVEY, "kismet")
PIDFILE = os.path.join(KISMET_DIR, "kismet.pid")
JSONL = os.path.join(SURVEY, "sightings.jsonl")
CSV_PATH = os.path.join(SURVEY, "wigle.csv")
AUDIT = os.path.join(SURVEY, "audit_report.md")
MON = "mon0"
PHY = "phy0"
NM_KEYFILE = "/etc/NetworkManager/conf.d/98-zoth-mon0-unmanaged.conf"


def nm_mark_unmanaged():
    """Keep NetworkManager from auto-deleting mon0 (it purges rogue vdevs).
    Idempotent; writes via temp file + sudo cp (conf.d is root-owned)."""
    body = f"[keyfile]\nunmanaged-devices+=interface-name:{MON}\n"
    if os.path.exists(NM_KEYFILE):
        try:
            if open(NM_KEYFILE).read() == body:
                return True
        except OSError:
            pass
    tmp = "/tmp/zoth_nm_mon0.conf"
    with open(tmp, "w") as fh:
        fh.write(body)
    r = sh(["sudo", "-n", "cp", tmp, NM_KEYFILE])
    if r.returncode != 0:
        print(f"warning: could not install NM drop-in ({r.stderr.strip()[:80]})")
        return False
    sh(["sudo", "-n", "nmcli", "general", "reload"])
    return True

CSV_HEADER = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
              "CurrentLatitude", "CurrentLongitude", "AltitudeMeters",
              "AccuracyMeters", "Type"]


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except (FileNotFoundError, OSError) as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def ensure_mon():
    """Create mon0 on phy0 if not already present. Never disturbs wlan0."""
    r = sh(["iw", "dev"])
    if re.search(r"^\tInterface " + MON + r"$", r.stdout, re.M):
        return True
    sh(["sudo", "-n", "iw", "phy", PHY, "interface", "add", MON, "type", "monitor"])
    sh(["sudo", "-n", "ip", "link", "set", MON, "up"])
    r = sh(["iw", "dev"])
    return bool(re.search(r"^\tInterface " + MON + r"$", r.stdout, re.M))


def drop_mon():
    sh(["sudo", "-n", "ip", "link", "set", MON, "down"])
    sh(["sudo", "-n", "iw", "phy", PHY, "interface", "del", MON])


def pid_alive(pid):
    return os.path.isdir(f"/proc/{pid}")


def cmd_start(args):
    bounded = None
    if "--seconds" in args:
        bounded = int(args[args.index("--seconds") + 1])
    os.makedirs(KISMET_DIR, exist_ok=True)
    if os.path.exists(PIDFILE):
        old = int(open(PIDFILE).read().strip())
        if pid_alive(old):
            print(f"kismet already running (pid {old}) — use stop first")
            return 1
    if not ensure_mon():
        print("could not create mon0 (check 'iw phy phy0 info' modes / sudo)")
        return 1
    print(f"monitor iface {MON} ready (wlan0 uplink untouched)")
    log = os.path.join(KISMET_DIR, "wd")
    kcmd = ["sudo", "-n", "kismet", "-c", MON, "--log-base", log,
            "--log-types", "js1", "--http-port", "2501",
            "--no-station-detection"]
    if bounded:
        kcmd += ["--wait-close", str(bounded)]
    p = subprocess.Popen(kcmd, start_new_session=True,
                         stdout=open(os.path.join(KISMET_DIR, "kismet.out"), "a"),
                         stderr=subprocess.STDOUT)
    open(PIDFILE, "w").write(str(p.pid))
    print(f"kismet started pid {p.pid} -> {KISMET_DIR}"
          + (f" (auto-closes after {bounded}s)" if bounded else " (runs until stop)"))
    return 0


def cmd_stop(args):
    if os.path.exists(PIDFILE):
        pid = int(open(PIDFILE).read().strip())
        if pid_alive(pid):
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                print(f"kismet pid {pid} stopped")
            except ProcessLookupError:
                print("kismet already gone")
        else:
            print("kismet not running (stale pidfile)")
        os.remove(PIDFILE)
    else:
        print("no pidfile — trying pkill")
        sh(["pkill", "-TERM", "-f", "kismet_7.x"])
    drop_mon()
    print(f"{MON} deleted")
    cmd_tail([])
    return 0


def cmd_status(args):
    if os.path.exists(PIDFILE):
        pid = int(open(PIDFILE).read().strip())
        print(f"kismet pid {pid} {'ALIVE' if pid_alive(pid) else 'DEAD'}")
    else:
        print("kismet: not started")
    r = sh(["iw", "dev", "list"])
    print(f"{MON}: {'present' if MON in r.stdout else 'absent'}")
    logs = sorted(glob.glob(os.path.join(KISMET_DIR, "*.js1")))
    print(f"js1 logs: {len(logs)}")
    return 0


def _kismet_wireless_rows():
    """Yield (mac, ssid, ch, rssi, crypt, wps, first_seen) from every js1 log."""
    for path in sorted(glob.glob(os.path.join(KISMET_DIR, "*.js1"))):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for dev in obj.get("devices", []):
                    if dev.get("type") != "wireless" and "beaconinfo" not in dev:
                        continue
                    bi = dev.get("beaconinfo", {})
                    basic = bi.get("basic", {}) if isinstance(bi, dict) else {}
                    mac = (basic.get("mac") or dev.get("devinfo", {}).get("mac")
                           or dev.get("key", "").split(":phy")[0])
                    if not mac:
                        continue
                    ssid = (basic.get("ssid") or dev.get("essid")
                            or (dev.get("devinfo", {}) or {}).get("ssid") or "")
                    ch = basic.get("channel") or basic.get("dot11_channel") \
                        or (dev.get("devinfo", {}) or {}).get("channel") or ""
                    rssi = basic.get("rssi") or basic.get("signal_dbm") \
                        or (dev.get("devinfo", {}) or {}).get("rssi") or ""
                    crypt = (basic.get("cryptstring") or "").strip()
                    wps = str(basic.get("wps", "")).lower() in ("1", "true", "yes", "enabled")
                    ft = (dev.get("devinfo", {}) or {}).get("first_time") \
                        or dev.get("first_time") or time.time()
                    try:
                        ft_s = datetime.fromtimestamp(float(ft)).strftime("%Y-%m-%d %H:%M:%S")
                    except (ValueError, OSError):
                        ft_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    yield mac, ssid, str(ch), str(rssi), crypt, wps, ft_s


def norm_auth(crypt):
    c = (crypt or "").lower()
    if not c or "op" in c or c == "none":
        return "open"
    if "wep" in c:
        return "wep"
    if "wpa3" in c:
        return "wpa3"
    if "wpa2" in c:
        return "wpa2"
    if "wpa" in c:
        return "wpa"
    return c


def cmd_tail(args):
    """Append host-side sightings to the shared JSONL + WiGLE CSV (dedupe by MAC)."""
    rows = {}
    for mac, ssid, ch, rssi, crypt, wps, ft in _kismet_wireless_rows():
        if not ssid:                      # unnamed probes aren't AP sightings
            continue
        key = mac.upper()
        if key not in rows:
            rows[key] = (ssid, ch, rssi, norm_auth(crypt), wps, ft)
    if not rows:
        print("no host sightings yet (kismet log empty or not started)")
        return 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(JSONL, "a", encoding="utf-8") as fh:
        for mac, (ssid, ch, rssi, auth, wps, ft) in rows.items():
            try:
                rssi_i = int(float(rssi))
            except (ValueError, TypeError):
                rssi_i = None
            fh.write(json.dumps({"type": "sight", "fam": "wifi", "src": "host",
                                 "mac": mac.lower(), "SSID": ssid, "AuthMode": auth,
                                 "Channel": ch, "RSSI": rssi_i, "WPS": bool(wps),
                                 "_t": now}, sort_keys=False) + "\n")

    seen = set()
    if os.path.exists(CSV_PATH):
        with open(CSV_PATH, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                seen.add(row["MAC"].upper())
    write_header = not os.path.exists(CSV_PATH) or os.path.getsize(CSV_PATH) == 0
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if write_header:
            w.writerow(CSV_HEADER)
        added = 0
        for mac, (ssid, ch, rssi, auth, wps, ft) in rows.items():
            if mac.upper() in seen:
                continue
            w.writerow([mac.upper(), ssid, auth, ft, ch, rssi, "", "", "", "", "WIFI"])
            added += 1
    print(f"host sightings merged: {len(rows)} unique APs, {added} new to CSV")
    return 0


def _paths_for(survey_dir=None):
    """Return canonical survey artifact paths for the given survey directory."""
    if survey_dir is None:
        return {
            "survey": SURVEY,
            "kismet": KISMET_DIR,
            "pidfile": PIDFILE,
            "jsonl": JSONL,
            "csv": CSV_PATH,
            "audit": AUDIT,
        }
    kismet_dir = os.path.join(survey_dir, "kismet")
    return {
        "survey": survey_dir,
        "kismet": kismet_dir,
        "pidfile": os.path.join(kismet_dir, "kismet.pid"),
        "jsonl": os.path.join(survey_dir, "sightings.jsonl"),
        "csv": os.path.join(survey_dir, "wigle.csv"),
        "audit": os.path.join(survey_dir, "audit_report.md"),
    }


def load_sightings(survey_dir=None):
    """Read sightings.jsonl and return deduped wifi/ble lists with explicit src tags.

    Host-sourced rows are tagged ``src="host"``; ESP32/board rows default to
    ``src="board"``. Safely returns empty lists if the file is absent.
    """
    paths = _paths_for(survey_dir)
    wifi_seen = {}
    ble_seen = {}
    counts = {"lines": 0, "wifi": 0, "ble": 0, "host": 0, "board": 0}
    jsonl_path = paths["jsonl"]
    if not os.path.exists(jsonl_path):
        return {
            "wifi": [],
            "ble": [],
            "counts": counts,
        }

    with open(jsonl_path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or rec.get("type") != "sight":
                continue
            counts["lines"] += 1
            src = "host" if rec.get("src") == "host" else "board"
            counts[src] += 1
            fam = rec.get("fam")
            ts = rec.get("_t") or ""
            if fam == "wifi":
                counts["wifi"] += 1
                mac = (rec.get("bssid") or rec.get("mac") or "").upper()
                if not mac:
                    continue
                wifi_seen[mac] = {
                    "MAC": mac,
                    "SSID": rec.get("ssid") if "ssid" in rec else rec.get("SSID", ""),
                    "AuthMode": rec.get("enc") if "enc" in rec else rec.get("AuthMode", "?"),
                    "FirstSeen": ts,
                    "Channel": rec.get("channel") if "channel" in rec else rec.get("Channel", ""),
                    "RSSI": rec.get("rssi") if "rssi" in rec else rec.get("RSSI", ""),
                    "Type": "WIFI",
                    "src": src,
                    "WPS": bool(rec.get("WPS", False)),
                }
            elif fam == "ble":
                counts["ble"] += 1
                mac = (rec.get("mac") or "").upper()
                if not mac:
                    continue
                ble_seen[mac] = {
                    "MAC": mac,
                    "SSID": rec.get("name") if "name" in rec else rec.get("SSID", ""),
                    "AuthMode": "IEEE802.11",
                    "FirstSeen": ts,
                    "Channel": "",
                    "RSSI": rec.get("rssi") if "rssi" in rec else rec.get("RSSI", ""),
                    "Type": "BT",
                    "src": src,
                }

    return {
        "wifi": list(wifi_seen.values()),
        "ble": list(ble_seen.values()),
        "counts": counts,
    }


def get_status(survey_dir=None):
    """Return structured host wardrive status without raising if Kismet/iw are absent."""
    paths = _paths_for(survey_dir)
    pid = None
    kismet_running = False
    if os.path.exists(paths["pidfile"]):
        try:
            pid = int(open(paths["pidfile"], encoding="utf-8").read().strip())
            kismet_running = pid_alive(pid)
        except (ValueError, OSError):
            pid = None
            kismet_running = False

    r = sh(["iw", "dev"])
    mon_present = bool(
        r.returncode == 0
        and re.search(r"^\s*Interface " + re.escape(MON) + r"$", r.stdout, re.M)
    )
    js1_logs = sorted(glob.glob(os.path.join(paths["kismet"], "*.js1")))
    sightings = load_sightings(survey_dir)
    counts = sightings["counts"]
    audit_exists = os.path.exists(paths["audit"])
    state = "running" if kismet_running else ("ready" if (js1_logs or counts["lines"] > 0 or audit_exists) else "idle")

    return {
        "kismet_running": kismet_running,
        "pid": pid,
        "mon_iface": MON,
        "mon_present": mon_present,
        "js1_logs": len(js1_logs),
        "jsonl_exists": os.path.exists(paths["jsonl"]),
        "csv_exists": os.path.exists(paths["csv"]),
        "audit_exists": audit_exists,
        "host_sightings": counts["host"],
        "board_sightings": counts["board"],
        "unique_wifi": len(sightings["wifi"]),
        "unique_ble": len(sightings["ble"]),
        "state": state,
    }


def build_audit_report(survey_dir=None, write=True):
    """Build the defensive AP security-policy audit report and structured summary."""
    paths = _paths_for(survey_dir)
    open_, weak, wps, wep = [], [], [], []
    total = 0
    best = {}
    if os.path.exists(paths["csv"]):
        with open(paths["csv"], newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                mac_val = (row.get("MAC") or "").strip()
                if not mac_val:
                    continue
                total += 1
                try:
                    rssi = int(float(row.get("RSSI", "")))
                except (ValueError, TypeError):
                    rssi = -999
                key = mac_val.upper()
                if key not in best or rssi > best[key][1]:
                    best[key] = (row, rssi)
    seen_macs = best
    # WPS flags live in the appended jsonl (only host rows carry it)
    wps_macs = set()
    if os.path.exists(paths["jsonl"]):
        with open(paths["jsonl"], encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("fam") == "wifi" and d.get("WPS"):
                    wps_macs.add((d.get("mac") or d.get("bssid") or "").upper())

    for mac, (row, rssi) in seen_macs.items():
        auth = (row.get("AuthMode") or "").lower()
        rec = (row.get("SSID") or "(hidden)", mac, auth, rssi, row.get("Channel") or "")
        if auth in ("open", ""):
            open_.append(rec)
        elif "wep" in auth:
            wep.append(rec)
        elif auth == "wpa":
            weak.append(rec)
        if mac in wps_macs:
            wps.append(rec)

    def rank(rows):
        return sorted(rows, key=lambda r: r[3], reverse=True)

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"# AP Security-Policy Audit — {ts}",
             "",
             f"Passive survey corpus: **{len(seen_macs)} unique APs** "
             f"({total} sighting rows) from ESP32 board + laptop Kismet.",
             "Read-only observations for defensive reporting.",
             "",
             f"## Open (no authentication) — {len(open_)}"]
    for s, m, a, r, c in rank(open_):
        lines.append(f"- `{m}` **{s}** ch{c} rssi {r} dBm")
    lines += ["", f"## WEP — {len(wep)}"]
    for s, m, a, r, c in rank(wep):
        lines.append(f"- `{m}` **{s}** ch{c} rssi {r} dBm")
    lines += ["", f"## WPA/TKIP (legacy, downgrade risk) — {len(weak)}"]
    for s, m, a, r, c in rank(weak):
        lines.append(f"- `{m}` **{s}** ch{c} rssi {r} dBm")
    lines += ["", f"## WPS enabled (PIN brute-able config risk) — {len(wps)}"]
    for s, m, a, r, c in rank(wps):
        lines.append(f"- `{m}` **{s}** ch{c} rssi {r} dBm")
    lines += ["", "## Recommendations (defensive)",
              "- Open/WEP APs inside your own scope: rotate to WPA2-AES/WPA3, or remove.",
              "- WPS-enabled APs: disable WPS (locked-PIN bypass class of risk).",
              "- WPA-only: force WPA2 minimum via controller/RRM.",
              "- Track these counts per drive to show area hardening trend over time."]
    report = "\n".join(lines) + "\n"
    if write:
        os.makedirs(paths["survey"], exist_ok=True)
        with open(paths["audit"], "w", encoding="utf-8") as fh:
            fh.write(report)
    summary = {
        "unique_aps": len(seen_macs),
        "total_rows": total,
        "open": len(open_),
        "wep": len(wep),
        "wpa": len(weak),
        "wps": len(wps),
    }
    return report, summary


def _parse_audit_summary(markdown_text):
    """Extract summary counters from an existing audit_report.md markdown string."""
    def _match_int(pattern):
        m = re.search(pattern, markdown_text)
        return int(m.group(1)) if m else 0

    return {
        "unique_aps": _match_int(r"\*\*(\d+)\s+unique APs\*\*"),
        "total_rows": _match_int(r"\((\d+)\s+sighting rows\)"),
        "open": _match_int(r"## Open \(no authentication\)\s+[—-]\s+(\d+)"),
        "wep": _match_int(r"## WEP\s+[—-]\s+(\d+)"),
        "wpa": _match_int(r"## WPA/TKIP[^\n]*[—-]\s+(\d+)"),
        "wps": _match_int(r"## WPS enabled[^\n]*[—-]\s+(\d+)"),
    }


def get_audit_report(survey_dir=None, regenerate=False):
    """Return structured audit report data; safe when audit_report.md is absent."""
    paths = _paths_for(survey_dir)
    audit_path = paths["audit"]
    if regenerate:
        report, summary = build_audit_report(survey_dir=survey_dir, write=True)
        mtime = datetime.fromtimestamp(os.path.getmtime(audit_path)).strftime("%Y-%m-%d %H:%M:%S")
        return {
            "exists": True,
            "state": "ready",
            "path": os.path.abspath(audit_path),
            "updated_at": mtime,
            "markdown": report,
            "summary": summary,
        }

    if not os.path.exists(audit_path):
        return {
            "exists": False,
            "state": "empty",
            "path": os.path.abspath(audit_path),
            "updated_at": None,
            "markdown": "",
            "summary": {
                "unique_aps": 0,
                "total_rows": 0,
                "open": 0,
                "wep": 0,
                "wpa": 0,
                "wps": 0,
            },
        }

    with open(audit_path, encoding="utf-8", errors="replace") as fh:
        markdown = fh.read()
    mtime = datetime.fromtimestamp(os.path.getmtime(audit_path)).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "exists": True,
        "state": "ready",
        "path": os.path.abspath(audit_path),
        "updated_at": mtime,
        "markdown": markdown,
        "summary": _parse_audit_summary(markdown),
    }


def cmd_audit(args):
    """Defensive AP security-policy report from the survey corpus."""
    report, _ = build_audit_report(write=True)
    print(report)
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    fn = {"start": cmd_start, "stop": cmd_stop, "status": cmd_status,
          "tail": cmd_tail, "audit": cmd_audit}.get(cmd)
    if not fn:
        print(f"unknown command: {cmd}")
        return 2
    return fn(sys.argv[2:])


if __name__ == "__main__":
    sys.exit(main())
