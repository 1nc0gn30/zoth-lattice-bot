/* ============================================================================
   PanelDraw.h — shared panel painting: palette, bespoke 5x7 font, glyph
   painter, and the instrument chrome.

   DEPENDENCY-FREE on purpose: no Arduino, no LovyanGFX, include-guarded, and
   templated over a tiny drawing "surface" that must provide exactly five
   primitives:

       fillScreen(uint16_t)
       fillRect(int x,int y,int w,int h,uint16_t)
       drawRect(int x,int y,int w,int h,uint16_t)
       drawPixel(int x,int y,uint16_t)
       fillCircle(int x,int y,int r,uint16_t)

   LGFX_Sprite already has all five, so the device passes its sprite straight
   in; tools/panel_preview.cpp implements the same five over a RAM buffer and
   writes PNGs.  That is what makes the 320x240 design reviewable without the
   board, and it is why ALL text on the panel is drawn with the font below
   rather than the panel's built-in font: host and device then produce the
   same pixels, and there is no missing-glyph (tofu) risk on either side.
   ========================================================================== */
#ifndef PANEL_DRAW_H
#define PANEL_DRAW_H

#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "LatticeCore.h"

namespace panel {

/* ------------------------------------------------------------------ palette */
/* RGB565 built from 8-bit components so the values are readable and the host
   preview is trivially faithful. */
static inline uint16_t rgb565(int r, int g, int b) {
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

static const uint16_t C_BLACK  = 0x0000;
static const uint16_t C_WHITE  = 0xFFFF;
static const uint16_t C_DIM    = rgb565( 58,  64,  74);   // unlit meter cell, rules
static const uint16_t C_MID    = rgb565(120, 128, 140);   // secondary text
static const uint16_t C_LIGHT  = rgb565(198, 206, 216);   // primary text
static const uint16_t C_HOT    = rgb565(255, 245, 225);   // peak / highlight
static const uint16_t C_GREEN  = rgb565( 60, 220, 130);
static const uint16_t C_CYAN   = rgb565(  0, 235, 255);
static const uint16_t C_ORANGE = rgb565(245, 165,  40);
static const uint16_t C_RED    = rgb565(240,  80,  90);

/* --------------------------------------------------------------------- font */
/* Bespoke 5x7 uppercase font.  Five columns in the low 5 bits of each row
   byte, bit 4 = leftmost; seven rows top to bottom.  Only the glyphs the
   panel can actually emit are present (ramps: A-Z 0-9 . , : ; + * ? / \ = |
   # @ % - and the chrome's separators) — an absent char draws a small hollow
   box, which is a visible bug report rather than a silent tofu.
   Advance is 6 px per char at scale 1 (5 + 1 gap). */
struct Glyph5x7 { char c; uint8_t row[7]; };

static const Glyph5x7 FONT[] = {
  {' ', {0x00,0x00,0x00,0x00,0x00,0x00,0x00}},
  {'!', {0x04,0x04,0x04,0x04,0x04,0x00,0x04}},
  {'#', {0x0A,0x0A,0x1F,0x0A,0x1F,0x0A,0x0A}},
  {'$', {0x04,0x0F,0x14,0x0E,0x05,0x1E,0x04}},
  {'%', {0x19,0x1A,0x02,0x04,0x08,0x0B,0x13}},
  {'&', {0x0C,0x12,0x14,0x08,0x15,0x12,0x0D}},
  {'(', {0x02,0x04,0x08,0x08,0x08,0x04,0x02}},
  {')', {0x08,0x04,0x02,0x02,0x02,0x04,0x08}},
  {'*', {0x00,0x15,0x0E,0x1F,0x0E,0x15,0x00}},
  {'+', {0x00,0x04,0x04,0x1F,0x04,0x04,0x00}},
  {',', {0x00,0x00,0x00,0x00,0x0C,0x0C,0x08}},
  {'-', {0x00,0x00,0x00,0x1F,0x00,0x00,0x00}},
  {'.', {0x00,0x00,0x00,0x00,0x00,0x0C,0x0C}},
  {'/', {0x01,0x01,0x02,0x04,0x08,0x10,0x10}},
  {'0', {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E}},
  {'1', {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E}},
  {'2', {0x0E,0x11,0x01,0x02,0x04,0x08,0x1F}},
  {'3', {0x1F,0x02,0x04,0x02,0x01,0x11,0x0E}},
  {'4', {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02}},
  {'5', {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E}},
  {'6', {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E}},
  {'7', {0x1F,0x01,0x02,0x04,0x08,0x08,0x08}},
  {'8', {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E}},
  {'9', {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C}},
  {':', {0x00,0x0C,0x0C,0x00,0x0C,0x0C,0x00}},
  {';', {0x00,0x0C,0x0C,0x00,0x0C,0x0C,0x08}},
  {'<', {0x02,0x04,0x08,0x10,0x08,0x04,0x02}},
  {'=', {0x00,0x00,0x1F,0x00,0x1F,0x00,0x00}},
  {'>', {0x08,0x04,0x02,0x01,0x02,0x04,0x08}},
  {'?', {0x0E,0x11,0x01,0x02,0x04,0x00,0x04}},
  {'@', {0x0E,0x11,0x17,0x15,0x17,0x10,0x0E}},
  {'A', {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11}},
  {'B', {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E}},
  {'C', {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E}},
  {'D', {0x1E,0x11,0x11,0x11,0x11,0x11,0x1E}},
  {'E', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F}},
  {'F', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10}},
  {'G', {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F}},
  {'H', {0x11,0x11,0x11,0x1F,0x11,0x11,0x11}},
  {'I', {0x1F,0x04,0x04,0x04,0x04,0x04,0x1F}},
  {'J', {0x07,0x02,0x02,0x02,0x02,0x12,0x0C}},
  {'K', {0x11,0x12,0x14,0x18,0x14,0x12,0x11}},
  {'L', {0x10,0x10,0x10,0x10,0x10,0x10,0x1F}},
  {'M', {0x11,0x1B,0x15,0x15,0x11,0x11,0x11}},
  {'N', {0x11,0x19,0x15,0x13,0x11,0x11,0x11}},
  {'O', {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E}},
  {'P', {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10}},
  {'Q', {0x0E,0x11,0x11,0x11,0x15,0x12,0x0D}},
  {'R', {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11}},
  {'S', {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E}},
  {'T', {0x1F,0x04,0x04,0x04,0x04,0x04,0x04}},
  {'U', {0x11,0x11,0x11,0x11,0x11,0x11,0x0E}},
  {'V', {0x11,0x11,0x11,0x11,0x11,0x0A,0x04}},
  {'W', {0x11,0x11,0x11,0x15,0x15,0x1B,0x11}},
  {'X', {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11}},
  {'Y', {0x11,0x11,0x0A,0x04,0x04,0x04,0x04}},
  {'Z', {0x1F,0x01,0x02,0x04,0x08,0x10,0x1F}},
  {'[', {0x0E,0x08,0x08,0x08,0x08,0x08,0x0E}},
  {']', {0x0E,0x02,0x02,0x02,0x02,0x02,0x0E}},
  {'^', {0x04,0x0A,0x11,0x00,0x00,0x00,0x00}},
  {'_', {0x00,0x00,0x00,0x00,0x00,0x00,0x1F}},
  {'|', {0x04,0x04,0x04,0x04,0x04,0x04,0x04}},
  {'~', {0x00,0x00,0x09,0x16,0x00,0x00,0x00}},

