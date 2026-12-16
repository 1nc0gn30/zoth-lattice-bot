/* ============================================================================
   ZothLink.h — Wi-Fi + device HTTP surface + NDJSON USB-Serial mirror.

   v2.0 Upgrades:
   - Stops Wi-Fi reconnect spam (`E wifi:sta is connecting, return error`) by
     backing off cleanly (30s -> 60s -> 120s) and never interrupting scans.
   - Works 100% over USB-Serial without Wi-Fi (skips blocking HTTP polls when
     offline; accepts host-pushed agent chips over NDJSON).
   - Adds /api/scan, /api/vol, /api/diag, and clean PA-managed SFX via AudioDuplex.
   ========================================================================== */
#ifndef ZOTH_LINK_H
#define ZOTH_LINK_H

#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <ESPmDNS.h>
#include "bot_config.h"
#include "bot_secrets.h"
#include "AudioDuplex.h"
#include "SurveyScan.h"
#include "CsiBridge.h"

#ifndef ZOTH_HOST
#define ZOTH_HOST     "127.0.0.1"
#endif
#ifndef ZOTH_PORT
#define ZOTH_PORT     11434
#endif
#ifndef ZOTH_TTS_PORT
#define ZOTH_TTS_PORT 8756
#endif
#ifndef ZOTH_BUS_PORT
#define ZOTH_BUS_PORT 8989
#endif
#ifndef ZOTH_AGENT_PORT
#define ZOTH_AGENT_PORT 8791
#endif
#ifndef ZOTH_AGENT_TOKEN
#define ZOTH_AGENT_TOKEN ""
#endif
#ifndef ZOTH_AGENT_TIMEOUT_MS
#define ZOTH_AGENT_TIMEOUT_MS 1200
#endif

struct BotState {
  int  fieldIdx   = 0;
  int  rampIdx    = 0;
  int  tubeIdx    = 0;
  bool sobel      = true;
  bool paused     = false;
  uint8_t volume     = 75;
  uint8_t micGain    = AUDIO_ADC_VOL_DEFAULT;
  uint8_t hudMode    = 0;   /* panel::HudMode: 0=lattice 1=scope 2=cockpit 3=clock */
  uint8_t brightness = 100; /* 0..100 software RGB565 physical TFT luminance dimmer */
  bool vadAuto       = true;
  uint8_t vadSens = 11;  /* milli-RMS threshold (11 = 0.011f) */
  int  mode       = 0;   /* panel::BotMode */
  String lastSaid;
  String lastReply;
  volatile bool forceRedraw = false;
  volatile bool dirtyPrefs  = false;
  uint32_t dirtyPrefsAt     = 0;
};
extern BotState g_bot;

struct MicState {
  float    level     = 0.0f;
  float    rms       = 0.0f;
  float    zcr       = 0.0f;
  float    floor     = 0.008f;
  uint8_t  state     = 0;      /* 0 silence 1 noise 2 speech 3 loud */
  bool     react     = true;
  bool     speaking  = false;
  uint32_t lastHeard = 0;
};
extern MicState g_mic;

static inline const char* micStateName(uint8_t s) {
  switch (s) {
    case 1:  return "noise";
    case 2:  return "speech";
    case 3:  return "loud";
    default: return "silence";
  }
}

class ZothLink {
public:
  void begin(AudioDuplex* audio) {
    _audio = audio;
    _loadWifiCreds();
    _wifiConfigured = (_wifiSsid.length() > 0 && _wifiSsid != "REPLACE_ME");
    if (_wifiConfigured) {
      _connectNow(6000);
    } else {
      WiFi.mode(WIFI_OFF);
      Serial.println("WIFI unconfigured — USB-Serial companion mode");
    }

    _routes();
    _server.begin();
    Serial.printf("HTTP listening on :%d\n", WEB_SERVER_PORT);
  }

  static const int MAX_WIFI_PROFILES = 4;

