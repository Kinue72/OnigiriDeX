# OnigiriDeX

Custom Android 15 / One UI 7 system for **Galaxy Z Flip5 (SM-F731B, SM-F731N, SM-F7310)** based on [UN1CA](https://github.com/salvogiangri/UN1CA/tree/fifteen), using Galaxy Z Fold5 software so the cover screen works as a full phone screen alongside wired Samsung DeX.

> **Disclaimer:** Most of this project was written by AI with partial human review. Back up your data and keep stock Samsung firmware before flashing. Use at your own risk.

## Highlights

- **Full cover-screen phone mode**: Auto-rotates upside down, rear-camera cover preview with optional mirror toggle, landscape Phone keypad, 3–7 × 3–4 cover home grid, optional **Hide camera cutout**, and opt-in **Use inner screen when open**.
- **Wired DeX & Monitor controls**: Live wallpapers on DeX, edge-push fullscreen taskbar, **DeX zones** (snapping, resizing, gap slider, shortcuts, auto-launch zone apps), DeX Screen recorder, DDC/CI **Monitor brightness** (with adaptive auto brightness), experimental **DeX / Mirroring high refresh rate**, **Fit mirroring to monitor**, and experimental **[High performance](docs/thermal.md)** (external cooler required).
- **Car & Media**: Auto power-on on power connect, deep **Standby when unplugged**, blocked Bluetooth auto-play on connect, smart monitor/BT audio routing, wet-port alarm disabled (dry the port before plugging in), bootloader warning skipped.
- **Root & Privacy**: KernelSU + susFS with built-in HMA-OSS, TEESimulator, and BRENE adapters (see [docs/essential-components.md](docs/essential-components.md)).

![Zone layouts](docs/images/onigiri-settings-zones.png)
![DeX Map left](docs/images/dex-zones-map-left.jpg)
![Zone apps](docs/images/dex-zone-apps.jpg)
![Car settings](docs/images/onigiri-settings-car.png)
![Monitor settings](docs/images/onigiri-settings-display.png)

## Installing & Updating

Requires an unlocked Galaxy Z Flip5 (`SM-F731B`, `SM-F731N`, or `SM-F7310`) and stock BL, CP, and CSC for your exact model (never Fold5 files):
- SM-F731B: [F731BXXS5EYI1](https://samfw.com/firmware/SM-F731B/XXV/F731BXXS5EYI1)
- SM-F731N: [F731NKSS5EYGB](https://samfw.com/firmware/SM-F731N/KOO/F731NKSS5EYGB)
- SM-F7310: [F7310ZSS7EYI1](https://samfw.com/firmware/SM-F7310/BRI/F7310ZSS7EYI1)

1. Download and join all `Onigiri_AP_<model>_….tar.md5.*` parts from the [latest release](https://github.com/Kinue72/OnigiriDeX/releases/latest) (optionally verify with `.sha256`).
2. Flash AP + stock BL/CP/CSC (wipe on first install) with Odin3, brokkr, or patched [odin4](docs/flashing.md).
3. Future updates arrive OTA via **Settings → Onigiri Software → Software update** (or flash AP alone to keep data).

<details>
<summary><b>Building locally</b></summary>

Requires Linux with Bash, Python 3, and JDK 21. Put stock firmware ZIPs for `SM-F731B`, donor `SM-F946B`, S24 (`S921BXXS9BYH1`), and any extra target models in `firmware/`.

```sh
git clone --recurse-submodules https://github.com/Kinue72/OnigiriDeX.git && cd OnigiriDeX
source ./buildenv.sh SM-F731B
onigiri build_dependencies
python3 scripts/import_fw.py SM-F731B firmware/flip5.zip
python3 scripts/import_fw.py donor firmware/fold5.zip
onigiri extract_fw
python3 scripts/extract_adaptive_display.py firmware/s24.zip
onigiri build_kernel && onigiri make_rom && onigiri build_odin
```

See [docs/releasing.md](docs/releasing.md) for signing keys, CI secrets, and release operations.

</details>

See [LICENSE](LICENSE) and [NOTICE](NOTICE).