  /* The six printable-ASCII chars the table was missing.  Their absence was a
     real bug: textAt() had to draw a box for them, which is exactly the tofu
     this panel must never show.  With these added every byte 0x20..0x7E has a
     glyph, so the fallback in textAt() is reachable only for control bytes and
     non-ASCII UTF-8 (a multi-byte cell never reaches textAt anyway). */
  {'"',  {0x0A,0x0A,0x00,0x00,0x00,0x00,0x00}},
  {'\'', {0x04,0x04,0x00,0x00,0x00,0x00,0x00}},
  {'\\', {0x10,0x10,0x08,0x04,0x02,0x01,0x01}},
  {'`',  {0x08,0x04,0x02,0x00,0x00,0x00,0x00}},
  {'{',  {0x06,0x04,0x08,0x10,0x08,0x04,0x06}},
  {'}',  {0x0C,0x04,0x02,0x01,0x02,0x04,0x0C}},
};

static const int NFONT = (int)(sizeof(FONT) / sizeof(FONT[0]));

/* char -> FONT index, memoised so the per-cell cost is one load. */
static inline int fontIndex(char c) {
  static int8_t memo[128];
  static bool   ready = false;
  if (!ready) {
    ready = true;
    for (int i = 0; i < 128; i++) memo[i] = -1;
    for (int i = 0; i < NFONT; i++) {
      unsigned char u = (unsigned char)FONT[i].c;
      if (u < 128) memo[u] = (int8_t)i;
    }
  }
  unsigned char u = (unsigned char)c;
  return (u < 128) ? (int)memo[u] : -1;
}

static const int FONT_W = 5;
static const int FONT_H = 7;
static const int FONT_ADV = 6;      /* glyph + 1 px gap */

static inline char upcase(char c) { return (c >= 'a' && c <= 'z') ? (char)(c - 32) : c; }

/* ------------------------------------------------------------- text helpers */
static inline int textW(const char* s, int scale) {
  int n = (int)strlen(s);
  if (n <= 0) return 0;
  return n * FONT_ADV * scale - scale;
}

/* Blit one glyph of the bespoke font.  ALL panel text goes through here, so
   the no-tofu rule is enforced in exactly one place: an out-of-font char
   renders as '?', never as an empty box. */
template <class S>
static void blitGlyph(S& s, int gi, int x, int y, uint16_t col, int scale) {
  if (gi < 0) gi = fontIndex('?');
  if (gi < 0) return;                       /* cannot happen: '?' is in FONT */
  const Glyph5x7& g = FONT[gi];
  for (int r = 0; r < FONT_H; r++) {
    uint8_t bits = g.row[r];
    if (!bits) continue;
    for (int c = 0; c < FONT_W; c++) {
      if (bits & (1 << (FONT_W - 1 - c)))
        s.fillRect(x + c * scale, y + r * scale, scale, scale, col);
    }
  }
}

template <class S>
static void textAt(S& s, int x, int y, const char* str, uint16_t col, int scale) {
  if (scale < 1) scale = 1;
  int cx = x;
  for (const char* p = str; *p; p++) {
    blitGlyph(s, fontIndex(upcase(*p)), cx, y, col, scale);
    cx += FONT_ADV * scale;
  }
}

template <class S>
static void textAtR(S& s, int rightX, int y, const char* str, uint16_t col, int scale) {
  textAt(s, rightX - textW(str, scale), y, str, col, scale);
}

/* Clipped text: never draws past maxX pixels, preventing header collisions. */
template <class S>
static int textAtClip(S& s, int x, int y, int maxX, const char* str, uint16_t col, int scale) {
  if (!str) return x;
  if (scale < 1) scale = 1;
  int cx = x;
  for (const char* p = str; *p; p++) {
    if (cx + FONT_W * scale > maxX) break;
    blitGlyph(s, fontIndex(upcase(*p)), cx, y, col, scale);
    cx += FONT_ADV * scale;
  }
  return cx;
}

/* ------------------------------------------------------------------ glyphs */
/* One lattice cell.  Braille dots are decoded from the U+28xx bit pattern,
   box shades are ordered-dither fills, lower eighths scale the block height,
   bullets are circles, katakana is stroked, and ASCII goes through the
   bespoke font - so the panel needs no CJK or box-drawing font at all. */
