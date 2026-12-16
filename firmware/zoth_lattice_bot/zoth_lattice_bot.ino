/* ============================================================================
   zoth_lattice_bot.ino — ZOTH LATTICE v2.0 AI Voice & Agent Companion
   Target: LAFVIN ESP32-S3 N16R8 AI Chatbot Shield (ST7789 320x240 + ES8311)

   Key Capabilities (v2.0):
   - Fixed ES8311 full-duplex audio (analog MIC1 + PGA + ADC digital volume +
     DC blocker + Core 0 PSRAM 256 KB speaker playback ring buffer).
   - 100% USB-Serial Voice & AI Bridge @ 921600 baud (zero Wi-Fi required!):
       * Hold UP (>=450 ms) -> Push-to-Talk voice capture (streams G.711 u-law
         over NDJSON to host STT -> Ollama/Hermes/AGY -> Kokoro TTS back to
         shield speaker + 320x240 caption!).
       * Press UP + DOWN together -> toggle Hands-Free Auto-Listen (VAD).
       * Short UP -> next visual field | Short DOWN -> next glyph ramp
       * Long DOWN (>=650 ms) -> next phosphor color tube.
   - LatticeCore audio reactivity wired to BOTH room mic & AI speaking voice
     (feeds g_P.kSeg so `audioReactive` & `sigil` bloom in real time).
   - Persistent NVS settings (`Preferences`) across reboots.
   - Full NDJSON command surface (`ping`, `clear`, `status`, `field`, `ramp`,
     `tube`, `sobel`, `react`, `paused`, `vol`, `mic_gain`, `sfx`, `say`,
     `reply`, `chip`, `mode`, `rec`, `rec_stop`, `vad`, `scan`, `spawn`,
     `diag`, `spk_start`, `spk`, `spk_end`, `csi`).
   - Opt-in WiFi CSI (`{"csi":1}` / `{"csi":0}`), off at boot, not saved in NVS.
   ========================================================================== */
#define LATTICE_FAST_FLOAT 1
#include <Arduino.h>
#include <Preferences.h>
#include "bot_config.h"
#include "AudioCodecUl.h"
#include "LatticeCore.h"
#include "PanelGFX.h"
#include "PanelDraw.h"
#include "AudioDuplex.h"
#include "ZothLink.h"
#include "SurveyScan.h"

static const int COLS = LATTICE_COLS;
static const int ROWS = 24;

static const char* SPAWN_TASK = "Reply with exactly: ZOTH SPAWN OK";

BotState      g_bot;
MicState      g_mic;
Preferences   g_prefs;

LGFX_Bot      tft;
LGFX_Sprite   canvas(&tft);
AudioDuplex   audio;
ZothLink      zlink;

static lattice::lum_t  g_lum[COLS * 24];
static lattice::FParams g_P;
static uint8_t         g_diffScratch[COLS * 24];

static char     g_ipBuf[24];
static char     g_capBuf[240];
static char     g_chipBuf[48] = ">ZOTH USB";
static uint16_t g_chipCol     = panel::C_CYAN;
static char     g_clockBuf[16] = "";
static bool     g_timerActive  = false;
static uint32_t g_timerEndMs   = 0;
static uint32_t g_capSetMs     = 0;

static uint32_t g_t0 = 0;
static uint32_t g_lastFrame = 0;
static uint32_t g_lastAgentPoll = 0;
static bool     g_audioOk = false;

static float    g_fps = 0.0f;
static float    g_meterPeak = 0.0f;

/* ---- USB Voice Recording & Playback State -------------------------------- */
static bool     g_recording     = false;
static bool     g_recFromButton = false;
static bool     g_recFromVad    = false;
static uint32_t g_recStartMs    = 0;
static uint32_t g_recMaxMs      = VOICE_MAX_MS;
static uint32_t g_recLastVoiceMs= 0;
static uint32_t g_recSamples    = 0;
static uint32_t g_recSeq        = 0;
static uint32_t g_vadSpeechSince= 0;
static bool     g_spkStreamOpen = false;
static uint32_t g_spkRxChunks   = 0;
static uint32_t g_spkRxBad      = 0;
static uint32_t g_spkRxSamples  = 0;
static uint32_t g_thinkStartMs  = 0;

/* v3.1 Live Audio Monitor (phone listen-in), HD/Fast TFT Mirror & Stealth Blackout */
static bool     g_monitorOn     = false;
static bool     g_monPassive    = false;  /* true = silent listen-in (suppress VAD auto-wake) */
static bool     g_mirrorOn      = false;
static bool     g_mirrorHd      = true;   /* true = pixel-perfect 320x240 HD; false = smart 160x120 */
static bool     g_stealthMode   = false;  /* true = physical TFT dark while mirror & audio stay live */
static uint32_t g_lastMirrorMs  = 0;
static uint32_t g_mirrorEveryMs = 340;    /* ~3 FPS fast, ~2 FPS HD */
static uint8_t* g_fbRleBuf      = nullptr;
static char*    g_fbB64Buf      = nullptr;

/* v3.2 Live 16 kHz Oscilloscope Waveform + 16-Band Goertzel Spectrum state */
static int8_t   g_scopeWave[128]  = {0};
static uint8_t  g_specBands[16]   = {0};
static uint8_t  g_specPeaks[16]   = {0};
static float    g_chipTempC       = 40.0f;
static uint32_t g_lastTempMs      = 0;

static void updateScopeDsp(const int16_t* samples, size_t n) {
  if (!samples || n < 128) return;
  /* Downsample waveform to 128 points with sensitive ambient display auto-gain */
  int32_t pk = 140;
  for (size_t i = 0; i < n; i++) {
    int32_t a = samples[i] < 0 ? -samples[i] : samples[i];
    if (a > pk) pk = a;
  }
  float scale = 118.0f / (float)pk;
  if (scale > 0.14f) scale = 0.14f; /* breathes nicely in quiet rooms without saturating */
  for (int i = 0; i < 128; i++) {
    size_t idx = (size_t)((i * (int)n) / 128);
    float v = (float)samples[idx] * scale;
    if (v > 127.0f) v = 127.0f;
    else if (v < -127.0f) v = -127.0f;
    g_scopeWave[i] = (int8_t)v;
  }

  /* 16 log-spaced Goertzel spectrum bins (250 Hz .. 7500 Hz @ 16 kHz)
     Active on both Scope HUD and Desk Clock HUD (ambient equalizer horizon). */
  if (g_bot.hudMode != panel::HUD_SCOPE && g_bot.hudMode != panel::HUD_CLOCK) return;
  static const float FREQS[16] = {
    250.0f, 340.0f, 460.0f, 620.0f, 820.0f, 1080.0f, 1420.0f, 1850.0f,
    2400.0f, 3050.0f, 3800.0f, 4600.0f, 5400.0f, 6100.0f, 6800.0f, 7500.0f
  };
  static float coeffs[16];
  static bool initDone = false;
  if (!initDone) {
    initDone = true;
    for (int b = 0; b < 16; b++) {
      coeffs[b] = 2.0f * cosf(6.2831853f * FREQS[b] / 16000.0f);
    }
  }
  const int N = (n >= 128) ? 128 : (int)n;
  for (int b = 0; b < 16; b++) {
    float c = coeffs[b];
    float q1 = 0.0f, q2 = 0.0f;
    for (int i = 0; i < N; i++) {
      float x = (float)samples[i] * (1.0f / 32768.0f);
      float q0 = c * q1 - q2 + x;
      q2 = q1;
      q1 = q0;
    }
    float pwr = q1 * q1 + q2 * q2 - q1 * q2 * c;
    if (pwr < 0.0f) pwr = 0.0f;
    float mag = sqrtf(pwr) / (float)N;
    /* Progressive high-frequency perceptual tilt + boosted log curve so all 16 bands breathe */
    float tiltGain = 540.0f + (float)b * 90.0f;
    float norm = log1pf(mag * tiltGain) * 0.62f;
    if (norm > 1.0f) norm = 1.0f;
    uint8_t target = (uint8_t)(norm * 255.0f);
    uint8_t cur = g_specBands[b];
    g_specBands[b] = (target > cur)
                       ? (uint8_t)((cur + target * 3) / 4)
                       : (uint8_t)((cur * 4 + target) / 5);
    if (g_specBands[b] >= g_specPeaks[b]) g_specPeaks[b] = g_specBands[b];
    else if (g_specPeaks[b] > 3)          g_specPeaks[b] -= 3;
    else                                  g_specPeaks[b] = 0;
  }
}

/* Circular 0.70 s PSRAM pre-roll ring so Hands-Free VAD never clips word #1 */
static int16_t* g_preRoll       = nullptr;
static size_t   g_preHead       = 0;
static size_t   g_preFill       = 0;

static int16_t  g_micBlk[320];       /* 20 ms @ 16 kHz */
static uint8_t  g_ulawBlk[320];
static char     g_b64Blk[480];
static uint8_t  g_spkDecBuf[1024];   /* up to 512 int16 PCM samples per chunk */
static uint32_t g_lastMic = 0;
static uint32_t g_lastLevelEmit = 0;
static float    g_agcPeak = 0.045f;
static float    g_noiseFloor = 0.0050f;

/* Serial line accumulation buffer (2048 bytes for 16-bit PCM base64 chunks) */
static char     g_serLine[2048];
static size_t   g_serLen = 0;

/* Forward declarations */
static void emitFace();
static void emitStatus();
static void renderChromeOnly();
static void startRecording(uint32_t maxMs, bool fromButton, bool fromVad = false);
static void stopRecording(const char* reason);
static void markDirty();
static void emitFramebufferRle(bool fullRes = false);
static void pushCanvasToTft();

#include "MenuApp.h"

