/* ============================================================================
   panel_preview.cpp — host-side renderer for the bot's 320x240 panel.

   It links the SAME PanelDraw.h the firmware uses (LatticeCore.h raster stage
   + bespoke font + glyph painter + instrument chrome) against a trivial RAM
   surface, and writes PPM frames.  Because both call panel::drawLattice() and
   panel::drawChrome(), what these PNGs show is what the panel shows — which is
   the only way to review the screen design with the board disconnected.

   build:  tools/build_preview.sh       (or: g++ -O2 -I firmware/zoth_lattice_bot)
   usage:  ./panel_preview [outdir]
   ========================================================================== */
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <string>
#include <vector>

#include "PanelDraw.h"
#include "bot_config.h"          /* LATTICE_COLS / LATTICE_ASPECT — the same
                                    constants the sketch builds with */

/* ------------------------------------------------------------- host surface */
/* Exactly the five primitives panel:: requires. */
struct Surface {
  int w, h;
  std::vector<uint16_t> px;

  Surface(int W, int H) : w(W), h(H), px((size_t)W * H, 0) {}

  void fillScreen(uint16_t c) { for (size_t i = 0; i < px.size(); i++) px[i] = c; }

  void fillRect(int x, int y, int ww, int hh, uint16_t c) {
    if (ww <= 0 || hh <= 0) return;
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + ww > w ? w : x + ww, y1 = y + hh > h ? h : y + hh;
    for (int yy = y0; yy < y1; yy++)
      for (int xx = x0; xx < x1; xx++) px[(size_t)yy * w + xx] = c;
  }

  void drawRect(int x, int y, int ww, int hh, uint16_t c) {
    fillRect(x, y, ww, 1, c);
    fillRect(x, y + hh - 1, ww, 1, c);
    fillRect(x, y, 1, hh, c);
    fillRect(x + ww - 1, y, 1, hh, c);
  }

  void drawPixel(int x, int y, uint16_t c) {
    if (x >= 0 && y >= 0 && x < w && y < h) px[(size_t)y * w + x] = c;
  }

  void fillCircle(int cx, int cy, int r, uint16_t c) {
    for (int dy = -r; dy <= r; dy++)
      for (int dx = -r; dx <= r; dx++)
        if (dx * dx + dy * dy <= r * r) drawPixel(cx + dx, cy + dy, c);
  }

  /* RGB565 -> RGB888 with bit replication, so mid greys don't band. */
  void writePPM(const char* path) const {
    FILE* f = fopen(path, "wb");
    if (!f) { perror(path); return; }
    fprintf(f, "P6\n%d %d\n255\n", w, h);
    std::vector<unsigned char> rgb((size_t)w * h * 3);
    for (size_t i = 0; i < px.size(); i++) {
      uint16_t c = px[i];
      unsigned r = ((c >> 11) & 0x1F) << 3, g = ((c >> 5) & 0x3F) << 2, b = (c & 0x1F) << 3;
      rgb[i * 3 + 0] = (unsigned char)(r | (r >> 5));
      rgb[i * 3 + 1] = (unsigned char)(g | (g >> 6));
      rgb[i * 3 + 2] = (unsigned char)(b | (b >> 5));
    }
    fwrite(rgb.data(), 1, rgb.size(), f);
    fclose(f);
  }
};

static const int W = 320, H = 240;
static const int COLS = LATTICE_COLS;
static const int ROWS = 24;      /* must equal lattice::rowsFor(COLS, aspect) */

/* ------------------------------------------------------------- font atlas --*/
/* Two proofs.  The card is what the panel gives us (320x240, native scale) —
   that is the legibility question.  The big sheet renders the same font on a
   much larger surface at scale 6, because a 320px-wide PNG of 5x7 glyphs is
   too small to proof by eye. */
static void glyphAtlasCard(const std::string& dir) {
  Surface s(W, H);
  s.fillScreen(panel::C_BLACK);

  char one[2] = {0, 0};
  int x = 4, y = 4;
  for (int i = 0; i < panel::NFONT; i++) {
    one[0] = panel::FONT[i].c;
    if (x + panel::FONT_ADV > W - 2) { x = 4; y += 10; }
    panel::textAt(s, x, y, one, panel::C_LIGHT, 1);
    x += panel::FONT_ADV;
  }
  y += 16;
  panel::textAt(s, 4, y, "SCALE 1: THE QUICK BROWN FOX 0123456789", panel::C_WHITE, 1);
  y += 10;
  panel::textAt(s, 4, y, "SCALE 2", panel::C_MID, 1);
  panel::textAt(s, 60, y - 3, "ZOTH LATTICE 25FPS", panel::C_WHITE, 2);
  y += 18;
  panel::textAt(s, 4, y, "RAMP GLYPHS: . , : ; + * ? % S # @ | / \\ - =", panel::C_MID, 1);
  y += 10;
  panel::textAt(s, 4, y, "IP 192.168.1.42  RMS0.043 ZCR0.09  RX", panel::C_LIGHT, 1);

  std::string p = dir + "/00_font_atlas.ppm";
  s.writePPM(p.c_str());
  printf("wrote %s\n", p.c_str());
}

