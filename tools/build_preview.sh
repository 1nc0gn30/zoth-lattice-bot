#!/usr/bin/env bash
# build_preview.sh — build the host panel renderer and turn its frames into PNGs.
# Run from the repo root.  Output lands in build/preview/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/preview"

mkdir -p "$OUT"

echo "== compiling host preview (same PanelDraw.h the firmware uses) =="
g++ -O2 -std=c++17 -Wall -Wextra \
    -I "$ROOT/firmware/zoth_lattice_bot" \
    -o "$OUT/panel_preview" \
    "$ROOT/tools/panel_preview.cpp"

echo "== rendering frames =="
"$OUT/panel_preview" "$OUT"

echo "== ppm -> png =="
python3 "$ROOT/tools/ppm2png.py" "$OUT"
ls -1 "$OUT"/*.png
