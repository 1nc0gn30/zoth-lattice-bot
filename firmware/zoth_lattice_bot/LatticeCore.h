/* ============================================================================
   LatticeCore.h — ZOTH lattice engine (ASCII / braille / block "magick")
   ----------------------------------------------------------------------------
   Host-independent C++ port of the RASTER stage of the studio engine
   (/opt/zoth-scene-foundry/src/zoth-ascii.js).  Constants are the studio's,
   verbatim: RAMPS, BAYER_4X4, BAYER_8X8, DITHER_STRENGTH (0.32/0.36),
   SOBEL_THRESHOLD (0.34), HIGHLIGHT rule (v>0.82 -> 255,250,235),
   colorFor tube*(0.35+v*0.65), rowsFor = max(18, round(cols*(1/aspect)*0.55)),
   sampler ny=(r/(rows-1))*2-1, nx=(c/(cols-1)*2-1)*aspect*0.72.

   This file has NO Arduino / ESP dependencies on purpose: it compiles with
   plain g++ so the raster contract can be parity-tested byte-for-byte against
   the studio's JS engine (tools/parity_test.cpp).  Keep it that way.

   The FIELD bank (lattice::fields::eval) is device-native: the studio's
   zoth-fields.js field bodies are not reproduced here.  Parity is guaranteed
   for the raster stage (luminance buffer -> glyphs + colour), which is the
   part that defines the look; fields are swappable by design (the studio file
   says so itself: "Swap the buffer source, keep the stage").
   ========================================================================== */
#ifndef LATTICE_CORE_H
#define LATTICE_CORE_H

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Single vs double precision.  The ESP32-S3 has a single-precision FPU and no
   double unit, so the device build defines LATTICE_FAST_FLOAT to keep 60fps.
   The parity test on the host leaves it undefined (double), which is what the
   JS engine's Number type is. */
#ifdef LATTICE_FAST_FLOAT
typedef float lreal;
static inline float lsin(float x)           { return sinf(x); }
static inline float lcos(float x)           { return cosf(x); }
static inline float lsqrt(float x)          { return sqrtf(x); }
static inline float latan2(float y, float x){ return atan2f(y, x); }
static inline float lexp(float x)           { return expf(x); }
static inline float lfabs(float x)          { return fabsf(x); }
static inline float lfloor(float x)         { return floorf(x); }
static inline float lfmod(float x, float y) { return fmodf(x, y); }
static inline float lpow(float x, float y)  { return powf(x, y); }
#else
typedef double lreal;
static inline double lsin(double x)            { return sin(x); }
static inline double lcos(double x)            { return cos(x); }
static inline double lsqrt(double x)           { return sqrt(x); }
static inline double latan2(double y, double x){ return atan2(y, x); }
static inline double lexp(double x)            { return exp(x); }
static inline double lfabs(double x)           { return fabs(x); }
static inline double lfloor(double x)          { return floor(x); }
static inline double lfmod(double x, double y) { return fmod(x, y); }
static inline double lpow(double x, double y)  { return pow(x, y); }
#endif