/* ----------------------------------------------------- physical TFT push --*/
static void pushCanvasToTft() {
  if (g_stealthMode || g_bot.brightness == 0) return;
  if (g_bot.brightness >= 99) {
    canvas.pushSprite(0, 0);
    return;
  }
  const uint16_t* fb = (const uint16_t*)canvas.getBuffer();
  if (!fb) { canvas.pushSprite(0, 0); return; }
  const uint32_t scale = ((uint32_t)g_bot.brightness * 256U) / 100U;
  uint16_t rowBuf[SCR_W];
  tft.startWrite();
  for (int y = 0; y < SCR_H; y++) {
    const uint16_t* src = fb + y * SCR_W;
    for (int x = 0; x < SCR_W; x++) {
      uint16_t p = src[x];
      if (!p) { rowBuf[x] = 0; continue; }
      uint16_t sw = (uint16_t)((p >> 8) | (p << 8));
      uint32_t r = (((sw >> 11) & 0x1F) * scale) >> 8;
      uint32_t g = (((sw >> 5)  & 0x3F) * scale) >> 8;
      uint32_t b = ((sw & 0x1F) * scale) >> 8;
      rowBuf[x] = (uint16_t)((r << 11) | (g << 5) | b);
    }
    tft.pushImage(0, y, SCR_W, 1, rowBuf);
  }
  tft.endWrite();
}

/* --------------------------------------------------------------- prefs -----*/
static void loadPrefs() {
  if (!g_prefs.begin("zothbot", false)) return;
  g_bot.fieldIdx = g_prefs.getInt("field", 0) % lattice::fields::NFIELDS;
  g_bot.rampIdx  = g_prefs.getInt("ramp", 0)  % lattice::NRAMPS;
  g_bot.tubeIdx  = g_prefs.getInt("tube", 0)  % lattice::NTUBES;
  g_bot.sobel    = g_prefs.getBool("sobel", true);
  g_mic.react    = g_prefs.getBool("react", true);
  g_bot.volume     = (uint8_t)g_prefs.getUChar("vol", 75);
  g_bot.micGain    = (uint8_t)g_prefs.getUChar("mgain", AUDIO_ADC_VOL_DEFAULT);
  g_bot.hudMode    = (uint8_t)(g_prefs.getUChar("hud", 0) % panel::NHUDS);
  g_bot.brightness = (uint8_t)g_prefs.getUChar("bright", 100);
  if (g_bot.brightness > 100) g_bot.brightness = 100;
  /* v2.2 key "vad2" defaults to true so hands-free voice works out of the box */
  g_bot.vadAuto  = g_prefs.getBool("vad2", true);
  g_bot.vadSens  = (uint8_t)g_prefs.getUChar("vads", 11);
  if (g_bot.vadSens < 6 || g_bot.vadSens > 40) g_bot.vadSens = 11;
  g_prefs.end();
}

static void savePrefsIfDirty() {
  if (!g_bot.dirtyPrefs) return;
  if (millis() - g_bot.dirtyPrefsAt < 1800) return;  /* debounce NVS writes */
  g_bot.dirtyPrefs = false;
  if (!g_prefs.begin("zothbot", false)) return;
  g_prefs.putInt("field", g_bot.fieldIdx);
  g_prefs.putInt("ramp",  g_bot.rampIdx);
  g_prefs.putInt("tube",  g_bot.tubeIdx);
  g_prefs.putBool("sobel", g_bot.sobel);
  g_prefs.putBool("react", g_mic.react);
  g_prefs.putUChar("vol", g_bot.volume);
  g_prefs.putUChar("mgain", g_bot.micGain);
  g_prefs.putUChar("hud", g_bot.hudMode);
  g_prefs.putUChar("bright", g_bot.brightness);
  g_prefs.putBool("vad2", g_bot.vadAuto);
  g_prefs.putUChar("vads", g_bot.vadSens);
  g_prefs.end();
}

static void markDirty() {
  g_bot.dirtyPrefs = true;
  g_bot.dirtyPrefsAt = millis();
  g_bot.forceRedraw = true;
}

/* --------------------------------------------------------------- pre-roll --*/
static void preRollPush(const int16_t* samples, size_t n) {
  if (!g_preRoll || !n) return;
  for (size_t i = 0; i < n; i++) {
    g_preRoll[g_preHead] = samples[i];
    g_preHead = (g_preHead + 1) % VOICE_PREROLL_SAMPLES;
    if (g_preFill < VOICE_PREROLL_SAMPLES) g_preFill++;
  }
}

static void preRollFlushToSerial() {
  if (!g_preRoll || g_preFill < 320) { g_preFill = 0; return; }
  /* Emit the most recent pre-roll samples (oldest -> newest) in 320-sample chunks */
  size_t start = (g_preHead + VOICE_PREROLL_SAMPLES - g_preFill) % VOICE_PREROLL_SAMPLES;
  size_t rem = g_preFill;
  while (rem >= 320) {
    for (size_t i = 0; i < 320; i++) {
      int16_t s = g_preRoll[(start + i) % VOICE_PREROLL_SAMPLES];
      g_ulawBlk[i] = audiocodec::ulawEncodeSample(s);
    }
    audiocodec::b64Encode(g_ulawBlk, 320, g_b64Blk, sizeof(g_b64Blk));
    Serial.printf("{\"type\":\"mic_data\",\"seq\":%u,\"b64\":\"%s\"}\n",
                  (unsigned)g_recSeq++, g_b64Blk);
    g_recSamples += 320;
    start = (start + 320) % VOICE_PREROLL_SAMPLES;
    rem -= 320;
  }
  g_preFill = 0;
}

/* --------------------------------------------------------------- voice rec -*/
static void startRecording(uint32_t maxMs, bool fromButton, bool fromVad) {
  if (!g_audioOk || g_recording) return;
  audio.clearPlayback();
  g_spkStreamOpen = false;

  if (!fromVad) {
    /* Manual PTT / Web button: crisp listen cue, then clear cue tail */
    audio.playSfx("listen");
    delay(150);
    audio.flushRx();
    g_preFill = 0;
  }

  g_recording      = true;
  g_recFromButton  = fromButton;
  g_recFromVad     = fromVad;
  g_recStartMs     = millis();
  g_recLastVoiceMs = g_recStartMs;
  g_recMaxMs       = (maxMs < 1000) ? 1000 : (maxMs > VOICE_MAX_MS ? VOICE_MAX_MS : maxMs);
  g_recSamples     = 0;
  g_recSeq         = 0;
  g_bot.mode       = panel::MODE_LISTEN;
  g_bot.lastReply  = "";
  g_bot.lastSaid   = "";

  const char* trig = fromButton ? "ptt" : (fromVad ? "vad" : "web");
  Serial.printf("{\"type\":\"mic_start\",\"sr\":%d,\"codec\":\"ulaw\",\"max_ms\":%u,\"trigger\":\"%s\"}\n",
                AUDIO_SAMPLE_RATE, (unsigned)g_recMaxMs, trig);

  /* Immediately flash cyan *LISTEN HUD so user sees instant confirmation! */
  renderChromeOnly();

  if (fromVad) {
    /* Flush 0.70 s pre-roll right away so the very first spoken word is intact! */
    preRollFlushToSerial();
  }
}

static void stopRecording(const char* reason) {
  if (!g_recording) return;
  const char* trig = g_recFromButton ? "ptt" : (g_recFromVad ? "vad" : "web");
  g_recording     = false;
  g_recFromButton = false;
  g_recFromVad    = false;
  g_preFill       = 0;
  g_bot.mode      = panel::MODE_THINK;
  g_thinkStartMs  = millis();
  if (strcmp(reason, "cancelled") != 0) audio.playSfx("think");
  Serial.printf("{\"type\":\"mic_end\",\"samples\":%u,\"chunks\":%u,\"reason\":\"%s\",\"trigger\":\"%s\"}\n",
                (unsigned)g_recSamples, (unsigned)g_recSeq, reason, trig);
}

