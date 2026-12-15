# ZOTH OS v2.1 — Companion Server, Agent Bridge & Hardware Deck

Host-side web deck, single-owner USB-Serial voice bridge, workstation agent dispatcher, and passive RF survey collector for `zoth-lattice-bot`.

## Architecture

| File | Responsibility |
|---|---|
| `host/zoth_os_server.py` | `ThreadingHTTPServer` web deck + hardened REST API (`/api/companion`, `/api/chat`, `/api/speak`, `/api/voice/record`, `/api/voice/browser`, `/api/board/control`, `/api/board/wifi`, `/api/scan`, `/api/survey`, `/api/wardrive/*`) |
| `host/usb_bridge.py` | Single-owner 921600-baud serial reader/writer handling live VU/noise-floor telemetry, G.711 μ-law voice capture/playback, survey routing, and header agent chip sync |
| `host/audio_codec_ul.py` | Bit-exact ITU-T G.711 μ-law encoder/decoder (verified against `firmware/zoth_lattice_bot/AudioCodecUl.h`) |
| `host/stt_engine.py` + `host/stt_stdio_worker.py` | Persistent local `faster-whisper` (`tiny.en`) STT worker |
| `host/tts_engine.py` + `host/kokoro_stdio_worker.py` | Persistent local Kokoro v1.0 ONNX neural TTS worker (with `espeak-ng` fallback) |
| `host/ai_brain.py` | Conversational router: direct hardware/visual intents → Hermes/AGY agent dispatch → local Ollama `/api/chat` (`zoth-fast:latest`) |
| `host/zoth_agents.py` + `host/zoth_os_agent_launcher.py` | Local CLI agent runner and registry (`hermes`, `agy`) |
| `host/survey_collector.py` + `host/wardrive_host.py` | Passive Wi-Fi/BLE sighting logger (`survey/sightings.jsonl`, `survey/wigle.csv`) and Kismet defensive audit parser |

## Usage

Start the companion deck (binds to loopback `127.0.0.1` by default; pass `--host <LAN-IP>` only when explicitly exposing on a trusted LAN/SoftAP for mobile control):

```bash
./scripts/start_companion.sh
# or directly:
.venv/bin/python host/zoth_os_server.py --host 127.0.0.1 --port 8000 --serial /dev/ttyUSB0
```

CLI agent launcher:

```bash
python3 host/zoth_os_agent_launcher.py list
python3 host/zoth_os_agent_launcher.py start zoth_agent
python3 host/zoth_os_agent_launcher.py stop zoth_agent
```

Web UI: `http://127.0.0.1:8000`
