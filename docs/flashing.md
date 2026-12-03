# Flashing with Odin

- **First install**: Flash stock Flip5 BL, CP, and CSC (CSC wipes data; HOME_CSC keeps it) with the Onigiri AP. **Never flash Fold5 BL/CP/CSC.**
- **Updates**: Flash AP alone to keep data, or use **Settings → Onigiri Software → Software update**.

## Linux and macOS: odin4

Patch [odin4](https://github.com/Llucs/odin4) (upstream `b8630fb`) before building to fix 0x685d USB handshakes and >= 8 GiB GNU tar sizes:

```sh
git clone https://github.com/Llucs/odin4 && cd odin4
git apply /path/to/OnigiriDeX/scripts/odin4/0001-Fix-handshake-and-large-tar-sizes.patch
cmake -B build -DODIN4_BUILD_GUI=OFF && cmake --build build
```

On macOS, remove Linux-only link flags (`-static-libgcc`, `-static-libstdc++`, `-z relro`, `-z now`, `-pie`) from `CMakeLists.txt`, unlock the Mac for USB accessory approval, and run with `sudo`.

Keep ~9 GB free in `/tmp`. Boot Download Mode (`adb reboot download`), then:

```sh
sudo ./build/odin4 -l
sudo ./build/odin4 --reboot -a out/Onigiri_AP_*.tar.md5
```

- **One session per Download Mode boot**: After a failed or `--check-only` run, restart Download Mode before retrying.
- `Failed to send reboot command` (exit 3) after the last image still means images were written; hold Volume Down + Power to reboot.
- `BOOTLOADER_FAIL code=3` on `super` means the image is not sparse.