/* --------------------------------------------------------------- listening -*/
static void listenTick() {
  if (!g_audioOk) return;
  uint32_t now = millis();
  if (g_recording) {
    /* Lossless 16 kHz capture loop: drain all queued DMA chunks (up to 4x 20ms)
       so zero audio samples are ever dropped during TFT refreshes. */
    for (int burst = 0; burst < 4 && g_recording; burst++) {
      size_t got = audio.capture(g_micBlk, 320, burst == 0 ? 25 : 2);
      if (got < 64) break;

      double acc = 0.0;
      int    zc  = 0;
      int16_t prev = g_micBlk[0];
      for (size_t i = 0; i < got; i++) {
        int32_t s = g_micBlk[i];
        acc += (double)s * (double)s;
        if ((s >= 0) != (prev >= 0)) zc++;
        prev = (int16_t)s;
        g_ulawBlk[i] = audiocodec::ulawEncodeSample(g_micBlk[i]);
      }
      float rms = sqrtf((float)(acc / (double)got)) / 32768.0f;
      g_mic.rms = rms;
      g_mic.zcr = (float)zc / (float)got;

      float excess = rms - (g_noiseFloor * 1.25f);
      if (excess < 0.0f) excess = 0.0f;
      if (excess > g_agcPeak) g_agcPeak = excess;
      else                    g_agcPeak *= 0.996f;
      if (g_agcPeak < 0.035f) g_agcPeak = 0.035f;
      float norm = excess / g_agcPeak;
      if (norm > 1.0f) norm = 1.0f;
      g_mic.level += (norm - g_mic.level) * ((norm > g_mic.level) ? 0.55f : 0.15f);
      if (g_mic.level > g_meterPeak) g_meterPeak = g_mic.level;
      else                           g_meterPeak *= 0.95f;

      audiocodec::b64Encode(g_ulawBlk, got, g_b64Blk, sizeof(g_b64Blk));
      Serial.printf("{\"type\":\"mic_data\",\"seq\":%u,\"b64\":\"%s\"}\n",
                    (unsigned)g_recSeq++, g_b64Blk);
      g_recSamples += (uint32_t)got;

      const float recVoiceCut = fmaxf(0.0085f, g_noiseFloor * 2.1f);
      if (rms >= recVoiceCut) g_recLastVoiceMs = millis();

      uint32_t elapsed = millis() - g_recStartMs;
      if (elapsed >= g_recMaxMs) {
        stopRecording("max_ms");
        break;
      } else if (!g_recFromButton && elapsed >= VOICE_MIN_MS &&
                 (millis() - g_recLastVoiceMs) >= VOICE_SILENCE_END_MS) {
        stopRecording("silence");
        break;
      }
    }
    return;
  }

  /* Non-blocking lossless idle DMA drain: pull ALL queued 256-sample chunks
     (takes <0.4 ms from RAM DMA) so the 0.70 s pre-roll is 100% continuous
     16 kHz audio with zero gaps and zero FPS stall! */
  if (now - g_lastMic < 12) return;
  g_lastMic = now;

  g_mic.speaking = zlink.saying();
  const bool inCooldown = (now - audio.lastSpokeMs()) < VOICE_SPEAK_COOLDOWN_MS;
  if (g_mic.speaking || inCooldown) g_preFill = 0;

  float peakBlkRms = 0.0f;
  float lastZcr = 0.0f;
  bool anyGot = false;
  for (int b = 0; b < 8; b++) {
    size_t got = audio.capture(g_micBlk, 256, 2);
    if (got < 64) break;
    anyGot = true;
    if (!g_mic.speaking && !inCooldown) {
      preRollPush(g_micBlk, got);
    }
    if (b == 0) updateScopeDsp(g_micBlk, got);
    if (g_monitorOn) {
      for (size_t i = 0; i < got; i++) {
        g_ulawBlk[i] = audiocodec::ulawEncodeSample(g_micBlk[i]);
      }
      audiocodec::b64Encode(g_ulawBlk, got, g_b64Blk, sizeof(g_b64Blk));
      Serial.printf("{\"type\":\"m\",\"d\":\"%s\"}\n", g_b64Blk);
    }
    double acc = 0.0;
    int zc = 0;
    int16_t prev = g_micBlk[0];
    for (size_t i = 0; i < got; i++) {
      int32_t s = g_micBlk[i];
      acc += (double)s * (double)s;
      if ((s >= 0) != (prev >= 0)) zc++;
      prev = (int16_t)s;
    }
    float bRms = sqrtf((float)(acc / (double)got)) / 32768.0f;
    float bZcr = (float)zc / (float)got;
    if (bRms >= peakBlkRms) {
      peakBlkRms = bRms;
      lastZcr = bZcr;
    }
  }
  if (!anyGot) return;

  float rms = peakBlkRms;
  float zcr = lastZcr;
  g_mic.rms = rms;
  g_mic.zcr = zcr;

  /* Adaptive room noise-floor calibration */
  if (!g_mic.speaking && !inCooldown && rms > 0.0004f) {
    if (rms < g_noiseFloor) {
      g_noiseFloor = g_noiseFloor * 0.90f + rms * 0.10f;
    } else if (rms < g_noiseFloor * 1.70f) {
      g_noiseFloor = g_noiseFloor * 0.965f + rms * 0.035f;
    }
    if (g_noiseFloor < 0.0020f) g_noiseFloor = 0.0020f;
    if (g_noiseFloor > 0.035f)  g_noiseFloor = 0.035f;
  }
  g_mic.floor = g_noiseFloor;

  float excess = rms - (g_noiseFloor * 1.30f);
  if (excess < 0.0f) excess = 0.0f;

  if (excess > g_agcPeak) g_agcPeak = excess;
  else                    g_agcPeak *= 0.995f;
  if (g_agcPeak < 0.025f) g_agcPeak = 0.025f;

  float norm = excess / g_agcPeak;
  if (norm > 1.0f) norm = 1.0f;

  float k = (norm > g_mic.level) ? 0.55f : 0.12f;
  g_mic.level += (norm - g_mic.level) * k;

  /* Active display VU level: follows AI's own voice when speaking, else mic! */
  float activeLevel = g_mic.speaking ? audio.speakLevel() : g_mic.level;
  if (activeLevel > g_meterPeak) g_meterPeak = activeLevel;
  else                           g_meterPeak *= 0.962f;

  const float silenceCut = fmaxf(0.0075f, g_noiseFloor * 1.75f);
  const float speechCut  = fmaxf(0.0110f, g_noiseFloor * 2.50f);
  const float loudCut    = fmaxf(0.14f,   g_noiseFloor * 14.0f);

  uint8_t st;
  if      (rms < silenceCut)                st = 0;
  else if (rms > loudCut)                   st = 3;
  else if (rms >= speechCut && zcr < 0.36f) st = 2;
  else                                      st = 1;

  if (st >= 2) { g_mic.state = st; g_mic.lastHeard = now; }
  else if (now - g_mic.lastHeard > 350) g_mic.state = st;

  /* --- Hands-Free Auto-Listen (VAD trigger with 0.70 s zero-clip pre-roll!) */
  if (g_bot.vadAuto && !(g_monitorOn && g_monPassive) && g_bot.mode == panel::MODE_IDLE && !g_mic.speaking && !inCooldown) {
    const float sensThresh = (float)g_bot.vadSens * 0.001f;
    const float vadCut = fmaxf(sensThresh, g_noiseFloor * 3.1f);
    if (rms >= vadCut && zcr < 0.36f) {
      if (!g_vadSpeechSince) g_vadSpeechSince = now;
      else if (now - g_vadSpeechSince >= 130) {
        g_vadSpeechSince = 0;
        startRecording(6500, false, true);
        return;
      }
    } else {
      g_vadSpeechSince = 0;
    }
  } else {
    g_vadSpeechSince = 0;
  }

  /* Update speaking/thinking timeouts cleanly */
  if (g_bot.mode == panel::MODE_SPEAK && !g_spkStreamOpen && !audio.isSpeaking()) {
    g_bot.mode = panel::MODE_IDLE;
  } else if (g_bot.mode == panel::MODE_THINK && (now - g_thinkStartMs > 25000)) {
    g_bot.mode = panel::MODE_IDLE;
  }

  if (now - g_lastLevelEmit > 250) {
    g_lastLevelEmit = now;
    zlink.emitLevel();
  }
}

/* Fast chrome-only refresh during active 16 kHz mic streaming so Core 1 never
   drops I2S DMA frames while still animating the cyan VU meter & LISTENING HUD. */
static void renderChromeOnly() {
  canvas.fillRect(0, 0, SCR_W, panel::UI_VIEW_Y, panel::C_BLACK);
  canvas.fillRect(0, panel::UI_VIEW_RULE_Y, SCR_W, SCR_H - panel::UI_VIEW_RULE_Y, panel::C_BLACK);

  const lattice::Ramp&    ramp = lattice::RAMPS[g_bot.rampIdx];
  const lattice::Palette& tube = lattice::TUBES[g_bot.tubeIdx];

  panel::UIState u = {};
  u.field   = lattice::fields::FIELD_IDS[g_bot.fieldIdx];
  u.ramp    = ramp.id;
  u.tube    = tube.id;
  u.mode    = g_bot.mode;
  u.vadAuto = g_bot.vadAuto;
  zlink.ip().toCharArray(g_ipBuf, sizeof(g_ipBuf));
  u.ip      = g_ipBuf;
  u.state   = g_mic.state;
  u.react   = g_mic.react;
  const bool speakingNow = (g_bot.mode == panel::MODE_SPEAK) || g_spkStreamOpen || audio.isSpeaking();
  u.level   = speakingNow ? audio.speakLevel() : g_mic.level;
  u.rms     = speakingNow ? audio.speakLevel() : g_mic.rms;
  u.zcr     = g_mic.zcr;
  u.peak    = g_meterPeak;
  u.fps     = g_fps;
  u.tubeColor = panel::rgb565(tube.r, tube.g, tube.b);
  if (g_recording) {
    u.caption = "SPEAK NOW (LISTENING 16KHZ)";
    u.captionIsReply = false;
  } else {
    String s = g_bot.lastReply.length() ? g_bot.lastReply : g_bot.lastSaid;
    u.captionIsReply = (g_bot.lastReply.length() > 0);
    if (s.length()) s.toCharArray(g_capBuf, sizeof(g_capBuf)); else g_capBuf[0] = 0;
    u.caption = g_capBuf;
  }
  u.agent      = g_chipBuf;
  u.agentColor = g_chipCol;
  u.clockStr   = g_clockBuf;
  if (g_timerActive) {
    int32_t rem = (int32_t)(g_timerEndMs - millis());
    if (rem <= 0) { g_timerActive = false; u.timerSec = 0; }
    else          { u.timerSec = (rem + 999) / 1000; }
  }
  u.captionPage = (int)(((millis() - g_capSetMs) / 2800UL) & 1UL);
  u.monitorOn   = g_monitorOn;
  u.monitorPassive = g_monPassive;

  panel::drawChrome(canvas, u);
  pushCanvasToTft();
}

/* Ultra-fast (<0.8 ms, zero PSRAM) direct TFT VU bar update while streaming
   lossless 16-bit PCM over USB so SPI never contends with UART0 RX! */
static void drawVuBarDirect() {
  if (g_stealthMode || g_bot.brightness == 0) return;
  float lvl = audio.speakLevel();
  if (lvl > g_meterPeak) g_meterPeak = lvl;
  else                   g_meterPeak *= 0.94f;
  int lit = (int)(lvl * panel::UI_NSEG + 0.5f);
  if (lit < 0) lit = 0; if (lit > panel::UI_NSEG) lit = panel::UI_NSEG;
  int peakSeg = (int)(g_meterPeak * panel::UI_NSEG + 0.5f);
  if (peakSeg < 0) peakSeg = 0; if (peakSeg >= panel::UI_NSEG) peakSeg = panel::UI_NSEG - 1;
  tft.startWrite();
  for (int i = 0; i < panel::UI_NSEG; i++) {
    int sx = panel::UI_SEG_X0 + i * panel::UI_SEG_PITCH;
    uint16_t col = panel::C_DIM;
    if (i < lit) {
      float f = (float)i / (float)(panel::UI_NSEG - 1);
      col = (f > 0.90f) ? panel::C_HOT : (f > 0.72f ? panel::C_ORANGE : panel::C_GREEN);
    } else if (i == peakSeg && g_meterPeak > 0.02f) {
      col = panel::C_HOT;
    }
    tft.fillRect(sx, panel::UI_METER_Y, panel::UI_SEG_PITCH - 1, panel::UI_METER_H, col);
  }
  tft.endWrite();
}

