/* ============================================================================
   bot_config.h — ZOTH lattice bot (LAFVIN ESP32-S3 N16R8 shield)
   Hardware pins are the board's real, documented ones (from the vendor tree's
   config.h pinout section).  NO credentials live in this repo: Wi-Fi / host
   values come from bot_secrets.h, which is git-ignored.
   ========================================================================== */
#ifndef BOT_CONFIG_H
#define BOT_CONFIG_H

#define BOT_APP_NAME    "ZOTH LATTICE"
#define BOT_APP_VERSION "v4.0"

/* --- Display: 2.0" ST7789 IPS TFT via SPI (240x320, landscape 320x240) -----*/
#define DISP_PIN_SCLK   41
#define DISP_PIN_MOSI   40
#define DISP_PIN_DC     39
#define DISP_PIN_CS     47
#define DISP_PIN_RST    -1
#define DISP_WIDTH      240
#define DISP_HEIGHT     320
#define DISP_FREQ_WRITE 40000000
#define DISP_INVERT     true
/* Landscape logical size after setRotation(1) */
#define SCR_W           320
#define SCR_H           240

/* --- Audio: ES8311 codec + I2S + PA ----------------------------------------*/
#define AUDIO_PIN_PA_EN   48
#define AUDIO_PIN_MCLK    38
#define AUDIO_PIN_BCLK    14
#define AUDIO_PIN_LRCK    13
#define AUDIO_PIN_DOUT    45   /* ESP -> ES8311 DAC  (speaker) */
#define AUDIO_PIN_DIN     12   /* ES7210@0x41 ADC -> ESP (microphone, verified live via GPIO toggle scan!) */
#define AUDIO_I2C_SDA     1
#define AUDIO_I2C_SCL     2
#define AUDIO_CODEC_ADDR  0x18
#define AUDIO_SAMPLE_RATE 16000  /* matches the vendor companion + host STT     */

/* Default ES7210 / ES8311 mic gain (0xE4 maps to ES7210 PGA +34.5 dB for
   conversational desk distance 1-3 ft; ES8311 fallback 0x1A = +30 dB). */
#define AUDIO_ADC_VOL_DEFAULT  0xE4
#define AUDIO_PGA_REG_DEFAULT  0x1A

/* Speaker playback ring buffer in PSRAM: 131072 int16 samples = 256 KB
   (~8.19 s of 16 kHz mono audio) so USB TTS bursts never underrun. */
#define SPK_RING_SAMPLES       131072

/* Dual-codec LAFVIN shield auto-detects ES7210 mic ADC at 0x40 or 0x41 on boot
   (verified at 0x41 on LAFVIN ESP32-S3 N16R8 shield with I2S DIN = GPIO 12). */
#define MIC_CODEC_ES7210  1
#define ES7210_I2C_ADDR   0x41

/* --- Buttons ---------------------------------------------------------------*/
#define BTN_UP_PIN        20
#define BTN_DOWN_PIN      19
#define BTN_DEBOUNCE_MS   35
#define BTN_LONGPRESS_MS  350
#define BTN_DOWN_LONG_MS  650
#define BTN_DOUBLE_TAP_MS 320

/* --- Voice capture / VAD defaults -----------------------------------------*/
#define VOICE_MAX_MS            8000
#define VOICE_MIN_MS            1300
#define VOICE_SILENCE_END_MS    1050
#define VOICE_VAD_RMS_THRESH    0.011f
#define VOICE_SPEAK_COOLDOWN_MS 750
#define VOICE_PREROLL_SAMPLES   11200  /* 0.70 s @ 16 kHz circular PSRAM pre-roll */

/* --- Host agent chip (host/zoth_agents.py) ---------------------------------*/
#define AGENT_POLL_MS     3000

/* --- Serial + web ---------------------------------------------------------*/
#define SERIAL_BAUD       921600
#define WEB_SERVER_PORT   80

/* --- Lattice defaults -----------------------------------------------------*/
/* Cell grid for 320x240.  aspect = SCR_W/SCR_H.  rows derived by rowsFor(). */
#define LATTICE_COLS      58
#define LATTICE_ASPECT    (1.3333333)
#define LATTICE_FPS       30

#endif // BOT_CONFIG_H