namespace lattice {

/* The FPU-precision alias also lives inside the namespace, so `lreal` and
   `lattice::lreal` name the same type (the parity harness compiles this header
   standalone, where only the qualified name is in scope). */
typedef ::lreal lreal;

/* Luminance and diffusion buffers are 32-bit.  The studio stores them in
   Float32Array (zoth-ascii.js: sampleField's `lum`, diffusion's `buf`), so it
   computes in double but rounds every store to float.  Keeping that split —
   lreal for arithmetic, lum_t for storage — is what makes floor(v*K), the 0.34
   Sobel test and the >0.82 highlight byte-exact rather than merely close. */
typedef float lum_t;

/* ---------------------------------------------------------------- raster --*/
enum GKind {
  G_SPACE = 0,
  G_TEXT,      // codepoint drawn with the panel's built-in font (ASCII range)
  G_BRAILLE,   // codepoint is a U+28xx braille pattern: decoded to 2x4 dots
  G_BLOCK,     // box-shade block, coverage from ramp index
  G_LOWER,     // U+2582..U+2588 lower eighths, height from ramp index
  G_DOT,       // newsprint bullet, radius from ramp index
  G_KANA       // halfwidth katakana: no CJK font on device -> stroke approx
};

struct Glyph {
  uint16_t cp;    // unicode codepoint (0 for space)
  uint8_t  kind;  // GKind
};

/* RAMPS, verbatim from zoth-ascii.js.  Braille codepoints carry their own dot
   pattern, so they are stored as codepoints and decoded by the renderer. */
static const Glyph RAMP_ASCII[]    = {{0,G_SPACE},{0x00B7,G_DOT},{',',G_TEXT},{':',G_TEXT},{';',G_TEXT},
                                      {'+',G_TEXT},{'*',G_TEXT},{'?',G_TEXT},{'%',G_TEXT},{'S',G_TEXT},
                                      {'#',G_TEXT},{'@',G_TEXT}};
static const Glyph RAMP_BRAILLE[]  = {{0,G_SPACE},{0x2801,G_BRAILLE},{0x2803,G_BRAILLE},{0x2807,G_BRAILLE},
                                      {0x280F,G_BRAILLE},{0x281F,G_BRAILLE},{0x283F,G_BRAILLE},{0x28FF,G_BRAILLE}};
static const Glyph RAMP_ATKINSON[] = {{0,G_SPACE},{0x00B7,G_DOT},{0x2591,G_BLOCK},{0x2592,G_BLOCK},
                                      {0x2593,G_BLOCK},{0x2588,G_BLOCK}};
static const Glyph RAMP_FLOYD[]    = {{0,G_SPACE},{0x00B7,G_DOT},{0x2591,G_BLOCK},{0x2592,G_BLOCK},
                                      {0x2593,G_BLOCK},{0x2588,G_BLOCK}};
static const Glyph RAMP_BAYER4[]   = {{0,G_SPACE},{0x00B7,G_DOT},{0x2591,G_BLOCK},{0x2592,G_BLOCK},
                                      {0x2593,G_BLOCK},{0x2588,G_BLOCK}};
static const Glyph RAMP_BLOCKS[]   = {{0,G_SPACE},{0x00B7,G_DOT},{0x2591,G_BLOCK},{0x2592,G_BLOCK},
                                      {0x2593,G_BLOCK},{0x2588,G_BLOCK}};
static const Glyph RAMP_BAYER8[]   = {{0,G_SPACE},{0,G_SPACE},{0x2582,G_LOWER},{0x2583,G_LOWER},
                                      {0x2584,G_LOWER},{0x2585,G_LOWER},{0x2586,G_LOWER},{0x2587,G_LOWER},
                                      {0x2588,G_LOWER}};
static const Glyph RAMP_NEWSPRINT[]= {{0,G_SPACE},{0x00B7,G_DOT},{0x2022,G_DOT},{0x25CF,G_DOT},{0x2B24,G_DOT}};
static const Glyph RAMP_HEX[]      = {{0,G_SPACE},{'.',G_TEXT},{'0',G_TEXT},{'1',G_TEXT},{'3',G_TEXT},
                                      {'7',G_TEXT},{'9',G_TEXT},{'A',G_TEXT},{'C',G_TEXT},{'E',G_TEXT},
                                      {'F',G_TEXT},{'#',G_TEXT}};
static const Glyph RAMP_KATAKANA[] = {{0,G_SPACE},{0x00B7,G_DOT},{':',G_TEXT},{'+',G_TEXT},{'=',G_TEXT},
                                      {'*',G_TEXT},{0xFF71,G_KANA},{0xFF72,G_KANA},{0xFF73,G_KANA},
                                      {0xFF74,G_KANA},{0xFF75,G_KANA},{0xFF76,G_KANA},{0xFF77,G_KANA},
                                      {0xFF78,G_KANA},{0xFF79,G_KANA},{0xFF7A,G_KANA},{0xFF7B,G_KANA},
                                      {0xFF7C,G_KANA},{0xFF7D,G_KANA},{0xFF7E,G_KANA},{0xFF7F,G_KANA}};

/* 1nc0gn30: the brand ramp, taken verbatim from 1nc0gn30.si's own glyph set —
   `glyph: '⣿⠿⠇⠋01/>_#*'[i % 11]` in main.js.  The site indexes it densest
   first; ramps here run sparsest first (index 0 is drawn at luminance 0), so
   this is that same string reversed, with a leading space for the dark end.
   Nothing is invented: every glyph and its order come from the site. */
static const Glyph RAMP_1NC0GN30[] = {{0,G_SPACE},{'*',G_TEXT},{'#',G_TEXT},{'_',G_TEXT},
                                      {'>',G_TEXT},{'/',G_TEXT},{'1',G_TEXT},{'0',G_TEXT},
                                      {0x280B,G_BRAILLE},{0x2807,G_BRAILLE},
                                      {0x283F,G_BRAILLE},{0x28FF,G_BRAILLE}};
static const Glyph RAMP_NOUS[] = {{0,G_SPACE},{0x2605,G_DOT},{'*',G_TEXT},{'#',G_TEXT},{'@',G_TEXT},
                                  {'!',G_TEXT},{0x2721,G_DOT},{0x2729,G_DOT},{0x272B,G_DOT},{0x2730,G_DOT}};

struct Ramp { const Glyph* g; int n; const char* id; };

static const Ramp RAMPS[] = {
  {RAMP_ASCII,    (int)(sizeof(RAMP_ASCII)/sizeof(Glyph)),    "ascii"},
  {RAMP_BRAILLE,  (int)(sizeof(RAMP_BRAILLE)/sizeof(Glyph)),  "braille"},
  {RAMP_ATKINSON, (int)(sizeof(RAMP_ATKINSON)/sizeof(Glyph)), "atkinson"},
  {RAMP_FLOYD,    (int)(sizeof(RAMP_FLOYD)/sizeof(Glyph)),    "floyd"},
  {RAMP_BAYER4,   (int)(sizeof(RAMP_BAYER4)/sizeof(Glyph)),   "bayer4"},
  {RAMP_BAYER8,   (int)(sizeof(RAMP_BAYER8)/sizeof(Glyph)),   "bayer8"},
  {RAMP_BLOCKS,   (int)(sizeof(RAMP_BLOCKS)/sizeof(Glyph)),   "blocks"},
  {RAMP_KATAKANA, (int)(sizeof(RAMP_KATAKANA)/sizeof(Glyph)), "katakana"},
  {RAMP_NEWSPRINT,(int)(sizeof(RAMP_NEWSPRINT)/sizeof(Glyph)),"newsprint"},
  {RAMP_HEX,      (int)(sizeof(RAMP_HEX)/sizeof(Glyph)),      "hex"},
  {RAMP_1NC0GN30, (int)(sizeof(RAMP_1NC0GN30)/sizeof(Glyph)), "1nc0gn30"},
  {RAMP_NOUS,     (int)(sizeof(RAMP_NOUS)/sizeof(Glyph)),     "nousresearch"}
};
static const int NRAMPS = (int)(sizeof(RAMPS)/sizeof(Ramp));

static inline int rampIndex(const char* id) {
  if (!id) return 0;
  for (int i = 0; i < NRAMPS; i++) if (!strcmp(id, RAMPS[i].id)) return i;
  return -1;
}

/* BAYER_4X4 / BAYER_8X8 as integers over the divisor, exactly as in JS. */
static const int BAYER_4X4[4][4] = {{0,8,2,10},{12,4,14,6},{3,11,1,9},{15,7,13,5}};
static const int BAYER_8X8[8][8] = {
  { 0,32, 8,40, 2,34,10,42},{48,16,56,24,50,18,58,26},
  {12,44, 4,36,14,46, 6,38},{60,28,52,20,62,30,54,22},
  { 3,35,11,43, 1,33, 9,41},{51,19,59,27,49,17,57,25},
  {15,47, 7,39,13,45, 5,37},{63,31,55,23,61,29,53,21}
};

static const double DITHER_BAYER4 = 0.32;
static const double DITHER_BAYER8 = 0.36;
static const double SOBEL_THRESHOLD = 0.34;
static const int HIGHLIGHT[3] = {255, 250, 235};

struct Rgb { uint8_t r, g, b; };

/* TUBE_PALETTES, verbatim. */
struct Palette { const char* id; uint8_t r, g, b; };
static const Palette TUBES[] = {
  {"gold",212,175,55},{"amber",245,158,11},{"emerald",16,185,129},
  {"cyan",0,240,255},{"crimson",244,63,94},{"neon",192,132,252}
};
static const Palette PRESETS[] = {
  {"cyberBust",56,189,248},{"liquidChrome",241,245,249},{"torus4d",212,175,55},
  {"merkaba",192,132,252},{"datamosh",236,72,153},{"radar",52,211,153},
  {"sigil",245,158,11},{"audioReactive",192,132,252}
};
static const int NTUBES = (int)(sizeof(TUBES)/sizeof(Palette));
static const int NPRESETS = (int)(sizeof(PRESETS)/sizeof(Palette));

static inline lreal clamp01(lreal v) { return v < 0 ? 0 : (v > 1 ? 1 : v); }
/* JS Math.round: half away from zero for positives. */
static inline int js_round(lreal x) { return (int)floor((double)x + 0.5); }

/* rowsFor(cols, aspect, density=0.55) — verbatim. */
static inline int rowsFor(int cols, lreal aspect, lreal density = 0.55) {
  int r = js_round(cols * (1.0 / aspect) * density);
  return r < 18 ? 18 : r;
}

/* ------------------------------------------------------------------ fields -*/
/* Device-native field bank.  eval returns luminance in [0,1].
   nx,ny in [-1,1] (ny flipped: +1 at bottom), t in seconds, P the studio's
   parameter names (light vector, warp, seed, kSeg). */
struct FParams {
  lreal lx, ly;    // light direction
  lreal warp;
  lreal seed;
  lreal kSeg;
  /* Grid geometry.  sampleField() fills these in, so a field that draws
     something positional (the 1nc0gn30 wordmark) can work in CELL coordinates
     instead of guessing the aspect and drifting from the sampler. */
  lreal aspect;
  int   cols, rows;
  FParams() : lx(-0.35), ly(-0.35), warp(1.15), seed(0), kSeg(0),
              aspect(1.3333333), cols(0), rows(0) {}
};

namespace fields {

static inline lreal hash2(lreal x, lreal y) {
  lreal h = lsin(x * (lreal)127.1 + y * (lreal)311.7) * (lreal)43758.5453123;
  return h - lfloor(h);
}
static inline lreal vnoise(lreal x, lreal y) {
  lreal ix = lfloor(x), iy = lfloor(y);
  lreal fx = x - ix, fy = y - iy;
  lreal ux = fx * fx * ((lreal)3.0 - (lreal)2.0 * fx), uy = fy * fy * ((lreal)3.0 - (lreal)2.0 * fy);
  lreal a = hash2(ix, iy), b = hash2(ix + (lreal)1.0, iy);
  lreal c = hash2(ix, iy + (lreal)1.0), d = hash2(ix + (lreal)1.0, iy + (lreal)1.0);
  return (a * ((lreal)1.0 - ux) + b * ux) * ((lreal)1.0 - uy) + (c * ((lreal)1.0 - ux) + d * ux) * uy;
}
static inline lreal fbm(lreal x, lreal y, int oct) {
  lreal s = 0, a = (lreal)0.5, f = (lreal)1.0;
  for (int i = 0; i < oct; i++) { s += a * vnoise(x * f, y * f); f *= (lreal)2.0; a *= (lreal)0.5; }
  return s;
}

/* sigil: concentric rune rings with angular notches. */
static inline lreal sigil(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal r = lsqrt(nx * nx + ny * ny);
  lreal a = latan2(ny, nx);
  lreal rings = (lreal)0.5 + (lreal)0.5 * lsin(r * (lreal)22.0 - t * (lreal)1.6 + P.seed);
  lreal sp1 = lfabs(lsin(a * ((lreal)6.0 + P.kSeg)));
  lreal spokes = sp1 * sp1 * sp1;
  lreal sp2 = lfabs(lsin(a * (lreal)11.0 + t * (lreal)0.7));
  lreal sp2_2 = sp2 * sp2;
  lreal spokes2 = sp2_2 * sp2_2 * sp2_2;
  lreal v = rings * ((lreal)0.35 + (lreal)0.65 * spokes) + (lreal)0.4 * spokes2 * ((lreal)1.0 - r);
  lreal core = clamp01((lreal)1.0 - r * (lreal)2.2);
  v = v * (lreal)0.75 + core * (lreal)0.6;
  return clamp01(v);
}

/* radar: rotating sweep with range rings and soft blips. */
static inline lreal radar(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal r = lsqrt(nx * nx + ny * ny);
  lreal a = latan2(ny, nx);
  if (r > (lreal)1.05) return (lreal)0.06;
  lreal rings = (lreal)0.55 + (lreal)0.45 * lcos(r * (lreal)26.0 - t * (lreal)0.8);
  lreal sweepA = lfmod(t * (lreal)1.7, (lreal)6.2831853);
  lreal d = a - sweepA;
  while (d > (lreal)3.14159265) d -= (lreal)6.2831853;
  while (d < (lreal)-3.14159265) d += (lreal)6.2831853;
  lreal sweep = lexp(-lfabs(d) * (lreal)2.6);
  lreal trail = (d < 0) ? lexp(d * (lreal)2.0) * (lreal)0.5 : (lreal)0.0;
  lreal bf = fbm(nx * (lreal)3.0 + P.seed, ny * (lreal)3.0 - P.seed, 3);
  lreal bf2 = bf * bf;
  lreal blip = (bf2 * bf2 * bf2) * (lreal)3.0;
  lreal v = rings * (lreal)0.34 + sweep * (lreal)0.95 + trail * (lreal)0.5 + blip * sweep;
  return clamp01(v);
}

/* torus4d: 4D lattice torus projected to 2D, shaded. */
static inline lreal torus4d(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal R = (lreal)0.62, r = (lreal)0.26;
  lreal u = latan2(ny, nx) + t * (lreal)0.5;
  lreal v = (lsqrt(nx * nx + ny * ny) - R) / r;
  lreal cs = lcos(u * P.warp), sn = lsin(u * P.warp);
  lreal cs2 = lcos(v * P.warp + t * (lreal)0.9), sn2 = lsin(v * P.warp - t * (lreal)0.6);
  lreal x = R + r * cs + (lreal)0.22 * cs2;
  lreal y = R + r * sn + (lreal)0.22 * sn2;
  lreal z = r * sn * cs2 + (lreal)0.18 * cs;
  lreal lum = z * (lreal)0.9 + (lreal)0.5 + (lreal)0.25 * lsin(x * (lreal)9.0 + y * (lreal)9.0 + t);
  return clamp01(lum);
}

/* merkaba: two counter-rotating tetrahedra read as a star lattice. */
static inline lreal merkaba(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal a1 = t * (lreal)0.6 + P.seed, a2 = -t * (lreal)0.9 - P.seed;
  lreal c1 = lcos(a1), s1 = lsin(a1), c2 = lcos(a2), s2 = lsin(a2);
  lreal x1 = nx * c1 - ny * s1, y1 = nx * s1 + ny * c1;
  lreal x2 = nx * c2 - ny * s2, y2 = nx * s2 + ny * c2;
  lreal tri1 = lfabs(x1) + lfabs(y1) - (lreal)0.7;
  lreal tri2 = lfabs(x2) + lfabs(y2) - (lreal)0.7;
  lreal e1 = lexp(-lfabs(tri1) * (lreal)14.0), e2 = lexp(-lfabs(tri2) * (lreal)14.0);
  lreal glow = lexp(-(nx * nx + ny * ny) * (lreal)3.0) * (lreal)0.5;
  return clamp01(e1 * (lreal)0.9 + e2 * (lreal)0.9 + glow);
}

/* liquidChrome: warped fbm metal. */
static inline lreal liquidChrome(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal w = P.warp;
  lreal qx = fbm(nx * (lreal)2.0 + t * (lreal)0.25, ny * (lreal)2.0, 3);
  lreal qy = fbm(nx * (lreal)2.0, ny * (lreal)2.0 - t * (lreal)0.22, 3);
  lreal n = fbm(nx * (lreal)3.0 * w + qx * (lreal)1.5, ny * (lreal)3.0 * w + qy * (lreal)1.5, 4);
  lreal band = lsin(n * (lreal)12.0 + t * (lreal)0.8) * (lreal)0.5 + (lreal)0.5;
  lreal lum = (lreal)0.25 + (lreal)0.75 * lpow(band, (lreal)1.4);
  lreal sp = clamp01((lreal)1.0 - lfabs(n - (lreal)0.5) * (lreal)2.0);
  lreal spec = sp * sp * sp;
  return clamp01(lum * (lreal)0.7 + spec * (lreal)0.6);
}

/* datamosh: blocky temporal corruption. */
static inline lreal datamosh(lreal nx, lreal ny, lreal t, const FParams& P) {
  int bx = (int)lfloor((nx + (lreal)1.0) * (lreal)14.0);
  int by = (int)lfloor((ny + (lreal)1.0) * (lreal)10.0);
  int fr = (int)lfloor(t * (lreal)6.0);
  lreal h = hash2(bx * (lreal)7.13 + fr * (lreal)0.37 + P.seed, by * (lreal)3.71);
  lreal shift = (h - (lreal)0.5) * (lreal)0.5;
  lreal v = fbm(nx * (lreal)2.4 + shift, ny * (lreal)2.4 + shift * (lreal)0.6, 3);
  lreal band = (lfmod(ny + h * (lreal)0.3, (lreal)0.28) < (lreal)0.12) ? (lreal)0.45 : (lreal)0.0;
  return clamp01(v * (lreal)0.9 + band);
}

/* cyberBust: silhouette head/chip motif with rim light. */
static inline lreal cyberBust(lreal nx, lreal ny, lreal t, const FParams& P) {
  (void)P;
  lreal x = nx * (lreal)0.9, y = ny * (lreal)0.9;
  lreal head = (lreal)1.0 - (x * x * (lreal)1.6 + (y + (lreal)0.15) * (y + (lreal)0.15) * (lreal)1.3);
  lreal shoulder = (lreal)1.0 - ((lfabs(x) - (lreal)0.55) * (lfabs(x) - (lreal)0.55) * (lreal)3.0 + (y - (lreal)0.62) * (y - (lreal)0.62) * (lreal)6.0);
  lreal shape = (head > 0) ? head : (shoulder > 0 ? shoulder * (lreal)0.6 : 0);
  lreal rim = lexp(-lfabs(shape) * (lreal)9.0);
  lreal grid = (lreal)0.5 + (lreal)0.5 * lsin(x * (lreal)30.0 + t) * lsin(y * (lreal)30.0 - t * (lreal)0.7);
  lreal scan = (lreal)0.5 + (lreal)0.5 * lsin((y - t) * (lreal)60.0);
  lreal v = shape * (lreal)0.8 + rim * (lreal)0.7 + grid * (lreal)0.12 * (shape > 0 ? (lreal)1.0 : (lreal)0.0) + scan * (lreal)0.05;
  return clamp01(v);
}

/* audioReactive: radial spectrum bloom driven by P.kSeg as level. */
static inline lreal audioReactive(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal r = lsqrt(nx * nx + ny * ny);
  lreal a = latan2(ny, nx);
  lreal level = P.kSeg;
  lreal bars = (lreal)0.5 + (lreal)0.5 * lsin(a * (lreal)16.0 + t * (lreal)2.0);
  lreal radial = lexp(-lfabs(r - ((lreal)0.25 + level * (lreal)0.6)) * (lreal)6.0);
  lreal core = lexp(-r * (lreal)4.0) * ((lreal)0.4 + level);
  lreal v = radial * ((lreal)0.6 + bars * (lreal)0.7) + core;
  return clamp01(v);
}

/* plasma: classic additive sines (kept as a low-cost fallback). */
static inline lreal plasma(lreal nx, lreal ny, lreal t, const FParams& P) {
  lreal v = lsin(nx * (lreal)3.0 + t) + lsin(ny * (lreal)4.0 - t * (lreal)0.8)
          + lsin((nx + ny) * (lreal)2.5 + t * (lreal)1.3) + lsin(lsqrt(nx * nx + ny * ny) * (lreal)6.0 - t * (lreal)2.0);
  return clamp01(v * (lreal)0.125 + (lreal)0.5 + P.seed * (lreal)0.0);
}

/* ------------------------------------------------------------- 1nc0gn30 ---*/
/* The brand art, on the panel.  This rasterises the 1nc0gn30 wordmark into the
   CELL grid, so it is drawn by whatever ramp / tube / Sobel / diffusion the
   panel is switched to — the mark runs through the engine instead of being a
   sticker painted over it.

   The six glyph bitmaps are the same 5x7 pattern as PanelDraw.h's UI font for
   these characters (checked against tools/font_proof.py's dump), kept local
   because LatticeCore must not depend on PanelDraw — PanelDraw includes THIS. */
static const uint8_t BRAND_FONT[6][7] = {
  {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E},  /* 1 */
  {0x11,0x19,0x15,0x13,0x11,0x11,0x11},  /* N */
  {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E},  /* C */
  {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E},  /* 0 — slashed, cannot read as O */
  {0x0E,0x11,0x10,0x17,0x11,0x11,0x07},  /* G */
  {0x1F,0x02,0x04,0x02,0x01,0x11,0x0E}   /* 3 */
};

static inline int brandGlyph(char c) {
  switch (c) {
    case '1': return 0;
    case 'N': return 1;
    case 'C': return 2;
    case '0': return 3;
    case 'G': return 4;
    case '3': return 5;
    default:  return -1;
  }
}

static const char BRAND_WORD[] = "1NC0GN30";
static const int  BRAND_ADV = 6;   /* glyph + 1 cell gap */
static const int  BRAND_GW  = 5;
static const int  BRAND_GH  = 7;

/* ------------------------------------------------------- zoth world marks ---*
   The same rasteriser, generalised so any wordmark can run through the engine.
   `1nc0gn30` keeps its exact proven glyphs above; the zoth world adds the
   NousResearch logo, the NullAI GhostByte mark and the zoth agents wordmark.
   Each new mark is a real lattice field, so it responds to whatever ramp / tube /
   Sobel / diffusion the panel is switched to — the art lives in the engine, it is
   not a sticker painted over it. */
static const uint8_t BRAND_FONT36[36][7] = {
  {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E},{0x04,0x0C,0x04,0x04,0x04,0x04,0x0E},
  {0x0C,0x06,0x06,0x0C,0x1C,0x00,0x00},{0x1F,0x02,0x04,0x02,0x01,0x11,0x0E},
  {0x04,0x0C,0x1C,0x1E,0x06,0x00,0x00},{0x0C,0x18,0x0C,0x06,0x0C,0x00,0x00},
  {0x04,0x18,0x1E,0x1A,0x0E,0x00,0x00},{0x0E,0x06,0x04,0x0C,0x08,0x00,0x00},
  {0x0C,0x1E,0x0E,0x1E,0x1E,0x00,0x00},{0x0C,0x1E,0x1E,0x0E,0x0C,0x00,0x00},
  {0x04,0x0C,0x0E,0x1E,0x1B,0x00,0x00},{0x0C,0x1A,0x1E,0x1A,0x1E,0x00,0x00},
  {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E},{0x0C,0x1B,0x1B,0x1B,0x1E,0x00,0x00},
  {0x0C,0x18,0x1C,0x18,0x1C,0x00,0x00},{0x0C,0x18,0x1C,0x18,0x18,0x00,0x00},
  {0x0E,0x11,0x10,0x17,0x11,0x11,0x07},{0x0A,0x1B,0x1F,0x1B,0x1B,0x00,0x00},
  {0x08,0x18,0x18,0x18,0x18,0x00,0x00},{0x08,0x08,0x08,0x08,0x08,0x18,0x00},
  {0x02,0x1E,0x1C,0x1E,0x1B,0x00,0x00},{0x08,0x18,0x18,0x18,0x1C,0x00,0x00},
  {0x09,0x1B,0x1F,0x1F,0x19,0x00,0x00},{0x11,0x19,0x15,0x13,0x11,0x11,0x11},
  {0x04,0x1B,0x1B,0x1B,0x0E,0x00,0x00},{0x0C,0x1A,0x1A,0x1C,0x18,0x00,0x00},
  {0x04,0x1B,0x1B,0x1B,0x0E,0x02,0x00},{0x0C,0x1A,0x1E,0x1E,0x1A,0x00,0x00},
  {0x0C,0x18,0x1C,0x06,0x1E,0x00,0x00},{0x1E,0x0C,0x0C,0x0C,0x0C,0x00,0x00},
  {0x0A,0x1B,0x1B,0x1B,0x0E,0x00,0x00},{0x10,0x1B,0x0A,0x0E,0x0C,0x00,0x00},
  {0x12,0x1E,0x1F,0x0D,0x0D,0x00,0x00},{0x12,0x0E,0x0C,0x0E,0x1A,0x00,0x00},
  {0x09,0x0F,0x06,0x04,0x04,0x00,0x00},{0x0E,0x06,0x0C,0x08,0x1E,0x00,0x00}
};
/* index into BRAND_FONT36 by char: '0'..'9' -> 0..9, 'A'..'Z' -> 10..35 */
static inline int brandG36(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'Z') return c - 'A' + 10;
  return -1;
}
/* Generic centred brand renderer.  Same geometry and sweep as `1nc0gn30`, but
   the word, glyph table, index function and advance are parameters. `adv` is
   the cells per glyph; words too wide for the panel get a tighter advance so
   every mark fits on-screen (NOUSRESEARCH at 6px = 71 cells > 58 cols). */
static inline lreal brandWord(const char* word, const uint8_t (*font)[7],
                              int (*gidx)(char), int len, int adv,
                              lreal nx, lreal ny, lreal t, const FParams& P) {
  const int cols = P.cols, rows = P.rows;
  if (cols < 12 || rows < 10 || len < 1 || adv < 1) return 0.0;
  lreal u = (nx / (P.aspect * 0.72) + 1.0) * 0.5;
  lreal v = (ny + 1.0) * 0.5;
  int c = (int)js_round(u * (cols - 1));
  int r = (int)js_round(v * (rows - 1));
  if (c < 0) c = 0; if (c >= cols) c = cols - 1;
  if (r < 0) r = 0; if (r >= rows) r = rows - 1;
  const int artW = len * adv - 1;
  const int x0 = (cols - artW) / 2;
  const int y0 = (rows - BRAND_GH) / 2;
  int ax = c - x0, ay = r - y0;
  if (ax >= 0 && ax < artW && ay >= 0 && ay < BRAND_GH) {
    int gi = gidx(word[ax / adv]);
    int px = ax % adv;
    if (gi >= 0 && px < BRAND_GW &&
        (font[gi][ay] & (1 << (BRAND_GW - 1 - px)))) {
      lreal sweep = fmod((lreal)t * 0.35, (lreal)1.6) - (lreal)0.3;
      lreal su = (lreal)ax / (lreal)artW;
      lreal d = su - sweep;
      return clamp01(0.88 + exp(-d * d * 26.0) * 0.28);
    }
  }
  if (c == 0 || c == cols - 1 || r == 0 || r == rows - 1) return 0.38;
  lreal sh   = fbm(nx * 2.2 + t * 0.10, ny * 2.2 - t * 0.08, 3);
  lreal band = 0.5 + 0.5 * sin((v * rows - t * 3.0) * 0.9);
  return clamp01(0.05 + sh * 0.17 + band * 0.05);
}
/* Advance that fits `len` glyphs of width BRAND_ADV into a `cols`-wide panel,
   clamping so single words never clip off-screen (but never below 3px/glyph). */
static inline int brandAdv(int cols, int len) {
  if (len < 1 || cols < 12) return BRAND_ADV;
  int adv = (cols - 6) / len;
  if (adv > BRAND_ADV) adv = BRAND_ADV;
  if (adv < 3) adv = 3;
  return adv;
}
/* The four zoth-world marks.  Each is a word run through the shared renderer. */
static inline lreal brandNous(lreal nx, lreal ny, lreal t, const FParams& P) {
  return brandWord("NOUSRESEARCH", BRAND_FONT36, brandG36, 12,
                   brandAdv(P.cols, 12), nx, ny, t, P);
}
static inline lreal brandGhostByte(lreal nx, lreal ny, lreal t, const FParams& P) {
  return brandWord("GHOSTBYTE", BRAND_FONT36, brandG36, 9,
                   brandAdv(P.cols, 9), nx, ny, t, P);
}
static inline lreal brandZoth(lreal nx, lreal ny, lreal t, const FParams& P) {
  return brandWord("ZOTH", BRAND_FONT36, brandG36, 4,
                   brandAdv(P.cols, 4), nx, ny, t, P);
}
/* `1nc0gn30` is unchanged: same proven 6-glyph mark, same geometry. */
static inline lreal brand(lreal nx, lreal ny, lreal t, const FParams& P) {
  return brandWord(BRAND_WORD, BRAND_FONT, brandGlyph,
                   (int)(sizeof(BRAND_WORD) - 1), BRAND_ADV, nx, ny, t, P);
}

static inline lreal eval(const char* name, lreal nx, lreal ny, lreal t, const FParams& P) {
  if (!name) return plasma(nx, ny, t, P);
  if (!strcmp(name, "sigil"))         return sigil(nx, ny, t, P);
  if (!strcmp(name, "radar"))         return radar(nx, ny, t, P);
  if (!strcmp(name, "torus4d"))       return torus4d(nx, ny, t, P);
  if (!strcmp(name, "merkaba"))       return merkaba(nx, ny, t, P);
  if (!strcmp(name, "liquidChrome"))  return liquidChrome(nx, ny, t, P);
  if (!strcmp(name, "datamosh"))      return datamosh(nx, ny, t, P);
  if (!strcmp(name, "cyberBust"))     return cyberBust(nx, ny, t, P);
  if (!strcmp(name, "audioReactive")) return audioReactive(nx, ny, t, P);
  if (!strcmp(name, "1nc0gn30"))      return brand(nx, ny, t, P);
  if (!strcmp(name, "nousresearch"))  return brandNous(nx, ny, t, P);
  if (!strcmp(name, "ghostbyte"))     return brandGhostByte(nx, ny, t, P);
  if (!strcmp(name, "zoth"))          return brandZoth(nx, ny, t, P);
  return plasma(nx, ny, t, P);
}

static const char* FIELD_IDS[] = {"sigil","radar","torus4d","merkaba","liquidChrome",
                                  "datamosh","cyberBust","audioReactive","1nc0gn30",
                                  "nousresearch","ghostbyte","zoth"};
static const int NFIELDS = (int)(sizeof(FIELD_IDS)/sizeof(char*));

} // namespace fields