/* --------------------------------------------------------------- rendering -*/
static void renderFrame(float t) {
  canvas.fillScreen(panel::C_BLACK);

  const bool speakingNow = audio.isSpeaking() || g_spkStreamOpen;
  const float activeAudio = speakingNow
                              ? audio.speakLevel()
                              : (g_mic.react ? g_mic.level : 0.0f);

  /* Drive LatticeCore field dynamics (audioReactive bloom & sigil energy)! */
  g_P.kSeg = (lattice::lreal)activeAudio;
  float animT = (g_bot.mode == panel::MODE_THINK) ? (t * 1.9f) : t;

  const lattice::Ramp&    ramp = lattice::RAMPS[g_bot.rampIdx];
  const lattice::Palette& tube = lattice::TUBES[g_bot.tubeIdx];

  int tr = (int)tube.r, tg = (int)tube.g, tb = (int)tube.b;
  if (tr + tg + tb < 240) { tr += 60; tg += 60; tb += 60; }
  if (tr > 255) tr = 255;
  if (tg > 255) tg = 255;
  if (tb > 255) tb = 255;
  uint16_t tubeCol = panel::rgb565(tr, tg, tb);

  int activeTimerSec = 0;
  if (g_timerActive) {
    int32_t rem = (int32_t)(g_timerEndMs - millis());
    if (rem <= 0) { g_timerActive = false; activeTimerSec = 0; }
    else          { activeTimerSec = (rem + 999) / 1000; }
  }

  /* Update ESP32-S3 die temperature every 3s (cheap internal sensor read) */
  uint32_t nowMs = millis();
  if (nowMs - g_lastTempMs >= 3000 || g_lastTempMs == 0) {
    g_lastTempMs = nowMs;
    g_chipTempC = temperatureRead();
  }

  zlink.ip().toCharArray(g_ipBuf, sizeof(g_ipBuf));

  if (g_bot.hudMode == panel::HUD_SCOPE) {
    panel::drawScopeHud(canvas, g_scopeWave, g_specBands, g_specPeaks,
                        g_mic.rms, g_mic.floor, g_mic.zcr,
                        audio.micGain(), g_bot.vadSens, tubeCol);
  } else if (g_bot.hudMode == panel::HUD_COCKPIT) {
    panel::CockpitData cd = {};
    cd.vol = g_bot.volume;
    cd.micGain = audio.micGain();
    cd.vadSens = g_bot.vadSens;
    cd.brightness = g_bot.brightness;
    cd.vadAuto = g_bot.vadAuto;
    cd.muted = audio.muted();
    cd.monitorOn = g_monitorOn;
    cd.monitorPassive = g_monPassive;
    cd.stealth = g_stealthMode;
    cd.hdMirror = g_mirrorHd;
    cd.rms = g_mic.rms;
    cd.floorVal = g_mic.floor;
    cd.tempC = g_chipTempC;
    cd.fps = g_fps;
    cd.uptimeS = nowMs / 1000UL;
    cd.freeHeap = ESP.getFreeHeap();
    cd.freePsram = ESP.getFreePsram();
    cd.underruns = audio.underruns();
    cd.es7210Addr = audio.es7210Addr();
    cd.wifiCount = survey::wifiCount;
    cd.bleCount = survey::bleCount;
    cd.timerSec = activeTimerSec;
    cd.persona = menuapp::personaIdStr();
    cd.voiceMode = menuapp::voiceModeStr();
    cd.hostStats = menuapp::hostStatsStr();
    cd.ip = g_ipBuf;
    panel::drawCockpitHud(canvas, cd, tubeCol);
  } else if (g_bot.hudMode == panel::HUD_CLOCK) {
    panel::drawClockHud(canvas, g_clockBuf, activeTimerSec,
                        menuapp::personaIdStr(), menuapp::hostStatsStr(),
                        activeAudio, g_monitorOn, g_monPassive, tubeCol, g_specBands);
  } else {
    lattice::sampleField(lattice::fields::FIELD_IDS[g_bot.fieldIdx],
                         COLS, ROWS, (lattice::lreal)animT, LATTICE_ASPECT, g_P, g_lum);
    const float gain = 1.0f + activeAudio * 1.35f;
    panel::drawLattice(canvas, g_lum, COLS, ROWS, g_bot.rampIdx,
                       (uint8_t)tube.r, (uint8_t)tube.g, (uint8_t)tube.b,
                       gain, activeAudio, g_bot.sobel,
                       0, panel::UI_VIEW_Y, SCR_W, panel::UI_VIEW_H,
                       g_diffScratch);
  }

  panel::UIState u = {};
  u.field   = (g_bot.hudMode == panel::HUD_LATTICE)
                ? lattice::fields::FIELD_IDS[g_bot.fieldIdx]
                : panel::hudNameFor(g_bot.hudMode);
  u.ramp    = (g_bot.hudMode == panel::HUD_LATTICE) ? ramp.id : "hud";
  u.tube    = tube.id;
  u.mode    = g_bot.mode;
  u.vadAuto = g_bot.vadAuto;
  u.ip      = g_ipBuf;

  u.state = g_mic.state;
  u.react = g_mic.react;
  u.level = activeAudio;
  u.rms   = speakingNow ? activeAudio : g_mic.rms;
  u.zcr   = g_mic.zcr;
  u.peak  = g_meterPeak;
  u.fps   = g_fps;
  u.tubeColor = tubeCol;

  String s = g_bot.lastReply.length() ? g_bot.lastReply : g_bot.lastSaid;
  u.captionIsReply = (g_bot.lastReply.length() > 0);
  if (s.length()) s.toCharArray(g_capBuf, sizeof(g_capBuf)); else g_capBuf[0] = 0;
  u.caption = g_capBuf;

  u.agent      = g_chipBuf;
  u.agentColor = g_chipCol;
  u.clockStr   = g_clockBuf;
  u.timerSec   = activeTimerSec;
  u.captionPage = (int)(((millis() - g_capSetMs) / 2800UL) & 1UL);
  u.monitorOn   = g_monitorOn;
  u.monitorPassive = g_monPassive;

  panel::drawChrome(canvas, u);
  pushCanvasToTft();
}

/* v3.1 Real-Time Dual-Resolution RGB332 PackBits-RLE Framebuffer Capture
   straight from the 16-bit PSRAM TFT sprite:
     fullRes=true  -> Native 320x240 HD (razor-sharp 5x7 font & menus)
     fullRes=false -> Smart 160x120 2x2 max-luma (preserves 1px font strokes) */
static inline uint8_t rgb565ToRgb332(uint16_t p) {
  /* LovyanGFX 16-bit PSRAM sprite stores big-endian RGB565 bytes */
  uint16_t sw = (uint16_t)((p >> 8) | (p << 8));
  uint8_t r = (uint8_t)((sw >> 11) & 0x1F);
  uint8_t g = (uint8_t)((sw >> 5)  & 0x3F);
  uint8_t b = (uint8_t)(sw & 0x1F);
  return (uint8_t)(((r >> 2) << 5) | ((g >> 3) << 2) | (b >> 3));
}

static inline uint8_t sampleBlock2x2Rgb332(const uint16_t* fb, int x, int y) {
  const int r0 = (y * 2) * SCR_W + (x * 2);
  const int r1 = r0 + SCR_W;
  uint16_t p0 = fb[r0], p1 = fb[r0 + 1], p2 = fb[r1], p3 = fb[r1 + 1];
  if ((p0 | p1 | p2 | p3) == 0) return 0;
  uint16_t best = p0;
  int bestL = -1;
  uint16_t arr[4] = {p0, p1, p2, p3};
  for (int k = 0; k < 4; k++) {
    uint16_t sw = (uint16_t)((arr[k] >> 8) | (arr[k] << 8));
    int l = ((sw >> 11) & 0x1F) * 3 + ((sw >> 5) & 0x3F) * 4 + (sw & 0x1F);
    if (l > bestL) { bestL = l; best = arr[k]; }
  }
  return rgb565ToRgb332(best);
}

static void emitFramebufferRle(bool fullRes) {
  const uint16_t* fb = (const uint16_t*)canvas.getBuffer();
  if (!fb || !g_fbRleBuf || !g_fbB64Buf) return;

  const int W = fullRes ? SCR_W : (SCR_W / 2);   /* 320 or 160 */
  const int H = fullRes ? SCR_H : (SCR_H / 2);   /* 240 or 120 */
  const int N = W * H;
  size_t outLen = 0;
  const size_t maxRle = 81000;

  auto pixAt = [fb, fullRes, W](int linearIdx) -> uint8_t {
    if (fullRes) return rgb565ToRgb332(fb[linearIdx]);
    int y = linearIdx / W;
    int x = linearIdx - y * W;
    return sampleBlock2x2Rgb332(fb, x, y);
  };

  int idx = 0;
  while (idx < N && outLen + 3 < maxRle) {
    uint8_t v = pixAt(idx);
    int run = 1;
    while (run < 127 && (idx + run) < N) {
      if (pixAt(idx + run) != v) break;
      run++;
    }
    if (run >= 3) {
      g_fbRleBuf[outLen++] = (uint8_t)(0x80 | run);
      g_fbRleBuf[outLen++] = v;
      idx += run;
    } else {
      size_t litHdr = outLen++;
      int lit = 0;
      while (lit < 127 && (idx + lit) < N && outLen + 2 < maxRle) {
        uint8_t vc = pixAt(idx + lit);
        /* Stop literal run if >=3 identical bytes begin ahead */
        if (lit >= 1 && (idx + lit + 2) < N) {
          if (pixAt(idx + lit + 1) == vc && pixAt(idx + lit + 2) == vc) {
            break;
          }
        }
        g_fbRleBuf[outLen++] = vc;
        lit++;
      }
      g_fbRleBuf[litHdr] = (uint8_t)lit;
      idx += lit;
    }
  }

  size_t b64Cap = 110000;
  audiocodec::b64Encode(g_fbRleBuf, outLen, g_fbB64Buf, b64Cap);
  size_t b64Len = strlen(g_fbB64Buf);
  Serial.printf("{\"type\":\"fb\",\"w\":%d,\"h\":%d,\"rle\":\"", W, H);
  Serial.write((const uint8_t*)g_fbB64Buf, b64Len);
  Serial.write("\"}\n", 3);
}