template <class S>
static void drawCell(S& s, const lattice::Cell& cell, int x0, int y0,
                     int cw, int ch, uint16_t fg) {
  switch (cell.kind) {
    case lattice::G_SPACE: break;

    case lattice::G_BRAILLE: {
      uint8_t bits = (uint8_t)(cell.cp - 0x2800);
      int dx = cw / 2, dy = ch / 4;
      int r  = ((dx < dy ? dx : dy) / 2) - 1;
      if (r < 1) r = 1;
      for (int d = 0; d < 8; d++) {
        if (!(bits & (1 << d))) continue;
        int col, row;
        switch (d) {
          case 0: col = 0; row = 0; break;
          case 1: col = 0; row = 1; break;
          case 2: col = 0; row = 2; break;
          case 3: col = 1; row = 0; break;
          case 4: col = 1; row = 1; break;
          case 5: col = 1; row = 2; break;
          case 6: col = 0; row = 3; break;
          default: col = 1; row = 3; break;
        }
        s.fillCircle(x0 + col * dx + dx / 2, y0 + row * dy + dy / 2, r, fg);
      }
      break;
    }

    case lattice::G_BLOCK: {
      int cov = 16;
      if      (cell.cp == 0x2591) cov = 4;
      else if (cell.cp == 0x2592) cov = 8;
      else if (cell.cp == 0x2593) cov = 12;
      if (cov >= 16) { s.fillRect(x0, y0, cw, ch, fg); break; }
      for (int y = 0; y < ch; y++)
        for (int x = 0; x < cw; x++)
          if (lattice::BAYER_4X4[y & 3][x & 3] < cov)
            s.drawPixel(x0 + x, y0 + y, fg);
      break;
    }

    case lattice::G_LOWER: {
      int eighths = (int)(cell.cp - 0x2582) + 2;   /* U+2582 = 2/8 */
      if (eighths > 8) eighths = 8;
      int hgt = (ch * eighths + 4) / 8;
      s.fillRect(x0, y0 + ch - hgt, cw, hgt, fg);
      break;
    }

    case lattice::G_DOT: {
      int m = (cw < ch ? cw : ch);
      int r;
      switch (cell.cp) {
        case 0x00B7: r = m / 8;     break;
        case 0x2022: r = m / 4;     break;
        case 0x25CF: r = m / 3;     break;
        case 0x2B24: r = m / 2 - 1; break;
        default:     r = m / 5;     break;
      }
      if (r < 1) r = 1;
      s.fillCircle(x0 + cw / 2, y0 + ch / 2, r, fg);
      break;
    }

    case lattice::G_KANA: {
      int t  = (cw / 6 < 1) ? 1 : cw / 6;
      int cx = x0 + cw / 3;
      s.fillRect(cx, y0 + 1, t, ch - 2, fg);
      int bars = 1 + (cell.rampIdx % 3);
      for (int i = 0; i < bars; i++) {
        int by = y0 + (ch * (i + 1)) / (bars + 1);
        s.fillRect(cx, by, cw / 2, t, fg);
      }
      break;
    }

    case lattice::G_TEXT:
    default: {
      char c = (char)cell.cp;
      if (!c) break;
      int sc = 1;
      if (cw >= 2 * FONT_W && ch >= 2 * FONT_H) sc = 2;
      int gw = FONT_W * sc;
      /* Centre the glyph in the cell; nudge 1 px up when the cell is tall so
         the glyph sits on the optical baseline of the row. */
      int gx = x0 + (cw - gw) / 2;
      int gy = y0 + (ch - FONT_H * sc) / 2;
      int gi = fontIndex(upcase(c));
      if (gi < 0) break;            /* no glyph -> blank cell, never a box */
      const Glyph5x7& g = FONT[gi];
      for (int r = 0; r < FONT_H; r++) {
        uint8_t bits = g.row[r];
        if (!bits) continue;
        if (sc == 1) {
          int py = gy + r;
          for (int cc = 0; cc < FONT_W; cc++)
            if (bits & (1 << (FONT_W - 1 - cc)))
              s.drawPixel(gx + cc, py, fg);
        } else {
          for (int cc = 0; cc < FONT_W; cc++)
            if (bits & (1 << (FONT_W - 1 - cc)))
              s.fillRect(gx + cc * sc, gy + r * sc, sc, sc, fg);
        }
      }
      break;
    }
  }
}

/* --------------------------------------------------------------- lattice --*/
/* The ONE cell loop.  The device sketch and the host preview both call this,
   so the panel and the PNG cannot drift.  It mirrors the studio's raster
   rules exactly: ordered dithering is a property of the Sobel path (the mode
   argument is null when Sobel is off), Sobel overrides even dithered output,
   and colour is derived from the ORIGINAL luminance.

   `gain` and `heat` are the audio-reactivity hooks (gain raises the luminance
   fed to the ramp = denser glyphs; heat leans the tube colour toward white).
   `diffScratch` must hold cols*rows bytes and is only touched for the
   atkinson/floyd ramps, so the caller can own it statically. */
template <class S>
static void drawLattice(S& s, const lattice::lum_t* lum, int cols, int rows,
                        int rampIdx, uint8_t tr, uint8_t tg, uint8_t tb,
                        float gain, float heat, bool sobel,
                        int ox, int oy, int w, int h,
                        uint8_t* diffScratch) {
  if (rampIdx < 0 || rampIdx >= lattice::NRAMPS) rampIdx = 0;
  const lattice::Ramp& ramp = lattice::RAMPS[rampIdx];
  const int K = ramp.n;
  const bool isDiff = (!strcmp(ramp.id, "atkinson") || !strcmp(ramp.id, "floyd"));

  if (isDiff && diffScratch)
    lattice::diffusion(lum, cols, rows, K, ramp.id, -1, diffScratch);

  for (int r = 0; r < rows; r++) {
    int y0 = oy + (r * h) / rows, y1 = oy + ((r + 1) * h) / rows;
    for (int c = 0; c < cols; c++) {
      int x0 = ox + (c * w) / cols, x1 = ox + ((c + 1) * w) / cols;
      int i = r * cols + c;

      lattice::lreal v = (lattice::lreal)(lum[i] * gain);
      if (v > (lattice::lreal)1.0) v = (lattice::lreal)1.0;
      if (v < (lattice::lreal)0.0) v = (lattice::lreal)0.0;

      int idx = (isDiff && diffScratch)
                  ? (int)diffScratch[i]
                  : lattice::lumToRampIndex(v, K, sobel ? ramp.id : 0, r, c);
      if (idx < 0) idx = 0;
      if (idx >= K) idx = K - 1;

      const lattice::Glyph& g = ramp.g[idx];
      uint16_t cp = g.cp;
      uint8_t  kind = g.kind;
      if (sobel) {
        /* Sobel reads the RAW luminance, not the gained value. */
        char e = lattice::sobelGlyph(lum, cols, rows, r, c, lattice::SOBEL_THRESHOLD);
        if (e) { cp = (uint16_t)(uint8_t)e; kind = lattice::G_TEXT; }
      }

      lattice::Rgb col = lattice::colorFor(v, tr, tg, tb);
      if (heat > 0.02f) {
        int hh = (int)(heat * 110.0f);
        int rr = col.r + hh, gg = col.g + hh / 2, bb = col.b + hh / 3;
        col.r = (uint8_t)(rr > 255 ? 255 : rr);
        col.g = (uint8_t)(gg > 255 ? 255 : gg);
        col.b = (uint8_t)(bb > 255 ? 255 : bb);
      }

      lattice::Cell cell;
      cell.cp = cp; cell.kind = kind; cell.rampIdx = (uint8_t)idx;
      cell.rgb565 = lattice::toRgb565(col);
      drawCell(s, cell, x0, y0, x1 - x0, y1 - y0, cell.rgb565);
    }
  }
}

/* ------------------------------------------------------------------- chrome */
/* Layout of the 320x240 instrument frame (pixels):

      0 .. 11   header      FIELD . RAMP . TUBE        right: NNFPS
     12         rule
     13 ..204  lattice viewport   (24 rows x 8 px = 192 px)
    205         rule
    206 ..211  ears meter      38 heat segments, peak-hold marker
    213 ..219  ears line       EARS <STATE> RMS.x ZCR.x RX     right: ip
    221         rule
    223, 232   caption         2 wrapped lines (what it heard / replied)
*/
static const int UI_HDR_TEXT_Y = 3;
static const int UI_HDR_RULE_Y = 12;
static const int UI_VIEW_Y     = 13;
static const int UI_VIEW_H     = 192;
static const int UI_VIEW_RULE_Y= 205;
static const int UI_METER_Y    = 206;
static const int UI_METER_H    = 6;
static const int UI_EARS_TEXT_Y= 213;
static const int UI_CAP_RULE_Y = 221;
static const int UI_CAP_Y0     = 223;
static const int UI_CAP_Y1     = 232;
static const int UI_NSEG       = 38;
static const int UI_SEG_PITCH  = 8;
static const int UI_SEG_X0     = 6;