  /* Save runtime Wi-Fi credentials to NVS (never echoes password) and connect. */
  bool setWifiCredentials(const String& ssid, const String& pass) {
    if (!ssid.length() || ssid.length() > 64) return false;
    Preferences wp;
    if (wp.begin("zothwifi", false)) {
      wp.putString("ssid", ssid);
      wp.putString("pass", pass);
      /* Also upsert into 4-slot saved profile ring for 1-tap hardware switching */
      int slot = -1;
      for (int i = 0; i < MAX_WIFI_PROFILES; i++) {
        String k = String("ps") + i;
        String existing = wp.getString(k.c_str(), "");
        if (existing == ssid || (!existing.length() && slot < 0)) {
          slot = i;
          if (existing == ssid) break;
        }
      }
      if (slot < 0) slot = 0;
      wp.putString((String("ps") + slot).c_str(), ssid);
      wp.putString((String("pp") + slot).c_str(), pass);
      wp.end();
    }
    _wifiSsid = ssid;
    _wifiPass = pass;
    _wifiConfigured = true;
    Serial.printf("{\"type\":\"wifi\",\"ssid\":\"%s\",\"status\":\"connecting\"}\n",
                  jsonEscape(_wifiSsid).c_str());
    bool ok = _connectNow(7500);
    Serial.printf("{\"type\":\"wifi\",\"ssid\":\"%s\",\"status\":\"%s\",\"ip\":\"%s\"}\n",
                  jsonEscape(_wifiSsid).c_str(), ok ? "connected" : "offline", ip().c_str());
    return ok;
  }

  int savedProfileCount() {
    int n = 0;
    Preferences wp;
    if (wp.begin("zothwifi", true)) {
      for (int i = 0; i < MAX_WIFI_PROFILES; i++) {
        if (wp.getString((String("ps") + i).c_str(), "").length()) n++;
      }
      wp.end();
    }
    return n;
  }

  String savedProfileSsid(int idx) {
    String out;
    Preferences wp;
    if (wp.begin("zothwifi", true)) {
      int seen = 0;
      for (int i = 0; i < MAX_WIFI_PROFILES; i++) {
        String s = wp.getString((String("ps") + i).c_str(), "");
        if (s.length()) {
          if (seen == idx) { out = s; break; }
          seen++;
        }
      }
      wp.end();
    }
    return out;
  }

  bool hasSavedPasswordFor(const String& ssid, String& passOut) {
    if (!ssid.length()) return false;
    if (ssid == _wifiSsid && _wifiPass.length()) { passOut = _wifiPass; return true; }
    Preferences wp;
    if (wp.begin("zothwifi", true)) {
      for (int i = 0; i < MAX_WIFI_PROFILES; i++) {
        if (wp.getString((String("ps") + i).c_str(), "") == ssid) {
          passOut = wp.getString((String("pp") + i).c_str(), "");
          wp.end();
          return true;
        }
      }
      wp.end();
    }
    return false;
  }

  bool connectSavedProfile(int idx) {
    String ssid = savedProfileSsid(idx);
    if (!ssid.length()) return false;
    String pass;
    hasSavedPasswordFor(ssid, pass);
    return setWifiCredentials(ssid, pass);
  }

  bool reconnectSaved() {
    if (!_wifiSsid.length()) return false;
    return setWifiCredentials(_wifiSsid, _wifiPass);
  }

  int wifiRssi() const { return online() ? WiFi.RSSI() : 0; }

  /* Abort an in-flight join without erasing NVS profiles. CSI calls this
     only when the station is not already associated. */
  void pauseWifiRetry() {
    if (WiFi.status() != WL_CONNECTED) WiFi.disconnect(false, false);
    _wifiTrying = false;
    _lastWifiRetry = millis();
  }

  /* After {"csi":0}, resume the saved station if CSI had turned the radio on
     from idle. A live association is left alone. NVS profiles are not rewritten. */
  void releaseRadioAfterCsi(bool tookRadio) {
    if (!tookRadio) return;
    _wifiTrying = false;
    if (_wifiConfigured && _wifiSsid.length() && _wifiSsid != "REPLACE_ME") {
      _connectNow(6000);
    } else {
      WiFi.disconnect(false, false);
      WiFi.mode(WIFI_OFF);
      Serial.println("WIFI unconfigured — USB-Serial companion mode");
    }
  }

  void clearWifiCredentials() {
    csi::stop();
    Preferences wp;
    if (wp.begin("zothwifi", false)) {
      wp.clear();
      wp.end();
    }
    _wifiSsid = "";
    _wifiPass = "";
    _wifiConfigured = false;
    _wifiTrying = false;
    WiFi.disconnect(true, true);
    WiFi.mode(WIFI_OFF);
    Serial.println("{\"type\":\"wifi\",\"status\":\"cleared\"}");
  }

  String wifiSsid() const { return _wifiSsid; }

