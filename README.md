# ZOTH LATTICE v4.0 — LAFVIN ESP32-S3 Precision Acoustic, Multi-HUD & Telepresence Deck

Standalone firmware, streaming host bridge, and dual-theme Web App GUI (**Obsidian Dark** + **Editorial Ivory Light**) for the **LAFVIN ESP32-S3 N16R8 AI Chatbot Shield** (`320×240` ST7789 IPS TFT + `ES8311` speaker DAC + `ES7210` 4-channel microphone ADC + `8 MB` OPI PSRAM).

Runs **100% locally over USB-Serial (921600 baud)** with zero cloud APIs and LAN / Tailscale phone access (`--lan --https-port 8444`):

- **Precision Acoustic Instrument Web Deck (`v4.0`)**: Dual Obsidian Dark & Editorial Ivory Alabaster themes (`T` shortcut, persisted in `localStorage`), instant-boot machined `4:3` hardware TFT chassis with hover touch-zone guides & active phosphor tube LED, 60fps 24-band peak-hold FFT + dBFS graticule oscilloscope, inline AI quick-ask on the Live Console, live shader preview monitor + phosphor tube swatches on the Visuals tab, RSSI micro-bars + search/filter on the RF tab, and raw framebuffer log filtering.
- **Upgraded On-Board `320×240` ST7789 TFT HUDs (`v4.0`)**: Sensitive ambient auto-gain oscilloscope with quadrant reticle & live `dBFS` readout, high-frequency tilt-compensated 16-band Goertzel FFT with horizontal dB grid & peak-hold caps, and a Desk Clock HUD with precision corner brackets plus a live 16-band ambient phosphor equalizer horizon.
- **1-Click Local / External Drive & `rclone` Cloud Archive Export (`v3.3`)**: Export live `320×240` HD TFT snapshots (`.png`), audio bookmarks / 30s DVR clips (`.wav`), or full session bundles (`.png` + `.wav` + Whisper captions & telemetry `.json`) directly to `./exports/` or a configurable external drive (`ZOTH_PASSPORT_MOUNT` / `ZOTH_PASSPORT_SUBDIR` in `.env.local`, see `.env.example`) and optionally sync asynchronously to any `rclone` remote (`ZOTH_GDRIVE_DEST`) via `GET/POST /api/exports`.
- **Real-Time Physical TFT Brightness Dimmer (`v3.3`)**: Software RGB565 scanline luminance scaling (`{"bright":0..100}`, persisted in NVS and wired into the Web Cockpit slider & presets) dims the physical ST7789 display down to a warm night glow while keeping the `320×240 HD` phone screen mirror 100% full brightness.
- **4 Live On-Board `320×240` TFT HUD Modes (`v3.2`)**: Switch seamlessly between **Lattice** (12 fields × 12 ramps × 6 phosphor tubes), **Audio Scope** (real-time 128-point ES7210 waveform + 16-band Goertzel spectrum analyzer with falling peak-hold caps), **Telemetry Cockpit** (live ESP32-S3 die temp °C, uptime, heap/PSRAM, ES7210 dB gain, VAD/floor, host stats, RF survey), and **Desk Clock** (scale-4 giant clock / countdown timer with dual phosphor equalizer rails) — persisted to NVS and mirrored pixel-perfect at `320×240 HD`.
- **One-Tap Operating Profiles & Hardware Audio Bench (`v3.2`)**: Instant `Desk AI`, `Stealth Listen`, `Night Clock`, and `Loud Room` profiles (`POST /api/board/profile`), noise-floor recalibration (`{"recal":1}`), ES8311 frequency tone/sweep tester (`{"tone_hz":880}` / `{"sfx":"sweep"}`), and strict CP2102 `/dev/ttyUSB0` hardware port isolation (never probes `/dev/ttyACM*`).
- **Live 16 kHz Listen-In, Voice Clarity DSP, Live Whisper Captions & 45s DVR (`v3.1`)**: Stream live audio from the LAFVIN ES7210 4-mic array (plus Kokoro TTS replies) to your phone via auto-reconnecting WebAudio PCM16 (`/api/audio/pcm`, with 110 Hz HPF + soft compressor DSP & screen Wake Lock) or native WAV (`/api/audio/live.wav`), toggle **Silent Monitor** (suppresses VAD auto-wake), toggle **Live Captions** (100% local Whisper auto-transcribes room speech into timestamped captions + playable `.wav` clips), **Bookmark 15s Clips** (`/api/audio/bookmark/<id>.wav`), or download the last 30s DVR `.wav`.
- **Two-Way Phone Intercom & Quick-Phrase Megaphone (`v3.1`)**: Hold **TALK TO DEVICE** on your phone (over HTTPS `:8444`) to pipe your voice straight through the LAFVIN ES8311 speaker (`/api/audio/intercom`), tap one-click quick phrases, adjust/mute board speaker volume inline, or hold **ASK ZOTH AI**.
- **Pixel-Perfect `320×240` HD TFT Mirror, Stealth Blackout & Menu Shortcuts (`v3.1`)**: Streams native `320×240` HD PackBits-RLE RGB332 captures (`/api/screen.mjpg` & `/api/screen.png`) with smart 2×2 max-luma `160×120` fallback during live audio, tap-to-control / fullscreen viewer, one-tap on-device Menu jump bar, physical **Stealth Blackout** mode (`{"stealth":1}` keeps mirror & audio live while the physical TFT stays dark), and scannable **QR codes** (`/api/qr.svg`) for LAN, Tailscale, and HTTPS phone onboarding.
- **On-Device 320×240 Interactive Menu System (`Hold DOWN`)**: Navigate **Modes & Personas**, **16-Turn Convo History** (full reader + Replay Aloud), **Wardriving & RF** (passive Wi-Fi/BLE scans + AP detail card & RSSI bar), **Wi-Fi Connections** (live scan + 4 saved NVS profiles + standalone `/api/live.wav` Wi-Fi audio stream), **Settings**, and **Timers & System**.
- **Lossless 16-bit PCM Speaker Streaming & Barge-In**: 63-tap Blackman-sinc 24 kHz→16 kHz anti-aliased FIR + 110 Hz tiny-speaker HPF, 200 ms PSRAM pre-buffer (`rx_bad=0`, `underruns=0`), plus instant hardware/web **Barge-In** interrupt mid-sentence.
- **Hands-Free Voice ON by Default**: 0.70 s PSRAM circular pre-roll ring buffer (zero clipped first syllables), adaptive room noise-floor calibration, and 750 ms post-speaker echo lockout.
- **5 Hardware-Synced AI Personas**: Double-tap **UP** (or click on the Web Deck, or speak *"switch persona to architect"*) to cycle `ZOTH Core`, `Code Architect`, `GhostBox Concierge`, `Focus Coach`, and `Tactical Brief` — auto-syncing Kokoro voice, speed, system prompt, and phosphor tube.
- **Real Local Voice Skills**: Countdown timers synced live to the 320×240 TFT (`TMM:SS`) with speaker `"alarm"` chime, persistent Voice Memory Vault (`"remember that..."` / `"recall..."`), live Linux CPU/RAM/disk/battery telemetry (`"check system stats"`), safe AST math & unit conversions, and Hermes/AGY agent dispatch.
- **2-Page Auto-Paginating TFT Subtitles & Live Clock**: Long spoken replies wrap cleanly across 2 pages (`1/2` → `2/2`) alongside a live host clock and 12 FPU-accelerated visual fields × 12 glyph ramps × 6 phosphor tubes.
- **Passive Wi-Fi & BLE RF Survey + Host Wardrive / Defensive Audit Dashboard**.