/* Companion voice/activity modes shown in the chrome. */
enum BotMode {
  MODE_IDLE     = 0,
  MODE_LISTEN   = 1,
  MODE_THINK    = 2,
  MODE_SPEAK    = 3,
  MODE_SCAN     = 4
};

/* v3.2 On-board 320x240 HUD viewports (all share unified chrome & VU bar). */
enum HudMode : uint8_t {
  HUD_LATTICE   = 0,
  HUD_SCOPE     = 1,
  HUD_COCKPIT   = 2,
  HUD_CLOCK     = 3,
  NHUDS         = 4
};

static inline const char* hudNameFor(int m) {
  switch (m) {
    case HUD_SCOPE:   return "scope";
    case HUD_COCKPIT: return "cockpit";
    case HUD_CLOCK:   return "clock";
    default:          return "lattice";
  }
}

struct CockpitData {
  uint8_t     vol;
  uint8_t     micGain;
  uint8_t     vadSens;
  uint8_t     brightness;
  bool        vadAuto;
  bool        muted;
  bool        monitorOn;
  bool        monitorPassive;
  bool        stealth;
  bool        hdMirror;
  float       rms;
  float       floorVal;
  float       tempC;
  float       fps;
  uint32_t    uptimeS;
  uint32_t    freeHeap;
  uint32_t    freePsram;
  uint32_t    underruns;
  uint8_t     es7210Addr;
  int         wifiCount;
  int         bleCount;
  int         timerSec;
  const char* persona;
  const char* voiceMode;
  const char* hostStats;
  const char* ip;
};

struct UIState {
  const char* field;      /* "sigil"           */
  const char* ramp;       /* "braille"         */
  const char* tube;       /* "cyan"            */
  const char* ip;         /* "192.168.1.42" or "USB" */
  const char* stateName;  /* "speech"          */
  int         state;      /* 0 silence .. 3 loud */
  bool        react;
  float       level;      /* smoothed 0..1     */
  float       rms;
  float       zcr;
  float       peak;       /* decaying peak 0..1 */
  float       fps;
  const char* caption;    /* what it heard / replied (may be "") */
  bool        captionIsReply;
  uint16_t    tubeColor;
  const char* agent;      /* live agent chip, e.g. ">HERMES 12S" (may be "") */
  uint16_t    agentColor;
  int         mode;       /* BotMode: 0 idle, 1 listen, 2 think, 3 speak, 4 scan */
  bool        vadAuto;    /* hands-free auto-listen armed */
  const char* clockStr;   /* optional live host clock e.g. "11:15P" */
  int         timerSec;   /* >0 shows live amber countdown TMM:SS */
  int         captionPage;/* 0 or 1 for auto-paginated long captions */
  bool        monitorOn;  /* v3.1 live phone listen-in active */
  bool        monitorPassive; /* v3.1 silent monitor (VAD suppressed) */
};

static inline const char* stateNameFor(int st) {
  switch (st) {
    case 3:  return "LOUD";
    case 2:  return "SPEECH";
    case 1:  return "NOISE";
    default: return "SILENT";
  }
}

static inline const char* modeLabelFor(int mode) {
  switch (mode) {
    case MODE_LISTEN: return "REC";
    case MODE_THINK:  return "THINK";
    case MODE_SPEAK:  return "SPEAK";
    case MODE_SCAN:   return "SCAN";
    default:          return "";
  }
}

