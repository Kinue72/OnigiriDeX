# OnigiriDeX

Custom Android 15 / One UI 7 ROM for **Galaxy Z Flip5 (SM-F731B, SM-F731N, SM-F7310)** based on [UN1CA](https://github.com/salvogiangri/UN1CA/tree/fifteen), running Fold5 software for full cover-screen use and wired Samsung DeX.

> Most of this project was written by AI with partial human review. Back up your data and keep stock Samsung firmware before flashing. Never flash Fold5 BL/CP/CSC.

## Install & Build

- **Install**: Download and join `Onigiri_AP_<model>_….tar.md5.*` from [Releases](https://github.com/Kinue72/OnigiriDeX/releases/latest) and flash with stock Flip5 BL/CP/CSC (first install wipes data). Future updates install via **Settings → Onigiri Software → Software update**.
- **Build locally**: `source ./buildenv.sh SM-F731B`, run `onigiri build_dependencies`, import stock Flip5/Fold5/S24 firmware (`scripts/import_fw.py`, `scripts/extract_adaptive_display.py`), then `onigiri extract_fw && onigiri build_kernel && onigiri make_rom && onigiri build_odin`.
- **Checks**: See `.github/workflows/check.yml`.

See [LICENSE](LICENSE) and [NOTICE](NOTICE).
