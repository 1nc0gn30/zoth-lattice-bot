# Zoth Lattice for Android

Installable WebView shell for the lattice deck. The APK bundles `host/web_ui.html` (copied in at build time) and loads it with your companion's address as the page origin, so `/api/...` calls, the screen mirror, and listen-in go to that computer. The phone does not replace the Python host.

## Install the debug APK

On a Pixel, either:

```bash
adb install -r zoth-lattice-debug.apk
```

or copy the APK onto the phone, open it from the Files app, and allow that app to install unknown apps when Android asks.

The debug APK is signed with the Android debug key. Installing a build signed by a different debug keystore requires uninstalling the previous copy first.

## Point it at the deck

1. On the computer, start the companion so the phone can reach it:

   ```bash
   ./scripts/start_companion.sh --lan --https-port 8444
   ```

   Without `--lan` the server stays on `127.0.0.1` and the phone cannot connect.

2. On the phone, Tailscale has to be connected if you use a tailnet address. The same LAN also works.

3. Open **Zoth Lattice**. Enter one of:

   - `http://<LAN-or-Tailscale-IP>:8000`
   - `https://<LAN-or-Tailscale-IP>:8444` for the microphone and intercom
   - a MagicDNS name, with the same ports

   **HTTP :8000** and **HTTPS :8444** rewrite whatever host is in the field. The address is remembered.

4. Leave **Trust this host's self-signed certificate** checked for port 8444. The companion writes a new self-signed cert each time it starts (`/tmp/zoth_lattice_tls.crt`), and the app accepts that cert only for the host you saved. Tap **Host** in the top bar to change it later.

## What matches the browser

Same deck as `host/web_ui.html`: live controls, TFT mirror, 16 kHz listen-in, chat, RF survey, and the phone tab. HTTP :8000 behaves like a phone browser on that URL, including no microphone (the page is not a secure context). HTTPS :8444 is a secure context, so hold-to-talk intercom and voice ask can use the mic after you allow it. WAV links save into the phone's Downloads folder. Links off the companion (the site, GitHub, the coffee link) open in the browser. The screen stays on while the app is in front. Google fonts load when the phone has internet; otherwise the deck uses the system fonts already named in its CSS.

## Rebuild

Requires Android SDK platform 35 and build-tools 35.0.0 (`ANDROID_HOME` or `android/local.properties` `sdk.dir`).

```bash
cd android
./gradlew :app:testDebugUnitTest :app:assembleDebug
```

The debug APK is `android/app/build/outputs/apk/debug/app-debug.apk`.