/* ----------------------------------------------------------- agent chip ----*/
static void pollAgents() {
  if (!zlink.canHttpHost()) return;  /* over USB, host pushes {"chip":"..."} directly */
  if (millis() - g_lastAgentPoll < AGENT_POLL_MS) return;
  g_lastAgentPoll = millis();

  zlink.refreshAgent();
  const ZothLink::AgentChip& a = zlink.agent();

  String s = ZothLink::chipText(a);
  if (s.length()) s.toCharArray(g_chipBuf, sizeof(g_chipBuf)); else g_chipBuf[0] = 0;

  if (!a.present)            g_chipCol = a.hostOk ? panel::C_DIM  : panel::C_RED;
  else if (a.state == "run") g_chipCol = panel::C_ORANGE;
  else                       g_chipCol = panel::C_GREEN;
}

/* ------------------------------------------------------------------ input --*/
static bool jsonStr(const String& line, const char* key, String& out) {
  String pat = String("\"") + key + "\"";
  int p = line.indexOf(pat);
  if (p < 0) return false;
  int colon = line.indexOf(':', p + pat.length());
  if (colon < 0) return false;
  int a = line.indexOf('"', colon + 1);
  if (a < 0) return false;
  out = "";
  out.reserve(64);
  for (int i = a + 1; i < (int)line.length(); i++) {
    char c = line[i];
    if (c == '\\' && i + 1 < (int)line.length()) {
      char n = line[++i];
      if (n == 'n') out += ' ';
      else if (n == '"' || n == '\\' || n == '/') out += n;
      else out += n;
    } else if (c == '"') {
      return true;
    } else {
      out += c;
    }
  }
  return false;
}

static bool jsonInt(const String& line, const char* key, int& out) {
  String pat = String("\"") + key + "\"";
  int p = line.indexOf(pat);
  if (p < 0) return false;
  int colon = line.indexOf(':', p + pat.length());
  if (colon < 0) return false;
  String rest = line.substring(colon + 1);
  rest.trim();
  if (!rest.length()) return false;
  if (rest.startsWith("true"))  { out = 1; return true; }
  if (rest.startsWith("false")) { out = 0; return true; }
  out = rest.toInt();
  return true;
}

static uint16_t colorByName(const String& name) {
  if (name == "green")  return panel::C_GREEN;
  if (name == "orange") return panel::C_ORANGE;
  if (name == "red")    return panel::C_RED;
  if (name == "cyan")   return panel::C_CYAN;
  if (name == "hot" || name == "white") return panel::C_HOT;
  return panel::C_MID;
}

static void emitFace() {
  Serial.printf("{\"type\":\"face\",\"hud\":\"%s\",\"bright\":%u,\"field\":\"%s\",\"ramp\":\"%s\",\"tube\":\"%s\","
                "\"sobel\":%s,\"react\":%s,\"paused\":%s,\"vol\":%u,\"mic_gain\":%u,\"vad\":%s,\"vad_thresh\":%u}\n",
                panel::hudNameFor(g_bot.hudMode),
                (unsigned)g_bot.brightness,
                lattice::fields::FIELD_IDS[g_bot.fieldIdx],
                lattice::RAMPS[g_bot.rampIdx].id,
                lattice::TUBES[g_bot.tubeIdx].id,
                g_bot.sobel ? "true" : "false",
                g_mic.react ? "true" : "false",
                g_bot.paused ? "true" : "false",
                (unsigned)g_bot.volume,
                (unsigned)audio.micGain(),
                g_bot.vadAuto ? "true" : "false",
                (unsigned)g_bot.vadSens);
}

