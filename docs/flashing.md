# Flashing with Odin

- **First install**: Flash stock Flip5 BL, CP, and CSC (CSC wipes data; HOME_CSC keeps it) with the Onigiri AP. **Never flash Fold5 BL/CP/CSC.**
- **Updates**: Flash AP alone to keep data, or use **Settings → Onigiri Software → Software update**.

## Linux and macOS: odin4

Patch [odin4](https://github.com/Llucs/odin4) (upstream `b8630fb`) before building to fix 0x685d USB handshakes and >= 8 GiB GNU tar sizes:

```sh
git clone https://github.com/Llucs/odin4 && cd odin4
git checkout b8630fb
git apply /path/to/OnigiriDeX/scripts/odin4/0001-Fix-handshake-and-large-tar-sizes.patch
cmake -B build -DODIN4_BUILD_GUI=OFF && cmake --build build
```

On macOS, remove Linux-only link flags (`-static-libgcc`, `-static-libstdc++`, `-z relro`, `-z now`, `-pie`) from `CMakeLists.txt`, unlock the Mac for USB accessory approval, and run with `sudo`.

`odin4` unpacks each image into a temporary file first, ~9 GB in all. Where `/tmp` is RAM (Debian 13, Arch, Fedora), point it at a disk: `sudo env TMPDIR=/var/tmp ./build/odin4 ...`. Packages up to `2026.10.20` are not shaped for `odin4` (corrupt `super` / `liblp: invalid geometry magic` boot-loop): flash a later release.

Boot Download Mode with `adb reboot download` (or turn the phone off, hold both volume keys while plugging in USB, then press Volume Up), confirm the phone is listed with `sudo ./build/odin4 -l`, then run **one** of the commands below:

**Update (keeps data):**

```sh
AP=/path/to/Onigiri_AP_SM-F731B_2026.xx.xx.tar.md5
sudo ./build/odin4 --reboot -a "$AP"
```

**First install (set `AP`, `BL`, `CP`, `CSC` to your joined AP and stock Flip5 files; wipes data):**

```sh
AP=/path/to/Onigiri_AP_SM-F731B_2026.xx.xx.tar.md5
BL=/path/to/BL_F731B.tar.md5 CP=/path/to/CP_F731B.tar.md5 CSC=/path/to/CSC_F731B.tar.md5
sudo ./build/odin4 --reboot -b "$BL" -a "$AP" -c "$CP" -s "$CSC"
```

- **One session per Download Mode boot**: After a failed or `--check-only` run, restart Download Mode before retrying.
- `Failed to send reboot command` (exit 3) after the last image still means images were written; hold Volume Down + Power to reboot.
- `BOOTLOADER_FAIL code=3` on `super` means the image is not sparse.