  void loop() {
    if (online()) {
      _server.handleClient();
      if (_saying) _pumpTts();
    } else if (_saying) {
      _tts.end();
      _ts = nullptr;
      _saying = false;
    }

    // Gentle non-spam Wi-Fi retry only when configured, not scanning, and not
    // parked by the opt-in CSI bridge (which is off unless {"csi":1}).
    if (_wifiConfigured && !online() && survey::state == survey::IDLE && !survey::csiHoldReconnect) {
      uint32_t now = millis();
      if (_wifiTrying) {
        if (now - _wifiTryStart > 6000) {
          WiFi.disconnect(false, false);
          _wifiTrying = false;
          _lastWifiRetry = now;
          if (_wifiBackoffMs < 180000) _wifiBackoffMs *= 2;
        }
      } else if (now - _lastWifiRetry >= _wifiBackoffMs) {
        WiFi.mode(WIFI_STA);
        WiFi.begin(_wifiSsid.c_str(), _wifiPass.c_str());
        _wifiTrying = true;
        _wifiTryStart = now;
      }
    } else if (_wifiTrying && online()) {
      _wifiTrying = false;
      _wifiBackoffMs = 45000;
      Serial.printf("WIFI ok ip=%s rssi=%d\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
      if (MDNS.begin("zoth-lattice")) MDNS.addService("http", "tcp", WEB_SERVER_PORT);
    }
  }

  bool online() const { return WiFi.status() == WL_CONNECTED; }
  String ip() const   { return online() ? WiFi.localIP().toString() : String("USB"); }
  bool saying() const { return _saying || (_audio && _audio->isSpeaking()); }

  void emitLevel() {
    Serial.printf("{\"type\":\"level\",\"rms\":%.4f,\"floor\":%.4f,\"level\":%.3f,\"zcr\":%.3f,"
                  "\"state\":\"%s\",\"react\":%s,\"mode\":%d,\"vad\":%s,\"speaking\":%s}\n",
                  g_mic.rms, g_mic.floor, g_mic.level, g_mic.zcr, micStateName(g_mic.state),
                  g_mic.react ? "true" : "false", g_bot.mode,
                  g_bot.vadAuto ? "true" : "false",
                  saying() ? "true" : "false");
  }

  void emit(const char* type, const String& k, const String& v) {
    Serial.printf("{\"type\":\"%s\",\"%s\":\"%s\"}\n",
                  type, k.c_str(), jsonEscape(v).c_str());
  }

  struct AgentChip {
    bool   present = false;
    bool   hostOk  = false;
    int    id      = 0;
    int    secs    = 0;
    String name, state, tail;
  };

  /* Skip blocking HTTP polls completely when offline or host is loopback. */
  bool canHttpHost() const {
    return online() && strcmp(ZOTH_HOST, "127.0.0.1") != 0 && strlen(ZOTH_HOST) > 0;
  }

  AgentChip pollAgents() {
    AgentChip a;
    if (!canHttpHost()) return a;
    String body = httpGet(_agentUrl("/board"), ZOTH_AGENT_TIMEOUT_MS);
    if (!body.length()) return a;
    int p = 0;
    while (p < (int)body.length()) {
      int e = body.indexOf('\n', p);
      if (e < 0) e = (int)body.length();
      String line = body.substring(p, e);
      line.trim();
      if (line.startsWith("HOST ok")) a.hostOk = true;
      else if (line.startsWith("AGENT ")) _parseAgentLine(line, a);
      p = e + 1;
    }
    return a;
  }

  String refreshAgent() {
    if (!canHttpHost()) return _usbChipText;
    _agent = pollAgents();
    return chipText(_agent);
  }
  const AgentChip& agent() const { return _agent; }

  void setUsbChip(const String& text) { _usbChipText = text; }
  const String& usbChip() const { return _usbChipText; }

  static String chipText(const AgentChip& a) {
    if (!a.present) return a.hostOk ? String(">IDLE") : String("");
    String n = a.name;  n.toUpperCase();
    String st = a.state; st.toUpperCase();
    String s = ">" + n + " " + st;
    if (a.state == "done" && a.tail.length()) {
      String t = a.tail; t.toUpperCase();
      if (t.length() > 10) t = t.substring(0, 10);
      s += " " + t;
    } else {
      s += " " + String(a.secs) + "S";
    }
    return s;
  }

  String spawn(const String& name, const String& task) {
    if (!task.length()) return String();
    // Always mirror spawn request over USB-Serial so host bridge can run it even offline!
    Serial.printf("{\"type\":\"spawn_req\",\"agent\":\"%s\",\"task\":\"%s\"}\n",
                  jsonEscape(name).c_str(), jsonEscape(task).c_str());
    if (!canHttpHost()) return String("{\"ok\":true,\"via\":\"usb\"}");
    return httpGet(_agentUrl("/spawn", "name=" + urlEncode(name) +
                                       "&task=" + urlEncode(task)),
                   ZOTH_AGENT_TIMEOUT_MS * 2);
  }

  static String jsonEscape(const String& s) {
    String o; o.reserve(s.length() + 8);
    for (size_t i = 0; i < s.length(); i++) {
      char c = s[i];
      if (c == '"' || c == '\\') { o += '\\'; o += c; }
      else if (c == '\n') o += "\\n";
      else if (c == '\r') o += "\\r";
      else if ((uint8_t)c >= 0x20) o += c;
    }
    return o;
  }

private:
  WebServer _server{WEB_SERVER_PORT};
  AudioDuplex* _audio = nullptr;
  bool _wifiConfigured = false;
  bool _wifiTrying = false;
  String _wifiSsid;
  String _wifiPass;
  uint32_t _lastWifiRetry = 0;
  uint32_t _wifiTryStart = 0;
  uint32_t _wifiBackoffMs = 45000;

  void _loadWifiCreds() {
    Preferences wp;
    if (wp.begin("zothwifi", true)) {
      String s = wp.getString("ssid", "");
      String p = wp.getString("pass", "");
      wp.end();
      if (s.length()) {
        _wifiSsid = s;
        _wifiPass = p;
        return;
      }
    }
    _wifiSsid = String(WIFI_SSID);
    _wifiPass = String(WIFI_PASS);
  }

  bool _connectNow(uint32_t timeoutMs) {
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);
    WiFi.setHostname("zoth-lattice");
    WiFi.begin(_wifiSsid.c_str(), _wifiPass.c_str());
    Serial.printf("WIFI connecting to \"%s\"\n", _wifiSsid.c_str());

    uint32_t t0 = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - t0 < timeoutMs) {
      delay(150);
      Serial.print('.');
    }
    Serial.println();
    if (WiFi.status() == WL_CONNECTED) {
      _wifiTrying = false;
      _wifiBackoffMs = 45000;
      Serial.printf("WIFI ok ip=%s rssi=%d\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
      if (MDNS.begin("zoth-lattice")) MDNS.addService("http", "tcp", WEB_SERVER_PORT);
      csi::onStationChanged();
      return true;
    }
    WiFi.disconnect(false, false);
    _wifiTrying = false;
    _lastWifiRetry = millis();
    _wifiBackoffMs = 45000;
    Serial.println("WIFI offline — running USB-Serial companion mode");
    csi::onStationChanged();
    return false;
  }

