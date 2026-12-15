/* ============================================================================
   AudioDuplex.h — ES8311 (DAC/Speaker @ 0x18) + ES7210 (Mic Array ADC @ 0x40/0x41)
   + IDF v5 full-duplex I2S + Core 0 PSRAM 256 KB playback ring buffer.

   Hardware verified on LAFVIN ESP32-S3 N16R8 AI Chatbot Shield:
   - I2C scan on SDA=1, SCL=2 finds 0x18 (ES8311 DAC) + 0x41 (ES7210 Mic ADC).
   - MCLK (4.096 MHz = 256 * 16 kHz) MUST be started via I2S BEFORE ES7210/ES8311
     I2C initialization so internal clock state machines lock cleanly.
   - When ES7210 is present, ES8311 SDPOUT (reg 0x0A bit 6) is tri-stated so
     ES7210 drives I2S DIN (GPIO 12) cleanly without bus contention.
   ========================================================================== */
#ifndef AUDIO_DUPLEX_H
#define AUDIO_DUPLEX_H

#include <Arduino.h>
#include <Wire.h>
#include <driver/i2s_std.h>
#include <driver/gpio.h>
#include <math.h>
#include "bot_config.h"
#include "AudioCodecUl.h"

class AudioDuplex {
public:
  bool begin() {
    Wire.begin(AUDIO_I2C_SDA, AUDIO_I2C_SCL, 100000);
    pinMode(AUDIO_PIN_PA_EN, OUTPUT);
    digitalWrite(AUDIO_PIN_PA_EN, LOW);

    _scanI2c();

    // Start I2S FIRST so 4.096 MHz MCLK is actively clocking both ES8311 & ES7210!
    if (!initI2s()) {
      Serial.println("AUDIO FAIL: I2S init failed");
      return false;
    }
    delay(20);

    if (!initEs8311()) {
      Serial.println("AUDIO FAIL: ES8311 I2C init failed");
      return false;
    }
    if (_es7210Addr != 0) {
      if (!initEs7210(_es7210Addr)) {
        Serial.println("AUDIO WARN: ES7210 init failed");
      }
    }

    _allocRing();
    setVolume(75);
    setMicGain(AUDIO_ADC_VOL_DEFAULT, AUDIO_PGA_REG_DEFAULT);

    // Core 0 speaker playback task at high priority (4) keeps I2S TX rock-solid.
    xTaskCreatePinnedToCore(_spkTaskTrampoline, "zoth_spk", 4096, this, 4, &_spkTask, 0);
    _ready = true;
    return true;
  }

  bool ready() const { return _ready; }

  /* ---- playback ---------------------------------------------------------- */
  size_t play(const int16_t* mono, size_t n) {
    if (!_tx || !mono || !n) return 0;
    return queuePcm(mono, n);
  }

  size_t queuePcm(const int16_t* mono, size_t n) {
    if (!_ring || !mono || !n) return 0;
    size_t queued = 0;
    while (queued < n) {
      uint32_t w = _rWrite;
      uint32_t r = _rRead;
      uint32_t used = w - r;
      if (used >= _ringCap) {
        delay(2);
        continue;
      }
      uint32_t avail = _ringCap - used;
      uint32_t chunk = (uint32_t)(n - queued);
      if (chunk > avail) chunk = avail;
      for (uint32_t i = 0; i < chunk; i++) {
        _ring[(w + i) & _ringMask] = mono[queued + i];
      }
      __sync_synchronize();
      _rWrite = w + chunk;
      uint32_t newUsed = (w + chunk) - _rRead;
      if (newUsed > _peakBuf) _peakBuf = newUsed;
      queued += chunk;
    }
    return queued;
  }

  size_t queueUlaw(const uint8_t* ulaw, size_t n) {
    if (!_ring || !ulaw || !n) return 0;
    int16_t tmp[256];
    size_t off = 0;
    while (off < n) {
      size_t cur = n - off;
      if (cur > 256) cur = 256;
      for (size_t i = 0; i < cur; i++) tmp[i] = audiocodec::ulawDecodeSample(ulaw[off + i]);
      queuePcm(tmp, cur);
      off += cur;
    }
    return n;
  }

  void setStreamOpen(bool open) {
    if (open && !_streamOpen) {
      _underruns = 0;
      _peakBuf = 0;
    }
    _streamOpen = open;
  }
  uint32_t underruns() const { return _underruns; }
  uint32_t peakBuf() const { return _peakBuf; }