static void emitStatus() {
  g_chipTempC = temperatureRead();
  Serial.printf("{\"type\":\"status\",\"app\":\"" BOT_APP_NAME "\",\"ver\":\"" BOT_APP_VERSION
                "\",\"ip\":\"%s\",\"ssid\":\"%s\",\"heap\":%u,\"psram\":%u,\"audio\":%s,"
                "\"es7210\":\"%02X\",\"floor\":%.4f,\"temp_c\":%.1f,\"uptime_s\":%u,\"underruns\":%u,"
                "\"hud\":\"%s\",\"bright\":%u,\"field\":\"%s\",\"ramp\":\"%s\",\"tube\":\"%s\","
                "\"sobel\":%s,\"react\":%s,\"paused\":%s,\"vol\":%u,"
                "\"mic_gain\":%u,\"vad\":%s,\"vad_thresh\":%u,\"mode\":%d,\"fps\":%.1f,"
                "\"mon\":%s,\"mon_passive\":%s,\"mirror\":%s,\"hd\":%s,\"stealth\":%s,\"muted\":%s,"
                "\"menu_open\":%s,\"menu_page\":\"%s\","
                "\"csi\":%s,\"csi_mode\":\"%s\",\"csi_ch\":%u,\"csi_hz\":%u,\"csi_frames\":%u}\n",
                zlink.ip().c_str(), ZothLink::jsonEscape(zlink.wifiSsid()).c_str(),
                (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram(),
                g_audioOk ? "true" : "false",
                (unsigned)audio.es7210Addr(), g_mic.floor, (double)g_chipTempC,
                (unsigned)(millis() / 1000UL), (unsigned)audio.underruns(),
                panel::hudNameFor(g_bot.hudMode), (unsigned)g_bot.brightness,
                lattice::fields::FIELD_IDS[g_bot.fieldIdx],
                lattice::RAMPS[g_bot.rampIdx].id,
                lattice::TUBES[g_bot.tubeIdx].id,
                g_bot.sobel ? "true" : "false",
                g_mic.react ? "true" : "false",
                g_bot.paused ? "true" : "false",
                (unsigned)g_bot.volume,
                (unsigned)audio.micGain(),
                g_bot.vadAuto ? "true" : "false",
                (unsigned)g_bot.vadSens,
                g_bot.mode, g_fps,
                g_monitorOn ? "true" : "false",
                g_monPassive ? "true" : "false",
                g_mirrorOn ? "true" : "false",
                g_mirrorHd ? "true" : "false",
                g_stealthMode ? "true" : "false",
                audio.muted() ? "true" : "false",
                menuapp::isOpen() ? "true" : "false",
                menuapp::pageName(menuapp::currentPage()),
                csi::enabled() ? "true" : "false",
                csi::modeName(),
                (unsigned)csi::channel(),
                (unsigned)csi::hz(),
                (unsigned)csi::frames());
}

static void processSerialLine(const String& line) {
  String val;
  int ival = 0;

  /* ---- Fast-path USB speaker audio stream ------------------------------ */
  /* Lossless 16-bit linear PCM (little-endian int16): {"p":"<b64>","n":320} */
  if (jsonStr(line, "p", val)) {
    int wantSamples = 0;
    bool hasN = jsonInt(line, "n", wantSamples);
    size_t dec = audiocodec::b64Decode(val.c_str(), val.length(), g_spkDecBuf, sizeof(g_spkDecBuf));
    if (hasN && (int)dec != wantSamples * 2) {
      g_spkRxBad++;
      return;
    }
    if (dec >= 2 && (dec & 1) == 0 && g_audioOk) {
      g_bot.mode = panel::MODE_SPEAK;
      audio.queuePcm((const int16_t*)g_spkDecBuf, dec / 2);
      g_spkRxChunks++;
      g_spkRxSamples += (uint32_t)(dec / 2);
    } else {
      g_spkRxBad++;
    }
    return;
  }
  /* Legacy 8-bit u-law chunk (backwards-compatible): {"spk":"<b64>"} */
  if (jsonStr(line, "spk", val)) {
    size_t dec = audiocodec::b64Decode(val.c_str(), val.length(), g_spkDecBuf, sizeof(g_spkDecBuf));
    if (dec > 0 && g_audioOk) {
      g_bot.mode = panel::MODE_SPEAK;
      audio.queueUlaw(g_spkDecBuf, dec);
      g_spkRxChunks++;
      g_spkRxSamples += (uint32_t)dec;
    } else {
      g_spkRxBad++;
    }
    return;
  }
  if (jsonInt(line, "spk_start", ival)) {
    audio.clearPlayback();
    audio.setStreamOpen(true);
    g_spkStreamOpen = true;
    g_spkRxChunks = 0;
    g_spkRxBad = 0;
    g_spkRxSamples = 0;
    g_bot.mode = panel::MODE_SPEAK;
    if (jsonStr(line, "caption", val)) {
      g_bot.lastReply = val;
      g_capSetMs = millis();
      menuapp::pushHistory(false, val);
    }
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonInt(line, "spk_more", ival)) {
    audio.setStreamOpen(true);
    g_spkStreamOpen = true;
    g_bot.mode = panel::MODE_SPEAK;
    if (jsonStr(line, "caption", val)) { g_bot.lastReply = val; g_capSetMs = millis(); }
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonInt(line, "stop_spk", ival)) {
    audio.clearPlayback();
    g_spkStreamOpen = false;
    g_bot.mode = panel::MODE_IDLE;
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonInt(line, "spk_end", ival)) {
    g_spkStreamOpen = false;
    audio.setStreamOpen(false);
    Serial.printf("{\"type\":\"spk_stats\",\"rx_chunks\":%u,\"rx_bad\":%u,\"rx_samples\":%u,\"underruns\":%u,\"peak_buf\":%u}\n",
                  (unsigned)g_spkRxChunks, (unsigned)g_spkRxBad, (unsigned)g_spkRxSamples,
                  (unsigned)audio.underruns(), (unsigned)audio.peakBuf());
    return;
  }

  /* ---- Diagnostics & health -------------------------------------------- */
  if (jsonInt(line, "ping", ival)) {
    Serial.printf("{\"type\":\"pong\",\"app\":\"" BOT_APP_NAME "\",\"ver\":\"" BOT_APP_VERSION
                  "\",\"heap\":%u,\"psram\":%u,\"audio\":%s,\"vol\":%u}\n",
                  (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram(),
                  g_audioOk ? "true" : "false", (unsigned)g_bot.volume);
    return;
  }
  if (jsonInt(line, "status", ival)) { emitStatus(); return; }
  if (jsonStr(line, "diag", val))    {
    if (val == "regs") audio.dumpRegs();
    else audio.diagnose();
    return;
  }
  if (jsonStr(line, "wifi_ssid", val)) {
    String pass = "";
    jsonStr(line, "wifi_pass", pass);
    zlink.setWifiCredentials(val, pass);
    return;
  }
  if (jsonInt(line, "wifi_clear", ival)) {
    zlink.clearWifiCredentials();
    return;
  }

  /* ---- v3.1 Live Audio Monitor, HD TFT Mirror, Stealth & Gesture Remote - */
  if (jsonInt(line, "mon", ival)) {
    g_monitorOn = (ival != 0);
    int pval = 0;
    if (jsonInt(line, "passive", pval)) g_monPassive = (pval != 0);
    g_bot.forceRedraw = true;
    emitStatus();
    return;
  }
  if (jsonInt(line, "mon_passive", ival)) {
    g_monPassive = (ival != 0);
    g_bot.forceRedraw = true;
    emitStatus();
    return;
  }
  if (jsonInt(line, "stealth", ival)) {
    g_stealthMode = (ival != 0);
    if (g_stealthMode) {
      tft.fillScreen(TFT_BLACK);
    } else {
      g_bot.forceRedraw = true;
    }
    emitStatus();
    return;
  }
  if (jsonInt(line, "bright", ival)) {
    if (ival < 0) ival = 0; if (ival > 100) ival = 100;
    g_bot.brightness = (uint8_t)ival;
    if (g_bot.brightness == 0) {
      tft.fillScreen(TFT_BLACK);
    } else {
      g_stealthMode = false;
      g_bot.forceRedraw = true;
    }
    markDirty();
    emitFace();
    emitStatus();
    return;
  }
  if (jsonInt(line, "mute", ival)) {
    audio.mute(ival != 0);
    emitStatus();
    return;
  }
  if (jsonInt(line, "hd", ival)) {
    g_mirrorHd = (ival != 0);
    if (g_mirrorOn) {
      g_lastMirrorMs = millis();
      emitFramebufferRle(g_mirrorHd || menuapp::isOpen());
    }
    emitStatus();
    return;
  }
  if (jsonInt(line, "mirror", ival)) {
    g_mirrorOn = (ival != 0);
    int hval = 0;
    if (jsonInt(line, "hd", hval)) g_mirrorHd = (hval != 0);
    if (g_mirrorOn) {
      g_lastMirrorMs = millis();
      emitFramebufferRle(g_mirrorHd || menuapp::isOpen());
    }
    emitStatus();
    return;
  }
  if (jsonInt(line, "snap", ival)) {
    emitFramebufferRle(true);
    return;
  }
  if (jsonStr(line, "hud", val)) {
    if      (val == "scope")   g_bot.hudMode = panel::HUD_SCOPE;
    else if (val == "cockpit") g_bot.hudMode = panel::HUD_COCKPIT;
    else if (val == "clock")   g_bot.hudMode = panel::HUD_CLOCK;
    else                       g_bot.hudMode = panel::HUD_LATTICE;
    if (menuapp::isOpen()) menuapp::close();
    audio.playSfx("blip");
    markDirty();
    emitFace();
    emitStatus();
    return;
  }
  if (jsonInt(line, "hud_next", ival)) {
    g_bot.hudMode = (uint8_t)((g_bot.hudMode + 1) % panel::NHUDS);
    if (menuapp::isOpen()) menuapp::close();
    audio.playSfx("chirp");
    markDirty();
    emitFace();
    emitStatus();
    return;
  }
  if (jsonInt(line, "recal", ival)) {
    g_noiseFloor = 0.0050f;
    g_agcPeak    = 0.035f;
    g_mic.floor  = g_noiseFloor;
    audio.playSfx("blip");
    g_bot.lastReply = "NOISE FLOOR RECALIBRATED";
    g_capSetMs = millis();
    g_bot.forceRedraw = true;
    emitStatus();
    return;
  }
  if (jsonInt(line, "tone_hz", ival)) {
    int ms = 200;
    jsonInt(line, "tone_ms", ms);
    audio.playTone((float)ival, ms, 0.18f);
    return;
  }
  if (jsonStr(line, "btn", val)) {
    if (val == "up") {
      if (menuapp::isOpen()) menuapp::navMove(-1);
      else { g_bot.fieldIdx = (g_bot.fieldIdx + 1) % lattice::fields::NFIELDS; audio.playSfx("blip"); markDirty(); emitFace(); }
    } else if (val == "down") {
      if (menuapp::isOpen()) menuapp::navMove(+1);
      else { g_bot.rampIdx = (g_bot.rampIdx + 1) % lattice::NRAMPS; audio.playSfx("blip"); markDirty(); emitFace(); }
    } else if (val == "select") {
      if (menuapp::isOpen()) menuapp::navSelect();
      else { audio.playSfx("persona"); Serial.println("{\"type\":\"persona_next\"}"); }
    } else if (val == "menu") {
      if (menuapp::isOpen()) { audio.playSfx("blip"); menuapp::close(); }
      else { audio.playSfx("persona"); menuapp::openPage(menuui::PG_MAIN); }
    } else if (val == "back") {
      if (menuapp::isOpen()) menuapp::navBack();
      else { g_bot.tubeIdx = (g_bot.tubeIdx + 1) % lattice::NTUBES; audio.playSfx("chirp"); markDirty(); emitFace(); }
    } else if (val == "ptt") {
      if (g_recording) stopRecording("remote_stop");
      else startRecording(6500, false, false);
    } else if (val == "barge") {
      audio.clearPlayback();
      g_spkStreamOpen = false;
      g_bot.mode = panel::MODE_IDLE;
      Serial.println("{\"type\":\"barge_in\",\"btn\":\"remote\"}");
      startRecording(6500, false, false);
    } else if (val == "silence") {
      audio.clearPlayback();
      g_spkStreamOpen = false;
      g_bot.mode = panel::MODE_IDLE;
      g_bot.lastReply = "SILENCED";
      g_capSetMs = millis();
      audio.playSfx("blip");
      g_bot.forceRedraw = true;
    }
    if (g_mirrorOn) emitFramebufferRle(g_mirrorHd || menuapp::isOpen());
    return;
  }

  /* ---- Voice recording controls ---------------------------------------- */
  if (jsonInt(line, "rec", ival)) {
    startRecording(ival > 0 ? (uint32_t)ival : 5000, false);
    return;
  }
  if (jsonInt(line, "rec_stop", ival)) {
    stopRecording("host_stop");
    return;
  }

  /* ---- Audio & SFX ----------------------------------------------------- */
  if (jsonStr(line, "sfx", val)) {
    audio.playSfx(val);
    zlink.emit("sfx", "name", val);
    return;
  }
  if (jsonInt(line, "vol", ival)) {
    if (ival < 0) ival = 0; if (ival > 100) ival = 100;
    g_bot.volume = (uint8_t)ival;
    audio.setVolume(g_bot.volume);
    markDirty();
    emitFace();
    return;
  }
  if (jsonInt(line, "mic_gain", ival)) {
    if (ival < 0) ival = 0; if (ival > 255) ival = 255;
    g_bot.micGain = (uint8_t)ival;
    audio.setMicGain(g_bot.micGain);
    markDirty();
    emitFace();
    audio.diagnose();
    return;
  }

  /* ---- Agent chip / mode / captions ------------------------------------ */
  if (jsonStr(line, "chip", val)) {
    val.toCharArray(g_chipBuf, sizeof(g_chipBuf));
    zlink.setUsbChip(val);
    String col;
    if (jsonStr(line, "chip_col", col)) g_chipCol = colorByName(col);
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonStr(line, "mode", val)) {
    if      (val == "listen") g_bot.mode = panel::MODE_LISTEN;
    else if (val == "think")  { g_bot.mode = panel::MODE_THINK; g_thinkStartMs = millis(); }
    else if (val == "speak")  g_bot.mode = panel::MODE_SPEAK;
    else if (val == "scan")   g_bot.mode = panel::MODE_SCAN;
    else                      g_bot.mode = panel::MODE_IDLE;
    g_bot.forceRedraw = true;
    return;
  }
  /* ---- On-device menu remote control & sync ---------------------------- */
  {
    String mcmd, ncmd;
    bool hasM = jsonStr(line, "menu", mcmd);
    bool hasN = jsonStr(line, "nav", ncmd);
    if (hasM || hasN) {
      menuapp::handleRemoteCommand(hasM ? mcmd : String(), hasN ? ncmd : String());
      return;
    }
  }
  if (jsonStr(line, "persona", val)) {
    menuapp::setPersonaId(val);
    if (menuapp::isOpen()) g_bot.forceRedraw = true;
    return;
  }
  if (jsonStr(line, "vmode", val)) {
    menuapp::setVoiceMode(val);
    if (menuapp::isOpen()) g_bot.forceRedraw = true;
    return;
  }
  if (jsonStr(line, "host_stats", val)) {
    menuapp::setHostStats(val);
    if (menuapp::isOpen()) g_bot.forceRedraw = true;
    return;
  }
  if (jsonStr(line, "hist_u", val)) { menuapp::pushHistory(true, val); return; }
  if (jsonStr(line, "hist_a", val)) { menuapp::pushHistory(false, val); return; }
  if (jsonInt(line, "hist_clear", ival)) { menuapp::clearHistory(); return; }

  if (jsonStr(line, "clock", val)) {
    val.toCharArray(g_clockBuf, sizeof(g_clockBuf));
    return;
  }
  if (jsonInt(line, "timer_s", ival)) {
    if (ival > 0) {
      g_timerActive = true;
      g_timerEndMs = millis() + (uint32_t)ival * 1000UL;
    } else {
      g_timerActive = false;
      g_timerEndMs = 0;
    }
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonStr(line, "reply", val)) {
    g_bot.lastReply = val;
    g_capSetMs = millis();
    menuapp::pushHistory(false, val);
    g_bot.forceRedraw = true;
    return;
  }
  if (jsonInt(line, "clear", ival)) {
    g_bot.lastSaid = "";
    g_bot.lastReply = "";
    audio.clearPlayback();
    g_spkStreamOpen = false;
    g_bot.mode = panel::MODE_IDLE;
    g_bot.forceRedraw = true;
    zlink.emit("clear", "ok", "1");
    return;
  }
  if (jsonStr(line, "spawn", val)) {
    String task = SPAWN_TASK;
    jsonStr(line, "task", task);
    String r = zlink.spawn(val, task);
    Serial.printf("SPAWN %s %s\n", val.c_str(), r.length() ? "sent" : "no-reply");
    g_lastAgentPoll = 0;
    return;
  }
  if (jsonStr(line, "say", val)) {
    g_bot.lastSaid = val;
    g_bot.lastReply = "";
    menuapp::pushHistory(true, val);
    g_bot.forceRedraw = true;
    return;
  }

  /* ---- Visual lattice controls ----------------------------------------- */
  bool changed = false;
  if (jsonStr(line, "field", val)) {
    for (int i = 0; i < lattice::fields::NFIELDS; i++)
      if (val == lattice::fields::FIELD_IDS[i]) { g_bot.fieldIdx = i; changed = true; }
  }
  if (jsonStr(line, "ramp", val)) {
    int i = lattice::rampIndex(val.c_str());
    if (i >= 0) { g_bot.rampIdx = i; changed = true; }
  }
  if (jsonStr(line, "tube", val)) {
    for (int i = 0; i < lattice::NTUBES; i++)
      if (val == lattice::TUBES[i].id) { g_bot.tubeIdx = i; changed = true; }
  }
  if (jsonInt(line, "sobel", ival))  { g_bot.sobel = (ival != 0); changed = true; }
  if (jsonInt(line, "react", ival))  { g_mic.react = (ival != 0); changed = true; }
  if (jsonInt(line, "paused", ival)) { g_bot.paused = (ival != 0); changed = true; }
  if (jsonInt(line, "vad_thresh", ival)) {
    if (ival < 6) ival = 6; if (ival > 40) ival = 40;
    g_bot.vadSens = (uint8_t)ival;
    changed = true;
  }
  if (jsonInt(line, "vad", ival))    {
    g_bot.vadAuto = (ival != 0);
    g_bot.lastReply = g_bot.vadAuto ? "HANDS-FREE VOICE ON" : "HANDS-FREE VOICE OFF";
    audio.playSfx(g_bot.vadAuto ? "coin" : "blip");
    changed = true;
  }
  if (changed) { markDirty(); emitFace(); return; }

  /* ---- Opt-in WiFi CSI (off unless this command is sent) -------------- */
  if (jsonInt(line, "csi", ival)) {
    if (ival) {
      if (!zlink.online()) zlink.pauseWifiRetry();
      int ch = -1, node = -1, hz = -1;
      jsonInt(line, "channel", ch);
      jsonInt(line, "node", node);
      jsonInt(line, "hz", hz);
      csi::start(ch, node, hz);
    } else {
      bool took = csi::stop();
      zlink.releaseRadioAfterCsi(took);
    }
    return;
  }

  /* ---- RF Survey Scan -------------------------------------------------- */
  if (jsonStr(line, "scan", val)) {
    if (survey::csiHoldScan) {
      Serial.println("{\"type\":\"survey\",\"state\":\"blocked\",\"reason\":\"csi\"}");
      return;
    }
    g_bot.mode = panel::MODE_SCAN;
    renderFrame((millis() - g_t0) / 1000.0f);
    Serial.printf("{\"type\":\"survey\",\"state\":\"busy\",\"kind\":\"%s\"}\n", val.c_str());
    survey::run(val);
    Serial.printf("{\"type\":\"survey\",\"state\":\"done\",\"scanned\":%u,\"stored\":%u}\n",
                  (unsigned)survey::scanned, (unsigned)survey::stored);
    g_bot.mode = panel::MODE_IDLE;
    audio.playSfx("done");
    return;
  }
}

static bool fastHandlePcmLine(const char* s, size_t len) {
  /* Zero-copy fast path for {"p":"<b64>","n":320} — zero String/heap churn! */
  if (len < 12 || strncmp(s, "{\"p\":\"", 6) != 0) return false;
  const char* b64Start = s + 6;
  const char* b64End = strchr(b64Start, '"');
  if (!b64End) { g_spkRxBad++; return true; }
  size_t b64Len = (size_t)(b64End - b64Start);

  int wantSamples = 0;
  bool hasN = false;
  const char* nKey = strstr(b64End, "\"n\":");
  if (nKey) {
    wantSamples = atoi(nKey + 4);
    hasN = (wantSamples > 0);
  }

  size_t dec = audiocodec::b64Decode(b64Start, b64Len, g_spkDecBuf, sizeof(g_spkDecBuf));
  if (hasN && (int)dec != wantSamples * 2) {
    g_spkRxBad++;
    return true;
  }
  if (dec >= 2 && (dec & 1) == 0 && g_audioOk) {
    g_bot.mode = panel::MODE_SPEAK;
    audio.queuePcm((const int16_t*)g_spkDecBuf, dec / 2);
    g_spkRxChunks++;
    g_spkRxSamples += (uint32_t)(dec / 2);
  } else {
    g_spkRxBad++;
  }
  return true;
}

static void handleSerial() {
  /* Drain up to 48 lines per loop tick; zero-copy fast path handles PCM16 at full wire speed. */
  int lines = 0;
  while (Serial.available() && lines < 48) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      g_serLine[g_serLen] = '\0';
      if (g_serLen > 0) {
        if (!fastHandlePcmLine(g_serLine, g_serLen)) {
          String line(g_serLine);
          line.trim();
          if (line.length() && line[0] == '{') processSerialLine(line);
        }
      }
      g_serLen = 0;
      lines++;
    } else if (g_serLen < sizeof(g_serLine) - 1) {
      g_serLine[g_serLen++] = c;
    } else {
      g_serLen = 0;  /* overflow guard */
      g_spkRxBad++;
    }
  }
}