/* -------------------------------------------------------------- sampler ---*/
/* sampleField: verbatim coordinate mapping.  lum must hold rows*cols lum_t.
   Evaluated in lreal (double, like JS Number) and stored at 32 bits, which is
   exactly what JS does when it writes into its Float32Array. */
static inline void sampleField(const char* fieldName, int cols, int rows,
                               lreal t, lreal aspect, const FParams& P, lum_t* lum) {
  /* Hand the grid geometry to the fields (see FParams::cols/rows).  A field
     that draws positionally — `1nc0gn30` — needs cell coordinates, and it must
     get them from here rather than hard-coding the aspect and drifting from
     the sampler. */
  FParams Pg = P;
  Pg.aspect = aspect; Pg.cols = cols; Pg.rows = rows;

  int ft = 0;
  for (int r = 0; r < rows; r++) {
    lreal ny = (rows == 1) ? 0 : ((lreal)r / (rows - 1)) * 2 - 1;
    for (int c = 0; c < cols; c++) {
      lreal nx = (cols == 1) ? 0 : (((lreal)c / (cols - 1)) * 2 - 1) * aspect * 0.72;
      lum[ft++] = (lum_t)fields::eval(fieldName, nx, ny, t, Pg);
    }
  }
}

/* lumToGlyph: returns index into ramp (not the glyph) so the caller can colour
   by the same index.  Mirrors JS lumToGlyph exactly. */
