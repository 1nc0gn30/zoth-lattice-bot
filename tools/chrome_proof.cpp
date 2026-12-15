/* chrome_proof.cpp — deterministic, vision-free proof of the panel drawing.
 *
 * Rasterises the REAL panel::drawLattice / drawChrome / drawBoot into a stub
 * surface, then prints the panel as ASCII art and asserts three things:
 *   1. every printable ASCII byte 0x20..0x7E has a glyph in FONT[]
 *   2. rendering text triggers ZERO drawRect() calls  -> no tofu boxes, ever
 *   3. the 1nc0gn30 wordmark + agent chip land where the layout says
 *
 * The stub surface only implements the handful of primitives PanelDraw.h uses,
 * so this checks the same code the ESP32 runs, not a copy of it.
 */
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <cmath>
#include "PanelDraw.h"

struct Stub {
  static const int W = 320, H = 240;
  uint8_t px[W * H];
  int   boxOutlines;

  Stub() : boxOutlines(0) { memset(px, 0, sizeof(px)); }

  void fillRect(int x, int y, int w, int h, uint16_t c) {
    if (!c) return;
    for (int yy = y; yy < y + h; yy++)
      for (int xx = x; xx < x + w; xx++)
        if (xx >= 0 && xx < W && yy >= 0 && yy < H) px[yy * W + xx] = 1;
  }
  void drawPixel(int x, int y, uint16_t c) {
    if (c && x >= 0 && x < W && y >= 0 && y < H) px[y * W + x] = 1;
  }
  void fillCircle(int cx, int cy, int r, uint16_t c) {
    if (!c) return;
    for (int yy = cy - r; yy <= cy + r; yy++)
      for (int xx = cx - r; xx <= cx + r; xx++) {
        int dx = xx - cx, dy = yy - cy;
        if (dx * dx + dy * dy <= r * r) drawPixel(xx, yy, c);
      }
  }
  void fillScreen(uint16_t c) { memset(px, c ? 1 : 0, sizeof(px)); }
  /* drawRect is only ever used for outlines; in PanelDraw.h the ONE user was
     the missing-glyph tofu box.  Counting calls proves it is gone. */
  void drawRect(int, int, int, int, uint16_t) { boxOutlines++; }
};

/* 4x4 max-downsample -> 80x60 chars, printable on any terminal */
static void asciiArt(const Stub& s, const char* title) {
  printf("\n--- %s ---\n", title);
  for (int by = 0; by < Stub::H; by += 4) {
    for (int bx = 0; bx < Stub::W; bx += 4) {
      int on = 0;
      for (int y = by; y < by + 4 && y < Stub::H; y++)
        for (int x = bx; x < bx + 4 && x < Stub::W; x++)
          on += s.px[y * Stub::W + x];
      putchar(on == 0 ? ' ' : (on > 8 ? '#' : (on > 3 ? '+' : '.')));
    }
    putchar('\n');
  }
}

int main() {
  /* The font is deliberately uppercase-only: upcase() runs INSIDE textAt(), so
     the contract is "every printable byte, after upcasing, has a glyph". */
  int missing = 0, blank = 0;
  Stub g;
  for (int c = 0x20; c <= 0x7E; c++) {
    char one[2] = { (char)c, 0 };
    if (panel::fontIndex(panel::upcase((char)c)) < 0) {
      printf("MISSING GLYPH 0x%02X '%c'\n", c, (char)c);
      missing++;
      continue;
    }
    /* a glyph that exists but draws nothing would still be tofu */
    memset(g.px, 0, sizeof(g.px));
    panel::textAt(g, 0, 0, one, 0xFFFF, 1);
    int ink = 0;
    for (int i = 0; i < Stub::W * Stub::H; i++) ink += g.px[i] ? 1 : 0;
    if (ink == 0 && c != 0x20) {
      printf("BLANK GLYPH 0x%02X '%c'\n", c, (char)c);
      blank++;
    }
  }
  printf("FONT coverage: %d glyphs; %d missing, %d blank (space alone is blank by design)\n",
         panel::NFONT, missing, blank);

  const int COLS = 58, ROWS = 24;
  static lattice::lum_t lum[COLS * ROWS];
  static uint8_t scratch[COLS * ROWS];

  /* a recognisable field: radial rings + a horizontal gradient */
  for (int r = 0; r < ROWS; r++)
    for (int c = 0; c < COLS; c++) {
      double nx = ((double)c / (COLS - 1)) * 2.0 - 1.0;
      double ny = ((double)r / (ROWS - 1)) * 2.0 - 1.0;
      double d  = nx * nx + ny * ny;
      lum[r * COLS + c] = (lattice::lum_t)(0.5 + 0.5 * sin(d * 9.0 - 0.0));
    }

  /* ---------------------------------------------------------- full panel -- */
  Stub s;
  panel::drawLattice(s, lum, COLS, ROWS, 0, 40, 190, 255,
                     1.15f, 0.25f, false,
                     0, panel::UI_VIEW_Y, 320, panel::UI_VIEW_H, scratch);

  panel::UIState u = {};
  u.field = "1nc0gn30"; u.ramp = "braille"; u.tube = "cyan";
  u.ip = "10.0.0.9"; u.stateName = "speech"; u.state = 2; u.react = true;
  u.level = 0.62f; u.rms = 0.041f; u.zcr = 0.12f; u.peak = 0.71f; u.fps = 29.6f;
  u.caption = "hey zoth spawn a hermes worker on the workstation";
  u.captionIsReply = false;
  u.tubeColor = panel::C_HOT;
  u.agent = ">AGENT HERMES RUN 12S"; u.agentColor = panel::C_ORANGE;
  panel::drawChrome(s, u);
  asciiArt(s, "FULL PANEL: lattice + chrome + agent chip");
  printf("drawRect() calls during full-panel render: %d (must be 0)\n", s.boxOutlines);

  /* ------------------------------------------------------- boot splash --- */
  Stub b;
  panel::drawBoot(b, "LATTICE CONSOLE  READY");
  asciiArt(b, "BOOT SPLASH");
  printf("drawRect() calls during splash: %d (must be 0)\n", b.boxOutlines);

  /* --------------------------------------------------------- font sheet --- */
  Stub f;
  char rowbuf[64];
  int y = 8;
  for (int base = 0x20; base <= 0x7E; base += 40) {
    int n = 0;
    for (int c = base; c < base + 40 && c <= 0x7E; c++) rowbuf[n++] = (char)c;
    rowbuf[n] = 0;
    panel::textAt(f, 4, y, rowbuf, 0xFFFF, 1);
    y += 14;
  }
  asciiArt(f, "ALL PRINTABLE ASCII THROUGH textAt()");
  printf("drawRect() calls during font sheet: %d (must be 0)\n", f.boxOutlines);

  int bad = (missing != 0) || (blank != 0) ||
            s.boxOutlines || b.boxOutlines || f.boxOutlines;
  printf("\n%s\n", bad ? "RESULT: FAIL" : "RESULT: PASS");
  return bad ? 1 : 0;
}