---

## Verified Hardware Pinout (LAFVIN ESP32-S3 N16R8 Shield)

| Subsystem | Device / Chip | Pins / Address | Notes |
|---|---|---|---|
| MCU / Memory | ESP32-S3 QFN56 rev v0.2 | 16 MB Flash (QIO), 8 MB OPI PSRAM | `huge_app` partition |
| Display | ST7789 2.0" IPS TFT (`320×240`) | SCLK=41, MOSI=40, DC=39, CS=47, RST=-1 | 40 MHz SPI, 16-bit PSRAM sprite |
| I2C Audio Bus | ES8311 DAC + ES7210 Mic ADC | SDA=1, SCL=2 (`0x18`, `0x41`) | Auto-detected at boot; chip IDs `0x8311` / `0x7210` |
| I2S Full-Duplex | 16 kHz, 16-bit Philips stereo | MCLK=38 (4.096 MHz), BCLK=14, LRCK=13, DOUT=45, **DIN=12**, PA_EN=48 | MCLK starts before codec init; ES8311 SDPOUT tri-stated (`0x0A=0x4C`) |
| Speaker Buffer | Core 0 FreeRTOS task | 256 KB PSRAM ring (`131072` samples, ~8.2 s) | Click-free PA_EN gating + live `speakLevel()` envelope |
| Physical Buttons | `INPUT_PULLUP` tactile switches | UP=GPIO 20, DOWN=GPIO 19 | Hardware PTT, VAD chord, and visual cycling |

---

## Physical Shield Button Controls