static inline int lumToRampIndex(lreal v, int K, const char* mode,
                                 int row, int col) {
  lreal d = v;
  if (mode && !strcmp(mode, "bayer4")) {
    lreal th = BAYER_4X4[row & 3][col & 3] / 16.0;
    d = clamp01(v + (th - 0.5) * DITHER_BAYER4);
  } else if (mode && !strcmp(mode, "bayer8")) {
    lreal th = BAYER_8X8[row & 7][col & 7] / 64.0;
    d = clamp01(v + (th - 0.5) * DITHER_BAYER8);
  }
  int idx = (int)floor((double)(d * K));
  if (idx < 0) idx = 0;
  if (idx > K - 1) idx = K - 1;
  return idx;
}

/* sobelGlyph: returns the direction stroke as an ASCII char, or 0 for none. */
static inline char sobelGlyph(const lum_t* lum, int cols, int rows,
                              int row, int col, lreal threshold) {
  if (row <= 0 || row >= rows - 1 || col <= 0 || col >= cols - 1) return 0;
  /* Each read is promoted to lreal before any operator runs, so the kernel is
     evaluated in double — matching JS, where a Float32Array read widens to a
     Number first and all arithmetic is therefore double. */
  #define L(rr, cc) ((lreal)lum[(rr) * cols + (cc)])
  lreal gx =
    -L(row - 1, col - 1) + L(row - 1, col + 1)
    - 2 * L(row, col - 1) + 2 * L(row, col + 1)
    - L(row + 1, col - 1) + L(row + 1, col + 1);
  lreal gy =
    -L(row - 1, col - 1) - 2 * L(row - 1, col) - L(row - 1, col + 1)
    + L(row + 1, col - 1) + 2 * L(row + 1, col) + L(row + 1, col + 1);
  #undef L
  lreal mag = sqrt((double)(gx * gx + gy * gy));
  if (mag > threshold) {
    lreal deg = fmod(((atan2((double)gy, (double)gx) * 180.0) / M_PI) + 180.0, 180.0);
    if (deg < 22.5 || deg >= 157.5) return '|';
    if (deg < 67.5) return '/';
    if (deg < 112.5) return '-';
    return '\\';
  }
  return 0;
}