/* --------------------------------------------------------------- buttons ---*
   INSIDE MENU (`menuapp::isOpen()`):
     Short tap UP            -> move cursor UP
     Short tap DOWN          -> move cursor DOWN
     Hold UP (300ms)         -> SELECT / TOGGLE / ENTER
     Hold DOWN (450ms)       -> BACK / EXIT MENU
     UP + DOWN together      -> EXIT MENU immediately
   LIVE LATTICE VIEW:
     While SPEAKING: Tap UP = Barge-In (cut & listen); Tap DOWN = silence
     Hold DOWN (550ms)       -> OPEN ZOTH OS MENU (Modes/History/Wardrive/WiFi/Settings/System)
     Hold UP (350ms)         -> Push-to-Talk AI Voice (hold & speak, release!)
     Tap UP / Double-tap UP  -> next visual field / cycle AI Persona
     Tap DN / Double-tap DN  -> next glyph ramp   / next phosphor color tube
     Press UP + DOWN         -> toggle Hands-Free Auto-Listen (VAD)
   ------------------------------------------------------------------------- */
static uint32_t g_btnAt       = 0;
static bool     g_btnLong     = false;
static bool     g_btnCombo    = false;
static bool     g_btnIsUp     = false;
static bool     g_btnBarge    = false;
static uint32_t g_upPendingAt = 0;
static uint32_t g_dnPendingAt = 0;