static void glyphAtlasSheet(const std::string& dir) {
  const int BIGW = 1280, BIGH = 560, SC = 6, ADV = panel::FONT_ADV * SC;
  Surface s(BIGW, BIGH);
  s.fillScreen(panel::C_BLACK);

  char one[2] = {0, 0};
  int perRow = (BIGW - 40) / ADV;
  int x = 20, y = 20;
  for (int i = 0; i < panel::NFONT; i++) {
    one[0] = panel::FONT[i].c;
    if (x + ADV > BIGW - 20) { x = 20; y += SC * 9; }
    panel::textAt(s, x, y, one, panel::C_WHITE, SC);
    x += ADV;
  }
  y += SC * 9 + 10;
  panel::textAt(s, 20, y, "THE QUICK BROWN FOX JUMPS OVER 1234567890 THE LAZY DOG",
                panel::C_LIGHT, 3);
  y += 30;
  panel::textAt(s, 20, y, "SIGIL ASCII GOLD  30FPS", panel::C_LIGHT, 2);
  y += 24;
  panel::textAt(s, 20, y, "EARS SILENT RMS0.004 ZCR0.06 RX  192.168.1.42", panel::C_MID, 2);

  std::string p = dir + "/00b_font_sheet.ppm";
  s.writePPM(p.c_str());
  printf("wrote %s  (%d glyphs, %d per row)\n", p.c_str(), panel::NFONT, perRow);
}

/* One full instrument frame, exactly as the device composes it. */
struct Frame {
  const char* name;
  const char* field;
  const char* ramp;
  const char* tube;
  bool  sobel;
  float level;      /* what it hears: smoothed loudness 0..1 */
  int   state;
  float rms, zcr, peak, fps;
  const char* caption;
  bool  reply;
  int   mode;
  const char* agent;
  uint16_t agentCol;
  bool  vadAuto;
};

static void renderFrame(const std::string& dir, const Frame& f, int idx) {
  Surface s(W, H);
  s.fillScreen(panel::C_BLACK);

  static lattice::lum_t lum[COLS * ROWS];
  static uint8_t diffScratch[COLS * ROWS];

  lattice::FParams P;
  P.kSeg = (lattice::lreal)(f.state == 0 && f.mode == 0 ? 0.0f : f.level);
  lattice::sampleField(f.field, COLS, ROWS, 1.7, (lattice::lreal)LATTICE_ASPECT, P, lum);

  int rampIdx = lattice::rampIndex(f.ramp);
  uint8_t tr = 212, tg = 175, tb = 55;
  for (int i = 0; i < lattice::NTUBES; i++)
    if (!strcmp(f.tube, lattice::TUBES[i].id)) {
      tr = lattice::TUBES[i].r; tg = lattice::TUBES[i].g; tb = lattice::TUBES[i].b;
    }

  float L = (f.state == 0 && f.mode == 0) ? 0.0f : f.level;
  float gain = 1.0f + L * 1.35f;

  panel::drawLattice(s, lum, COLS, ROWS, rampIdx, tr, tg, tb,
                     gain, L, f.sobel,
                     0, panel::UI_VIEW_Y, W, panel::UI_VIEW_H, diffScratch);

  panel::UIState u = {};
  u.field = f.field; u.ramp = f.ramp; u.tube = f.tube;
  u.ip = "USB";
  u.state = f.state;
  u.react = true;
  u.level = L; u.rms = f.rms; u.zcr = f.zcr; u.peak = f.peak; u.fps = f.fps;
  u.caption = f.caption; u.captionIsReply = f.reply;
  u.tubeColor = panel::rgb565(tr, tg, tb);
  u.agent = f.agent ? f.agent : "";
  u.agentColor = f.agentCol ? f.agentCol : panel::C_CYAN;
  u.mode = f.mode;
  u.vadAuto = f.vadAuto;
  panel::drawChrome(s, u);

  char path[512];
  snprintf(path, sizeof(path), "%s/%02d_%s.ppm", dir.c_str(), idx, f.name);
  s.writePPM(path);
  printf("wrote %s\n", path);
}

/* Dump a field's cell grid as text: which glyph the panel would pick for every
   cell.  This is how the wordmark gets proofed — reading the real cell grid
   beats squinting at a 320px PNG, and it needs no vision model. */