/* diffusion: Atkinson / Floyd-Steinberg, verbatim weights.  out holds ramp
   INDICES (0..K-1) so colour still comes from the original luminance. */
static inline void diffusion(const lum_t* lum, int w, int h, int K,
                             const char* kind, lreal strength,
                             uint8_t* outIdx) {
  /* buf is 32-bit on purpose: JS does `new Float32Array(lum)` and `buf[i] +=
     err*w`, so each accumulation is a double add rounded back to float. */
  lum_t* buf = (lum_t*)malloc(sizeof(lum_t) * w * h);
  memcpy(buf, lum, sizeof(lum_t) * w * h);
  lreal amt = (strength < 0) ? 1.0 : strength;   /* JS: undefined -> 1.0 */
  for (int y = 0; y < h; y++) {
    for (int x = 0; x < w; x++) {
      int i = y * w + x;
      lreal v = clamp01((lreal)buf[i]);
      int idx = (int)floor((double)(v * K));
      if (idx < 0) idx = 0;
      if (idx > K - 1) idx = K - 1;
      outIdx[i] = (uint8_t)idx;
      lreal q = ((lreal)idx + 0.5) / K;
      lreal err = (v - q) * amt;
      #define SPREAD(xx, yy, ww) do { int _x=(xx); int _y=(yy); \
        if (_x>=0 && _x<w && _y>=0 && _y<h) \
          buf[_y*w+_x] = (lum_t)((lreal)buf[_y*w+_x] + err*(ww)); } while(0)
      if (kind && !strcmp(kind, "atkinson")) {
        SPREAD(x + 1, y, 1.0 / 8);     SPREAD(x + 2, y, 1.0 / 8);
        SPREAD(x - 1, y + 1, 1.0 / 8); SPREAD(x, y + 1, 1.0 / 8); SPREAD(x + 1, y + 1, 1.0 / 8);
        SPREAD(x, y + 2, 1.0 / 8);
      } else {
        SPREAD(x + 1, y, 7.0 / 16);    SPREAD(x - 1, y + 1, 3.0 / 16);
        SPREAD(x, y + 1, 5.0 / 16);    SPREAD(x + 1, y + 1, 1.0 / 16);
      }
      #undef SPREAD
    }
  }
  free(buf);
}