  void clearPlayback() {
    _streamOpen = false;
    _rRead = _rWrite;
    _speakLevel = 0.0f;
  }

  bool isSpeaking() const {
    return _playing || _streamOpen || (_rWrite != _rRead);
  }

  uint32_t queuedSamples() const { return _rWrite - _rRead; }
  float speakLevel() const { return _speakLevel; }
  uint32_t lastSpokeMs() const { return _lastSpokeMs; }
  uint8_t es7210Addr() const { return _es7210Addr; }

  /* ---- capture (mic) ----------------------------------------------------- */
  size_t capture(int16_t* mono, size_t n, uint32_t timeout_ms = 200) {
    if (!_rx || !mono || !n) return 0;
    static const size_t FRAMES = 256;
    int16_t buf[FRAMES * 2];
    size_t got = 0;
    uint32_t t0 = millis();
    while (got < n && (millis() - t0) < timeout_ms) {
      size_t want = (n - got) > FRAMES ? FRAMES : (n - got);
      size_t bytes = 0;
      uint32_t waitMs = timeout_ms < 40 ? timeout_ms : 40;
      esp_err_t e = i2s_channel_read(_rx, buf, want * 4, &bytes, waitMs);
      if (e != ESP_OK || bytes == 0) {
        if (timeout_ms <= 5) break;
        continue;
      }
      size_t frames = bytes / 4;
      for (size_t i = 0; i < frames && got < n; i++) {
        int32_t s = _useRightSlot ? buf[i * 2 + 1] : buf[i * 2];
        // 1st-order DC blocker (alpha = 0.992)
        _dcEst = _dcEst * 0.992f + (float)s * 0.008f;
        int32_t out = s - (int32_t)_dcEst;
        if (out > 32767) out = 32767;
        else if (out < -32768) out = -32768;
        mono[got++] = (int16_t)out;
      }
    }
    return got;
  }

  /* ---- synthesized SFX --------------------------------------------------- */
  void playSfx(const String& name) {
    if (!_ready) return;
    if (name == "boot") {
      _tone(523.25f, 60, 0.16f);
      _tone(659.25f, 60, 0.18f);
      _tone(1046.5f, 95, 0.20f);
    } else if (name == "listen") {
      _tone(587.33f, 45, 0.17f);
      _tone(880.0f, 70, 0.20f);
    } else if (name == "think") {
      _tone(440.0f, 40, 0.13f);
      _tone(554.37f, 50, 0.13f);
    } else if (name == "done") {
      _tone(659.25f, 45, 0.16f);
      _tone(987.77f, 80, 0.18f);
    } else if (name == "error" || name == "thud") {
      _tone(220.0f, 75, 0.18f);
      _tone(146.83f, 110, 0.18f);
    } else if (name == "coin") {
      _tone(987.77f, 50, 0.18f);
      _tone(1318.51f, 115, 0.18f);
    } else if (name == "chirp") {
      _tone(1100.0f, 38, 0.14f);
      _tone(1480.0f, 48, 0.16f);
    } else if (name == "persona") {
      _tone(587.33f, 42, 0.15f);
      _tone(880.0f, 52, 0.17f);
      _tone(1174.66f, 75, 0.18f);
    } else if (name == "alarm") {
      for (int k = 0; k < 2; k++) {
        _tone(880.0f, 75, 0.21f);
        _tone(1108.73f, 75, 0.21f);
        _tone(1318.51f, 110, 0.23f);
      }
    } else if (name == "sweep") {
      playSweep();
    } else {
      _tone(880.0f, 30, 0.13f);
    }
  }

  void playTone(float hz, int ms, float amp = 0.18f) {
    if (!_ready) return;
    if (hz < 120.0f) hz = 120.0f;
    if (hz > 4000.0f) hz = 4000.0f;
    if (ms < 20) ms = 20;
    if (ms > 1200) ms = 1200;
    if (amp < 0.02f) amp = 0.02f;
    if (amp > 0.26f) amp = 0.26f;
    _tone(hz, (uint32_t)ms, amp);
  }

  void playSweep() {
    if (!_ready) return;
    static const float freqs[6] = {330.0f, 440.0f, 587.33f, 783.99f, 1046.5f, 1396.9f};
    for (int i = 0; i < 6; i++) _tone(freqs[i], 55, 0.16f);
  }

