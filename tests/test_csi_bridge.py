"""ADR-018 frame bytes, serial mux, and the lattice host's CSI line filter."""
from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FW = REPO / "firmware" / "zoth_lattice_bot"
HOST = REPO / "host"

if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

from usb_bridge import lattice_line_is_text  # noqa: E402

MAGIC = 0xC5110001
MAGIC_BYTES = b"\x01\x00\x11\xc5"


def freq_mhz(channel: int) -> int:
    if 1 <= channel <= 13:
        return 2412 + (channel - 1) * 5
    if channel == 14:
        return 2484
    if 36 <= channel <= 177:
        return 5000 + channel * 5
    return 0


def pack_adr018(node, channel, sequence, rssi, noise, iq, first_word_invalid=False) -> bytes:
    iq = bytes(iq)
    flags = 0
    if first_word_invalid:
        z = min(4, len(iq))
        iq = bytes(z) + iq[z:]
        flags |= 0x20
    n_sc = len(iq) // 2
    hdr = struct.pack(
        "<IBBHIIbbBB",
        MAGIC,
        node or 1,
        1,
        n_sc,
        freq_mhz(channel),
        sequence,
        rssi,
        noise,
        0,
        flags,
    )
    assert len(hdr) == 20
    return hdr + iq


def iter_adr018(buf: bytes):
    i = 0
    while True:
        j = buf.find(MAGIC_BYTES, i)
        if j < 0 or j + 20 > len(buf):
            return
        n_ant = buf[j + 5]
        n_sc = struct.unpack_from("<H", buf, j + 6)[0]
        if n_ant == 0 or n_sc == 0:
            i = j + 1
            continue
        need = 20 + n_ant * n_sc * 2
        if j + need > len(buf):
            return
        yield buf[j : j + need]
        i = j + need


def test_packer_matches_cpp(tmp_path):
    exe = tmp_path / "csi_frame_test"
    subprocess.run(
        ["g++", "-O2", "-std=c++17", f"-I{FW}", str(REPO / "tools" / "csi_frame_test.cpp"), "-o", str(exe)],
        check=True,
    )
    proc = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    cpp = bytes.fromhex(proc.stdout.strip())
    iq = bytes([0x01, 0x02, 0x03, 0x04, 0x7B, 0x00, 0x41, 0x0A])
    expect = pack_adr018(1, 6, 7, -40, -90, iq, False)
    assert cpp == expect
    assert cpp[:4] == MAGIC_BYTES
    assert struct.unpack_from("<I", cpp, 8)[0] == 2437
    assert struct.unpack_from("<I", cpp, 12)[0] == 7
    assert struct.unpack_from("<b", cpp, 16)[0] == -40
    assert cpp[20:] == iq


def test_ndjson_stays_intact_around_raw_frames():
    iq = bytes([0x01, 0x02, 0x03, 0x04, 0x7B, 0x00, 0x41, 0x0A, 0x10, 0x0A])
    frame = pack_adr018(1, 11, 3, -55, -92, iq, False)
    assert b"\n" in frame  # the delimiter problem the extra 0x0A solves
    status = b'{"type":"status","csi":false,"app":"ZOTH LATTICE"}'
    level = b'{"type":"level","rms":0.0120}'
    stream = status + b"\n" + frame + b"\n" + level + b"\n" + b"pixel-ruview csi\n"

    text_lines = []
    for chunk in stream.split(b"\n"):
        raw = chunk + b"\n"
        if lattice_line_is_text(raw):
            text_lines.append(chunk.decode("ascii"))

    assert status.decode() in text_lines
    assert level.decode() in text_lines
    assert "pixel-ruview csi" in text_lines
    frames = list(iter_adr018(stream))
    assert frames == [frame]
    # The host delimiter after the frame is not consumed as I/Q.
    assert stream[stream.find(MAGIC_BYTES) + len(frame) :].startswith(b"\n")


def test_line_filter_keeps_boot_logs_and_drops_binary():
    assert lattice_line_is_text(b"ZOTH LATTICE v4.0\n")
    assert lattice_line_is_text(b"AUDIO ok\r\n")
    assert lattice_line_is_text(b'{"type":"pong","ver":"v4.0"}\n')
    assert not lattice_line_is_text(b"")
    assert not lattice_line_is_text(b"\n")
    assert not lattice_line_is_text(MAGIC_BYTES + b"\x00\xff more\n")


def test_sanitized_first_word_sets_flag_bit5():
    iq = bytes([9, 8, 7, 6, 5, 4])
    frame = pack_adr018(2, 1, 0, -10, -88, iq, True)
    assert frame[4] == 2
    assert frame[5] == 1
    assert struct.unpack_from("<H", frame, 6)[0] == 3
    assert struct.unpack_from("<I", frame, 8)[0] == 2412
    assert frame[19] & 0x20
    assert frame[20:24] == b"\x00\x00\x00\x00"
    assert frame[24:26] == bytes([5, 4])
