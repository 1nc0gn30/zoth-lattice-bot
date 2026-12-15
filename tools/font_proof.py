#!/usr/bin/env python3
"""font_proof.py — dump the panel's 5x7 font as ASCII art.

Rationale: a 320x240 PNG of 5x7 glyphs cannot be proofed by eye, and asking a
vision model to read a bitmap font is unreliable.  This parses the FONT[] table
straight out of PanelDraw.h (the single source of truth the panel draws from),
so what you read here IS the bit pattern the device burns to the screen.

usage: font_proof.py [path/to/PanelDraw.h]
"""
import re
import sys

HDR = sys.argv[1] if len(sys.argv) > 1 else "firmware/zoth_lattice_bot/PanelDraw.h"

src = open(HDR, encoding="utf-8").read()
m = re.search(r"FONT\[\]\s*=\s*\{(.*?)\n\};", src, re.S)
if not m:
    sys.exit("could not find FONT[] in " + HDR)

# {'A', {0x0E,0x11,...}},   — char may be an escaped literal like '\\'
rows = re.findall(r"\{\s*'((?:\\[\\']|\\.|[^'])?)'\s*,\s*\{([^}]*)\}\s*\}", m.group(1))
if not rows:
    sys.exit("FONT[] found but no glyph rows parsed")

glyphs = []
for ch, nums in rows:
    try:
        ch = ch.encode().decode("unicode_escape")
    except Exception:
        pass
    vals = [int(v, 16) if v.strip().lower().startswith("0x") else int(v)
            for v in nums.split(",") if v.strip()]
    if len(vals) != 7:
        print("!! glyph %r has %d rows, expected 7" % (ch, len(vals)))
    glyphs.append((ch, vals))

W = 5
PER = 16

print("%d glyphs in %s\n" % (len(glyphs), HDR))

for start in range(0, len(glyphs), PER):
    blk = glyphs[start:start + PER]
    print("         " + "".join(("%-6s" % (c if c != " " else "sp")) for c, _ in blk).rstrip())
    for r in range(7):
        line = "  row%d:  " % r
        for _, vals in blk:
            bits = vals[r] & 0x1F
            line += "".join("#" if bits & (1 << (W - 1 - c)) else "." for c in range(W)) + " "
        print(line.rstrip())
    print()

dupes = {}
for i, (c, v) in enumerate(glyphs):
    dupes.setdefault(tuple(v), []).append(c)
same = {k: v for k, v in dupes.items() if len(v) > 1 and k != (0, 0, 0, 0, 0, 0, 0)}
print("distinct bitmaps: %d" % len(dupes))
if same:
    for k, v in same.items():
        print("  duplicate bitmap shared by: %s" % " ".join(repr(x) for x in v))
else:
    print("no two non-space glyphs share a bitmap")