  bool _saying = false;
  HTTPClient _tts;
  WiFiClient* _ts = nullptr;
  int16_t _abuf[320];
  AgentChip _agent;
  String _usbChipText = ">ZOTH USB";

  void _routes() {
    _server.on("/api/status", HTTP_GET, [this]() {
      String j = "{";
      j += "\"app\":\"" BOT_APP_NAME "\",\"ver\":\"" BOT_APP_VERSION "\",";
      j += "\"ip\":\"" + ip() + "\",\"rssi\":" + String(WiFi.RSSI()) + ",";
      j += "\"heap\":" + String(ESP.getFreeHeap()) + ",\"psram\":" + String(ESP.getFreePsram()) + ",";
      j += "\"field\":\"" + String(lattice::fields::FIELD_IDS[g_bot.fieldIdx]) + "\",";
      j += "\"ramp\":\"" + String(lattice::RAMPS[g_bot.rampIdx].id) + "\",";
      j += "\"tube\":\"" + String(lattice::TUBES[g_bot.tubeIdx].id) + "\",";
      j += "\"sobel\":" + String(g_bot.sobel ? "true" : "false") + ",";
      j += "\"react\":" + String(g_mic.react ? "true" : "false") + ",";
      j += "\"vad\":" + String(g_bot.vadAuto ? "true" : "false") + ",";
      j += "\"mode\":" + String(g_bot.mode) + ",";
      j += "\"heard\":\"" + String(micStateName(g_mic.state)) + "\",";
      j += "\"level\":" + String(g_mic.level, 3) + ",";
      j += "\"volume\":" + String(g_bot.volume) + "}";
      _server.send(200, "application/json", j);
    });

    _server.on("/api/face", HTTP_GET, [this]() {
      if (_server.hasArg("field")) {
        int i = _fieldIdx(_server.arg("field")); if (i >= 0) g_bot.fieldIdx = i;
      }
      if (_server.hasArg("ramp")) {
        int i = lattice::rampIndex(_server.arg("ramp").c_str()); if (i >= 0) g_bot.rampIdx = i;
      }
      if (_server.hasArg("tube")) {
        for (int i = 0; i < lattice::NTUBES; i++)
          if (_server.arg("tube") == lattice::TUBES[i].id) g_bot.tubeIdx = i;
      }
      if (_server.hasArg("sobel")) g_bot.sobel = (_server.arg("sobel") != "0" && _server.arg("sobel") != "false");
      if (_server.hasArg("paused")) g_bot.paused = (_server.arg("paused") == "1" || _server.arg("paused") == "true");
      if (_server.hasArg("react")) g_mic.react = (_server.arg("react") != "0" && _server.arg("react") != "false");
      g_bot.forceRedraw = true;
      g_bot.dirtyPrefs = true;
      g_bot.dirtyPrefsAt = millis();
      _server.send(200, "application/json", "{\"ok\":true}");
      emit("face", "field", String(lattice::fields::FIELD_IDS[g_bot.fieldIdx]));
    });

    _server.on("/api/vol", HTTP_GET, [this]() {
      if (_server.hasArg("v")) {
        int v = _server.arg("v").toInt();
        if (v < 0) v = 0; if (v > 100) v = 100;
        g_bot.volume = (uint8_t)v;
        if (_audio) _audio->setVolume(g_bot.volume);
        g_bot.dirtyPrefs = true;
        g_bot.dirtyPrefsAt = millis();
      }
      _server.send(200, "application/json", "{\"ok\":true,\"volume\":" + String(g_bot.volume) + "}");
    });

    _server.on("/api/say", HTTP_GET, [this]() {
      String text = _server.arg("text");
      String voice = _server.hasArg("voice") ? _server.arg("voice") : String("af_heart");
      g_bot.lastSaid = text;
      _server.send(200, "application/json", "{\"ok\":true}");
      emit("say", "text", text);
      if (text.length() && canHttpHost()) startSpeak(text, voice);
    });

    _server.on("/api/sfx", HTTP_GET, [this]() {
      String n = _server.arg("name");
      _server.send(200, "application/json", "{\"ok\":true}");
      emit("sfx", "name", n);
      if (_audio) _audio->playSfx(n);
    });

    _server.on("/api/scan", HTTP_GET, [this]() {
      bool w = _server.arg("wifi") == "1" || _server.arg("wifi") == "true";
      bool b = _server.arg("ble") == "1" || _server.arg("ble") == "true";
      String kind = (w && b) ? "all" : (w ? "wifi" : (b ? "ble" : ""));
      if (!kind.length()) { _server.send(400, "application/json", "{\"error\":\"pass wifi=1 or ble=1\"}"); return; }
      if (survey::csiHoldScan) {
        _server.send(409, "application/json", "{\"ok\":false,\"error\":\"csi\"}");
        Serial.println("{\"type\":\"survey\",\"state\":\"blocked\",\"reason\":\"csi\"}");
        return;
      }
      _server.send(200, "application/json", "{\"ok\":true,\"kind\":\"" + kind + "\"}");
      survey::run(kind);
    });

    _server.on("/api/diag", HTTP_GET, [this]() {
      if (_audio) _audio->diagnose();
      _server.send(200, "application/json", "{\"ok\":true}");
    });

    _server.on("/api/bus", HTTP_GET, [this]() {
      String r = canHttpHost() ? httpGet("http://" ZOTH_HOST ":" + String(ZOTH_BUS_PORT) + "/status") : "";
      _server.send(200, "application/json", r.length() ? r : "{\"error\":\"bus unreachable\"}");
      emit("bus", "len", String(r.length()));
    });

    _server.on("/api/ask", HTTP_GET, [this]() {
      String q = _server.arg("text");
      String voice = _server.hasArg("voice") ? _server.arg("voice") : String("af_heart");
      _server.send(200, "application/json", "{\"ok\":true,\"queued\":true}");
      emit("ask", "text", q);
      if (q.length() && canHttpHost()) {
        String reply = askZoth(q);
        g_bot.lastReply = reply;
        if (reply.length()) startSpeak(reply, voice);
      }
    });

    _server.on("/api/live.wav", HTTP_GET, [this]() {
      if (!_audio) { _server.send(503, "text/plain", "no audio"); return; }
      /* Infinite streaming 16 kHz 16-bit mono WAV directly over Wi-Fi (works on phone Safari/Chrome!) */
      WiFiClient c = _server.client();
      c.print("HTTP/1.1 200 OK\r\nContent-Type: audio/wav\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n");
      const uint8_t wavHdr[44] = {
        'R','I','F','F', 0xFF,0xFF,0xFF,0x7F, 'W','A','V','E',
        'f','m','t',' ', 16,0,0,0, 1,0, 1,0,
        0x80,0x3E,0x00,0x00, 0x00,0x7D,0x00,0x00, 2,0, 16,0,
        'd','a','t','a', 0xFF,0xFF,0xFF,0x7F
      };
      c.write(wavHdr, 44);
      int16_t buf[320];
      uint32_t t0 = millis();
      while (c.connected() && (millis() - t0) < 180000UL) {
        size_t got = _audio->capture(buf, 320, 60);
        if (got > 0) {
          if (c.write((uint8_t*)buf, got * 2) == 0) break;
        }
        yield();
      }
    });

    _server.on("/api/mic", HTTP_GET, [this]() {
      if (!_audio) { _server.send(503, "text/plain", "no audio"); return; }
      uint32_t ms = _server.hasArg("ms") ? (uint32_t)_server.arg("ms").toInt() : 1500;
      if (ms > 8000) ms = 8000;
      size_t total = (size_t)(AUDIO_SAMPLE_RATE * ms / 1000);
      _server.setContentLength(total * 2);
      _server.send(200, "application/octet-stream", "");
      WiFiClient c = _server.client();
      int16_t buf[512];
      size_t sent = 0;
      while (sent < total) {
        size_t want = (total - sent) > 512 ? 512 : (total - sent);
        size_t got = _audio->capture(buf, want, 300);
        if (!got) break;
        c.write((uint8_t*)buf, got * 2);
        sent += got;
      }
      emit("mic", "samples", String(sent));
    });

    _server.on("/api/level", HTTP_GET, [this]() {
      String j = "{\"level\":" + String(g_mic.level, 3) +
                 ",\"rms\":" + String(g_mic.rms, 4) +
                 ",\"zcr\":" + String(g_mic.zcr, 3) +
                 ",\"state\":\"" + String(micStateName(g_mic.state)) + "\"" +
                 ",\"react\":" + String(g_mic.react ? "true" : "false") +
                 ",\"msSinceHeard\":" + String(g_mic.lastHeard ? (millis() - g_mic.lastHeard) : 0) + "}";
      _server.send(200, "application/json", j);
    });

    _server.on("/api/agents", HTTP_GET, [this]() {
      String chip = refreshAgent();
      const AgentChip& a = agent();
      String j = "{\"host\":" + String(a.hostOk ? "true" : "false") +
                 ",\"present\":" + String(a.present ? "true" : "false") +
                 ",\"id\":" + String(a.id) +
                 ",\"name\":\"" + a.name + "\",\"state\":\"" + a.state + "\"" +
                 ",\"secs\":" + String(a.secs) +
                 ",\"chip\":\"" + jsonEscape(chip) + "\"}";
      _server.send(200, "application/json", j);
      emit("agents", "chip", chip);
    });

    _server.on("/api/spawn", HTTP_GET, [this]() {
      String name = _server.hasArg("agent") ? _server.arg("agent") : String("hermes");
      String task = _server.arg("task");
      String r = spawn(name, task);
      _server.send(200, "application/json",
                   r.length() ? r : String("{\"error\":\"agent service unreachable\"}"));
      emit("spawn", "name", name);
    });

    _server.onNotFound([this]() {
      _server.send(404, "application/json", "{\"error\":\"no route\"}");
    });
  }