template <class S>
static void drawChrome(S& s, const UIState& u) {
  char buf[128];

  /* ---------------------------------------------------------- header ----- */
  snprintf(buf, sizeof(buf), "%dFPS", (int)(u.fps + 0.5f));
  int fpsW = textW(buf, 1);
  int fpsX = 316 - fpsW;
  textAt(s, fpsX, UI_HDR_TEXT_Y, buf, C_DIM, 1);

  /* Compute strict left/right boundaries so left labels and agent chip can
     NEVER collide on any field/ramp/tube/agent combination. */
  const char* chip = (u.agent && u.agent[0]) ? u.agent : "";
  uint16_t chipCol = u.agentColor ? u.agentColor : C_MID;
  if (u.mode == MODE_LISTEN)     { chip = "*LISTEN"; chipCol = C_CYAN;   }
  else if (u.mode == MODE_THINK) { chip = "*THINK";  chipCol = C_ORANGE; }
  else if (u.mode == MODE_SPEAK) { chip = "*SPEAK";  chipCol = C_GREEN;  }
  else if (u.mode == MODE_SCAN)  { chip = "*RFSCAN"; chipCol = C_GREEN;  }
  else if (u.monitorOn)          { chip = u.monitorPassive ? "*SILENT" : "*LIVE-MON"; chipCol = C_RED; }

  int rightEdge = fpsX - 6;
  int leftLimit = rightEdge;
  if (chip[0]) {
    int chipW = textW(chip, 1);
    int maxChipW = 132;  /* cap chip width so field+ramp always have room */
    if (chipW > maxChipW) chipW = maxChipW;
    int chipX = rightEdge - chipW;
    if (chipX < 140) chipX = 140;
    textAtClip(s, chipX, UI_HDR_TEXT_Y, rightEdge, chip, chipCol, 1);
    leftLimit = chipX - 6;
  }

  int x = 4;
  if (u.field && u.field[0]) {
    x = textAtClip(s, x, UI_HDR_TEXT_Y, leftLimit, u.field, u.tubeColor, 1) + 5;
  }
  if (u.ramp && u.ramp[0] && x + 18 < leftLimit) {
    x = textAtClip(s, x, UI_HDR_TEXT_Y, leftLimit, u.ramp, C_MID, 1) + 5;
  }
  if (u.tube && u.tube[0] && x + 18 < leftLimit) {
    textAtClip(s, x, UI_HDR_TEXT_Y, leftLimit, u.tube, C_DIM, 1);
  }
  s.fillRect(0, UI_HDR_RULE_Y, 320, 1, C_DIM);

  /* ------------------------------------------------------------ rules ---- */
  uint16_t ruleCol = C_DIM;
  if (u.mode == MODE_LISTEN)     ruleCol = C_CYAN;
  else if (u.mode == MODE_THINK) ruleCol = C_ORANGE;
  else if (u.mode == MODE_SPEAK) ruleCol = C_GREEN;
  s.fillRect(0, UI_VIEW_RULE_Y, 320, 1, ruleCol);
  s.fillRect(0, UI_CAP_RULE_Y,  320, 1, C_DIM);

  /* ------------------------------------------------------ ears meter ----- */
  int lit = (int)(u.level * UI_NSEG + 0.5f);
  if (lit < 0) lit = 0;
  if (lit > UI_NSEG) lit = UI_NSEG;
  int peakSeg = (int)(u.peak * UI_NSEG + 0.5f);
  if (peakSeg < 0) peakSeg = 0;
  if (peakSeg > UI_NSEG - 1) peakSeg = UI_NSEG - 1;

  uint16_t meterBase = u.tubeColor;
  if (u.mode == MODE_LISTEN)     meterBase = C_CYAN;
  else if (u.mode == MODE_SPEAK) meterBase = C_GREEN;
  else if (u.mode == MODE_THINK) meterBase = C_ORANGE;

  for (int i = 0; i < UI_NSEG; i++) {
    int sx = UI_SEG_X0 + i * UI_SEG_PITCH;
    uint16_t col = C_DIM;
    if (i < lit) {
      float f = (float)i / (float)(UI_NSEG - 1);
      if      (f > 0.90f) col = C_HOT;
      else if (f > 0.72f) col = C_ORANGE;
      else                col = meterBase;
    }
    if (i == peakSeg && u.peak > 0.02f && i >= lit) col = C_HOT;
    s.fillRect(sx, UI_METER_Y, UI_SEG_PITCH - 1, UI_METER_H, col);
  }

  /* ------------------------------------------------------- ears line ----- */
  const char* earsTag = (u.mode == MODE_LISTEN) ? "LISTENING"
                      : (u.mode == MODE_SPEAK)  ? "SPEAKING"
                      : (u.mode == MODE_THINK)  ? "THINKING"
                      : (u.mode == MODE_SCAN)   ? "SCANNING"
                      : stateNameFor(u.state);
  snprintf(buf, sizeof(buf), "EARS %s RMS%.3f %s%s",
           earsTag, (double)u.rms,
           u.react ? "RX" : "--",
           u.vadAuto ? " VAD" : "");
  uint16_t earCol = (u.mode == MODE_LISTEN) ? C_CYAN
                  : (u.mode == MODE_SPEAK)  ? C_GREEN
                  : (u.mode == MODE_THINK)  ? C_ORANGE
                  : (u.state >= 2 ? C_LIGHT : C_MID);

  char rightTag[24];
  uint16_t rightCol = C_DIM;
  if (u.timerSec > 0) {
    int mm = u.timerSec / 60;
    int ss = u.timerSec % 60;
    snprintf(rightTag, sizeof(rightTag), "T%02d:%02d", mm > 99 ? 99 : mm, ss);
    rightCol = C_ORANGE;
  } else if (u.clockStr && u.clockStr[0]) {
    snprintf(rightTag, sizeof(rightTag), "%s", u.clockStr);
    rightCol = C_MID;
  } else {
    snprintf(rightTag, sizeof(rightTag), "%s", (u.ip && u.ip[0]) ? u.ip : "-");
  }
  int ipW = textW(rightTag, 1);
  int ipX = 316 - ipW;
  textAtClip(s, 4, UI_EARS_TEXT_Y, ipX - 6, buf, earCol, 1);
  textAt(s, ipX, UI_EARS_TEXT_Y, rightTag, rightCol, 1);

  /* --------------------------------------------------------- caption ----- */
  const char* capBody = (u.caption && u.caption[0]) ? u.caption : "";
  if (!capBody[0]) {
    if (u.mode == MODE_LISTEN)     capBody = "LISTENING... SPEAK NOW";
    else if (u.mode == MODE_THINK) capBody = "THINKING...";
    else if (u.mode == MODE_SCAN)  capBody = "PASSIVE WIFI/BLE RF SURVEY...";
    else if (u.monitorOn && u.monitorPassive) capBody = "LIVE LISTEN-IN ACTIVE (VAD MUTED)";
    else if (u.vadAuto)            capBody = "VOICE READY - JUST SPEAK OR HOLD UP";
  }
  if (capBody[0]) {
    const char* lead = (u.mode == MODE_LISTEN) ? "MIC> "
                     : (u.mode == MODE_THINK)  ? "AI> "
                     : (u.captionIsReply ? "ZOTH> " : "HEARD> ");
    uint16_t capCol = (u.mode == MODE_LISTEN) ? C_CYAN
                    : (u.mode == MODE_THINK)  ? C_ORANGE
                    : (u.captionIsReply ? C_WHITE : C_LIGHT);
    int maxCols = (320 - 8) / FONT_ADV;          /* 52 chars at scale 1 */
    int leadLen = (int)strlen(lead);
    int room1   = maxCols - leadLen;
    int n       = (int)strlen(capBody);

    /* Helper: split `src` into 2 word-wrapped lines (line1 room `r1`, line2 `maxCols`) */
    auto split2 = [&](const char* src, int r1, char* o1, size_t sz1, char* o2, size_t sz2, int& consumed) {
      int len = (int)strlen(src);
      int cut1 = -1;
      if (len > r1) {
        for (int i = r1; i > 0; i--) { if (src[i] == ' ') { cut1 = i; break; } }
        if (cut1 <= 0) cut1 = r1;
      }
      int n1 = (cut1 > 0) ? cut1 : len;
      snprintf(o1, sz1, "%.*s", n1, src);
      int p2 = n1;
      if (p2 < len && src[p2] == ' ') p2++;
      int rem = len - p2;
      if (rem <= 0) {
        o2[0] = 0;
        consumed = len;
        return;
      }
      int cut2 = -1;
      if (rem > maxCols) {
        for (int i = maxCols; i > 0; i--) { if (src[p2 + i] == ' ') { cut2 = i; break; } }
        if (cut2 <= 0) cut2 = maxCols;
      }
      int n2 = (cut2 > 0) ? cut2 : rem;
      snprintf(o2, sz2, "%.*s", n2, src + p2);
      consumed = p2 + n2;
      if (consumed < len && src[consumed] == ' ') consumed++;
    };

    char b1[80], b2[80], l1[88], l2[88];
    b1[0] = b2[0] = l1[0] = l2[0] = 0;
    int used1 = 0;
    split2(capBody, room1, b1, sizeof(b1), b2, sizeof(b2), used1);
    bool hasPage2 = (used1 < n);
    if (hasPage2 && (u.captionPage & 1)) {
      int used2 = 0;
      split2(capBody + used1, maxCols - 4, b1, sizeof(b1), b2, sizeof(b2), used2);
      snprintf(l1, sizeof(l1), "... %s", b1);
      snprintf(l2, sizeof(l2), "%s", b2);
    } else {
      snprintf(l1, sizeof(l1), "%s%s", lead, b1);
      snprintf(l2, sizeof(l2), "%s", b2);
    }
    if (hasPage2) {
      /* Leave 4 chars on right of line 2 for "1/2" / "2/2" indicator */
      if ((int)strlen(l2) > maxCols - 4) l2[maxCols - 4] = '\0';
      const char* pg = (u.captionPage & 1) ? "2/2" : "1/2";
      textAtR(s, 316, UI_CAP_Y1, pg, C_DIM, 1);
    }
    textAt(s, 4, UI_CAP_Y0, l1, capCol, 1);
    if (l2[0]) textAt(s, 4, UI_CAP_Y1, l2, capCol, 1);
  }
}

