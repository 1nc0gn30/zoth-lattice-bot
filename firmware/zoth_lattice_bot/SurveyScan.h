/* ============================================================================
   SurveyScan.h — RF survey commands for the ZOTH lattice companion.

   Streams one `{"type":"sight",...}` NDJSON line per emitter found, over the
   same serial mirror the host collector already watches.  The firmware never
   joins, transmits to, or attempts a credential on anything it hears — it only
   reads what devices broadcast.

   Fixes vs v1.0:
   - Fixed scan timeout bug: `millis() - d0 < 15000UL` instead of `millis() < 20000UL`
     (which previously failed whenever board uptime exceeded 20 seconds!).
   - Replaced `new SurveyCb` heap leak per BLE scan with a single static instance.
   ========================================================================== */
#ifndef SURVEY_SCAN_H
#define SURVEY_SCAN_H

#include <Arduino.h>
#include <WiFi.h>
#ifdef CONFIG_BT_ENABLED
#include <BLEDevice.h>
#include <BLEScan.h>
#include <BLEAdvertisedDevice.h>
#endif

#define SURVEY_MAX_APS   128
#define SURVEY_MAX_BLE   96
#define SURVEY_CACHE_MAX 40

namespace survey {

enum Busy { IDLE, WIFI, BLE, BOTH };

struct Sighting {
  bool    isWifi;
  char    name[33];    /* SSID or BLE name */
  char    mac[18];     /* BSSID or BLE MAC */
  int8_t  channel;
  int8_t  rssi;
  char    enc[16];     /* open/wep/wpa/wpa2/wpa3/ble */
  bool    hidden;
};

volatile Busy     state   = IDLE;
volatile uint32_t scanned = 0;   /* emitters seen (incl. dropped) */
volatile uint32_t stored  = 0;   /* emitters streamed to host */
/* Set by the opt-in CSI bridge while it owns the radio. Default false, so
   scans and the station reconnect loop behave exactly as before. */
volatile bool     csiHoldScan = false;
volatile bool     csiHoldReconnect = false;
Sighting          cache[SURVEY_CACHE_MAX];
int               cacheCount = 0;
int               wifiCount  = 0;
int               bleCount   = 0;

static void clearCache() {
  cacheCount = 0;
  wifiCount = 0;
  bleCount = 0;
}

static void addToCache(bool isWifi, const String& mac, const String& name,
                       int channel, int rssi, const char* enc, bool hidden) {
  /* Deduplicate by MAC and keep strongest RSSI */
  for (int i = 0; i < cacheCount; i++) {
    if (cache[i].isWifi == isWifi && mac.equalsIgnoreCase(cache[i].mac)) {
      if (rssi > cache[i].rssi) cache[i].rssi = (int8_t)rssi;
      if (name.length() && !cache[i].name[0]) name.toCharArray(cache[i].name, sizeof(cache[i].name));
      return;
    }
  }
  int slot = cacheCount;
  if (slot >= SURVEY_CACHE_MAX) {
    /* Replace weakest entry if stronger */
    int worst = 0;
    for (int i = 1; i < SURVEY_CACHE_MAX; i++) {
      if (cache[i].rssi < cache[worst].rssi) worst = i;
    }
    if (rssi <= cache[worst].rssi) return;
    slot = worst;
  } else {
    cacheCount++;
    if (isWifi) wifiCount++; else bleCount++;
  }
  Sighting& s = cache[slot];
  s.isWifi  = isWifi;
  s.channel = (int8_t)channel;
  s.rssi    = (int8_t)(rssi < -127 ? -127 : rssi);
  s.hidden  = hidden;
  name.toCharArray(s.name, sizeof(s.name));
  mac.toCharArray(s.mac, sizeof(s.mac));
  strncpy(s.enc, enc ? enc : "?", sizeof(s.enc) - 1);
  s.enc[sizeof(s.enc) - 1] = '\0';
}

static void sortCacheByRssi() {
  for (int i = 0; i < cacheCount - 1; i++) {
    for (int j = i + 1; j < cacheCount; j++) {
      if (cache[j].rssi > cache[i].rssi) {
        Sighting tmp = cache[i];
        cache[i] = cache[j];
        cache[j] = tmp;
      }
    }
  }
}

static String jsonEsc(const String& s) {
  String o;
  o.reserve(s.length() + 4);
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"' || c == '\\') { o += '\\'; o += c; }
    else if ((uint8_t)c >= 0x20) o += c;
  }
  return o;
}

static void emitWifi(const String& bssid, const String& ssid, int channel,
                     int rssi, const char* enc, bool hidden, int gen) {
  addToCache(true, bssid, ssid, channel, rssi, enc, hidden);
  String esc = jsonEsc(ssid);
  Serial.printf("{\"type\":\"sight\",\"fam\":\"wifi\",\"bssid\":\"%s\","
                "\"ssid\":\"%s\",\"channel\":%d,\"rssi\":%d,\"enc\":\"%s\","
                "\"hidden\":%s,\"gen\":%d}\n",
                bssid.c_str(), esc.c_str(), channel, rssi, enc,
                hidden ? "true" : "false", gen);
  stored++;
}

