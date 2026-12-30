# OnigiriDeX

Custom Android 17 / One UI 9 system for **Galaxy Z Flip5 (SM-F731B, SM-F731N, SM-F7310)** based on [UN1CA](https://github.com/GoRhanHee-World/UN1CA/tree/seventeen), using Galaxy Z Fold5 software so the cover screen works as a full phone screen alongside wired Samsung DeX.

> **Disclaimer:** Most of this project was written by AI with partial human review. Back up your data and keep stock Samsung firmware before flashing. Use at your own risk.

## Highlights

- **Full cover-screen phone mode**: Auto-rotates upside down, rear-camera cover preview with optional mirror toggle, landscape Phone keypad, 3–7 × 3–4 cover home grid, optional **Hide camera cutout**, and opt-in **Use inner screen when open**.
- **Wired DeX & Monitor controls**: Live wallpapers on DeX (they rest while windows cover most of the desktop), edge-push fullscreen taskbar, **DeX zones** (snapping, resizing, gap slider, shortcuts, auto-launch zone apps), DDC/CI **Monitor brightness** (with adaptive auto brightness), experimental **DeX / Mirroring high refresh rate**, **Fit mirroring to monitor** with a **Mirroring size**, HDR video converted on the phone so monitors never switch into their own (often dark) HDR mode (opt-in **Send HDR to monitor** for DisplayPort monitors with good HDR; reconnect to apply), and experimental **High performance** (opt-in, requires an external cooler and SDHMS enabled; measured 143 fps TestUFO / 69 fps WebGL Aquarium on 144 Hz DeX).
- **Car & Media**: Auto power-on on power connect, deep **Standby when unplugged**, blocked Bluetooth auto-play on connect, smart monitor/BT audio routing, USB-C moisture detection disabled (real water no longer stops charging; dry the port before plugging in), bootloader warning skipped.
- **Root & Privacy**: KernelSU + susFS with built-in HMA-OSS, TEESimulator, and BRENE adapters (see [docs/essential-components.md](docs/essential-components.md)).

![Zone layouts](docs/images/onigiri-settings-zones.png)
![DeX Map left](docs/images/dex-zones-map-left.jpg)
![Zone apps](docs/images/dex-zone-apps.jpg)
![Car settings](docs/images/onigiri-settings-car.png)
![Monitor settings](docs/images/onigiri-settings-display.png)

## Installing & Updating

Requires a Galaxy Z Flip5 (`SM-F731B`, `SM-F731N`, or `SM-F7310`) with an **unlocked bootloader** (US and Japanese models cannot unlock; unlocking requires Android 15 / One UI 7 or older) and stock BL, CP, and CSC for your exact model (**never flash Fold5 files, or a One UI 8 or 9 BL: it removes bootloader unlocking**):
- SM-F731B: [F731BXXS5EYI1](https://samfw.com/firmware/SM-F731B/XXV/F731BXXS5EYI1)
- SM-F731N: [F731NKSS5EYGB](https://samfw.com/firmware/SM-F731N/KOO/F731NKSS5EYGB)
- SM-F7310: [F7310ZSS7EYI1](https://samfw.com/firmware/SM-F7310/BRI/F7310ZSS7EYI1)

1. Download and join all `Onigiri_AP_<model>_….tar.md5.*` parts from the [latest release](https://github.com/Kinue72/OnigiriDeX/releases/latest) (optionally verify with `.sha256`).
2. Flash AP + stock BL/CP/CSC (wipe on first install) with patched [odin4](docs/flashing.md), Odin3, or brokkr. Only `odin4` has been tested with Onigiri so far; if the phone keeps restarting after Odin3 or brokkr, reflash with `odin4`.
3. Future updates arrive OTA via **Settings → Onigiri Software → Software update** (or flash AP alone to keep data). A new One UI version downloads as a complete build (about 7 GB) and also keeps your data.

<details>
<summary><b>Building & Releasing</b></summary>

Requires Linux with Bash, Python 3, and JDK 21. Put stock firmware ZIPs for `SM-F731B` (`F731BXXS5EYI1` for its vendor and device trees, `F731BXXS7HZL2` for its One UI 9 system files), donor Fold5 `SM-F946B` (`F946BXXS7HZL2`), S24 (`S921BXXS9BYH1`), and any extra target models in `firmware/`.

```sh
git clone --recurse-submodules https://github.com/Kinue72/OnigiriDeX.git && cd OnigiriDeX
source ./buildenv.sh SM-F731B
onigiri build_dependencies
python3 scripts/import_fw.py SM-F731B firmware/flip5.zip
python3 scripts/import_fw.py SM-F731B-system firmware/flip5-oneui9.zip
python3 scripts/import_fw.py donor firmware/fold5.zip
onigiri extract_fw
python3 scripts/extract_adaptive_display.py firmware/s24.zip
onigiri build_kernel && onigiri make_rom && onigiri build_odin
```

For `SM-F731N` or `SM-F7310`, import both of its ZIPs the same way (`<model>` and `<model>-system`, versions in `onigiri/configs/firmware.json`) and run `source ./buildenv.sh <model>` **before** `onigiri extract_fw` (so its OTA tools are extracted), then `onigiri build_odin`.

- **Trying an APK or JAR without flashing**: on a rooted phone already running Onigiri, `onigiri live_push /system/framework/services.jar` mounts the one `make_rom` just built over the installed one, restarts Android and returns when it is back (`<path>=<file>` takes another file). `onigiri live_push --undo` or a reboot restores the ROM's own.
- **Signing keys**: Back up `security/onigiri_{platform,ota}.{pk8,x509.pem}` and reuse the same keys for updates (losing the OTA key requires reflashing recovery with Odin). Upload as a flat archive to CI:
  `tar -C security -cz onigiri_platform.pk8 onigiri_platform.x509.pem onigiri_ota.pk8 onigiri_ota.x509.pem | base64 -w0 | gh secret set ONIGIRI_SIGNING_KEYS --repo Kinue72/OnigiriDeX`
- **CI firmware draft**: Never publish the private `firmware` or `build-cache` drafts. After extracting firmware locally, pack `onigiri-fw.tar.zst.NN` (donor + `SM-F731B` + `SM-S921B_XXV/software`) and one `onigiri-fw-<model>.tar.zst.NN` per extra model, then replace the draft:
  ```sh
  jq -r '(.targets[], .donor) | "\(.model)/\(.csc)" + ("", if .system then "-system" else empty end)' onigiri/configs/firmware.json | while read -r F; do python3 scripts/verify_fw.py "$F" "out/fw/${F/\//_}" || exit 1; done
  rm -rf out/tmp/fw && mkdir -p out/tmp/fw
  tar -C out -cf - fw/SM-F946B_XXV fw/SM-F731B_XXV fw/SM-F731B_XXV-system fw/SM-S921B_XXV/software | zstd -T0 -10 | split -b 1900M -d -a 2 - out/tmp/fw/onigiri-fw.tar.zst.
  tar -C out -cf - fw/SM-F731N_KOO fw/SM-F731N_KOO-system | zstd -T0 -10 | split -b 1900M -d -a 2 - out/tmp/fw/onigiri-fw-SM-F731N.tar.zst.
  tar -C out -cf - fw/SM-F7310_BRI fw/SM-F7310_BRI-system | zstd -T0 -10 | split -b 1900M -d -a 2 - out/tmp/fw/onigiri-fw-SM-F7310.tar.zst.
  gh release delete firmware --repo Kinue72/OnigiriDeX --yes
  gh release create firmware --repo Kinue72/OnigiriDeX --draft --title "Firmware for CI (never publish)" \
    --notes "Pre-extracted pinned Samsung firmware for .github/workflows/release.yml." out/tmp/fw/onigiri-fw*.tar.zst.*
  ```
- **Checks**: `scripts/check.py` runs what CI checks on every pull request, all at once (`-v` lists them, a word filters them: `scripts/check.py essential`).
- **Releasing & dry runs**: Push a release tag (anything except `candidate-*`, `dry-run-*`, `firmware`, `build-cache`) to publish via `.github/workflows/release.yml`, or trigger **Actions → Release → Run workflow** manually for a dry run.
- **Big updates**: when an OTA would pass 400 MB or most of the build changed, the release carries a complete build instead. Phones install it only from releases after `2026.12.09`; older ones are first offered the previous release's OTA. So publish a small release before the first big one.
- **PR titles**: Write PR titles for phone users (`feat` → New, `fix`/`perf` → Fixed in Software update).

</details>

See [LICENSE](LICENSE) and [NOTICE](NOTICE).
