/* ============================================================================
   MenuUI.h — ZOTH OS v2.5 On-Device 320x240 Phosphor Menu System
   Navigated with 2 physical shield buttons (UP=GPIO20, DOWN=GPIO19) OR over
   USB-Serial remote commands from the Web Deck (:8000).

   DEPENDENCY-FREE over PanelDraw.h's surface primitives so host preview tools
   and the ESP32-S3 ST7789 sprite produce pixel-identical frames.
   ========================================================================== */
#ifndef MENU_UI_H
#define MENU_UI_H

#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "PanelDraw.h"

namespace menuui {

enum Page : uint8_t {
  PG_MAIN        = 0,
  PG_MODES       = 1,
  PG_HISTORY     = 2,
  PG_HIST_DETAIL = 3,
  PG_WARDRIVE    = 4,
  PG_RF_DETAIL   = 5,
  PG_WIFI        = 6,
  PG_SETTINGS    = 7,
  PG_SYSTEM      = 8,
};

static const int MAX_ROWS     = 48;
static const int VISIBLE_ROWS = 9;
static const int ROW_H        = 20;
static const int BODY_Y0      = 21;

struct Row {
  char     label[44];
  char     badge[18];
  uint16_t labelCol;
  uint16_t badgeCol;
  int16_t  tag;        /* action id or backing array index */
};

struct DetailView {
  char     heading[46];
  char     meta[56];
  char     body[360];
  char     actionHint[48];
  int      rssi;       /* optional signal bar (-100..-30, 0 = none) */
  uint16_t accentCol;
};

struct ViewModel {
  char       title[40];
  char       rightHdr[16];
  char       footerLine1[54];
  char       footerLine2[54];
  char       toast[48];
  uint16_t   accentCol;
  bool       isDetail;
  Row        rows[MAX_ROWS];
  int        rowCount;
  int        cursor;
  int        scroll;
  DetailView detail;
};

static const uint16_t BG_ROOT  = panel::rgb565(  5,   7,  11);
static const uint16_t BG_HDR   = panel::rgb565( 14,  18,  28);
static const uint16_t BG_SEL   = panel::rgb565( 24,  34,  52);
static const uint16_t BG_CARD  = panel::rgb565( 11,  15,  24);
static const uint16_t BG_TOAST = panel::rgb565( 20,  38,  52);
static const uint16_t C_GOLD   = panel::rgb565(224, 188,  74);
static const uint16_t C_RULE   = panel::rgb565( 40,  48,  66);

static inline void clampScroll(int& cursor, int& scroll, int count) {
  if (count <= 0) { cursor = 0; scroll = 0; return; }
  if (cursor < 0) cursor = count - 1;
  if (cursor >= count) cursor = 0;
  if (cursor < scroll) scroll = cursor;
  if (cursor >= scroll + VISIBLE_ROWS) scroll = cursor - VISIBLE_ROWS + 1;
  if (scroll < 0) scroll = 0;
  int maxScroll = count - VISIBLE_ROWS;
  if (maxScroll < 0) maxScroll = 0;
  if (scroll > maxScroll) scroll = maxScroll;
}

template <class S>
static void drawWrappedText(S& s, int x, int y, int maxW, int maxLines,
                            const char* text, uint16_t col) {
  if (!text || !text[0]) return;
  int maxChars = maxW / panel::FONT_ADV;
  if (maxChars < 8) maxChars = 8;
  const char* p = text;
  int lineIdx = 0;
  char lineBuf[64];

  while (*p && lineIdx < maxLines) {
    while (*p == ' ') p++;
    if (!*p) break;
    int rem = (int)strlen(p);
    int take = rem;
    if (take > maxChars) {
      int cut = -1;
      for (int i = maxChars; i > 0; i--) {
        if (p[i] == ' ' || p[i] == '\n') { cut = i; break; }
      }
      take = (cut > 0) ? cut : maxChars;
    }
    /* Respect explicit newlines */
    for (int i = 0; i < take; i++) {
      if (p[i] == '\n') { take = i; break; }
    }
    int n = take < (int)sizeof(lineBuf) - 1 ? take : (int)sizeof(lineBuf) - 1;
    memcpy(lineBuf, p, (size_t)n);
    lineBuf[n] = '\0';
    panel::textAt(s, x, y + lineIdx * 11, lineBuf, col, 1);
    p += take;
    if (*p == '\n' || *p == ' ') p++;
    lineIdx++;
  }
}

template <class S>
static void draw(S& s, const ViewModel& vm) {
  const uint16_t acc = vm.accentCol ? vm.accentCol : C_GOLD;
  s.fillScreen(BG_ROOT);

  /* ---- Header bar (y = 0..17) ------------------------------------------ */
  s.fillRect(0, 0, 320, 17, BG_HDR);
  s.fillRect(0, 17, 320, 1, acc);
  int rightEdge = 314;
  if (vm.rightHdr[0]) {
    int rw = panel::textW(vm.rightHdr, 1);
    panel::textAt(s, 314 - rw, 5, vm.rightHdr, panel::C_MID, 1);
    rightEdge = 314 - rw - 8;
  }
  panel::textAtClip(s, 6, 5, rightEdge, vm.title, acc, 1);

  /* ---- Body (y = 19..213) ---------------------------------------------- */
  if (vm.isDetail) {
    s.fillRect(6, 22, 308, 174, BG_CARD);
    s.drawRect(6, 22, 308, 174, C_RULE);
    s.fillRect(6, 22, 3, 174, acc);

    panel::textAtClip(s, 14, 27, 308, vm.detail.heading, panel::C_WHITE, 1);
    if (vm.detail.meta[0]) {
      panel::textAtClip(s, 14, 38, 308, vm.detail.meta, acc, 1);
    }
    s.fillRect(12, 48, 296, 1, C_RULE);

    int bodyY = 53;
    if (vm.detail.rssi < 0) {
      /* Draw crisp 20-segment RSSI strength meter */
      int pct = (vm.detail.rssi + 100) * 100 / 60;
      if (pct < 0) pct = 0; if (pct > 100) pct = 100;
      int lit = (pct * 24 + 50) / 100;
      panel::textAt(s, 14, bodyY, "SIGNAL:", panel::C_MID, 1);
      for (int i = 0; i < 24; i++) {
        uint16_t sc = panel::C_DIM;
        if (i < lit) sc = (i > 16) ? panel::C_GREEN : (i > 8 ? C_GOLD : panel::C_ORANGE);
        s.fillRect(60 + i * 7, bodyY, 5, 7, sc);
      }
      char rbuf[16];
      snprintf(rbuf, sizeof(rbuf), "%dDB", vm.detail.rssi);
      panel::textAtR(s, 306, bodyY, rbuf, panel::C_LIGHT, 1);
      bodyY += 13;
    }

    drawWrappedText(s, 14, bodyY, 294, (176 - bodyY) / 11, vm.detail.body, panel::C_LIGHT);

    if (vm.detail.actionHint[0]) {
      s.fillRect(10, 180, 300, 13, BG_SEL);
      panel::textAtClip(s, 15, 183, 306, vm.detail.actionHint, panel::C_CYAN, 1);
    }
  } else {
    /* Scrollable list (up to 9 rows visible) */
    int vis = vm.rowCount < VISIBLE_ROWS ? vm.rowCount : VISIBLE_ROWS;
    int listRight = (vm.rowCount > VISIBLE_ROWS) ? 309 : 315;
    for (int i = 0; i < vis; i++) {
      int idx = vm.scroll + i;
      if (idx >= vm.rowCount) break;
      const Row& row = vm.rows[idx];
      int y0 = BODY_Y0 + i * ROW_H;
      bool sel = (idx == vm.cursor);

      if (sel) {
        s.fillRect(4, y0, listRight - 4, ROW_H - 2, BG_SEL);
        s.fillRect(4, y0, 3, ROW_H - 2, acc);
      } else {
        s.fillRect(6, y0 + ROW_H - 2, listRight - 10, 1, panel::rgb565(16, 20, 30));
      }

      int badgeLeft = listRight - 4;
      if (row.badge[0]) {
        int bw = panel::textW(row.badge, 1);
        badgeLeft = listRight - 4 - bw;
        uint16_t bcol = row.badgeCol ? row.badgeCol : panel::C_MID;
        panel::textAt(s, badgeLeft, y0 + 6, row.badge, bcol, 1);
        badgeLeft -= 6;
      }

      if (sel) {
        panel::textAt(s, 10, y0 + 6, ">", acc, 1);
      }
      uint16_t lcol = sel ? panel::C_WHITE : (row.labelCol ? row.labelCol : panel::C_LIGHT);
      panel::textAtClip(s, 19, y0 + 6, badgeLeft, row.label, lcol, 1);
    }

    /* Right scrollbar when list exceeds 9 rows */
    if (vm.rowCount > VISIBLE_ROWS) {
      int trackY = BODY_Y0;
      int trackH = VISIBLE_ROWS * ROW_H - 2;
      s.fillRect(313, trackY, 3, trackH, panel::rgb565(22, 28, 42));
      int thumbH = (trackH * VISIBLE_ROWS) / vm.rowCount;
      if (thumbH < 12) thumbH = 12;
      int maxS = vm.rowCount - VISIBLE_ROWS;
      int thumbY = trackY + ((trackH - thumbH) * vm.scroll) / (maxS > 0 ? maxS : 1);
      s.fillRect(313, thumbY, 3, thumbH, acc);
    }
  }

  /* ---- Transient Toast Bar (y = 200..214) ------------------------------ */
  if (vm.toast[0]) {
    s.fillRect(4, 200, 312, 14, BG_TOAST);
    s.drawRect(4, 200, 312, 14, panel::C_CYAN);
    panel::textAtClip(s, 10, 204, 310, vm.toast, panel::C_WHITE, 1);
  }

  /* ---- Footer Controls Bar (y = 215..239) ------------------------------ */
  s.fillRect(0, 215, 320, 1, C_RULE);
  s.fillRect(0, 216, 320, 24, BG_HDR);
  panel::textAtClip(s, 5, 219, 315,
                    vm.footerLine1[0] ? vm.footerLine1 : "UP/DN:MOVE  HOLD UP:OPEN  HOLD DN:BACK",
                    panel::C_CYAN, 1);
  if (vm.footerLine2[0]) {
    panel::textAtClip(s, 5, 229, 315, vm.footerLine2, panel::C_MID, 1);
  }
}

}  // namespace menuui
#endif  // MENU_UI_H