  String _agentUrl(const String& path, const String& extra = "") {
    String p = extra;
    if (strlen(ZOTH_AGENT_TOKEN)) {
      if (p.length()) p += "&";
      p += "token=" + urlEncode(String(ZOTH_AGENT_TOKEN));
    }
    return "http://" ZOTH_HOST ":" + String(ZOTH_AGENT_PORT) + path +
           (p.length() ? "?" + p : String());
  }

  static bool _tok(const String& s, int& p, String& out) {
    while (p < (int)s.length() && s[p] == ' ') p++;
    if (p >= (int)s.length()) return false;
    int st = p;
    while (p < (int)s.length() && s[p] != ' ') p++;
    out = s.substring(st, p);
    return true;
  }

  static void _parseAgentLine(const String& line, AgentChip& a) {
    int p = 0; String t;
    if (!_tok(line, p, t) || t != "AGENT") return;
    if (!_tok(line, p, t)) return;  a.id = t.toInt();
    if (!_tok(line, p, a.name)) return;
    if (!_tok(line, p, a.state)) return;
    if (!_tok(line, p, t)) return;  a.secs = t.toInt();
    while (p < (int)line.length() && line[p] == ' ') p++;
    a.tail = line.substring(p);
    a.present = true;
  }

  int _fieldIdx(const String& n) {
    for (int i = 0; i < lattice::fields::NFIELDS; i++)
      if (n == lattice::fields::FIELD_IDS[i]) return i;
    return -1;
  }