static void dumpField(const char* field, const char* rampId, double t) {
  static lattice::lum_t lum[COLS * ROWS];
  lattice::FParams P;
  lattice::sampleField(field, COLS, ROWS, (lattice::lreal)t,
                       (lattice::lreal)LATTICE_ASPECT, P, lum);
  int ri = lattice::rampIndex(rampId);
  const lattice::Ramp& ramp = lattice::RAMPS[ri];

  printf("field=%s ramp=%s t=%.2f grid=%dx%d K=%d\n",
         field, rampId, t, COLS, ROWS, ramp.n);
  for (int r = 0; r < ROWS; r++) {
    for (int c = 0; c < COLS; c++) {
      int idx = lattice::lumToRampIndex(lum[r * COLS + c], ramp.n, 0, r, c);
      uint16_t cp = ramp.g[idx].cp;
      putchar(cp == 0 ? ' ' : (cp < 128 ? (char)cp : '?'));
    }
    putchar('\n');
  }
}

int main(int argc, char** argv) {
  std::string dir = (argc > 1) ? argv[1] : "out";

  /* --dump <field> [ramp] [t] : text proof of the cell grid, no PNG needed. */
  if (argc > 2 && !strcmp(argv[2], "--dump")) {
    dumpField(argc > 3 ? argv[3] : "1nc0gn30",
              argc > 4 ? argv[4] : "ascii",
              argc > 5 ? atof(argv[5]) : 0.0);
    return 0;
  }

  int rows = lattice::rowsFor(COLS, (lattice::lreal)LATTICE_ASPECT);
  printf("grid: %d cols x %d rows (rowsFor says %d) %s\n", COLS, ROWS, rows,
         rows == ROWS ? "OK" : "*** MISMATCH vs sketch ***");
  if (rows != ROWS) return 2;

  glyphAtlasCard(dir);
  glyphAtlasSheet(dir);

  const Frame frames[] = {
    {"brand_wordmark_gold", "1nc0gn30",  "1nc0gn30","gold",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"brand_braille_cyan",  "1nc0gn30",  "braille", "cyan",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">HERMES RUN 4S", panel::C_ORANGE, false},
    {"brand_ascii_em",      "1nc0gn30",  "ascii",   "emerald", true,  0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"nous_ascii_gold",     "nousresearch","ascii",  "gold",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"nous_braille_neon",   "nousresearch","braille","neon",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"ghost_ascii_cyan",    "ghostbyte",  "ascii",   "cyan",    true,  0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"ghost_hex_crimson",   "ghostbyte",  "hex",     "crimson", false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"zoth_kana_amber",     "zoth",       "katakana","amber",   false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"sigil_ascii_gold",   "sigil",      "ascii",   "gold",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"radar_braille_cyan", "radar",      "braille", "cyan",    true,  0.00f, 0, 0.004f, 0.06f, 0.02f, 29.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"torus_blocks_em",    "torus4d",    "blocks",  "emerald", false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"chrome_bayer8_neon", "liquidChrome","bayer8", "neon",    false, 0.00f, 0, 0.003f, 0.05f, 0.02f, 28.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"bust_hex_amber",     "cyberBust",  "hex",     "amber",   true,  0.00f, 0, 0.004f, 0.06f, 0.02f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"mosh_atkinson_crim", "datamosh",   "atkinson","crimson", false, 0.00f, 0, 0.004f, 0.07f, 0.02f, 26.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"merkaba_kana_gold",  "merkaba",    "katakana","gold",    false, 0.00f, 0, 0.004f, 0.06f, 0.02f, 29.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, false},
    {"audio_news_neon",    "audioReactive","newsprint","neon",  false, 0.80f, 3, 0.310f, 0.12f, 0.86f, 30.0f, "", false, 0, ">ZOTH USB", panel::C_CYAN, true},
    {"hearing_speech",     "sigil",      "braille", "cyan",    true,  0.55f, 2, 0.061f, 0.09f, 0.62f, 30.0f,
                                                          "i hear you - braille is reacting to your voice", false, 1, "", 0, true},
    {"thinking_ai",        "merkaba",    "bayer8",  "amber",   false, 0.35f, 0, 0.015f, 0.05f, 0.40f, 30.0f,
                                                          "consulting zoth brain on ollama zoth-fast...", false, 2, "", 0, true},
    {"reply_loud",         "radar",      "ascii",   "emerald", false, 0.92f, 3, 0.420f, 0.18f, 0.95f, 30.0f,
                                                          "latched. radar is the field and emerald is the tube", true, 3, "", 0, true},
  };
  int n = (int)(sizeof(frames) / sizeof(frames[0]));
  for (int i = 0; i < n; i++) renderFrame(dir, frames[i], i + 1);
  return 0;
}