| Action | Gesture | Behavior |
|---|---|---|
| **Instant Barge-In (While Speaking)** | Tap **UP** during playback | Immediately cuts speech, cancels Kokoro/Ollama stream, and starts listening right away |
| **Instant Silence (While Speaking)** | Tap **DOWN** during playback | Immediately cuts speech and returns cleanly to idle |
| **Cycle AI Persona** | Double-tap **UP** | Cycles `ZOTH Core → Architect → Concierge → Coach → Brief` (syncs Kokoro voice + phosphor tube + chime) |
| **Push-to-Talk Voice** | Hold **UP** (`>= 350 ms`), speak, release | Streams lossless 16 kHz G.711 μ-law audio over USB → Whisper STT → Local Skills / Ollama / Agents → lossless 16-bit PCM Kokoro voice out of shield speaker |
| **Hands-Free Voice (VAD)** | Press **UP + DOWN** together | Toggles adaptive noise-floor auto-listen mode (with 750 ms post-speaker echo cooldown) |
| **Next Visual Field** | Short press **UP** | Cycles 12 fields (`sigil`, `radar`, `torus4d`, `merkaba`, `liquidChrome`, `datamosh`, `cyberBust`, `audioReactive`, `1nc0gn30`, `nousresearch`, `ghostbyte`, `zoth`) |
| **Next Glyph Ramp** | Short press **DOWN** | Cycles 12 ramps (`ascii`, `braille`, `atkinson`, `floyd`, `bayer4`, `bayer8`, `blocks`, `katakana`, `newsprint`, `hex`, `1nc0gn30`, `nousresearch`) |
| **Open ZOTH OS Menu** | Hold **DOWN** (`>= 550 ms`) | Opens the 6-screen on-device menu (Modes, History, Wardriving, Wi-Fi, Settings, Timers/System). Inside menu: `UP/DN` moves cursor, `Hold UP` selects/toggles, `Hold DN` goes back/exits |
| **Next Phosphor Tube** | Double-tap **DOWN** | Cycles 6 tubes (`gold`, `amber`, `emerald`, `cyan`, `crimson`, `neon`) |

Settings (`field`, `ramp`, `tube`, `sobel`, `react`, `vol`, `vad`) persist automatically in ESP32 NVS (`Preferences`).

---

## Quick Start

### 1. Start the Companion Deck (Web App GUI + Phone LAN/HTTPS Listen-In Bridge)

```bash
./scripts/start_companion.sh --lan --https-port 8444
# or localhost-only:
.venv/bin/python host/zoth_os_server.py --host 127.0.0.1 --port 8000 --serial /dev/ttyUSB0
```

Open **`http://<LAN-or-Tailscale-IP>:8000`** on your phone (or **`https://<IP>:8444`** for two-way phone mic intercom) for:
- **Live & Listen-In Tab**: Real-time `320×240` hardware TFT mirror (`/api/screen.mjpg`), hardware D-Pad remote, live 16 kHz ES7210 listen-in (`/api/audio/pcm` + `/api/audio/live.wav`), 64-band FFT oscilloscope, Silent Monitor toggle, 30s DVR `.wav` download, Hold-to-Talk Intercom, quick TTS megaphone, and SFX soundboard.
- **AI, Voice & Agents Tab**: Live chat transcript, 5 hardware-synced personas, Ollama model switcher, Kokoro voice/speed selector, countdown timers, Voice Memory Vault, and Hermes/AGY agent dispatch.
- **Visuals & Audio HW Tab**: 12 fields × 12 glyph ramps × 6 phosphor tubes, Sobel/Audio-Reactive/Pause/VAD toggles, speaker volume, ES7210 mic gain, VAD threshold, and codec diagnostics.
- **RF Survey & Wi-Fi Tab**: Passive Wi-Fi/BLE scans (`survey/sightings.jsonl`, `survey/wigle.csv`), host wardrive audit, and NVS Wi-Fi provisioning.
- **Phone Access & Logs Tab**: Direct LAN, Tailscale, and HTTPS copy links plus live serial/NDJSON diagnostics.

### 2. Compile & Flash Firmware

```bash
FQBN="esp32:esp32:esp32s3:FlashSize=16M,PartitionScheme=huge_app,PSRAM=opi,UploadSpeed=921600,FlashMode=qio"
arduino-cli compile --fqbn "$FQBN" --build-path build/fw firmware/zoth_lattice_bot
arduino-cli upload  --fqbn "$FQBN" --input-dir  build/fw -p /dev/ttyUSB0 firmware/zoth_lattice_bot
```

> **Note:** Do not pass `--build-property build.extra_flags=...` to `arduino-cli compile` — it overrides Arduino-ESP32's `-DBOARD_HAS_PSRAM` flag and disables the 8 MB OPI PSRAM. `#define LATTICE_FAST_FLOAT 1` is already enabled directly in `firmware/zoth_lattice_bot/zoth_lattice_bot.ino`.

