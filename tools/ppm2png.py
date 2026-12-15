#!/usr/bin/env python3
"""ppm2png.py — convert the preview's PPM frames to PNG.

Kept deliberately tiny: the renderer writes PPM (no zlib in C++), and Pillow
turns it into something an image viewer / the vision tool can read.
usage: ppm2png.py <dir>
"""
import glob
import os
import sys

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow not available in this python; run with a python that has PIL")

d = sys.argv[1] if len(sys.argv) > 1 else "."
files = sorted(glob.glob(os.path.join(d, "*.ppm")))
if not files:
    sys.exit("no .ppm files in " + d)

for p in files:
    im = Image.open(p)
    out = os.path.splitext(p)[0] + ".png"
    im.save(out)
    print("%-34s %s" % (os.path.basename(out), "%dx%d" % im.size))

print("%d frame(s) -> %s" % (len(files), d))
