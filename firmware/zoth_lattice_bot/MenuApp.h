/* ============================================================================
   MenuApp.h — ZOTH OS v2.5 On-Device Menu Controller & PSRAM History Buffer
   Screens:
     1. Modes & Personas   (5 AI personas, Voice Trigger mode, test greeting)
     2. Convo History      (16-turn PSRAM log + full reader + Replay Aloud)
     3. Wardriving & RF    (Live Wi-Fi/BLE passive scans + AP/BLE detail card)
     4. Wi-Fi Connections  (Live nearby scan + 4 NVS profiles + Web Deck handoff)
     5. Settings           (Vol, VAD, Thresh, Mic Gain, Field/Ramp/Tube/Sobel/Mute/Diag)
     6. Timers & System    (+1m/+5m/+15m timers + live ESP32 & Host telemetry)
   ========================================================================== */
#ifndef MENU_APP_H
#define MENU_APP_H

#include <Arduino.h>
#include "MenuUI.h"
#include "SurveyScan.h"

namespace menuapp {

static const int HIST_MAX = 16;

struct HistItem {
  bool isUser;
  char text[220];
};

static HistItem*        s_hist       = nullptr;
static int              s_histCount  = 0;
static bool             s_open       = false;
static menuui::Page     s_page       = menuui::PG_MAIN;
static int              s_cursor     = 0;
static int              s_scroll     = 0;
static int              s_detailIdx  = 0;
static char             s_toast[48]  = "";
static uint32_t         s_toastUntil = 0;

static char             s_personaId[16]  = "zoth";
static char             s_voiceMode[12]  = "open";
static char             s_hostStats[96]  = "HOST STATS PENDING";
static menuui::ViewModel s_vm;

static const char* PERSONA_IDS[5]    = {"zoth", "architect", "concierge", "coach", "brief"};
static const char* PERSONA_LABELS[5] = {"ZOTH CORE", "CODE ARCHITECT", "GHOSTBOX CONCIERGE", "FOCUS COACH", "TACTICAL BRIEF"};
static const char* PERSONA_TUBES[5]  = {"gold", "cyan", "emerald", "amber", "neon"};
static const uint8_t VAD_PRESETS[5]  = {8, 11, 15, 20, 28};
static const uint8_t MIC_PRESETS[5]  = {128, 165, 200, 228, 255};
static const char*   MIC_LABELS[5]   = {"18DB", "24DB", "30DB", "34.5DB", "37.5DB"};

static const char* pageName(menuui::Page p) {
  switch (p) {
    case menuui::PG_MODES:       return "modes";
    case menuui::PG_HISTORY:     return "history";
    case menuui::PG_HIST_DETAIL: return "hist_detail";
    case menuui::PG_WARDRIVE:    return "wardrive";
    case menuui::PG_RF_DETAIL:   return "rf_detail";
    case menuui::PG_WIFI:        return "wifi";
    case menuui::PG_SETTINGS:    return "settings";
    case menuui::PG_SYSTEM:      return "system";
    default:                     return "main";
  }
}

static void init() {
  if (!s_hist) {
    s_hist = (HistItem*)ps_malloc(HIST_MAX * sizeof(HistItem));
    if (!s_hist) s_hist = (HistItem*)malloc(HIST_MAX * sizeof(HistItem));
    s_histCount = 0;
  }
}

static bool isOpen() { return s_open; }
static menuui::Page currentPage() { return s_page; }
static int historyCount() { return s_histCount; }
static const char* personaIdStr() { return s_personaId; }
static const char* voiceModeStr() { return s_voiceMode; }
static const char* hostStatsStr() { return s_hostStats; }

static void setPersonaId(const String& pid) {
  String low = pid; low.toLowerCase();
  low.toCharArray(s_personaId, sizeof(s_personaId));
}
static void setVoiceMode(const String& vm) {
  String low = vm; low.toLowerCase();
  low.toCharArray(s_voiceMode, sizeof(s_voiceMode));
}
static void setHostStats(const String& st) {
  st.toCharArray(s_hostStats, sizeof(s_hostStats));
}

static void toast(const char* msg, uint32_t ms = 2400) {
  strncpy(s_toast, msg ? msg : "", sizeof(s_toast) - 1);
  s_toast[sizeof(s_toast) - 1] = '\0';
  s_toastUntil = millis() + ms;
  g_bot.forceRedraw = true;
}

static void pushHistory(bool isUser, const String& text) {
  if (!s_hist || !text.length()) return;
  String clean = text;
  clean.trim();
  if (!clean.length()) return;
  /* Skip status placeholders */
  if (clean == "TRANSCRIBING..." || clean == "STOPPED" || clean == "BARGE-IN: LISTENING") return;
  if (s_histCount > 0) {
    const HistItem& last = s_hist[s_histCount - 1];
    if (last.isUser == isUser && clean.equals(last.text)) return;
  }
  if (s_histCount >= HIST_MAX) {
    memmove(&s_hist[0], &s_hist[1], (HIST_MAX - 1) * sizeof(HistItem));
    s_histCount = HIST_MAX - 1;
  }
  s_hist[s_histCount].isUser = isUser;
  clean.toCharArray(s_hist[s_histCount].text, sizeof(s_hist[s_histCount].text));
  s_histCount++;
  if (s_open && s_page == menuui::PG_HISTORY) g_bot.forceRedraw = true;
}

static void clearHistory() {
  s_histCount = 0;
  if (s_open && (s_page == menuui::PG_HISTORY || s_page == menuui::PG_HIST_DETAIL)) {
    s_page = menuui::PG_HISTORY;
    s_cursor = 0; s_scroll = 0;
    g_bot.forceRedraw = true;
  }
}

static void emitMenuState() {
  Serial.printf("{\"type\":\"menu_state\",\"open\":%s,\"page\":\"%s\",\"cursor\":%d,\"hist\":%d,\"rf\":%d}\n",
                s_open ? "true" : "false", pageName(s_page), s_cursor, s_histCount, survey::cacheCount);
}

static void addRow(const char* label, const char* badge, uint16_t bcol, int16_t tag,
                   uint16_t lcol = panel::C_LIGHT) {
  if (s_vm.rowCount >= menuui::MAX_ROWS) return;
  menuui::Row& r = s_vm.rows[s_vm.rowCount++];
  strncpy(r.label, label ? label : "", sizeof(r.label) - 1);
  r.label[sizeof(r.label) - 1] = '\0';
  strncpy(r.badge, badge ? badge : "", sizeof(r.badge) - 1);
  r.badge[sizeof(r.badge) - 1] = '\0';
  r.labelCol = lcol;
  r.badgeCol = bcol;
  r.tag      = tag;
}

static int activeTimerRemSec() {
  if (!g_timerActive) return 0;
  int32_t rem = (int32_t)(g_timerEndMs - millis());
  if (rem <= 0) { g_timerActive = false; return 0; }
  return (rem + 999) / 1000;
}

static void buildView() {
  memset(&s_vm, 0, sizeof(s_vm));
  const lattice::Palette& tube = lattice::TUBES[g_bot.tubeIdx];
  int tr = tube.r, tg = tube.g, tb = tube.b;
  if (tr + tg + tb < 240) { tr += 60; tg += 60; tb += 60; }
  if (tr > 255) tr = 255; if (tg > 255) tg = 255; if (tb > 255) tb = 255;
  s_vm.accentCol = panel::rgb565(tr, tg, tb);

  if (s_toast[0] && (int32_t)(millis() - s_toastUntil) < 0) {
    strncpy(s_vm.toast, s_toast, sizeof(s_vm.toast) - 1);
  } else {
    s_toast[0] = '\0';
  }

  /* Compact footer status line */
  int trem = activeTimerRemSec();
  char tStr[14] = "";
  if (trem > 0) snprintf(tStr, sizeof(tStr), " T%02d:%02d", trem / 60, trem % 60);
  else if (g_clockBuf[0]) snprintf(tStr, sizeof(tStr), " %s", g_clockBuf);
  snprintf(s_vm.footerLine2, sizeof(s_vm.footerLine2), "VOL:%u%% VAD:%s WIFI:%s%s",
           (unsigned)g_bot.volume, g_bot.vadAuto ? "ON" : "OFF",
           zlink.online() ? "ON" : "USB", tStr);

  char tmp[48], bdg[20];

  switch (s_page) {
    case menuui::PG_MAIN: {
      snprintf(s_vm.title, sizeof(s_vm.title), "ZOTH OS %s // MENU", BOT_APP_VERSION);
      String pUp = String(s_personaId); pUp.toUpperCase();
      addRow("1. MODES & PERSONAS", pUp.c_str(), panel::C_CYAN, 1);
      snprintf(bdg, sizeof(bdg), "%d TURNS", s_histCount);
      addRow("2. CONVO HISTORY", bdg, menuui::C_GOLD, 2);
      snprintf(bdg, sizeof(bdg), "%dW %dB", survey::wifiCount, survey::bleCount);
      addRow("3. WARDRIVING & RF", bdg, survey::cacheCount ? panel::C_GREEN : panel::C_MID, 3);
      addRow("4. WIFI CONNECTIONS", zlink.online() ? "ONLINE" : "USB",
             zlink.online() ? panel::C_GREEN : panel::C_DIM, 4);
      snprintf(bdg, sizeof(bdg), "VOL %u%%", (unsigned)g_bot.volume);
      addRow("5. SETTINGS", bdg, panel::C_LIGHT, 5);
      if (trem > 0) snprintf(bdg, sizeof(bdg), "T%02d:%02d", trem / 60, trem % 60);
      else          snprintf(bdg, sizeof(bdg), "%.0f FPS", g_fps);
      addRow("6. TIMERS & SYSTEM", bdg, trem > 0 ? panel::C_ORANGE : panel::C_MID, 6);
      addRow("< EXIT TO LIVE LATTICE", "LIVE", panel::C_GREEN, 99, panel::C_GREEN);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:OPEN  HOLD DN:EXIT");
      break;
    }

    case menuui::PG_MODES: {
      snprintf(s_vm.title, sizeof(s_vm.title), "MODES & PERSONAS");
      for (int i = 0; i < 5; i++) {
        bool act = (strcmp(s_personaId, PERSONA_IDS[i]) == 0);
        addRow(PERSONA_LABELS[i], act ? "ACTIVE" : PERSONA_TUBES[i],
               act ? panel::C_GREEN : panel::C_DIM, i);
      }
      String vmUp = String(s_voiceMode); vmUp.toUpperCase();
      addRow("VOICE TRIGGER MODE", vmUp.c_str(), panel::C_CYAN, 10);
      addRow("SPEAK TEST GREETING", "TTS", menuui::C_GOLD, 11);
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:SET   HOLD DN:BACK");
      break;
    }

    case menuui::PG_HISTORY: {
      snprintf(s_vm.title, sizeof(s_vm.title), "CONVO HISTORY (%d)", s_histCount);
      if (s_histCount == 0) {
        addRow("(NO CONVERSATIONS YET)", "EMPTY", panel::C_DIM, -1, panel::C_MID);
      } else {
        for (int i = s_histCount - 1; i >= 0; i--) {
          const HistItem& h = s_hist[i];
          snprintf(tmp, sizeof(tmp), "%s %s", h.isUser ? "U:" : "Z:", h.text);
          addRow(tmp, h.isUser ? "YOU" : "ZOTH",
                 h.isUser ? panel::C_CYAN : menuui::C_GOLD, i,
                 h.isUser ? panel::C_LIGHT : panel::C_WHITE);
        }
        addRow("CLEAR ALL HISTORY", "WIPE", panel::C_RED, 98, panel::C_RED);
      }
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:READ  HOLD DN:BACK");
      break;
    }

    case menuui::PG_HIST_DETAIL: {
      s_vm.isDetail = true;
      snprintf(s_vm.title, sizeof(s_vm.title), "CONVO TURN #%d", s_detailIdx + 1);
      if (s_detailIdx >= 0 && s_detailIdx < s_histCount) {
        const HistItem& h = s_hist[s_detailIdx];
        snprintf(s_vm.detail.heading, sizeof(s_vm.detail.heading), "%s SAID:", h.isUser ? "YOU" : "ZOTH");
        snprintf(s_vm.detail.meta, sizeof(s_vm.detail.meta), "TURN %d OF %d", s_detailIdx + 1, s_histCount);
        strncpy(s_vm.detail.body, h.text, sizeof(s_vm.detail.body) - 1);
        snprintf(s_vm.detail.actionHint, sizeof(s_vm.detail.actionHint), "HOLD UP: REPLAY ALOUD  |  UP/DN: PREV/NEXT");
      }
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:TURN  HOLD UP:SPEAK HOLD DN:BACK");
      break;
    }

    case menuui::PG_WARDRIVE: {
      snprintf(s_vm.title, sizeof(s_vm.title), "WARDRIVING (%dW %dB)", survey::wifiCount, survey::bleCount);
      addRow("> SCAN WIFI (PASSIVE)", "RUN", panel::C_CYAN, 100, panel::C_CYAN);
      addRow("> SCAN BLE (PASSIVE)", "RUN", panel::C_CYAN, 101, panel::C_CYAN);
      addRow("> SCAN WIFI + BLE", "BOTH", menuui::C_GOLD, 102, menuui::C_GOLD);
      if (survey::cacheCount > 0) {
        addRow("> CLEAR RF CACHE", "WIPE", panel::C_ORANGE, 103, panel::C_ORANGE);
      }
      for (int i = 0; i < survey::cacheCount && s_vm.rowCount < menuui::MAX_ROWS - 1; i++) {
        const survey::Sighting& s = survey::cache[i];
        const char* nm = s.name[0] ? s.name : (s.hidden ? "<HIDDEN>" : s.mac);
        snprintf(tmp, sizeof(tmp), "%c %s", s.isWifi ? 'W' : 'B', nm);
        if (s.isWifi) {
          snprintf(bdg, sizeof(bdg), "%d %s", (int)s.rssi,
                   strcmp(s.enc, "open") == 0 ? "OPEN" :
                   strcmp(s.enc, "wep") == 0 ? "WEP" :
                   strcmp(s.enc, "wpa3") == 0 ? "WPA3" : "WPA2");
        } else {
          snprintf(bdg, sizeof(bdg), "%d BLE", (int)s.rssi);
        }
        uint16_t bcol = !s.isWifi ? panel::C_CYAN
                      : (strcmp(s.enc, "open") == 0 ? panel::C_RED
                         : (strcmp(s.enc, "wep") == 0 || strcmp(s.enc, "wpa") == 0 ? panel::C_ORANGE : panel::C_GREEN));
        addRow(tmp, bdg, bcol, i);
      }
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:SCAN/INFO  HOLD DN:BACK");
      break;
    }

    case menuui::PG_RF_DETAIL: {
      s_vm.isDetail = true;
      snprintf(s_vm.title, sizeof(s_vm.title), "RF EMITTER DETAIL");
      if (s_detailIdx >= 0 && s_detailIdx < survey::cacheCount) {
        const survey::Sighting& s = survey::cache[s_detailIdx];
        snprintf(s_vm.detail.heading, sizeof(s_vm.detail.heading), "%s: %s",
                 s.isWifi ? "WIFI AP" : "BLE DEV",
                 s.name[0] ? s.name : (s.hidden ? "<HIDDEN SSID>" : "<UNNAMED>"));
        snprintf(s_vm.detail.meta, sizeof(s_vm.detail.meta), "MAC: %s", s.mac);
        s_vm.detail.rssi = s.rssi;
        if (s.isWifi) {
          snprintf(s_vm.detail.body, sizeof(s_vm.detail.body),
                   "CHANNEL: %d (2.4GHZ)\nSECURITY: %s\nHIDDEN: %s\nSOURCE: ESP32-S3 PASSIVE SCAN",
                   (int)s.channel, s.enc, s.hidden ? "YES" : "NO");
          snprintf(s_vm.detail.actionHint, sizeof(s_vm.detail.actionHint),
                   "HOLD UP: CONNECT THIS WIFI");
        } else {
          snprintf(s_vm.detail.body, sizeof(s_vm.detail.body),
                   "TYPE: BLUETOOTH LOW ENERGY\nRSSI: %d DBM\nSOURCE: ESP32-S3 PASSIVE BLE SCAN",
                   (int)s.rssi);
          snprintf(s_vm.detail.actionHint, sizeof(s_vm.detail.actionHint),
                   "UP/DN: NEXT DEVICE  |  HOLD DN: BACK");
        }
      }
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:ITEM  HOLD UP:ACT   HOLD DN:BACK");
      break;
    }

    case menuui::PG_WIFI: {
      snprintf(s_vm.title, sizeof(s_vm.title), "WIFI CONNECTIONS");
      if (zlink.online()) {
        snprintf(tmp, sizeof(tmp), "CONNECTED: %s", zlink.wifiSsid().c_str());
        snprintf(bdg, sizeof(bdg), "%dDB", zlink.wifiRssi());
        addRow(tmp, bdg, panel::C_GREEN, -1, panel::C_GREEN);
        snprintf(tmp, sizeof(tmp), "IP: %s", zlink.ip().c_str());
        addRow(tmp, "HTTP:80", panel::C_CYAN, -1, panel::C_LIGHT);
      } else {
        addRow("STATUS: USB-ONLY MODE", "OFFLINE", panel::C_DIM, -1, panel::C_MID);
      }
      addRow("> SCAN NEARBY WIFI", "SCAN", panel::C_CYAN, 200, panel::C_CYAN);
      if (zlink.wifiSsid().length()) {
        snprintf(tmp, sizeof(tmp), "> RECONNECT: %s", zlink.wifiSsid().c_str());
        addRow(tmp, "SAVED", menuui::C_GOLD, 201, menuui::C_GOLD);
      }
      addRow("> DISCONNECT / USB ONLY", "CLEAR", panel::C_ORANGE, 202, panel::C_ORANGE);

      /* Saved NVS profiles (up to 4) */
      int pcnt = zlink.savedProfileCount();
      for (int i = 0; i < pcnt; i++) {
        String pssid = zlink.savedProfileSsid(i);
        snprintf(tmp, sizeof(tmp), "PROFILE: %s", pssid.c_str());
        addRow(tmp, "1-TAP", panel::C_GREEN, 210 + i);
      }

      /* Scanned Wi-Fi APs from survey::cache */
      for (int i = 0; i < survey::cacheCount && s_vm.rowCount < menuui::MAX_ROWS - 1; i++) {
        const survey::Sighting& s = survey::cache[i];
        if (!s.isWifi || !s.name[0]) continue;
        String dummyPass;
        bool saved = zlink.hasSavedPasswordFor(String(s.name), dummyPass);
        bool isOpen = (strcmp(s.enc, "open") == 0);
        snprintf(bdg, sizeof(bdg), "%d %s", (int)s.rssi, saved ? "KEY" : (isOpen ? "OPEN" : "LOCK"));
        addRow(s.name, bdg, saved ? panel::C_GREEN : (isOpen ? panel::C_CYAN : panel::C_ORANGE), 300 + i);
      }
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:CONN  HOLD DN:BACK");
      break;
    }

    case menuui::PG_SETTINGS: {
      snprintf(s_vm.title, sizeof(s_vm.title), "SETTINGS (NVS SAVED)");
      addRow("HUD DISPLAY MODE", panel::hudNameFor(g_bot.hudMode), menuui::C_GOLD, 12);
      snprintf(bdg, sizeof(bdg), "%u%%", (unsigned)g_bot.brightness);
      addRow("TFT BRIGHTNESS", bdg, panel::C_CYAN, 14);
      snprintf(bdg, sizeof(bdg), "%u%%", (unsigned)g_bot.volume);
      addRow("SPEAKER VOLUME", bdg, menuui::C_GOLD, 1);
      addRow("HANDS-FREE VAD", g_bot.vadAuto ? "ON" : "OFF", g_bot.vadAuto ? panel::C_GREEN : panel::C_DIM, 2);
      snprintf(bdg, sizeof(bdg), "0.%03u", (unsigned)g_bot.vadSens);
      addRow("VAD THRESHOLD", bdg, panel::C_CYAN, 3);
      int mgIdx = 3;
      uint8_t curMg = audio.micGain();
      for (int i = 0; i < 5; i++) { if (curMg <= MIC_PRESETS[i] + 10) { mgIdx = i; break; } }
      addRow("ES7210 MIC GAIN", MIC_LABELS[mgIdx], panel::C_CYAN, 4);
      addRow("VISUAL FIELD", lattice::fields::FIELD_IDS[g_bot.fieldIdx], s_vm.accentCol, 5);
      addRow("GLYPH RAMP", lattice::RAMPS[g_bot.rampIdx].id, panel::C_LIGHT, 6);
      addRow("PHOSPHOR TUBE", lattice::TUBES[g_bot.tubeIdx].id, s_vm.accentCol, 7);
      addRow("SOBEL EDGES", g_bot.sobel ? "ON" : "OFF", g_bot.sobel ? panel::C_GREEN : panel::C_DIM, 8);
      addRow("AUDIO REACTIVE", g_mic.react ? "ON" : "OFF", g_mic.react ? panel::C_GREEN : panel::C_DIM, 9);
      addRow("MUTE SPEAKER", audio.muted() ? "MUTED" : "LIVE", audio.muted() ? panel::C_RED : panel::C_GREEN, 10);
      addRow("STEALTH SCREEN", g_stealthMode ? "DARK" : "LIVE", g_stealthMode ? panel::C_RED : panel::C_GREEN, 13);
      addRow("RUN AUDIO DIAG", "TEST", panel::C_CYAN, 11);
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:STEP  HOLD DN:BACK");
      break;
    }

    case menuui::PG_SYSTEM: {
      snprintf(s_vm.title, sizeof(s_vm.title), "TIMERS & SYSTEM");
      addRow("> START +1 MIN TIMER", "+60S", panel::C_CYAN, 1, panel::C_CYAN);
      addRow("> START +5 MIN TIMER", "+5M", panel::C_CYAN, 2, panel::C_CYAN);
      addRow("> START +15 MIN FOCUS", "+15M", menuui::C_GOLD, 3, menuui::C_GOLD);
      if (trem > 0) {
        snprintf(bdg, sizeof(bdg), "T%02d:%02d", trem / 60, trem % 60);
        addRow("> CANCEL ACTIVE TIMER", bdg, panel::C_RED, 4, panel::C_RED);
      }
      addRow("> SPEAK SYSTEM STATS", "VOICE", panel::C_GREEN, 5, panel::C_GREEN);
      snprintf(tmp, sizeof(tmp), "HEAP %uK  PSRAM %.1fM",
               (unsigned)(ESP.getFreeHeap() / 1024), (double)ESP.getFreePsram() / 1048576.0);
      addRow(tmp, BOT_APP_VERSION, panel::C_MID, -1, panel::C_MID);
      snprintf(tmp, sizeof(tmp), "CODEC: ES8311 + ES7210@%02X", (unsigned)audio.es7210Addr());
      addRow(tmp, g_audioOk ? "OK" : "ERR", g_audioOk ? panel::C_GREEN : panel::C_RED, -1, panel::C_MID);
      addRow(s_hostStats, "HOST", panel::C_MID, -1, panel::C_LIGHT);
      addRow("< BACK TO MENU", "", panel::C_MID, 99, panel::C_MID);
      snprintf(s_vm.footerLine1, sizeof(s_vm.footerLine1), "UP/DN:MOVE  HOLD UP:RUN   HOLD DN:BACK");
      break;
    }
  }

  menuui::clampScroll(s_cursor, s_scroll, s_vm.rowCount);
  s_vm.cursor = s_cursor;
  s_vm.scroll = s_scroll;
  if (!s_vm.isDetail && s_vm.rowCount > 0) {
    snprintf(s_vm.rightHdr, sizeof(s_vm.rightHdr), "%d/%d", s_cursor + 1, s_vm.rowCount);
  }
}

static void render() {
  buildView();
  menuui::draw(canvas, s_vm);
  pushCanvasToTft();
}

static void openPage(menuui::Page pg) {
  s_open   = true;
  s_page   = pg;
  s_cursor = 0;
  s_scroll = 0;
  g_bot.forceRedraw = true;
  emitMenuState();
}

static void close() {
  s_open = false;
  s_page = menuui::PG_MAIN;
  g_bot.forceRedraw = true;
  emitMenuState();
}

static void navMove(int delta) {
  if (!s_open) return;
  if (s_page == menuui::PG_HIST_DETAIL && s_histCount > 0) {
    s_detailIdx = (s_detailIdx - delta + s_histCount) % s_histCount;
    audio.playSfx("blip");
    g_bot.forceRedraw = true;
    return;
  }
  if (s_page == menuui::PG_RF_DETAIL && survey::cacheCount > 0) {
    s_detailIdx = (s_detailIdx + delta + survey::cacheCount) % survey::cacheCount;
    audio.playSfx("blip");
    g_bot.forceRedraw = true;
    return;
  }
  buildView();
  if (s_vm.rowCount > 0) {
    s_cursor = (s_cursor + delta + s_vm.rowCount) % s_vm.rowCount;
    menuui::clampScroll(s_cursor, s_scroll, s_vm.rowCount);
  }
  audio.playSfx("blip");
  g_bot.forceRedraw = true;
  emitMenuState();
}

static void navBack() {
  if (!s_open) return;
  audio.playSfx("blip");
  if (s_page == menuui::PG_HIST_DETAIL)    { openPage(menuui::PG_HISTORY);  return; }
  if (s_page == menuui::PG_RF_DETAIL)      { openPage(menuui::PG_WARDRIVE); return; }
  if (s_page != menuui::PG_MAIN)           { openPage(menuui::PG_MAIN);     return; }
  close();
}

static void runScanFromMenu(const char* kind) {
  if (survey::csiHoldScan) {
    Serial.println("{\"type\":\"survey\",\"state\":\"blocked\",\"reason\":\"csi\"}");
    toast("TURN CSI OFF TO SCAN", 2200);
    audio.playSfx("error");
    return;
  }
  toast(strcmp(kind, "ble") == 0 ? "SCANNING BLE (6S)..." : "SCANNING WIFI...", 12000);
  render();
  Serial.printf("{\"type\":\"survey\",\"state\":\"busy\",\"kind\":\"%s\"}\n", kind);
  survey::run(String(kind));
  Serial.printf("{\"type\":\"survey\",\"state\":\"done\",\"scanned\":%u,\"stored\":%u}\n",
                (unsigned)survey::scanned, (unsigned)survey::stored);
  char doneMsg[48];
  snprintf(doneMsg, sizeof(doneMsg), "FOUND %d WIFI / %d BLE", survey::wifiCount, survey::bleCount);
  toast(doneMsg, 2600);
  audio.playSfx("done");
  g_bot.forceRedraw = true;
}

static void tryConnectScannedAp(const survey::Sighting& s) {
  if (!s.name[0]) { toast("HIDDEN SSID - USE WEB DECK", 2600); return; }
  String ssid(s.name);
  String savedPass;
  if (strcmp(s.enc, "open") == 0) {
    toast("CONNECTING OPEN WIFI...", 8000);
    render();
    bool ok = zlink.setWifiCredentials(ssid, "");
    toast(ok ? "WIFI CONNECTED!" : "WIFI CONNECT FAILED", 2800);
    audio.playSfx(ok ? "coin" : "error");
    return;
  }
  if (zlink.hasSavedPasswordFor(ssid, savedPass)) {
    toast("CONNECTING SAVED WIFI...", 8000);
    render();
    bool ok = zlink.setWifiCredentials(ssid, savedPass);
    toast(ok ? "WIFI CONNECTED!" : "WIFI CONNECT FAILED", 2800);
    audio.playSfx(ok ? "coin" : "error");
    return;
  }
  /* Secured network with unknown key -> notify host Web Deck to pre-fill SSID! */
  Serial.printf("{\"type\":\"wifi_pick\",\"ssid\":\"%s\",\"enc\":\"%s\"}\n",
                ZothLink::jsonEscape(ssid).c_str(), s.enc);
  toast("ENTER KEY IN WEB DECK :8000", 3500);
  audio.playSfx("chirp");
}

static void navSelect() {
  if (!s_open) return;

  /* Detail screens actions */
  if (s_page == menuui::PG_HIST_DETAIL) {
    if (s_detailIdx >= 0 && s_detailIdx < s_histCount) {
      Serial.printf("{\"type\":\"menu_action\",\"action\":\"replay\",\"text\":\"%s\"}\n",
                    ZothLink::jsonEscape(String(s_hist[s_detailIdx].text)).c_str());
      toast("REPLAYING ON SPEAKER...", 2200);
      audio.playSfx("coin");
    }
    return;
  }
  if (s_page == menuui::PG_RF_DETAIL) {
    if (s_detailIdx >= 0 && s_detailIdx < survey::cacheCount) {
      const survey::Sighting& s = survey::cache[s_detailIdx];
      if (s.isWifi) tryConnectScannedAp(s);
    }
    return;
  }

  buildView();
  if (s_cursor < 0 || s_cursor >= s_vm.rowCount) return;
  int16_t tag = s_vm.rows[s_cursor].tag;
  if (tag < 0) return;

  if (tag == 99) { navBack(); return; }

  switch (s_page) {
    case menuui::PG_MAIN:
      audio.playSfx("coin");
      if      (tag == 1) openPage(menuui::PG_MODES);
      else if (tag == 2) openPage(menuui::PG_HISTORY);
      else if (tag == 3) openPage(menuui::PG_WARDRIVE);
      else if (tag == 4) openPage(menuui::PG_WIFI);
      else if (tag == 5) openPage(menuui::PG_SETTINGS);
      else if (tag == 6) openPage(menuui::PG_SYSTEM);
      break;

    case menuui::PG_MODES:
      if (tag >= 0 && tag < 5) {
        setPersonaId(PERSONA_IDS[tag]);
        for (int i = 0; i < lattice::NTUBES; i++) {
          if (strcmp(lattice::TUBES[i].id, PERSONA_TUBES[tag]) == 0) g_bot.tubeIdx = i;
        }
        Serial.printf("{\"type\":\"menu_action\",\"action\":\"persona\",\"value\":\"%s\"}\n", PERSONA_IDS[tag]);
        audio.playSfx("persona");
        markDirty(); emitFace();
        toast(PERSONA_LABELS[tag], 2000);
      } else if (tag == 10) {
        const char* nxt = (strcmp(s_voiceMode, "open") == 0) ? "wake"
                        : (strcmp(s_voiceMode, "wake") == 0 ? "ptt" : "open");
        setVoiceMode(nxt);
        Serial.printf("{\"type\":\"menu_action\",\"action\":\"voice_mode\",\"value\":\"%s\"}\n", nxt);
        audio.playSfx("coin");
        char m[36]; snprintf(m, sizeof(m), "VOICE MODE: %s", nxt);
        toast(m, 2000);
      } else if (tag == 11) {
        Serial.println("{\"type\":\"menu_action\",\"action\":\"test_speak\"}");
        toast("SPEAKING TEST GREETING...", 2200);
        audio.playSfx("coin");
      }
      break;

    case menuui::PG_HISTORY:
      if (tag == 98) {
        clearHistory();
        Serial.println("{\"type\":\"menu_action\",\"action\":\"clear_history\"}");
        toast("HISTORY CLEARED", 1800);
        audio.playSfx("blip");
      } else if (tag >= 0 && tag < s_histCount) {
        s_detailIdx = tag;
        audio.playSfx("coin");
        openPage(menuui::PG_HIST_DETAIL);
      }
      break;

    case menuui::PG_WARDRIVE:
      if      (tag == 100) runScanFromMenu("wifi");
      else if (tag == 101) runScanFromMenu("ble");
      else if (tag == 102) runScanFromMenu("all");
      else if (tag == 103) {
        survey::clearCache();
        Serial.println("{\"type\":\"menu_action\",\"action\":\"clear_survey\"}");
        toast("RF CACHE CLEARED", 1800);
        audio.playSfx("blip");
      } else if (tag >= 0 && tag < survey::cacheCount) {
        s_detailIdx = tag;
        audio.playSfx("coin");
        openPage(menuui::PG_RF_DETAIL);
      }
      break;

    case menuui::PG_WIFI:
      if (tag == 200) {
        runScanFromMenu("wifi");
      } else if (tag == 201) {
        toast("RECONNECTING SAVED WIFI...", 8000);
        render();
        bool ok = zlink.reconnectSaved();
        toast(ok ? "WIFI CONNECTED!" : "WIFI OFFLINE", 2600);
        audio.playSfx(ok ? "coin" : "error");
      } else if (tag == 202) {
        zlink.clearWifiCredentials();
        toast("WIFI CLEARED (USB MODE)", 2200);
        audio.playSfx("blip");
      } else if (tag >= 210 && tag < 220) {
        toast("CONNECTING PROFILE...", 8000);
        render();
        bool ok = zlink.connectSavedProfile(tag - 210);
        toast(ok ? "WIFI CONNECTED!" : "PROFILE FAILED", 2600);
        audio.playSfx(ok ? "coin" : "error");
      } else if (tag >= 300 && (tag - 300) < survey::cacheCount) {
        tryConnectScannedAp(survey::cache[tag - 300]);
      }
      break;

    case menuui::PG_SETTINGS:
      if (tag == 1) {
        g_bot.volume = (g_bot.volume >= 100) ? 0 : (uint8_t)(((g_bot.volume / 10) + 1) * 10);
        audio.setVolume(g_bot.volume);
        audio.playSfx("blip");
        markDirty(); emitFace();
      } else if (tag == 2) {
        g_bot.vadAuto = !g_bot.vadAuto;
        audio.playSfx(g_bot.vadAuto ? "coin" : "blip");
        markDirty(); emitFace();
      } else if (tag == 3) {
        int nextI = 0;
        for (int i = 0; i < 5; i++) if (g_bot.vadSens < VAD_PRESETS[i]) { nextI = i; break; }
        g_bot.vadSens = VAD_PRESETS[nextI];
        audio.playSfx("blip");
        markDirty(); emitFace();
      } else if (tag == 4) {
        int nextI = 0;
        uint8_t curMg = audio.micGain();
        for (int i = 0; i < 5; i++) if (curMg < MIC_PRESETS[i] - 5) { nextI = i; break; }
        audio.setMicGain(MIC_PRESETS[nextI]);
        g_bot.micGain = MIC_PRESETS[nextI];
        markDirty();
        audio.playSfx("blip");
        toast(MIC_LABELS[nextI], 1600);
      } else if (tag == 12) {
        g_bot.hudMode = (uint8_t)((g_bot.hudMode + 1) % panel::NHUDS);
        audio.playSfx("chirp");
        markDirty(); emitFace(); emitStatus();
        toast(panel::hudNameFor(g_bot.hudMode), 1600);
      } else if (tag == 13) {
        g_stealthMode = !g_stealthMode;
        if (g_stealthMode) tft.fillScreen(TFT_BLACK);
        else g_bot.forceRedraw = true;
        emitStatus();
        toast(g_stealthMode ? "STEALTH BLACKOUT ON" : "DISPLAY RESTORED", 1600);
      } else if (tag == 14) {
        static const uint8_t BR_STEPS[5] = {20, 40, 60, 80, 100};
        int ni = 0;
        for (int i = 0; i < 5; i++) if (g_bot.brightness < BR_STEPS[i]) { ni = i; break; }
        g_bot.brightness = BR_STEPS[ni];
        if (g_bot.brightness > 0) g_stealthMode = false;
        audio.playSfx("blip");
        markDirty(); emitFace(); emitStatus();
        char m[28];
        snprintf(m, sizeof(m), "BRIGHTNESS %u%%", (unsigned)g_bot.brightness);
        toast(m, 1500);
      } else if (tag == 5) {
        g_bot.fieldIdx = (g_bot.fieldIdx + 1) % lattice::fields::NFIELDS;
        audio.playSfx("blip"); markDirty(); emitFace();
      } else if (tag == 6) {
        g_bot.rampIdx = (g_bot.rampIdx + 1) % lattice::NRAMPS;
        audio.playSfx("blip"); markDirty(); emitFace();
      } else if (tag == 7) {
        g_bot.tubeIdx = (g_bot.tubeIdx + 1) % lattice::NTUBES;
        audio.playSfx("chirp"); markDirty(); emitFace();
      } else if (tag == 8) {
        g_bot.sobel = !g_bot.sobel;
        audio.playSfx("blip"); markDirty(); emitFace();
      } else if (tag == 9) {
        g_mic.react = !g_mic.react;
        audio.playSfx("blip"); markDirty(); emitFace();
      } else if (tag == 10) {
        audio.mute(!audio.muted());
        if (!audio.muted()) audio.playSfx("blip");
        toast(audio.muted() ? "SPEAKER MUTED" : "SPEAKER LIVE", 1800);
      } else if (tag == 11) {
        audio.diagnose();
        char m[48];
        snprintf(m, sizeof(m), "ES7210@%02X FLOOR:%.4f", (unsigned)audio.es7210Addr(), (double)g_mic.floor);
        toast(m, 2600);
        audio.playSfx("done");
      }
      g_bot.forceRedraw = true;
      break;

    case menuui::PG_SYSTEM:
      if (tag == 1 || tag == 2 || tag == 3) {
        int secs = (tag == 1) ? 60 : (tag == 2 ? 300 : 900);
        g_timerActive = true;
        g_timerEndMs = millis() + (uint32_t)secs * 1000UL;
        Serial.printf("{\"type\":\"menu_action\",\"action\":\"timer_add\",\"seconds\":%d}\n", secs);
        audio.playSfx("coin");
        toast(tag == 1 ? "+1 MIN TIMER STARTED" : (tag == 2 ? "+5 MIN TIMER STARTED" : "+15 MIN FOCUS STARTED"), 2000);
      } else if (tag == 4) {
        g_timerActive = false;
        g_timerEndMs = 0;
        Serial.println("{\"type\":\"menu_action\",\"action\":\"timer_cancel\"}");
        audio.playSfx("blip");
        toast("TIMERS CANCELLED", 1800);
      } else if (tag == 5) {
        Serial.println("{\"type\":\"menu_action\",\"action\":\"system_stats\"}");
        audio.playSfx("coin");
        toast("SPEAKING SYSTEM STATS...", 2000);
      }
      g_bot.forceRedraw = true;
      break;

    default:
      break;
  }
}

static bool handleRemoteCommand(const String& menuCmd, const String& navCmd) {
  bool handled = false;
  if (menuCmd.length()) {
    handled = true;
    if      (menuCmd == "close" || menuCmd == "exit") close();
    else if (menuCmd == "toggle")   { if (s_open) close(); else openPage(menuui::PG_MAIN); }
    else if (menuCmd == "open" || menuCmd == "main") openPage(menuui::PG_MAIN);
    else if (menuCmd == "modes")    openPage(menuui::PG_MODES);
    else if (menuCmd == "history")  openPage(menuui::PG_HISTORY);
    else if (menuCmd == "wardrive") openPage(menuui::PG_WARDRIVE);
    else if (menuCmd == "wifi")     openPage(menuui::PG_WIFI);
    else if (menuCmd == "settings") openPage(menuui::PG_SETTINGS);
    else if (menuCmd == "system")   openPage(menuui::PG_SYSTEM);
  }
  if (navCmd.length()) {
    handled = true;
    if (!s_open && navCmd != "back") openPage(menuui::PG_MAIN);
    else if (navCmd == "up")     navMove(-1);
    else if (navCmd == "down")   navMove(+1);
    else if (navCmd == "select") navSelect();
    else if (navCmd == "back")   navBack();
  }
  return handled;
}

}  // namespace menuapp
#endif  // MENU_APP_H