  String httpGet(const String& url, uint32_t timeoutMs = 4000) {
    HTTPClient h;
    if (!h.begin(url)) return "";
    h.setTimeout(timeoutMs);
    int code = h.GET();
    String body = (code > 0) ? h.getString() : String("");
    h.end();
    return body;
  }

  String askZoth(const String& prompt) {
    HTTPClient h;
    String url = "http://" ZOTH_HOST ":" + String(ZOTH_PORT) + "/api/generate";
    if (!h.begin(url)) return "";
    h.setTimeout(20000);
    h.addHeader("Content-Type", "application/json");
    String body = "{\"model\":\"zoth-fast:latest\",\"prompt\":\"";
    body += jsonEscape(prompt);
    body += "\",\"stream\":false}";
    int code = h.POST(body);
    String reply;
    if (code == 200) {
      String r = h.getString();
      reply = jsonField(r, "response");
    }
    h.end();
    return reply;
  }

  void startSpeak(const String& text, const String& voice) {
    if (_saying) { _tts.end(); _saying = false; }
    String url = "http://" ZOTH_HOST ":" + String(ZOTH_TTS_PORT)
               + "/api/tts?voice=" + voice + "&text=" + urlEncode(text);
    if (!_tts.begin(url)) { emit("tts", "error", "begin"); return; }
    _tts.setTimeout(8000);
    int code = _tts.GET();
    if (code != 200) { emit("tts", "error", String(code)); _tts.end(); return; }
    _ts = _tts.getStreamPtr();
    _saying = true;
  }