static void handleButtons() {
  uint32_t now = millis();
  bool upDown   = (digitalRead(BTN_UP_PIN) == LOW);
  bool downDown = (digitalRead(BTN_DOWN_PIN) == LOW);
  bool any      = upDown || downDown;

  /* --- MENU MODE NAVIGATION --------------------------------------------- */
  if (menuapp::isOpen()) {
    g_upPendingAt = 0;
    g_dnPendingAt = 0;
    if (upDown && downDown) {
      if (!g_btnCombo) {
        g_btnCombo = true;
        g_btnLong  = true;
        audio.playSfx("blip");
        menuapp::close();
      }
      return;
    }
    if (any) {
      if (!g_btnAt) {
        g_btnAt   = now;
        g_btnLong = false;
        g_btnIsUp = upDown;
      } else if (!g_btnLong) {
        uint32_t held = now - g_btnAt;
        if (g_btnIsUp && held >= 300) {
          g_btnLong = true;
          menuapp::navSelect();
        } else if (!g_btnIsUp && held >= 450) {
          g_btnLong = true;
          menuapp::navBack();
        }
      }
    } else if (g_btnAt) {
      if (!g_btnLong && !g_btnCombo && (now - g_btnAt) >= BTN_DEBOUNCE_MS) {
        if (g_btnIsUp) menuapp::navMove(-1);
        else           menuapp::navMove(+1);
      }
      g_btnAt = 0;
      g_btnCombo = false;
    }
    return;
  }

  /* --- LIVE LATTICE MODE ------------------------------------------------ */
  /* Fire delayed single-tap UP (next field) / DOWN (next ramp) after double-tap window */
  if (g_upPendingAt && !any && (now - g_upPendingAt) >= BTN_DOUBLE_TAP_MS) {
    g_upPendingAt = 0;
    g_bot.fieldIdx = (g_bot.fieldIdx + 1) % lattice::fields::NFIELDS;
    audio.playSfx("blip");
    markDirty();
    emitFace();
  }
  if (g_dnPendingAt && !any && (now - g_dnPendingAt) >= BTN_DOUBLE_TAP_MS) {
    g_dnPendingAt = 0;
    g_bot.rampIdx = (g_bot.rampIdx + 1) % lattice::NRAMPS;
    audio.playSfx("blip");
    markDirty();
    emitFace();
  }

  /* Chord: UP + DOWN together toggles Hands-Free VAD mode */
  if (upDown && downDown) {
    g_upPendingAt = 0;
    g_dnPendingAt = 0;
    if (!g_btnCombo) {
      g_btnCombo = true;
      g_btnLong  = true;
      if (g_recording) stopRecording("cancelled");
      g_bot.vadAuto = !g_bot.vadAuto;
      g_bot.lastReply = g_bot.vadAuto ? "HANDS-FREE VOICE ON" : "HANDS-FREE VOICE OFF";
      g_capSetMs = now;
      audio.playSfx(g_bot.vadAuto ? "coin" : "blip");
      markDirty();
      emitFace();
    }
    return;
  }

  if (any) {
    if (!g_btnAt) {
      g_btnAt    = now;
      g_btnLong  = false;
      g_btnIsUp  = upDown;
      g_btnBarge = false;

      /* Instant Barge-In if speaker is currently streaming or talking! */
      if (g_bot.mode == panel::MODE_SPEAK || g_spkStreamOpen || audio.isSpeaking()) {
        g_btnBarge = true;
        g_btnLong  = true;
        g_upPendingAt = 0;
        g_dnPendingAt = 0;
        audio.clearPlayback();
        g_spkStreamOpen = false;
        g_bot.mode = panel::MODE_IDLE;
        Serial.printf("{\"type\":\"barge_in\",\"btn\":\"%s\"}\n", upDown ? "up" : "down");
        if (upDown) {
          g_bot.lastReply = "BARGE-IN: LISTENING";
          g_capSetMs = now;
          delay(60);
          startRecording(6500, false, false);
        } else {
          g_bot.lastReply = "STOPPED";
          g_capSetMs = now;
          audio.playSfx("blip");
          g_bot.forceRedraw = true;
        }
        return;
      }
    } else if (!g_btnLong && !g_btnBarge) {
      uint32_t held = now - g_btnAt;
      if (g_btnIsUp && held >= BTN_LONGPRESS_MS) {
        g_btnLong = true;
        g_upPendingAt = 0;
        startRecording(VOICE_MAX_MS, true);
      } else if (!g_btnIsUp && held >= 550) {
        /* Hold DOWN -> Open ZOTH OS Menu! */
        g_btnLong = true;
        g_dnPendingAt = 0;
        audio.playSfx("persona");
        menuapp::openPage(menuui::PG_MAIN);
      }
    }
  } else if (g_btnAt) {
    if (g_recording && g_recFromButton) {
      stopRecording("ptt_release");
    } else if (!g_btnLong && !g_btnCombo && !g_btnBarge && (now - g_btnAt) >= BTN_DEBOUNCE_MS) {
      if (g_btnIsUp) {
        if (g_upPendingAt && (now - g_upPendingAt) < BTN_DOUBLE_TAP_MS) {
          g_upPendingAt = 0;
          audio.playSfx("persona");
          Serial.println("{\"type\":\"persona_next\"}");
        } else {
          g_upPendingAt = now;
        }
      } else {
        if (g_dnPendingAt && (now - g_dnPendingAt) < BTN_DOUBLE_TAP_MS) {
          /* Double-tap DOWN -> next phosphor color tube */
          g_dnPendingAt = 0;
          g_bot.tubeIdx = (g_bot.tubeIdx + 1) % lattice::NTUBES;
          audio.playSfx("chirp");
          markDirty();
          emitFace();
        } else {
          g_dnPendingAt = now;
        }
      }
    }
    g_btnAt = 0;
    g_btnCombo = false;
    g_btnBarge = false;
  }
}

/* ------------------------------------------------------------------- setup -*/
void setup() {
  Serial.setRxBufferSize(32768);
  Serial.begin(SERIAL_BAUD);
  delay(150);
  Serial.printf("\n" BOT_APP_NAME " " BOT_APP_VERSION "\n");

  loadPrefs();

  pinMode(BTN_UP_PIN, INPUT_PULLUP);
  pinMode(BTN_DOWN_PIN, INPUT_PULLUP);

  tft.init();
  tft.setRotation(1);
  tft.fillScreen(TFT_BLACK);

  canvas.setColorDepth(16);
  canvas.setPsram(true);
  if (!canvas.createSprite(SCR_W, SCR_H)) {
    canvas.setPsram(false);
    canvas.createSprite(SCR_W, SCR_H);
  }
  Serial.printf("DISPLAY %dx%d sprite=%s psram_free=%u\n", SCR_W, SCR_H,
                canvas.getBuffer() ? "ok" : "FAIL", (unsigned)ESP.getFreePsram());

  panel::drawBoot(canvas, BOT_APP_NAME " " BOT_APP_VERSION);
  canvas.pushSprite(0, 0);

  g_preRoll = (int16_t*)ps_malloc(VOICE_PREROLL_SAMPLES * sizeof(int16_t));
  if (!g_preRoll) g_preRoll = (int16_t*)malloc(VOICE_PREROLL_SAMPLES * sizeof(int16_t));
  g_fbRleBuf = (uint8_t*)ps_malloc(82000);
  g_fbB64Buf = (char*)ps_malloc(112000);
  menuapp::init();

  g_audioOk = audio.begin();
  if (g_audioOk) {
    audio.setVolume(g_bot.volume);
    audio.setMicGain(g_bot.micGain);
    Serial.println("AUDIO ok");
    audio.dump();
    audio.playSfx("boot");
    // Allow ~320 ms for ES7210 VMID/MICBIAS analog ramp + boot chime settle
    delay(320);
    audio.diagnose();
  } else {
    Serial.println("AUDIO FAIL (lattice still runs)");
  }

  zlink.begin(&audio);
  g_t0 = millis();
  g_lastFrame = g_t0;
  zlink.emit("boot", "app", BOT_APP_NAME " " BOT_APP_VERSION);
  emitStatus();
}

/* -------------------------------------------------------------------- loop -*/
void loop() {
  csi::poll();
  handleSerial();
  handleButtons();
  if (g_spkStreamOpen) {
    /* Paint *SPEAK header + caption once on spk_start/spk_more, then ONLY run
       <0.8 ms direct VU bar updates during PCM transfer -> 0 UART drops! */
    uint32_t now = millis();
    if (!menuapp::isOpen()) {
      if (g_bot.forceRedraw) {
        g_bot.forceRedraw = false;
        g_lastFrame = now;
        renderChromeOnly();
      } else if (now - g_lastFrame >= 90) {
        g_lastFrame = now;
        drawVuBarDirect();
      }
    }
    return;
  }
  listenTick();
  if (g_recording) {
    uint32_t now = millis();
    if (!menuapp::isOpen() && (now - g_lastFrame >= 125 || g_bot.forceRedraw)) {
      g_lastFrame = now;
      g_bot.forceRedraw = false;
      renderChromeOnly();
    }
    return;
  }
  zlink.loop();
  pollAgents();
  savePrefsIfDirty();

  uint32_t now = millis();
  /* During live audio listen-in, prefer smart 160x120 for animated lattice so
     16 kHz I2S DMA never stutters; menus & idle HD always use pixel-perfect 320x240! */
  bool useHd = g_mirrorHd && (!g_monitorOn || menuapp::isOpen());
  uint32_t mirEvery = (useHd || menuapp::isOpen())
                        ? (g_monitorOn ? 650 : 420)
                        : (g_monitorOn ? 420 : g_mirrorEveryMs);
  if (menuapp::isOpen()) {
    if (g_bot.forceRedraw || (now - g_lastFrame >= 1000)) {
      g_lastFrame = now;
      g_bot.forceRedraw = false;
      menuapp::render();
      if (g_mirrorOn) { g_lastMirrorMs = now; emitFramebufferRle(true); }
    } else if (g_mirrorOn && (now - g_lastMirrorMs >= mirEvery)) {
      g_lastMirrorMs = now;
      emitFramebufferRle(true);
    }
    return;
  }

  uint32_t frameMs = 1000 / LATTICE_FPS;
  if ((!g_bot.paused || g_bot.forceRedraw) && (now - g_lastFrame >= frameMs || g_bot.forceRedraw)) {
    float dt = (now - g_lastFrame) / 1000.0f;
    if (dt > 0.001f && dt < 1.0f) g_fps = g_fps * 0.88f + (1.0f / dt) * 0.12f;
    g_lastFrame = now;
    g_bot.forceRedraw = false;
    renderFrame((now - g_t0) / 1000.0f);
    if (g_mirrorOn && (now - g_lastMirrorMs >= mirEvery)) {
      g_lastMirrorMs = now;
      emitFramebufferRle(useHd);
    }
  } else if (g_mirrorOn && (now - g_lastMirrorMs >= mirEvery)) {
    g_lastMirrorMs = now;
    emitFramebufferRle(useHd);
  }
}