  /* ---- control ----------------------------------------------------------- */
  void setVolume(uint8_t percent) {
    if (percent > 100) percent = 100;
    _volPercent = percent;
    /* ES8311 reg 0x32: 0x00 = mute, 0xBF = 0.0 dB.
       Tiny 8-ohm 1W NS4150B class-D shield speakers clip above ~0xB8 (-3.5 dB).
       Map 1..100% cleanly across 0x70 (-39.5 dB) .. 0xBA (-2.5 dB) so 75% is
       0xA8 (-11.5 dB) — crisp, clear, zero speaker/5V-rail clipping! */
    uint8_t vol = (percent == 0) ? 0x00 : (uint8_t)(0x70 + ((uint16_t)percent * (0xBA - 0x70)) / 100);
    writeReg(AUDIO_CODEC_ADDR, 0x32, vol);
  }
  uint8_t volume() const { return _volPercent; }

  void setMicGain(uint8_t adcDigitalVol, uint8_t pgaReg = AUDIO_PGA_REG_DEFAULT) {
    _adcVol = adcDigitalVol;
    _pgaReg = pgaReg;
    if (_es7210Addr != 0) {
      // Map 0..255 -> ES7210 PGA gain step 0x00..0x0E (0..37.5 dB), bit4=1 enable
      uint8_t step = (uint8_t)((adcDigitalVol * 14) / 255);
      if (step > 0x0E) step = 0x0E;
      uint8_t gval = (uint8_t)(0x10 | step);
      writeReg(_es7210Addr, 0x43, gval);
      writeReg(_es7210Addr, 0x44, gval);
      writeReg(_es7210Addr, 0x45, gval);
      writeReg(_es7210Addr, 0x46, gval);
    } else {
      writeReg(AUDIO_CODEC_ADDR, 0x14, _pgaReg);
      writeReg(AUDIO_CODEC_ADDR, 0x17, _adcVol);
    }
  }
  uint8_t micGain() const { return _adcVol; }

  void ampOn(bool on) {
    if (_muted && on) return;
    digitalWrite(AUDIO_PIN_PA_EN, on ? HIGH : LOW);
  }
  bool muted() const { return _muted; }
  void mute(bool m) {
    _muted = m;
    writeReg(AUDIO_CODEC_ADDR, 0x13, m ? 0x00 : 0x10);
    if (m) digitalWrite(AUDIO_PIN_PA_EN, LOW);
  }

  /* Live hardware diagnostic: chip IDs + stereo slot capture proof. */
  void diagnose() {
    uint8_t id1 = 0, id2 = 0, r14 = 0, r17 = 0, r32 = 0;
    readReg(AUDIO_CODEC_ADDR, 0xFD, id1);
    readReg(AUDIO_CODEC_ADDR, 0xFE, id2);
    readReg(AUDIO_CODEC_ADDR, 0x14, r14);
    readReg(AUDIO_CODEC_ADDR, 0x17, r17);
    readReg(AUDIO_CODEC_ADDR, 0x32, r32);

    uint8_t e1 = 0, e2 = 0, e43 = 0;
    if (_es7210Addr) {
      readReg(_es7210Addr, 0x3D, e1);
      readReg(_es7210Addr, 0x3E, e2);
      readReg(_es7210Addr, 0x43, e43);
    }

    int16_t raw[512];  // 256 stereo frames
    size_t bytes = 0;
    double lAcc = 0, rAcc = 0;
    int32_t lMin = 32767, lMax = -32768, rMin = 32767, rMax = -32768;
    int frames = 0;
    // Discard one stale DMA block then measure fresh samples
    if (_rx) i2s_channel_read(_rx, raw, sizeof(raw), &bytes, 60);
    if (_rx && i2s_channel_read(_rx, raw, sizeof(raw), &bytes, 120) == ESP_OK && bytes >= 4) {
      frames = (int)(bytes / 4);
      double lMean = 0, rMean = 0;
      for (int i = 0; i < frames; i++) { lMean += raw[i * 2]; rMean += raw[i * 2 + 1]; }
      lMean /= frames; rMean /= frames;
      for (int i = 0; i < frames; i++) {
        int32_t lv = raw[i * 2], rv = raw[i * 2 + 1];
        if (lv < lMin) lMin = lv; if (lv > lMax) lMax = lv;
        if (rv < rMin) rMin = rv; if (rv > rMax) rMax = rv;
        double ld = lv - lMean, rd = rv - rMean;
        lAcc += ld * ld; rAcc += rd * rd;
      }
      double lRms = sqrt(lAcc / frames) / 32768.0;
      double rRms = sqrt(rAcc / frames) / 32768.0;
      if (rRms > lRms * 1.8 && rRms > 0.0005) _useRightSlot = true;
      else if (lRms > 0.0005) _useRightSlot = false;
      Serial.printf(
          "{\"type\":\"audio_diag\",\"es8311_id\":\"%02X%02X\","
          "\"es7210_addr\":\"%02X\",\"es7210_id\":\"%02X%02X\",\"es7210_g\":\"%02X\","
          "\"r32\":\"%02X\",\"frames\":%d,"
          "\"l_rms\":%.5f,\"r_rms\":%.5f,\"l_span\":%d,\"r_span\":%d,\"slot\":\"%s\"}\n",
          id1, id2, _es7210Addr, e1, e2, e43, r32, frames,
          lRms, rRms, (int)(lMax - lMin), (int)(rMax - rMin),
          _useRightSlot ? "R" : "L");
    } else {
      Serial.printf("{\"type\":\"audio_diag\",\"es8311_id\":\"%02X%02X\",\"es7210_addr\":\"%02X\",\"frames\":0}\n",
                    id1, id2, _es7210Addr);
    }
  }