### 3. Build 320×240 Host Panel Previews & Run Tests

```bash
bash tools/build_preview.sh          # compiles host preview using shared PanelDraw.h + renders 21 PNGs
python3 tools/font_proof.py          # verifies 69 unique 5x7 font glyphs (zero tofu)
pytest -v                            # runs hardening, voice codec C++/Python parity, wardrive & UI tests
```

---

## USB-Serial NDJSON Protocol (`921600` baud)

Host → Board commands (one JSON object per newline):
- Live Telepresence & Multi-HUD (`v3.3`): `{"hud":"lattice|scope|cockpit|clock"}`, `{"hud_next":1}`, `{"bright":0..100}`, `{"recal":1}`, `{"tone_hz":880,"tone_ms":220}`, `{"mon":1,"passive":0|1}`, `{"mon":0}`, `{"mirror":1|0,"hd":0|1}`, `{"hd":0|1}`, `{"stealth":0|1}`, `{"mute":0|1}`, `{"snap":1}`, `{"btn":"up|down|select|menu|back|ptt|barge|silence"}`
- Voice & Audio: `{"rec":5500}`, `{"rec_stop":1}`, `{"stop_spk":1}`, `{"vad":1}`, `{"vad_thresh":11}`, `{"vol":80}`, `{"mic_gain":228}`, `{"sfx":"persona|alarm|coin"}`, `{"diag":"audio"}`, `{"spk_start":1,"caption":"..."}`, `{"p":"<b64-pcm16>","n":320}`, `{"spk_end":1}`
- Display, Clock & Timers: `{"field":"merkaba","ramp":"braille","tube":"cyan"}`, `{"sobel":1}`, `{"react":1}`, `{"paused":0}`, `{"say":"..."}`, `{"reply":"..."}`, `{"chip":">ARCHITECT","chip_col":"cyan"}`, `{"clock":"11:15P"}`, `{"timer_s":120}`, `{"clear":1}`
- RF & Network: `{"scan":"wifi"}`, `{"scan":"ble"}`, `{"scan":"all"}`, `{"wifi_ssid":"...","wifi_pass":"..."}`, `{"wifi_clear":1}`, `{"status":1}`, `{"ping":1}`
- Opt-in WiFi CSI (off at boot, not saved): `{"csi":1}` starts, `{"csi":0}` stops. Optional `channel` (1–14, promiscuous only), `node` (1–255), `hz` (5–40, default 20). `{"status":1}` adds `csi`, `csi_mode`, `csi_ch`, `csi_hz`, `csi_frames`.

### Opt-in RuView CSI bridge

CSI is a capability on this same LAFVIN sketch. Boot, audio, the TFT, survey scans, saved Wi-Fi profiles, and every existing NDJSON command stay as they are until something writes `{"csi":1}\n`. Power loss or reset turns it back off. `{"csi":0}` restores the previous station: if the board was already associated, that association is kept; if CSI had to turn the radio on, the saved profile is rejoined (or Wi-Fi is turned off when none is saved). Profiles in NVS are not rewritten. Survey scans are refused while CSI is on (`{"type":"survey","state":"blocked","reason":"csi"}`) because both use the radio.

While CSI is on the UART carries normal NDJSON lines plus raw ADR-018 frames. Each frame is the RuView ESP32 layout (magic `0xC5110001`, bytes `01 00 11 C5`, 20-byte little-endian header, then the raw ESP-IDF I/Q buffer) followed by one extra `0x0A` that is **not** part of the frame. That newline keeps the lattice host's line reader from gluing the next JSON object onto the binary. The host drops non-printable fragments. A phone parser must scan the byte stream for the magic and consume exactly `20 + n_antennas * n_subcarriers * 2` bytes (`n_antennas` is 1), then resync. I/Q bytes are copied unchanged from the driver; if the hardware marks the first word invalid, those 4 bytes are zeroed and header flag bit 5 is set.

This bridge does **not** emit ADR-039 compressed CSI (`0xC5110005`). The phone must accept raw ADR-018. Turning CSI on also prints one ASCII line, `pixel-ruview csi`, which the dedicated firmware used as its identity. It is not printed at boot.

Opening the CP2102 often pulses DTR and resets the board, which clears CSI. After boot the phone (or the lattice host) has to send `{"csi":1}` again. One firmware flash of this sketch keeps the lattice features; CSI is the extra mode.

---

Engineered by Neal Frazier Tech ([@1nc0gn30](https://github.com/1nc0gn30)) • [NullAI Platform](https://nullai.tech)
