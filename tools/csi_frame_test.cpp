/* Host-side lock for CsiFrame.h. Prints one ADR-018 frame as hex, then checks
   the magic, channel map, and first-word sanitation. Exit 0 on success. */
#include <cstdio>
#include <cstdint>
#include <cstring>
#include "CsiFrame.h"

static int fail(int code) {
  std::fprintf(stderr, "csi_frame_test failed: %d\n", code);
  return code;
}

int main() {
  const uint8_t iq[8] = {0x01, 0x02, 0x03, 0x04, 0x7b, 0x00, 0x41, 0x0a};
  uint8_t buf[64];
  const size_t n = csi_adr018_pack(buf, sizeof(buf), 1, 6, 7, -40, -90, iq, 8, false);
  if (n != 28) return fail(1);
  if (buf[0] != 0x01 || buf[1] != 0x00 || buf[2] != 0x11 || buf[3] != 0xC5) return fail(2);

  uint32_t freq = 0;
  std::memcpy(&freq, buf + 8, 4);
  if (freq != 2437) return fail(6);
  if (csi_freq_mhz_from_channel(1) != 2412) return fail(7);
  if (csi_freq_mhz_from_channel(14) != 2484) return fail(8);
  if (csi_freq_mhz_from_channel(36) != 5180) return fail(9);
  if (csi_freq_mhz_from_channel(0) != 0) return fail(10);
  if (csi_adr018_pack(buf, sizeof(buf), 1, 6, 1, 0, 0, iq, 7, false) != 0) return fail(11);

  uint8_t sanitized[64];
  const size_t n2 = csi_adr018_pack(sanitized, sizeof(sanitized), 1, 6, 7, -40, -90, iq, 8, true);
  if (n2 != 28) return fail(12);
  if (sanitized[19] != CSI_FLAG_FIRST_WORD_SANITIZED) return fail(3);
  if (sanitized[20] || sanitized[21] || sanitized[22] || sanitized[23]) return fail(4);
  if (sanitized[24] != 0x7b) return fail(5);

  for (size_t i = 0; i < n; i++) std::printf("%02x", buf[i]);
  std::printf("\n");
  return 0;
}