  /* Non-destructive I2C register dump for ES8311 & ES7210 diagnostics. */
  void dumpRegs() {
    if (_es7210Addr) {
      Serial.print("ES7210 regs 00..15:");
      for (uint8_t r = 0x00; r <= 0x15; r++) {
        uint8_t v = 0; readReg(_es7210Addr, r, v);
        Serial.printf(" %02X=%02X", r, v);
      }
      Serial.println();
      Serial.print("ES7210 regs 40..4C:");
      for (uint8_t r = 0x40; r <= 0x4C; r++) {
        uint8_t v = 0; readReg(_es7210Addr, r, v);
        Serial.printf(" %02X=%02X", r, v);
      }
      Serial.println();
    }
    diagnose();
  }

  void flushRx() {
    if (!_rx) return;
    int16_t trash[256 * 2];
    size_t bytes = 0;
    for (int i = 0; i < 6; i++) {
      if (i2s_channel_read(_rx, trash, sizeof(trash), &bytes, 2) != ESP_OK || bytes == 0) break;
    }
  }

  void dump() {
    Serial.printf("AUDIO es8311=0x%02X es7210=0x%02X sr=%d din=%d dout=%d ring=%u\n",
                  AUDIO_CODEC_ADDR, _es7210Addr, AUDIO_SAMPLE_RATE,
                  AUDIO_PIN_DIN, AUDIO_PIN_DOUT, (unsigned)_ringCap);
  }

private:
  i2s_chan_handle_t _tx = nullptr, _rx = nullptr;
  TaskHandle_t _spkTask = nullptr;
  int16_t* _ring = nullptr;
  uint32_t _ringCap = 0;
  uint32_t _ringMask = 0;
  volatile uint32_t _rWrite = 0;
  volatile uint32_t _rRead = 0;
  volatile bool _playing = false;
  volatile bool _streamOpen = false;
  volatile uint32_t _underruns = 0;
  volatile uint32_t _peakBuf = 0;
  volatile float _speakLevel = 0.0f;
  volatile uint32_t _lastSpokeMs = 0;

  bool _ready = false;
  bool _muted = false;
  uint8_t _es7210Addr = 0;
  bool _useRightSlot = false;
  uint8_t _volPercent = 75;
  uint8_t _adcVol = AUDIO_ADC_VOL_DEFAULT;
  uint8_t _pgaReg = AUDIO_PGA_REG_DEFAULT;
  float _dcEst = 0.0f;

  void _allocRing() {
    _ringCap = SPK_RING_SAMPLES;
    _ringMask = _ringCap - 1;
    _ring = (int16_t*)ps_malloc(_ringCap * sizeof(int16_t));
    if (!_ring) {
      _ringCap = 16384;
      _ringMask = _ringCap - 1;
      _ring = (int16_t*)malloc(_ringCap * sizeof(int16_t));
    }
  }