/* ---------------------------------------------------------- v3.2 HUD modes -*/
template <class S>
static void drawScopeHud(S& s, const int8_t* wave128, const uint8_t* bands16,
                         const uint8_t* peaks16, float rms, float floorVal,
                         float zcr, uint8_t micGain, uint8_t vadSens,
                         uint16_t tubeCol) {
  const uint16_t bgCard = rgb565(9, 13, 20);
  const uint16_t gridC  = rgb565(26, 34, 48);
  const uint16_t ruleC  = rgb565(38, 48, 66);

  /* ---- Top pane: 128-point live 16 kHz waveform oscilloscope (y=17..105) -- */
  const int ox = 6, oy = 17, ow = 308, oh = 88;
  s.fillRect(ox, oy, ow, oh, bgCard);
  s.drawRect(ox, oy, ow, oh, ruleC);
  /* Precision corner brackets */
  s.fillRect(ox, oy, 6, 1, tubeCol); s.fillRect(ox, oy, 1, 6, tubeCol);
  s.fillRect(ox + ow - 6, oy, 6, 1, tubeCol); s.fillRect(ox + ow - 1, oy, 1, 6, tubeCol);
  const int midY = oy + oh / 2 + 4;
  for (int x = ox + 4; x < ox + ow - 4; x += 4) s.drawPixel(x, midY, gridC);
  s.fillRect(ox + 2, midY - 22, ow - 4, 1, rgb565(16, 22, 34));
  s.fillRect(ox + 2, midY + 22, ow - 4, 1, rgb565(16, 22, 34));
  /* Vertical timebase quadrant ticks */
  for (int q = 1; q <= 3; q++) {
    int qx = ox + (ow * q) / 4;
    for (int y = oy + 16; y < oy + oh - 4; y += 5) s.drawPixel(qx, y, rgb565(20, 28, 42));
  }

  textAt(s, ox + 5, oy + 4, "ES7210 SCOPE 16KHZ", C_CYAN, 1);
  char hdrR[40];
  int dbGain = (int)((micGain * 375) / 255);
  int dbfs = (rms > 0.0001f) ? (int)(20.0f * log10f(rms)) : -80;
  if (dbfs < -80) dbfs = -80;
  snprintf(hdrR, sizeof(hdrR), "%dDBFS  +%d.%dDB", dbfs, dbGain / 10, dbGain % 10);
  textAtR(s, ox + ow - 5, oy + 4, hdrR, C_MID, 1);

  if (wave128) {
    int prevY = midY;
    const uint16_t glowC = rgb565(42, 30, 12);
    for (int i = 0; i < 128; i++) {
      int x0 = ox + 4 + (i * (ow - 8)) / 127;
      int x1 = ox + 4 + ((i + 1) * (ow - 8)) / 127;
      if (x1 <= x0) x1 = x0 + 1;
      int dy = ((int)wave128[i] * 32) / 127;
      int y = midY - dy;
      if (y < oy + 14) y = oy + 14;
      if (y > oy + oh - 4) y = oy + oh - 4;
      int lo = (y < prevY) ? y : prevY;
      int hi = (y > prevY) ? y : prevY;
      uint16_t col = (dy > 22 || dy < -22) ? C_HOT : tubeCol;
      if (lo > oy + 15) s.fillRect(x0, lo - 1, x1 - x0, 1, glowC);
      s.fillRect(x0, lo, x1 - x0, (hi - lo) + 2, col);
      prevY = y;
    }
  }

  /* ---- Bottom pane: 16-band phosphor spectrum analyzer (y=110..201) ------ */
  const int sx = 6, sy = 110, sw = 308, sh = 91;
  s.fillRect(sx, sy, sw, sh, bgCard);
  s.drawRect(sx, sy, sw, sh, ruleC);
  s.fillRect(sx, sy, 6, 1, C_CYAN); s.fillRect(sx, sy, 1, 6, C_CYAN);
  s.fillRect(sx + sw - 6, sy, 6, 1, C_CYAN); s.fillRect(sx + sw - 1, sy, 1, 6, C_CYAN);

  char specInfo[48];
  snprintf(specInfo, sizeof(specInfo), "16-BAND FFT  FLR:%.3f  VAD:.%03u  ZCR:%.2f",
           (double)floorVal, (unsigned)vadSens, (double)zcr);
  textAtClip(s, sx + 5, sy + 4, sx + sw - 5, specInfo, C_MID, 1);

  const int barAreaY = sy + 15;
  const int barAreaH = sh - 26;
  const int pitch = (sw - 12) / 16;   /* 18 px */
  const int bw = pitch - 4;           /* 14 px */
  /* Subtle dB reference horizontals across the FFT chamber */
  s.fillRect(sx + 4, barAreaY + barAreaH / 4, sw - 8, 1, rgb565(17, 23, 35));
  s.fillRect(sx + 4, barAreaY + barAreaH / 2, sw - 8, 1, rgb565(17, 23, 35));
  s.fillRect(sx + 4, barAreaY + (barAreaH * 3) / 4, sw - 8, 1, rgb565(17, 23, 35));
  for (int b = 0; b < 16; b++) {
    int bx = sx + 8 + b * pitch;
    int val = bands16 ? (int)bands16[b] : 0;
    int pk  = peaks16 ? (int)peaks16[b] : 0;
    int bh  = (val * barAreaH) / 255;
    if (bh < 2 && val > 2) bh = 2;
    int py  = barAreaY + barAreaH - ((pk * barAreaH) / 255);
    s.fillRect(bx, barAreaY, bw, barAreaH, rgb565(14, 19, 29));
    if (bh > 0) {
      int topY = barAreaY + barAreaH - bh;
      for (int seg = 0; seg < bh; seg += 3) {
        int yy = barAreaY + barAreaH - seg - 2;
        if (yy < topY) yy = topY;
        float frac = (float)seg / (float)barAreaH;
        uint16_t c = (frac > 0.78f) ? C_HOT : (frac > 0.54f ? C_ORANGE : tubeCol);
        s.fillRect(bx, yy, bw, 2, c);
      }
    }
    if (pk > 4) {
      if (py < barAreaY) py = barAreaY;
      s.fillRect(bx, py, bw, 2, C_WHITE);
    }
  }
  textAt(s, sx + 8, sy + sh - 9, "250HZ", C_DIM, 1);
  textAt(s, sx + 104, sy + sh - 9, "1.5KHZ", C_DIM, 1);
  textAt(s, sx + 204, sy + sh - 9, "4KHZ", C_DIM, 1);
  textAtR(s, sx + sw - 8, sy + sh - 9, "7.5KHZ", C_DIM, 1);
}