  void _pumpTts() {
    if (!_ts) { _saying = false; return; }
    int avail = _ts->available();
    if (avail > 0) {
      int want = avail; if (want > (int)sizeof(_abuf)) want = sizeof(_abuf);
      int n = _ts->readBytes((uint8_t*)_abuf, want);
      if (n > 1 && _audio) _audio->queuePcm(_abuf, n / 2);
    } else if (!_ts->connected() && _ts->available() == 0) {
      _tts.end(); _ts = nullptr; _saying = false;
      emit("tts", "done", "1");
    }
  }

  static String urlEncode(const String& s) {
    String o; const char* hex = "0123456789ABCDEF";
    for (size_t i = 0; i < s.length(); i++) {
      char c = s[i];
      if (isalnum(c) || strchr("-_.~", c)) o += c;
      else { o += '%'; o += hex[(c >> 4) & 0xF]; o += hex[c & 0xF]; }
    }
    return o;
  }

  static String jsonField(const String& j, const char* key) {
    String pat = String("\"") + key + "\"";
    int p = j.indexOf(pat); if (p < 0) return "";
    p = j.indexOf(':', p); if (p < 0) return "";
    p = j.indexOf('"', p); if (p < 0) return "";
    String out; out.reserve(256);
    for (size_t i = p + 1; i < j.length(); i++) {
      char c = j[i];
      if (c == '\\') { char n = j[++i];
        if (n == 'n') out += '\n'; else if (n == 't') out += '\t';
        else if (n == '"') out += '"'; else if (n == '\\') out += '\\';
        else if (n == 'u') { out += '?'; i += 4; }
      } else if (c == '"') break; else out += c;
    }
    return out;
  }
};

#endif // ZOTH_LINK_H