  void _tone(float freqHz, int durMs, float amp) {
    int total = (AUDIO_SAMPLE_RATE * durMs) / 1000;
    int16_t buf[256];
    int done = 0;
    while (done < total) {
      int cur = total - done;
      if (cur > 256) cur = 256;
      for (int i = 0; i < cur; i++) {
        int idx = done + i;
        float env = 1.0f;
        if (idx < 48) env = (float)idx / 48.0f;
        else if (total - idx < 80) env = (float)(total - idx) / 80.0f;
        float s = sinf(2.0f * 3.14159265f * freqHz * (float)idx / (float)AUDIO_SAMPLE_RATE);
        buf[i] = (int16_t)(s * amp * env * 28000.0f);
      }
      queuePcm(buf, (size_t)cur);
      done += cur;
    }
  }

  static void _spkTaskTrampoline(void* arg) {
    ((AudioDuplex*)arg)->_spkLoop();
  }

  void _spkLoop() {
    static const uint32_t CHUNK = 256;
    static const uint32_t PREBUF_SAMPLES = 3200; /* 200 ms jitter cushion before PA unmute */
    int16_t stereo[CHUNK * 2];
    uint32_t idleTicks = 0;
    bool ampActive = false;
    bool needFadeIn = false;
    int16_t lastSample = 0;

    for (;;) {
      uint32_t avail = _rWrite - _rRead;

      /* While a host stream just started, wait until 200 ms is buffered (or
         stream closes for short utterances) so playback never starves/stutters! */
      if (!ampActive && _streamOpen && avail < PREBUF_SAMPLES) {
        vTaskDelay(pdMS_TO_TICKS(5));
        continue;
      }

      if (avail == 0) {
        if (ampActive) {
          if (_streamOpen) {
            /* Mid-stream jitter: hold PA ON and smoothly decay last sample to 0
               (never toggle PA_EN mid-sentence -> zero class-D pop!). */
            _underruns++;
            for (uint32_t i = 0; i < CHUNK; i++) {
              lastSample = (int16_t)((int32_t)lastSample * 15 / 16);
              stereo[i * 2] = lastSample;
              stereo[i * 2 + 1] = lastSample;
            }
            size_t wr = 0;
            i2s_channel_write(_tx, stereo, sizeof(stereo), &wr, 50);
            continue;
          }
          idleTicks++;
          if (idleTicks <= 6) {
            /* Gentle tail decay + DMA flush before gating PA_EN LOW */
            for (uint32_t i = 0; i < CHUNK; i++) {
              lastSample = (int16_t)((int32_t)lastSample * 15 / 16);
              stereo[i * 2] = lastSample;
              stereo[i * 2 + 1] = lastSample;
            }
            size_t wr = 0;
            i2s_channel_write(_tx, stereo, sizeof(stereo), &wr, 50);
          } else {
            digitalWrite(AUDIO_PIN_PA_EN, LOW);
            ampActive = false;
            _playing = false;
            _speakLevel = 0.0f;
            _lastSpokeMs = millis();
            lastSample = 0;
          }
        }
        vTaskDelay(pdMS_TO_TICKS(5));
        continue;
      }

      idleTicks = 0;
      _playing = true;
      _lastSpokeMs = millis();
      if (!ampActive && !_muted) {
        /* Prime 1 silent DMA block right before enabling PA_EN for zero wake pop */
        memset(stereo, 0, sizeof(stereo));
        size_t wr0 = 0;
        i2s_channel_write(_tx, stereo, sizeof(stereo), &wr0, 50);
        digitalWrite(AUDIO_PIN_PA_EN, HIGH);
        vTaskDelay(pdMS_TO_TICKS(12));
        ampActive = true;
        needFadeIn = true;
      }

      uint32_t cur = avail > CHUNK ? CHUNK : avail;
      uint32_t r = _rRead;
      double acc = 0.0;
      for (uint32_t i = 0; i < cur; i++) {
        int32_t s = _ring[(r + i) & _ringMask];
        if (needFadeIn && i < 64) {
          s = (s * (int32_t)i) / 64;
        }
        int16_t s16 = (int16_t)s;
        stereo[i * 2] = s16;
        stereo[i * 2 + 1] = s16;
        lastSample = s16;
        acc += (double)s16 * (double)s16;
      }
      needFadeIn = false;
      __sync_synchronize();
      _rRead = r + cur;

      float rms = sqrtf((float)(acc / (double)cur)) / 18000.0f;
      if (rms > 1.0f) rms = 1.0f;
      _speakLevel = _speakLevel * 0.45f + rms * 0.55f;

      size_t written = 0;
      i2s_channel_write(_tx, stereo, cur * 4, &written, portMAX_DELAY);
    }
  }

