/* ============================================================================
   CsiFrame.h — RuView ADR-018 CSI frame packer (host-testable, no Arduino).

   This is the on-wire CSI payload used by the opt-in lattice bridge. It matches
   RuView firmware `csi_serialize_frame()` (magic 0xC5110001, 20-byte header,
   then the raw ESP-IDF CSI buffer). Little-endian, same as ESP32 and the phone.

   ADR-018 frame (magic bytes on the wire: 01 00 11 C5):

     Offset  Size  Field
     0       4     Magic 0xC5110001 (LE)
     4       1     Node ID (this bridge uses 1 unless {"csi":1,"node":N})
     5       1     Antenna count (always 1 on ESP32-S3)
     6       2     Subcarrier count (LE u16) = iq_len / 2
     8       4     Frequency MHz (LE u32), from the RX channel
     12      4     Sequence (LE u32), increments per emitted frame
     16      1     RSSI (i8)
     17      1     Noise floor (i8)
     18      1     PPDU type (0 — HE tagging off, same as RuView S3 default)
     19      1     Flags (bit 5 set when the first CSI word was zeroed)
     20      N     Raw I/Q bytes copied from wifi_csi_info_t.buf (N = iq_len)

   ESP-IDF's buffer is copied unchanged (not swapped). When `first_word_invalid`
   is set, the first 4 I/Q bytes are zeroed in the COPY and flag bit 5 is set.
   Packet length stays 20 + iq_len so older length-based readers stay aligned.

   This packer does NOT emit ADR-039 compressed CSI (magic 0xC5110005). A phone
   parser must accept raw ADR-018. Compressed layout, if a later update needs
   it: magic u32, node u8, channel u8, original I/Q length u16 LE, compressed
   length u16 LE, then XOR-delta RLE pairs (value, run).

   Serial mux (lattice only, not part of the ADR-018 frame): each frame is
   written raw, then one extra 0x0A so the lattice host's readline() keeps the
   next NDJSON object on its own line. That 0x0A is NOT part of the frame.
   The phone must scan the byte stream for 01 00 11 C5 and consume exactly
   20 + n_antennas * n_subcarriers * 2 bytes, then resync. NDJSON between
   frames is ASCII and will not contain that magic.
   ========================================================================== */
#ifndef CSI_FRAME_H
#define CSI_FRAME_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

static const uint32_t CSI_ADR018_MAGIC = 0xC5110001u;
static const uint32_t CSI_ADR039_COMPRESSED_MAGIC = 0xC5110005u;
static const size_t   CSI_ADR018_HEADER = 20;
static const uint8_t  CSI_FLAG_FIRST_WORD_SANITIZED = (1u << 5);
static const size_t   CSI_MAX_IQ = 512;
static const size_t   CSI_MAX_FRAME = CSI_ADR018_HEADER + CSI_MAX_IQ;

static inline uint32_t csi_freq_mhz_from_channel(uint8_t channel) {
  if (channel >= 1 && channel <= 13) return 2412u + (uint32_t)(channel - 1) * 5u;
  if (channel == 14) return 2484u;
  if (channel >= 36 && channel <= 177) return 5000u + (uint32_t)channel * 5u;
  return 0u;
}

/* Returns frame size, or 0 if the inputs cannot form a legal ADR-018 frame. */
static inline size_t csi_adr018_pack(uint8_t* buf, size_t cap,
                                    uint8_t node_id, uint8_t channel,
                                    uint32_t sequence, int8_t rssi, int8_t noise_floor,
                                    const uint8_t* iq, uint16_t iq_len,
                                    bool first_word_invalid) {
  if (!buf || !iq || iq_len < 2 || (iq_len & 1) || iq_len > CSI_MAX_IQ) return 0;
  const size_t frame = CSI_ADR018_HEADER + (size_t)iq_len;
  if (cap < frame) return 0;

  const uint8_t n_antennas = 1;
  const uint16_t n_sub = (uint16_t)(iq_len / (2 * n_antennas));
  const uint32_t magic = CSI_ADR018_MAGIC;
  const uint32_t freq = csi_freq_mhz_from_channel(channel);

  memcpy(buf + 0, &magic, 4);
  buf[4] = node_id ? node_id : 1;
  buf[5] = n_antennas;
  memcpy(buf + 6, &n_sub, 2);
  memcpy(buf + 8, &freq, 4);
  memcpy(buf + 12, &sequence, 4);
  buf[16] = (uint8_t)rssi;
  buf[17] = (uint8_t)noise_floor;
  buf[18] = 0;
  buf[19] = 0;
  memcpy(buf + CSI_ADR018_HEADER, iq, iq_len);
  if (first_word_invalid) {
    const size_t z = iq_len < 4 ? (size_t)iq_len : 4;
    memset(buf + CSI_ADR018_HEADER, 0, z);
    buf[19] = (uint8_t)(buf[19] | CSI_FLAG_FIRST_WORD_SANITIZED);
  }
  return frame;
}

#endif /* CSI_FRAME_H */
