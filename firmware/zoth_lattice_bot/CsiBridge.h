/* ============================================================================
   CsiBridge.h — Opt-in WiFi CSI capture for the LAFVIN ESP32-S3 lattice.

   OFF by default. Not stored in NVS. Boot, audio, display, and NDJSON are
   unchanged until {"csi":1}. {"csi":0} disables the callback, leaves
   promiscuous mode, restores modem sleep, and (only if CSI had brought the
   radio up from idle) asks the caller to resume the saved station or turn
   Wi-Fi back off. Saved zothwifi profiles are never written here.

   Radio: ESP32-S3 CSI is reliable only with promiscuous mode and modem sleep
   disabled (RuView esp32-csi-node). The promiscuous filter is MGMT-only so
   the data-frame interrupt storm that crashes the Wi-Fi task stays off.
   Association is kept when the station is already connected. When it is not,
   the bridge parks on 2.4 GHz channel 6 (or "channel") without touching NVS.
   Survey scans are refused while CSI is on; they use the same radio.
   ========================================================================== */
#ifndef CSI_BRIDGE_H
#define CSI_BRIDGE_H

#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include <esp_timer.h>
#include <string.h>
#include "SurveyScan.h"
#include "CsiFrame.h"

namespace csi {

static const int CSI_Q = 4;

struct Slot {
  uint16_t len;
  uint8_t  data[CSI_MAX_FRAME];
};

static Slot            s_q[CSI_Q];
static uint8_t         s_w = 0;
static uint8_t         s_r = 0;
static portMUX_TYPE    s_mux = portMUX_INITIALIZER_UNLOCKED;
static volatile bool   s_enabled = false;
static bool            s_tookRadio = false;
static uint8_t         s_node = 1;
static uint8_t         s_channel = 0;
static uint8_t         s_hz = 20;
static uint32_t        s_intervalUs = 50000;
static uint32_t        s_seq = 0;
static int64_t         s_lastUs = 0;
static uint32_t        s_emitted = 0;
static uint32_t        s_drops = 0;
static uint32_t        s_lastCheck = 0;
static uint8_t         s_tx[CSI_MAX_FRAME];

static bool enabled() { return s_enabled; }
static uint8_t channel() { return s_channel; }
static uint8_t hz() { return s_hz; }
static uint32_t frames() { return s_emitted; }
static uint32_t drops() { return s_drops; }
static bool tookRadio() { return s_tookRadio; }

static const char* modeName() {
  if (!s_enabled) return "off";
  if (WiFi.status() == WL_CONNECTED && !s_tookRadio) return "sta";
  return "promisc";
}

static void applyHz(int hz) {
  if (hz < 5) hz = 5;
  if (hz > 40) hz = 40;
  s_hz = (uint8_t)hz;
  s_intervalUs = 1000000UL / (uint32_t)s_hz;
}

static void emitState(const char* state) {
  Serial.printf("{\"type\":\"csi\",\"state\":\"%s\",\"csi_mode\":\"%s\","
                "\"channel\":%u,\"node\":%u,\"hz\":%u,\"format\":\"adr018\","
                "\"magic\":\"C5110001\",\"frames\":%u,\"drops\":%u}\n",
                state, modeName(), (unsigned)s_channel, (unsigned)s_node,
                (unsigned)s_hz, (unsigned)s_emitted, (unsigned)s_drops);
}

/* Defined below; registered by arm(). */
static void onCsi(void* ctx, wifi_csi_info_t* info);

static bool arm() {
  esp_err_t e1 = esp_wifi_set_promiscuous(true);
  wifi_promiscuous_filter_t filt;
  memset(&filt, 0, sizeof(filt));
  filt.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT;
  esp_wifi_set_promiscuous_filter(&filt);
  esp_wifi_set_ps(WIFI_PS_NONE);
  if (s_tookRadio || WiFi.status() != WL_CONNECTED) {
    esp_wifi_set_channel(s_channel, WIFI_SECOND_CHAN_NONE);
  }
  wifi_csi_config_t cfg;
  memset(&cfg, 0, sizeof(cfg));
  cfg.lltf_en = true;
  cfg.htltf_en = true;
  cfg.stbc_htltf2_en = true;
  cfg.ltf_merge_en = true;
  cfg.channel_filter_en = false;
  cfg.manu_scale = false;
  cfg.shift = 0;
  esp_err_t e2 = esp_wifi_set_csi_config(&cfg);
  esp_err_t e3 = esp_wifi_set_csi_rx_cb(onCsi, NULL);
  esp_err_t e4 = esp_wifi_set_csi(true);
  return e1 == ESP_OK && e2 == ESP_OK && e3 == ESP_OK && e4 == ESP_OK;
}

static void onCsi(void* ctx, wifi_csi_info_t* info) {
  (void)ctx;
  if (!s_enabled || info == NULL || info->buf == NULL) return;
  if (info->len < 2 || info->len > CSI_MAX_IQ || (info->len & 1)) return;

  const int64_t now = esp_timer_get_time();
  if (s_lastUs != 0 && (uint32_t)(now - s_lastUs) < s_intervalUs) return;

  const uint16_t iqLen = (uint16_t)info->len;
  const uint8_t ch = (uint8_t)info->rx_ctrl.channel;
  const int8_t rssi = (int8_t)info->rx_ctrl.rssi;
  const int8_t noise = (int8_t)info->rx_ctrl.noise_floor;
  const bool badWord = info->first_word_invalid;

  portENTER_CRITICAL(&s_mux);
  if (!s_enabled) {
    portEXIT_CRITICAL(&s_mux);
    return;
  }
  const uint8_t next = (uint8_t)((s_w + 1) % CSI_Q);
  if (next == s_r) {
    s_drops++;
    portEXIT_CRITICAL(&s_mux);
    return;
  }
  const uint32_t seq = s_seq++;
  s_lastUs = now;
  const size_t n = csi_adr018_pack(s_q[s_w].data, CSI_MAX_FRAME, s_node, ch, seq,
                                   rssi, noise, (const uint8_t*)info->buf, iqLen, badWord);
  if (n == 0) {
    portEXIT_CRITICAL(&s_mux);
    return;
  }
  s_q[s_w].len = (uint16_t)n;
  s_w = next;
  portEXIT_CRITICAL(&s_mux);
}

static void onStationChanged() {
  if (!s_enabled) return;
  if (WiFi.status() == WL_CONNECTED) {
    s_tookRadio = false;
    survey::csiHoldReconnect = false;
    uint8_t ch = (uint8_t)WiFi.channel();
    if (ch >= 1 && ch <= 14) s_channel = ch;
  }
  arm();
}

static bool start(int channel, int node, int hz) {
  if (survey::state != survey::IDLE) {
    Serial.println("{\"type\":\"csi\",\"state\":\"blocked\",\"reason\":\"survey\",\"csi_mode\":\"off\"}");
    return false;
  }
  if (node >= 1 && node <= 255) s_node = (uint8_t)node;
  if (!s_node) s_node = 1;
  if (hz > 0) applyHz(hz);
  else if (s_intervalUs == 0) applyHz(20);

  if (s_enabled) {
    emitState("on");
    return true;
  }

  const bool assoc = (WiFi.status() == WL_CONNECTED);
  s_tookRadio = !assoc;
  if (!assoc) {
    int ch = channel;
    if (ch < 1 || ch > 14) ch = 6;
    s_channel = (uint8_t)ch;
    WiFi.mode(WIFI_STA);
    WiFi.disconnect(false, false);
    delay(40);
    survey::csiHoldReconnect = true;
  } else {
    survey::csiHoldReconnect = false;
    uint8_t chNow = (uint8_t)WiFi.channel();
    s_channel = (chNow >= 1 && chNow <= 14) ? chNow : 1;
  }
  survey::csiHoldScan = true;
  s_enabled = true;
  s_lastUs = 0;
  if (!arm()) {
    s_enabled = false;
    s_tookRadio = false;
    survey::csiHoldScan = false;
    survey::csiHoldReconnect = false;
    esp_wifi_set_csi(false);
    esp_wifi_set_promiscuous(false);
    esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
    Serial.println("{\"type\":\"csi\",\"state\":\"error\",\"reason\":\"radio\",\"csi_mode\":\"off\"}");
    return false;
  }
  /* Banner the dedicated CSI firmware printed. Emitted only once CSI is
     actually on, so a normal lattice boot line is unchanged. */
  Serial.println("pixel-ruview csi");
  emitState("on");
  return true;
}

/* Disables CSI. Returns true when the caller should restore the station
   (CSI had turned the radio on because the board was not associated). */
static bool stop() {
  if (!s_enabled) {
    survey::csiHoldScan = false;
    survey::csiHoldReconnect = false;
    return false;
  }
  const bool took = s_tookRadio;
  s_enabled = false;
  s_tookRadio = false;
  survey::csiHoldScan = false;
  survey::csiHoldReconnect = false;
  portENTER_CRITICAL(&s_mux);
  s_w = 0;
  s_r = 0;
  portEXIT_CRITICAL(&s_mux);
  esp_wifi_set_csi(false);
  esp_wifi_set_csi_rx_cb(NULL, NULL);
  esp_wifi_set_promiscuous(false);
  esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
  emitState("off");
  return took;
}

static void poll() {
  for (int n = 0; n < CSI_Q; n++) {
    uint16_t len = 0;
    portENTER_CRITICAL(&s_mux);
    if (s_r == s_w) {
      portEXIT_CRITICAL(&s_mux);
      break;
    }
    len = s_q[s_r].len;
    if (len > CSI_MAX_FRAME) len = CSI_MAX_FRAME;
    memcpy(s_tx, s_q[s_r].data, len);
    s_r = (uint8_t)((s_r + 1) % CSI_Q);
    portEXIT_CRITICAL(&s_mux);
    if (!len) continue;
    Serial.write(s_tx, len);
    Serial.write((uint8_t)'\n');
    s_emitted++;
  }

  if (!s_enabled) return;
  const uint32_t now = millis();
  if (s_lastCheck != 0 && (now - s_lastCheck) < 2000) return;
  s_lastCheck = now;
  bool prom = false;
  if (esp_wifi_get_promiscuous(&prom) != ESP_OK || !prom) {
    onStationChanged();
  } else if (WiFi.status() == WL_CONNECTED) {
    s_tookRadio = false;
    survey::csiHoldReconnect = false;
    uint8_t ch = (uint8_t)WiFi.channel();
    if (ch >= 1 && ch <= 14) s_channel = ch;
  }
}

}  // namespace csi

#endif /* CSI_BRIDGE_H */