/* colorFor: verbatim highlight rule. */
static inline Rgb colorFor(lreal v, uint8_t tr, uint8_t tg, uint8_t tb) {
  if (v > 0.82) return Rgb{(uint8_t)HIGHLIGHT[0], (uint8_t)HIGHLIGHT[1], (uint8_t)HIGHLIGHT[2]};
  lreal k = 0.35 + v * 0.65;
  return Rgb{(uint8_t)js_round(tr * k), (uint8_t)js_round(tg * k), (uint8_t)js_round(tb * k)};
}

/* --------------------------------------------------------------- frame ----*/
/* One rendered lattice frame: per-cell glyph kind + params + rgb565 colour. */
struct Cell {
  uint16_t cp;
  uint8_t  kind;
  uint8_t  rampIdx;
  uint16_t rgb565;
};

static inline uint16_t toRgb565(const Rgb& c) {
  return (uint16_t)(((c.r & 0xF8) << 8) | ((c.g & 0xFC) << 3) | (c.b >> 3));
}

struct Scene {
  int cols, rows;
  int rampId;
  const Ramp* ramp;
  Rgb tube;
  lum_t* lum;         // 32-bit storage, like the studio's Float32Array
  uint8_t* diffIdx;   // null unless atkinson/floyd
  Cell* cells;
};