template <class S>
static void drawCockpitHud(S& s, const CockpitData& c, uint16_t tubeCol) {
  const uint16_t bgCard = rgb565(9, 13, 20);
  const uint16_t ruleC  = rgb565(38, 48, 66);
  char buf[64];

  /* ---- Card 1 (Left): Audio & Voice Pipeline ----------------------------- */
  s.fillRect(6, 17, 152, 91, bgCard);
  s.drawRect(6, 17, 152, 91, ruleC);
  s.fillRect(6, 17, 2, 91, C_CYAN);
  textAt(s, 12, 22, "AUDIO & VOICE", C_CYAN, 1);
  if (c.monitorOn) {
    textAtR(s, 154, 22, c.monitorPassive ? "SILENT" : "MON", C_RED, 1);
  }
  s.fillRect(10, 32, 144, 1, ruleC);

  snprintf(buf, sizeof(buf), "SPK %s%u%%", c.muted ? "MUTE " : "", (unsigned)c.vol);
  textAt(s, 12, 37, buf, c.muted ? C_RED : C_LIGHT, 1);
  int volW = (c.muted ? 0 : (int)c.vol) * 56 / 100;
  s.fillRect(96, 38, 56, 5, C_DIM);
  if (volW > 0) s.fillRect(96, 38, volW, 5, tubeCol);

  int dbGain = (int)((c.micGain * 375) / 255);
  snprintf(buf, sizeof(buf), "MIC +%d.%dDB (%u)", dbGain / 10, dbGain % 10, (unsigned)c.micGain);
  textAt(s, 12, 49, buf, C_LIGHT, 1);

  snprintf(buf, sizeof(buf), "VAD %s .%03u", c.vadAuto ? "ON " : "OFF", (unsigned)c.vadSens);
  textAt(s, 12, 61, buf, c.vadAuto ? C_GREEN : C_MID, 1);
  snprintf(buf, sizeof(buf), "FLR %.3f", (double)c.floorVal);
  textAtR(s, 154, 61, buf, C_MID, 1);

  snprintf(buf, sizeof(buf), "ID  %s", (c.persona && c.persona[0]) ? c.persona : "ZOTH");
  textAtClip(s, 12, 74, 154, buf, tubeCol, 1);

  snprintf(buf, sizeof(buf), "TRG %s  UR:%u",
           (c.voiceMode && c.voiceMode[0]) ? c.voiceMode : "OPEN",
           (unsigned)c.underruns);
  textAtClip(s, 12, 87, 154, buf, C_MID, 1);

  /* ---- Card 2 (Right): ESP32-S3 Silicon Telemetry ------------------------ */
  s.fillRect(162, 17, 152, 91, bgCard);
  s.drawRect(162, 17, 152, 91, ruleC);
  s.fillRect(162, 17, 2, 91, tubeCol);
  textAt(s, 168, 22, "ESP32-S3 SILICON", tubeCol, 1);
  s.fillRect(166, 32, 144, 1, ruleC);

  snprintf(buf, sizeof(buf), "TEMP %.1fC", (double)c.tempC);
  uint16_t tCol = (c.tempC > 65.0f) ? C_RED : (c.tempC > 52.0f ? C_ORANGE : C_GREEN);
  textAt(s, 168, 37, buf, tCol, 1);
  snprintf(buf, sizeof(buf), "%.0fFPS", (double)c.fps);
  textAtR(s, 310, 37, buf, C_MID, 1);

  uint32_t hh = c.uptimeS / 3600;
  uint32_t mm = (c.uptimeS % 3600) / 60;
  uint32_t ss = c.uptimeS % 60;
  snprintf(buf, sizeof(buf), "UP  %02u:%02u:%02u", (unsigned)hh, (unsigned)mm, (unsigned)ss);
  textAt(s, 168, 49, buf, C_LIGHT, 1);

  snprintf(buf, sizeof(buf), "RAM %uK  PS %.1fM",
           (unsigned)(c.freeHeap / 1024), (double)c.freePsram / 1048576.0);
  textAtClip(s, 168, 61, 310, buf, C_LIGHT, 1);

  /* PSRAM usage bar (8 MB total) */
  int psPct = (int)((c.freePsram * 100UL) / (8UL * 1024UL * 1024UL));
  if (psPct > 100) psPct = 100;
  s.fillRect(168, 72, 140, 5, C_DIM);
  s.fillRect(168, 72, (psPct * 140) / 100, 5, C_GREEN);

  snprintf(buf, sizeof(buf), "CODEC 18+%02X %s",
           (unsigned)c.es7210Addr, c.hdMirror ? "HD" : "160P");
  textAtClip(s, 168, 87, 310, buf, C_CYAN, 1);

  /* ---- Card 3 (Bottom): Host Workstation, RF & Timers -------------------- */
  s.fillRect(6, 112, 308, 89, bgCard);
  s.drawRect(6, 112, 308, 89, ruleC);
  s.fillRect(6, 112, 2, 89, C_GREEN);
  textAt(s, 12, 117, "WORKSTATION, RF & LINK", C_GREEN, 1);
  snprintf(buf, sizeof(buf), "LINK:%s", (c.ip && c.ip[0]) ? c.ip : "USB");
  textAtR(s, 310, 117, buf, C_MID, 1);
  s.fillRect(10, 127, 300, 1, ruleC);

  const char* hs = (c.hostStats && c.hostStats[0]) ? c.hostStats : "HOST TELEMETRY SYNCING...";
  textAtClip(s, 12, 134, 308, hs, C_WHITE, 1);

  snprintf(buf, sizeof(buf), "RF SURVEY: %d WIFI  %d BLE", c.wifiCount, c.bleCount);
  textAt(s, 12, 150, buf, C_CYAN, 1);

  if (c.timerSec > 0) {
    snprintf(buf, sizeof(buf), "TIMER: %02d:%02d", c.timerSec / 60, c.timerSec % 60);
    textAtR(s, 308, 150, buf, C_ORANGE, 1);
  } else {
    textAtR(s, 308, 150, "TIMER: IDLE", C_DIM, 1);
  }

  int dbfs = (c.rms > 0.0001f) ? (int)(20.0f * log10f(c.rms)) : -80;
  if (dbfs < -80) dbfs = -80;
  snprintf(buf, sizeof(buf), "RMS %.4f (%dDB)  BRT:%u%%  %s",
           (double)c.rms, dbfs, (unsigned)c.brightness, c.hdMirror ? "320P" : "160P");
  textAtClip(s, 12, 168, 308, buf, C_MID, 1);

  textAtClip(s, 12, 184, 308, "HOLD DN: MENU   ZOTH v4.0 :8000 / :8444", C_DIM, 1);
}

