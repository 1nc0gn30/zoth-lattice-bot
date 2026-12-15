"""L1/L3 hardening tests for zoth_os_server (live in-process HTTP, no serial)."""
import inspect
import json
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOST = REPO / "host"

import importlib.util

_spec = importlib.util.spec_from_file_location("zoth_os_server", HOST / "zoth_os_server.py")
srv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srv)


@pytest.fixture()
def server(tmp_path):
    srv.ZothOSHandler.serial_conn = None
    srv.ZothOSHandler.ble = None
    srv.ZothOSHandler.collector = None
    srv.ZothOSHandler.survey_dir = tmp_path
    httpd = HTTPServer(("127.0.0.1", 0), srv.ZothOSHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()


def req(port, path, method=None, body=None):
    data = body if isinstance(body, bytes) else (
        json.dumps(body).encode() if body is not None else None)
    if method is None:
        method = "POST" if data is not None else "GET"
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if data is not None:
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def raw_request(port, head_lines, body=b""):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        s.sendall(("\r\n".join(head_lines) + "\r\n\r\n").encode() + body)
        chunks = []
        s.settimeout(3)
        try:
            while True:
                c = s.recv(65536)
                if not c:
                    break
                chunks.append(c)
        except socket.timeout:
            pass
        return b"".join(chunks).decode("latin1")
    finally:
        s.close()


def test_root_serves_hardened_ui(server):
    status, headers, body = req(server, "/")
    assert status == 200
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert "X-Frame-Options" not in headers
    text = body.decode()
    assert "<!DOCTYPE html>" in text and "escHtml" in text


def test_json_endpoints_hardened(server):
    for path in ("/api/status", "/api/fields", "/api/agents/list"):
        status, headers, body = req(server, path)
        assert status == 200, path
        assert headers.get("X-Content-Type-Options") == "nosniff"
        json.loads(body)


def test_field_ramp_tube_allowlist(server):
    status, _, _ = req(server, "/api/field/sigil")
    assert status == 200
    for bad in ("/api/field/../../etc", "/api/ramp/<script>", "/api/tube/NOPE",
                "/api/field/%2e%2e"):
        status, _, body = req(server, bad)
        assert status == 400, f"{bad} -> {status}"
        assert b"Unknown" in body


def test_agent_path_allowlist(server):
    status, _, _ = req(server, "/api/agent/zoth_agent/start")
    assert status == 200
    for bad in ("..%2fetc%2fpasswd", "<script>alert(1)</script>", "a%20b",
                "a" * 65, "%2e%2e%2f", "", "..", "."):
        status, _, _ = req(server, f"/api/agent/{bad}/start")
        assert status == 400, f"{bad!r} -> {status}"
    status, _, _ = req(server, "/api/agent/zoth_agent/rm")
    assert status == 400


def test_agent_run_validates_name_and_params(server):
    status, _, body = req(server, "/api/agent/run",
                           body={"agent": "zoth_agent", "params": {"speed": 3}})
    assert status == 200
    assert json.loads(body)["agent"] == "zoth_agent"
    for bad in ({"agent": "../../x", "params": {}},
                {"agent": "ok", "params": [1, 2]},
                {"params": {}},
                {"agent": "", "params": {}},
                {"agent": "x" * 65, "params": {}}):
        status, _, _ = req(server, "/api/agent/run", body=bad)
        assert status == 400, f"{bad} -> {status}"


def test_bad_json_and_shapes_rejected(server):
    status, _, _ = req(server, "/api/agent/run", body=b"{not json")
    assert status == 400
    status, _, _ = req(server, "/api/agent/run", body=["not", "a", "dict"])
    assert status == 400
    status, _, _ = req(server, "/api/agent/run", method="POST")
    assert status == 400  # empty body -> {} -> missing agent name


def test_missing_agent_is_400_not_500(server):
    # Empty JSON object: agent name None -> 400 (never a 500 traceback)
    status, _, body = req(server, "/api/agent/run", body={})
    assert status == 400
    assert b"Traceback" not in body


def test_garbage_content_length_is_400(server):
    resp = raw_request(server, ["POST /api/agent/run HTTP/1.1", "Host: x",
                                "Content-Length: abc", "Content-Type: application/json"], b"{}")
    assert "400" in resp.split("\r\n", 1)[0], resp[:80]
    assert "Traceback" not in resp


def test_oversize_body_is_413(server):
    big = b'{"agent":"zoth_agent","params":{"pad":"' + b"x" * 70000 + b'"}}'
    status, _, body = req(server, "/api/agent/run", body=big)
    assert status == 413, f"expected 413, got {status}"


def test_post_clear_ping_parity(server):
    # The web UI POSTs clear; both must behave like their GET twins.
    for path, want in (("/api/clear", "cleared"), ("/api/ping", "pinged")):
        status, _, body = req(server, path, method="POST")
        assert status == 200, path
        assert json.loads(body)["status"] == want


def test_unknown_routes_404_and_head_is_stock_501(server):
    status, _, _ = req(server, "/nope-xyz")
    assert status == 404
    status, _, _ = req(server, "/api/nope", method="POST", body={})
    assert status == 404
    status, _, _ = req(server, "/api/status", method="HEAD")
    assert status == 501  # stock BaseHTTPRequestHandler; fleet-accepted


def test_loopback_bind_is_default_and_host_flag_exists():
    sig = inspect.signature(srv.run_server)
    assert sig.parameters["host"].default == "127.0.0.1"
    src = (HOST / "zoth_os_server.py").read_text(encoding="utf-8")
    assert '"0.0.0.0"' not in src
    res = subprocess.run(["python3", str(HOST / "zoth_os_server.py"), "--help"],
                         capture_output=True, text=True, timeout=15)
    assert res.returncode == 0 and "--host" in res.stdout


def test_readme_documents_host_flag():
    text = (REPO / "README-ZOTH-OS.md").read_text(encoding="utf-8")
    assert "--host" in text