static inline void sceneFree(Scene& s) {
  if (s.lum)     { free(s.lum); s.lum = 0; }
  if (s.diffIdx) { free(s.diffIdx); s.diffIdx = 0; }
  if (s.cells)   { free(s.cells); s.cells = 0; }
}

/* Full pipeline: field -> glyphs -> colour.  Allocates; call sceneFree.
   sobel=true uses the contour override; diffusion runs for atkinson/floyd. */
static inline bool renderScene(Scene& s, const char* fieldName, int cols, int rows,
                               lreal t, lreal aspect, const FParams& P,
                               int rampId, const char* tubeId, bool sobel,
                               lreal threshold, lreal diffusionStrength) {
  memset(&s, 0, sizeof(s));
  if (rampId < 0 || rampId >= NRAMPS) rampId = 0;
  s.cols = cols; s.rows = rows; s.rampId = rampId;
  s.ramp = &RAMPS[rampId];
  int K = s.ramp->n;
  const char* mode = s.ramp->id;

  int tr = 212, tg = 175, tb = 55;
  if (tubeId) for (int i = 0; i < NTUBES; i++)
    if (!strcmp(tubeId, TUBES[i].id)) { tr = TUBES[i].r; tg = TUBES[i].g; tb = TUBES[i].b; }
  s.tube = Rgb{(uint8_t)tr, (uint8_t)tg, (uint8_t)tb};

  int n = cols * rows;
  s.lum = (lum_t*)malloc(sizeof(lum_t) * n);
  s.cells = (Cell*)malloc(sizeof(Cell) * n);
  if (!s.lum || !s.cells) { sceneFree(s); return false; }

  sampleField(fieldName, cols, rows, t, aspect, P, s.lum);

  bool isDiff = (!strcmp(mode, "atkinson") || !strcmp(mode, "floyd"));
  if (isDiff) {
    s.diffIdx = (uint8_t*)malloc(n);
    if (!s.diffIdx) { sceneFree(s); return false; }
    diffusion(s.lum, cols, rows, K, mode, diffusionStrength, s.diffIdx);
  }

  for (int r = 0; r < rows; r++) {
    for (int c = 0; c < cols; c++) {
      int i = r * cols + c;
      lreal v = s.lum[i];
      int idx;
      if (isDiff) {
        idx = s.diffIdx[i];
      } else {
        idx = lumToRampIndex(v, K, sobel ? mode : 0, r, c);
      }
      const Glyph& g = s.ramp->g[idx];
      uint16_t cp = g.cp;
      uint8_t kind = g.kind;
      if (sobel) {
        char e = sobelGlyph(s.lum, cols, rows, r, c, threshold);
        if (e) { cp = (uint16_t)(uint8_t)e; kind = G_TEXT; }
      }
      Rgb col = colorFor(v, s.tube.r, s.tube.g, s.tube.b);
      Cell& cell = s.cells[i];
      cell.cp = cp; cell.kind = kind; cell.rampIdx = (uint8_t)idx;
      cell.rgb565 = toRgb565(col);
    }
  }
  return true;
}

} // namespace lattice
#endif // LATTICE_CORE_H