template <class S>
static void drawClockHud(S& s, const char* clockStr, int timerSec,
                         const char* persona, const char* hostStats,
                         float level, bool monitorOn, bool monitorPassive,
                         uint16_t tubeCol, const uint8_t* bands16 = nullptr) {
  const uint16_t bgCard = rgb565(7, 10, 16);
  const uint16_t ruleC  = rgb565(34, 42, 58);

  s.fillRect(6, 17, 308, 184, bgCard);
  s.drawRect(6, 17, 308, 184, ruleC);
  /* Precision corner brackets */
  s.fillRect(6, 17, 10, 1, tubeCol); s.fillRect(6, 17, 1, 10, tubeCol);
  s.fillRect(304, 17, 10, 1, tubeCol); s.fillRect(313, 17, 1, 10, tubeCol);
  s.fillRect(6, 200, 10, 1, tubeCol); s.fillRect(6, 191, 1, 10, tubeCol);
  s.fillRect(304, 200, 10, 1, tubeCol); s.fillRect(313, 191, 1, 10, tubeCol);

  /* Symmetrical left/right audio-reactive phosphor equalizer rails */
  int lit = (int)(level * 16.0f + 0.5f);
  if (lit < 1) lit = 1;
  if (lit > 16) lit = 16;
  for (int i = 0; i < 16; i++) {
    int ry = 186 - i * 10;
    uint16_t col = (i < lit) ? ((i > 12) ? C_HOT : (i > 9 ? C_ORANGE : tubeCol)) : rgb565(20, 26, 38);
    s.fillRect(14, ry, 7, 6, col);
    s.fillRect(299, ry, 7, 6, col);
  }

  /* Top persona / monitor badge */
  char topLbl[48];
  if (monitorOn) {
    snprintf(topLbl, sizeof(topLbl), "%s  |  %s",
             (persona && persona[0]) ? persona : "ZOTH CORE",
             monitorPassive ? "SILENT MONITOR" : "LIVE LISTEN-IN");
  } else {
    snprintf(topLbl, sizeof(topLbl), "%s  //  DESK TIMEPIECE",
             (persona && persona[0]) ? persona : "ZOTH CORE");
  }
  int tw = textW(topLbl, 1);
  textAt(s, (320 - tw) / 2, 28, topLbl, monitorOn ? C_RED : C_CYAN, 1);
  s.fillRect(48, 41, 224, 1, ruleC);

  /* Main giant scale-4 clock or countdown timer */
  char bigTxt[16];
  uint16_t bigCol = tubeCol;
  if (timerSec > 0) {
    snprintf(bigTxt, sizeof(bigTxt), "%02d:%02d", timerSec / 60, timerSec % 60);
    bigCol = C_ORANGE;
  } else if (clockStr && clockStr[0]) {
    snprintf(bigTxt, sizeof(bigTxt), "%s", clockStr);
  } else {
    snprintf(bigTxt, sizeof(bigTxt), "ZOTH");
  }
  int sc = (strlen(bigTxt) <= 6) ? 4 : 3;
  int bw = textW(bigTxt, sc);
  int by = (sc == 4) ? 62 : 68;
  textAt(s, (320 - bw) / 2, by, bigTxt, bigCol, sc);

  /* Live 16-band ambient phosphor spectrum horizon below the clock (y=114..144) */
  const int eqX = 48, eqY = 114, eqW = 224, eqH = 26;
  const int eqPitch = eqW / 16; /* 14 px */
  const int eqBarW = eqPitch - 3; /* 11 px */
  s.fillRect(eqX, eqY + eqH + 2, eqW, 1, ruleC);
  for (int b = 0; b < 16; b++) {
    int bx = eqX + b * eqPitch + 1;
    int v = bands16 ? (int)bands16[b] : (int)(level * 180.0f);
    int bh = (v * eqH) / 255;
    if (bh < 2) bh = 2;
    if (bh > eqH) bh = eqH;
    s.fillRect(bx, eqY, eqBarW, eqH, rgb565(13, 18, 28));
    for (int seg = 0; seg < bh; seg += 3) {
      int yy = eqY + eqH - seg - 2;
      if (yy < eqY) yy = eqY;
      float f = (float)seg / (float)eqH;
      uint16_t c = (f > 0.78f) ? C_HOT : (f > 0.52f ? C_ORANGE : tubeCol);
      s.fillRect(bx, yy, eqBarW, 2, c);
    }
  }

  /* Sub-clock host & timer bar */
  const char* sub = (timerSec > 0)
                      ? "COUNTDOWN TIMER ACTIVE"
                      : ((hostStats && hostStats[0]) ? hostStats : "USB 921600  ES8311 + ES7210 READY");
  int sw = textW(sub, 1);
  if (sw < 260) textAt(s, (320 - sw) / 2, 154, sub, C_LIGHT, 1);
  else          textAtClip(s, 32, 154, 288, sub, C_LIGHT, 1);

  const char* hint = "SPEAK ANYTIME | HOLD UP:PTT | HOLD DN:MENU";
  int hw = textW(hint, 1);
  textAtClip(s, (320 - hw) / 2, 178, 294, hint, C_DIM, 1);
}

/* ------------------------------------------------------------- boot splash */
/* Brand art on the panel: the 1nc0gn30 wordmark, drawn big through the SAME
   bespoke font the lattice and the chrome use.  FONT's '1','N','C','0','G','3'
   bitmaps are byte-identical to LatticeCore's BRAND_FONT (cross-checked by
   tools/font_proof.py), so the splash is the wordmark the engine rasters - not
   a lookalike re-drawn for the panel. */
template <class S>
static void drawBoot(S& s, const char* sub) {
  s.fillScreen(0x0000);                     /* TFT_BLACK */
  const char* mark = "1NC0GN30";
  const int   sc   = 4;
  int w = textW(mark, sc);                  /* 188 px at scale 4 */
  textAt(s, (320 - w) / 2, 86, mark, C_HOT, sc);
  s.fillRect((320 - w) / 2, 122, w, 1, C_DIM);
  if (sub && sub[0]) {
    int sw = textW(sub, 1);
    textAt(s, (320 - sw) / 2, 134, sub, C_MID, 1);
  }
}

} // namespace panel
#endif // PANEL_DRAW_H
