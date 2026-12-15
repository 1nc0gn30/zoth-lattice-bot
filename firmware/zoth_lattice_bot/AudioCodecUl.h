/* ============================================================================
   AudioCodecUl.h — Dependency-free ITU-T G.711 u-law + Base64 codec.
   Allows bidirectional 16 kHz voice audio over 921600-baud NDJSON USB-Serial
   (~21.3 KB/s base64 — <25% of baud capacity) without framing collisions.
   ========================================================================== */
#ifndef AUDIO_CODEC_UL_H
#define AUDIO_CODEC_UL_H

#include <stddef.h>
#include <stdint.h>

namespace audiocodec {

/* Standard ITU-T G.711 u-law encode: int16 PCM -> uint8 u-law. */
static inline uint8_t ulawEncodeSample(int16_t pcm) {
  const int BIAS = 0x84;
  const int CLIP = 32635;
  int sign = (pcm < 0) ? 0x80 : 0x00;
  int sample = (pcm < 0) ? -(int)pcm : (int)pcm;
  if (sample > CLIP) sample = CLIP;
  sample += BIAS;

  int exponent = 7;
  for (int mask = 0x4000; (sample & mask) == 0 && exponent > 0; mask >>= 1) {
    exponent--;
  }
  int mantissa = (sample >> (exponent + 3)) & 0x0F;
  return (uint8_t)(~(sign | (exponent << 4) | mantissa));
}

/* Standard ITU-T G.711 u-law decode: uint8 u-law -> int16 PCM. */
static inline int16_t ulawDecodeSample(uint8_t u) {
  u = (uint8_t)(~u);
  int sign = u & 0x80;
  int exponent = (u >> 4) & 0x07;
  int mantissa = u & 0x0F;
  int sample = ((mantissa << 3) + 0x84) << exponent;
  sample -= 0x84;
  return (int16_t)(sign ? -sample : sample);
}

static inline size_t b64Encode(const uint8_t* in, size_t len, char* out, size_t outCap) {
  static const char T[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  size_t o = 0;
  for (size_t i = 0; i < len; i += 3) {
    if (o + 4 >= outCap) break;
    uint32_t v = ((uint32_t)in[i]) << 16;
    if (i + 1 < len) v |= ((uint32_t)in[i + 1]) << 8;
    if (i + 2 < len) v |= (uint32_t)in[i + 2];
    out[o++] = T[(v >> 18) & 0x3F];
    out[o++] = T[(v >> 12) & 0x3F];
    out[o++] = (i + 1 < len) ? T[(v >> 6) & 0x3F] : '=';
    out[o++] = (i + 2 < len) ? T[v & 0x3F] : '=';
  }
  if (o < outCap) out[o] = '\0';
  return o;
}

static inline int8_t b64Val(char c) {
  if (c >= 'A' && c <= 'Z') return (int8_t)(c - 'A');
  if (c >= 'a' && c <= 'z') return (int8_t)(c - 'a' + 26);
  if (c >= '0' && c <= '9') return (int8_t)(c - '0' + 52);
  if (c == '+') return 62;
  if (c == '/') return 63;
  return -1;
}

static inline size_t b64Decode(const char* in, size_t len, uint8_t* out, size_t outCap) {
  size_t o = 0;
  uint32_t acc = 0;
  int bits = 0;
  for (size_t i = 0; i < len; i++) {
    char c = in[i];
    if (c == '=' || c == '\0') break;
    int8_t v = b64Val(c);
    if (v < 0) continue;
    acc = (acc << 6) | (uint32_t)v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      if (o < outCap) out[o++] = (uint8_t)((acc >> bits) & 0xFF);
    }
  }
  return o;
}

}  // namespace audiocodec
#endif  // AUDIO_CODEC_UL_H
