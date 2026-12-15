/* ============================================================================
   PanelGFX.h — LovyanGFX panel + procedural glyph renderer.
   The "magick" glyphs are drawn procedurally (braille dots decoded from the
   codepoint, box-shade blocks as ordered-dither fills, newsprint as circles),
   so the device needs no CJK/box-drawing font and stays byte-consistent with
   the raster contract in LatticeCore.h.
   ========================================================================== */
#ifndef PANEL_GFX_H
#define PANEL_GFX_H

#include <LovyanGFX.hpp>
#include "bot_config.h"
#include "LatticeCore.h"

class LGFX_Bot : public lgfx::LGFX_Device {
  lgfx::Panel_ST7789   _panel;
  lgfx::Bus_SPI        _bus;
public:
  LGFX_Bot() {
    { auto c = _bus.config();
      c.spi_host    = SPI2_HOST;
      c.spi_mode    = 0;
      c.freq_write  = DISP_FREQ_WRITE;
      c.freq_read   = 16000000;
      c.pin_sclk    = DISP_PIN_SCLK;
      c.pin_mosi    = DISP_PIN_MOSI;
      c.pin_miso    = -1;
      c.pin_dc      = DISP_PIN_DC;
      _bus.config(c);
      _panel.setBus(&_bus);
    }
    { auto c = _panel.config();
      c.pin_cs   = DISP_PIN_CS;
      c.pin_rst  = DISP_PIN_RST;
      c.pin_busy = -1;
      c.panel_width  = DISP_WIDTH;
      c.panel_height = DISP_HEIGHT;
      c.offset_x = 0; c.offset_y = 0; c.offset_rotation = 0;
      c.invert   = DISP_INVERT;
      c.rgb_order = false;
      c.dlen_16bit = false;
      c.bus_shared = false;
      _panel.config(c);
    }
    setPanel(&_panel);
  }
};

/* ------------------------------------------------------------------ renderer */
class GlyphPainter {
public:
  GlyphPainter(LGFX_Sprite* s) : spr(s) {}

  /* Draw one cell.  x0,y0 is the cell's top-left in sprite pixels. */
  void drawCell(const lattice::Cell& cell, int x0, int y0, int cw, int ch,
                uint16_t fg, uint16_t bg) {
    switch (cell.kind) {
      case lattice::G_SPACE: break;
      case lattice::G_BRAILLE: drawBraille(cell.cp, x0, y0, cw, ch, fg); break;
      case lattice::G_BLOCK:   drawBlock(cell.cp, x0, y0, cw, ch, fg);   break;
      case lattice::G_LOWER:   drawLower(cell.cp, x0, y0, cw, ch, fg);   break;
      case lattice::G_DOT:     drawDot(cell.cp, x0, y0, cw, ch, fg);     break;
      case lattice::G_KANA:    drawKana(cell.rampIdx, x0, y0, cw, ch, fg); break;
      case lattice::G_TEXT:
      default:                 drawText((char)cell.cp, x0, y0, cw, ch, fg); break;
    }
  }

private:
  LGFX_Sprite* spr;

  /* 2x4 braille lattice, dot bits per Unicode: bit0..5 = dots 1..6,
     bit6 = dot7, bit7 = dot8. */
  void drawBraille(uint16_t cp, int x0, int y0, int cw, int ch, uint16_t fg) {
    uint8_t bits = (uint8_t)(cp - 0x2800);
    int dx = cw / 2, dy = ch / 4;
    int r  = (dx < dy ? dx : dy) / 2 - 1;
    if (r < 1) r = 1;
    for (int d = 0; d < 8; d++) {
      if (!(bits & (1 << d))) continue;
      int col, row;
      switch (d) { case 0: col=0; row=0; break; case 1: col=0; row=1; break;
                   case 2: col=0; row=2; break; case 3: col=1; row=0; break;
                   case 4: col=1; row=1; break; case 5: col=1; row=2; break;
                   case 6: col=0; row=3; break; default: col=1; row=3; break; }
      int cx = x0 + col * dx + dx / 2;
      int cy = y0 + row * dy + dy / 2;
      spr->fillCircle(cx, cy, r, fg);
    }
  }

  /* Box shades as ordered-dither fills so ░▒▓ read correctly at any cell size. */
  void drawBlock(uint16_t cp, int x0, int y0, int cw, int ch, uint16_t fg) {
    int cov = 16;                       // 16/16 = full block
    if (cp == 0x2591) cov = 4;          // ░ 25%
    else if (cp == 0x2592) cov = 8;     // ▒ 50%
    else if (cp == 0x2593) cov = 12;    // ▓ 75%
    for (int y = 0; y < ch; y++) {
      for (int x = 0; x < cw; x++) {
        if (lattice::BAYER_4X4[y & 3][x & 3] < cov) spr->drawPixel(x0 + x, y0 + y, fg);
      }
    }
  }

  /* U+2582..U+2588 lower eighths. */
  void drawLower(uint16_t cp, int x0, int y0, int cw, int ch, uint16_t fg) {
    int eighths = (int)(cp - 0x2582) + 2;      // U+2582 = 2/8
    if (eighths > 8) eighths = 8;
    int hgt = (ch * eighths + 4) / 8;
    spr->fillRect(x0, y0 + ch - hgt, cw, hgt, fg);
  }

  /* Newsprint bullets / middle dot: radius by codepoint. */
  void drawDot(uint16_t cp, int x0, int y0, int cw, int ch, uint16_t fg) {
    int m = (cw < ch ? cw : ch);
    int r;
    switch (cp) {
      case 0x00B7: r = m / 8;  break;   // ·
      case 0x2022: r = m / 4;  break;   // •
      case 0x25CF: r = m / 3;  break;   // ●
      case 0x2B24: r = m / 2 - 1; break; // ⬤
      default:     r = m / 5;  break;
    }
    if (r < 1) r = 1;
    spr->fillCircle(x0 + cw / 2, y0 + ch / 2, r, fg);
  }

  /* Halfwidth katakana approximation: a vertical spine plus 1-3 cross strokes,
     density rising with ramp index (no CJK font on the panel). */
  void drawKana(uint8_t rampIdx, int x0, int y0, int cw, int ch, uint16_t fg) {
    int t = (cw / 6 < 1) ? 1 : cw / 6;
    int cx = x0 + cw / 3;
    spr->fillRect(cx, y0 + 1, t, ch - 2, fg);
    int bars = 1 + (rampIdx % 3);
    for (int i = 0; i < bars; i++) {
      int by = y0 + (ch * (i + 1)) / (bars + 1);
      spr->fillRect(cx, by, cw / 2, t, fg);
    }
  }

  /* ASCII-range characters via the panel's built-in font. */
  void drawText(char c, int x0, int y0, int cw, int ch, uint16_t fg) {
    if (!c || c == ' ') return;
    spr->setTextColor(fg);
    int sx = 1, sy = 1;
    if (cw >= 12 && ch >= 16) { sx = 2; sy = 2; }
    spr->setTextSize(sx, sy);
    spr->setCursor(x0, y0 + (ch - 8 * sy) / 2);
    spr->write(c);
  }
};

#endif // PANEL_GFX_H