static void emitBle(const String& mac, const String& name, int rssi,
                    int advType, bool hasName) {
  addToCache(false, mac, hasName ? name : String(), 0, rssi, "ble", !hasName);
  String esc = hasName ? jsonEsc(name) : String();
  Serial.printf("{\"type\":\"sight\",\"fam\":\"ble\",\"mac\":\"%s\","
                "\"name\":\"%s\",\"rssi\":%d,\"adv\":%d,\"named\":%s}\n",
                mac.c_str(), esc.c_str(), rssi, advType,
                hasName ? "true" : "false");
  stored++;
}

static int runWifiScan() {
  WiFi.mode(WIFI_STA);
  WiFi.disconnect(false, false);
  delay(100);

  int n = 0;
  bool started = false;
  unsigned long d0 = millis();
  for (int attempt = 0; attempt < 3 && !started; attempt++) {
    WiFi.scanDelete();
    delay(120);
    WiFi.scanNetworks(true, true);           /* async + include hidden SSIDs */
    d0 = millis();
    n = WiFi.scanComplete();
    while (n < 0 && (millis() - d0) < 350UL) { delay(20); n = WiFi.scanComplete(); }
    started = (n != 0);
    if (!started) {
      WiFi.disconnect(false, false);
      delay(200);
    }
  }
  if (!started) n = 0;
  unsigned long wait0 = millis();
  while (n < 0 && (millis() - wait0) < 12000UL) {
    delay(25);
    n = WiFi.scanComplete();
  }
  n = WiFi.scanComplete();
  if (n < 0) n = 0;

  int kept = 0;
  for (int i = 0; i < n && kept < SURVEY_MAX_APS; i++) {
    String ssid = WiFi.SSID(i);
    bool hidden = !ssid.length();
    int rssi = WiFi.RSSI(i);
    if (rssi >= 0) { scanned++; continue; }
    String bssid = WiFi.BSSIDstr(i);
    const char* enc = "?";
    switch (WiFi.encryptionType(i)) {
      case WIFI_AUTH_OPEN:            enc = "open";            break;
      case WIFI_AUTH_WEP:             enc = "wep";             break;
      case WIFI_AUTH_WPA_PSK:
      case WIFI_AUTH_WPA_WPA2_PSK:    enc = "wpa";             break;
      case WIFI_AUTH_WPA2_ENTERPRISE: enc = "wpa2-enterprise"; break;
      case WIFI_AUTH_WPA3_PSK:
      case WIFI_AUTH_WPA2_WPA3_PSK:   enc = "wpa3";            break;
      default:                        enc = "wpa2";            break;
    }
    int gen = (WiFi.channel(i) <= 14) ? 4 : 6;
    emitWifi(bssid, ssid, WiFi.channel(i), rssi, enc, hidden, gen);
    kept++;
  }
  scanned += (uint32_t)n;
  WiFi.scanDelete();
  return kept;
}

#ifdef CONFIG_BT_ENABLED
static void onBleResult(BLEAdvertisedDevice& adv) {
  if (stored >= SURVEY_MAX_BLE) return;
  int rssi = adv.getRSSI();
  if (rssi >= 0) { scanned++; return; }
  bool named = adv.haveName();
  emitBle(adv.getAddress().toString().c_str(),
          named ? String(adv.getName().c_str()) : String(),
          rssi, (int)adv.getAdvType(), named);
  scanned++;
}

struct SurveyCb : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice adv) override { onBleResult(adv); }
};

static void runBleScan(int secs = 6) {
  static bool inited = false;
  static SurveyCb s_cb;
  Serial.printf("{\"type\":\"survey\",\"phase\":\"ble-wifi-off\"}\n");
  WiFi.disconnect(false, false);
  WiFi.mode(WIFI_OFF);
  delay(150);
  Serial.printf("{\"type\":\"survey\",\"phase\":\"ble-init\"}\n");
  if (!inited) { BLEDevice::init(""); inited = true; }
  BLEScan* s = BLEDevice::getScan();
  s->setAdvertisedDeviceCallbacks(&s_cb, false);
  s->setActiveScan(false);
  s->setInterval(100);
  s->setWindow(99);
  Serial.printf("{\"type\":\"survey\",\"phase\":\"ble-start\"}\n");
  uint32_t t0 = millis();
  s->start(secs, false);
  Serial.printf("{\"type\":\"survey\",\"phase\":\"ble-clear\",\"ms\":%u}\n",
                (unsigned)(millis() - t0));
  s->clearResults();
  Serial.printf("{\"type\":\"survey\",\"phase\":\"ble-wifi-on\"}\n");
  WiFi.mode(WIFI_STA);
}
#endif // CONFIG_BT_ENABLED

static bool run(const String& what) {
  if (csiHoldScan) {
    Serial.println("{\"type\":\"survey\",\"state\":\"blocked\",\"reason\":\"csi\"}");
    return false;
  }
  bool doWifi = (what == "all" || what == "wifi");
  bool doBle  = (what == "all" || what == "ble");
  if (!doWifi && !doBle) return false;
  scanned = 0;
  stored  = 0;
  state = doWifi && doBle ? BOTH : (doWifi ? WIFI : BLE);

  if (doWifi) runWifiScan();
#ifdef CONFIG_BT_ENABLED
  if (doBle)  runBleScan();
#else
  if (doBle) Serial.printf("{\"type\":\"sight\",\"fam\":\"ble\",\"mac\":\"-\","
                           "\"name\":\"(BT disabled)\",\"rssi\":-999,\"adv\":0,"
                           "\"named\":false}\n");
#endif
  sortCacheByRssi();
  state = IDLE;
  return true;
}

}  // namespace survey
#endif // SURVEY_SCAN_H