  void _scanI2c() {
    Serial.print("I2C scan:");
    int found = 0;
    for (uint8_t addr = 0x08; addr <= 0x77; addr++) {
      Wire.beginTransmission(addr);
      if (Wire.endTransmission() == 0) {
        Serial.printf(" 0x%02X", addr);
        if (addr == 0x40 || addr == 0x41) _es7210Addr = addr;
        found++;
      }
    }
    if (!found) Serial.print(" (none)");
    Serial.println();
  }

  bool writeReg(uint8_t addr, uint8_t reg, uint8_t val) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    Wire.write(val);
    return Wire.endTransmission() == 0;
  }

  bool readReg(uint8_t addr, uint8_t reg, uint8_t& out) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) return false;
    if (Wire.requestFrom(addr, (uint8_t)1) != 1) return false;
    out = Wire.read();
    return true;
  }

  /* ES8311 DAC/Codec initialization for 16 kHz / 4.096 MHz MCLK. */
  bool initEs8311() {
    const uint8_t A = AUDIO_CODEC_ADDR;
    delay(10);
    if (!writeReg(A, 0x00, 0x1F)) return false;
    delay(20);
    writeReg(A, 0x00, 0x00); delay(10);
    writeReg(A, 0x00, 0x80); delay(10);

    writeReg(A, 0x01, 0x3F); delay(10);
    writeReg(A, 0x02, 0x00);
    writeReg(A, 0x03, 0x10);
    writeReg(A, 0x04, 0x10);
    writeReg(A, 0x05, 0x00);
    writeReg(A, 0x06, 0x03);
    writeReg(A, 0x07, 0x00);
    writeReg(A, 0x08, 0xFF);
    writeReg(A, 0x09, 0x0C);  // 16-bit Philips I2S DAC input
    // If ES7210 drives I2S DIN (GPIO 46), tri-state ES8311 SDPOUT (bit 6 = 0x40)!
    writeReg(A, 0x0A, _es7210Addr ? 0x4C : 0x0C);

    writeReg(A, 0x0D, 0x01);
    writeReg(A, 0x0E, _es7210Addr ? 0x62 : 0x02);  // power down ES8311 ADC if ES7210 handles mic
    writeReg(A, 0x10, 0x1F);  // internal bias / VMID config per Espressif esp_codec_dev
    writeReg(A, 0x11, 0x7F);
    writeReg(A, 0x12, 0x00);  // enable DAC
    writeReg(A, 0x13, 0x10);  // enable HP/speaker drive

    if (!_es7210Addr) {
      writeReg(A, 0x14, AUDIO_PGA_REG_DEFAULT);
      writeReg(A, 0x15, 0x40);
      writeReg(A, 0x16, 0x24);
      writeReg(A, 0x17, AUDIO_ADC_VOL_DEFAULT);
      writeReg(A, 0x1B, 0x0A);
      writeReg(A, 0x1C, 0x6A);
    }

    writeReg(A, 0x31, 0x00);  // unmute DAC
    writeReg(A, 0x37, 0x08);  // bypass DAC EQ

    uint8_t id1 = 0, id2 = 0;
    readReg(A, 0xFD, id1);
    readReg(A, 0xFE, id2);
    Serial.printf("ES8311 chip_id=0x%02X%02X\n", id1, id2);
    return true;
  }

  /* ES7210 4-channel Mic ADC initialization for 16 kHz / 4.096 MHz MCLK (256fs)
     using the exact esp_codec_dev coeff_div table entry for (4096000, 16000). */
  bool initEs7210(uint8_t A) {
    uint8_t id1 = 0, id2 = 0;
    readReg(A, 0x3D, id1);
    readReg(A, 0x3E, id2);
    Serial.printf("ES7210@0x%02X chip_id=0x%02X%02X\n", A, id1, id2);

    if (!writeReg(A, 0x00, 0xFF)) return false;  // full reset
    delay(15);
    writeReg(A, 0x00, 0x32); delay(15);          // release reset into config
    writeReg(A, 0x09, 0x30);                     // time control 0
    writeReg(A, 0x0A, 0x30);                     // time control 1
    writeReg(A, 0x23, 0x2A);                     // ADC HPF enable
    writeReg(A, 0x22, 0x0A);                     // ADC HPF config
    writeReg(A, 0x21, 0x2A);
    writeReg(A, 0x20, 0x0A);

    // Slave mode, standard 16-bit Philips I2S stereo (MIC1=L, MIC2=R)
    writeReg(A, 0x08, 0x10);                     // slave mode
    writeReg(A, 0x11, 0x60);                     // 16-bit word length, I2S Philips
    writeReg(A, 0x12, 0x00);                     // normal stereo (non-TDM)

    // Clock dividers for MCLK = 4.096 MHz, Fs = 16 kHz:
    // dll=1, doubler=1, adc_div=1 -> 0xC1; OSR=0x20; LRCK_DIV=0x0100 (256)
    writeReg(A, 0x02, 0xC1);
    writeReg(A, 0x03, 0x04);
    writeReg(A, 0x04, 0x01);
    writeReg(A, 0x05, 0x00);
    writeReg(A, 0x07, 0x20);
    writeReg(A, 0x06, 0x00);                     // power up digital

    // Analog front-end, 2.87V MICBIAS, MIC1+MIC2+MIC3+MIC4 enabled w/ +34.5dB PGA
    writeReg(A, 0x40, 0x43);                     // analog VMID
    writeReg(A, 0x41, 0x70);                     // MIC1/2 bias 2.87V
    writeReg(A, 0x42, 0x70);                     // MIC3/4 bias 2.87V
    writeReg(A, 0x43, 0x1C);                     // MIC1 PGA on + ~34.5dB
    writeReg(A, 0x44, 0x1C);                     // MIC2 PGA on + ~34.5dB
    writeReg(A, 0x45, 0x1C);
    writeReg(A, 0x46, 0x1C);
    writeReg(A, 0x47, 0x08);                     // MIC1 power
    writeReg(A, 0x48, 0x08);                     // MIC2 power
    writeReg(A, 0x49, 0x08);
    writeReg(A, 0x4A, 0x08);
    writeReg(A, 0x4B, 0x00);                     // power ON MIC1/2 PGA & ADC
    writeReg(A, 0x4C, 0x00);                     // power ON MIC3/4 PGA & ADC

    // Enable clocks and launch chip state machine (CSM)
    writeReg(A, 0x01, 0x00);                     // all clocks ON
    writeReg(A, 0x00, 0x71);
    delay(10);
    writeReg(A, 0x00, 0x41);
    delay(20);
    return true;
  }

  bool initI2s() {
    i2s_chan_config_t chan = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan.auto_clear = true;
    chan.dma_desc_num = 12;
    chan.dma_frame_num = 256;
    if (i2s_new_channel(&chan, &_tx, &_rx) != ESP_OK) return false;

    i2s_std_config_t std = {};
    std.clk_cfg  = I2S_STD_CLK_DEFAULT_CONFIG(AUDIO_SAMPLE_RATE);
    std.clk_cfg.mclk_multiple = I2S_MCLK_MULTIPLE_256;
    std.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT,
                                                       I2S_SLOT_MODE_STEREO);
    std.gpio_cfg.mclk = (gpio_num_t)AUDIO_PIN_MCLK;
    std.gpio_cfg.bclk = (gpio_num_t)AUDIO_PIN_BCLK;
    std.gpio_cfg.ws   = (gpio_num_t)AUDIO_PIN_LRCK;
    std.gpio_cfg.dout = (gpio_num_t)AUDIO_PIN_DOUT;
    std.gpio_cfg.din  = (gpio_num_t)AUDIO_PIN_DIN;
    std.gpio_cfg.invert_flags.mclk_inv = false;
    std.gpio_cfg.invert_flags.bclk_inv = false;
    std.gpio_cfg.invert_flags.ws_inv   = false;

    if (i2s_channel_init_std_mode(_tx, &std) != ESP_OK) return false;
    if (i2s_channel_init_std_mode(_rx, &std) != ESP_OK) return false;
    if (i2s_channel_enable(_tx) != ESP_OK) return false;
    if (i2s_channel_enable(_rx) != ESP_OK) return false;
    return true;
  }
};

#endif // AUDIO_DUPLEX_H
