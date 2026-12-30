#!/usr/bin/env python3
"""Usage: slim_fw.py <fw_dir> <out_dir> <hash> [<model>...]

Builds slimmed, parallel-sharded firmware archives from an extracted out/fw tree for CI's
build-cache draft release:

- fw-donor-s0-<hash>.tar.zst .. fw-donor-s3-<hash>.tar.zst:
    Only the donor (Fold5) partitions actually used (system, product, system_ext, metadata,
    vendor/build.prop) plus SM-S921B_XXV/software, balanced by size across 4 independent shards
    so runners download and extract all 4 cores in parallel.
- fw-target-<model>-<hash>.tar.zst:
    Only the target (Flip5) files actually read, from both its firmwares: the one the hardware half
    comes from, and <model>_<csc>-system for the system blobs (fota, kernel, avb, odm, metadata, selinux
    policies, product overlay, build.props, floating_feature.xml, and ~150 MB of stock system
    blobs) — ~350 MB instead of 7.3 GB.
- fw-vendor-<model>-<hash>.tar.zst:
    Only fw/<model>_<csc>/vendor, fetched only when the cached vendor.img misses.
"""
import concurrent.futures
import fnmatch
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARDS = 4

# Exact target system files/directories read by stock_blobs/customize.sh and 00_hardware/customize.sh.
TARGET_SYSTEM_DIRS = (
    "system/etc/saiv",
    "system/saiv",
    "system/cameradata",
)
TARGET_SYSTEM_FILES = (
    "system/build.prop",
    "system/etc/floating_feature.xml",
    # Its heat policy is one asset per model on One UI 9 (thermal).
    "system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk",
    "system/etc/libnfc-nci.conf",
    "system/etc/vintf/compatibility_matrix.device.xml",
    "system/etc/init/digitalkey_init_ble_tss2.rc",
    "system/etc/public.libraries-camera.samsung.txt",
    "system/etc/public.libraries-arcsoft.txt",
    "system/bin/lpm",
    "system/usr/share/alsa/alsa.conf",
    "system/media/bootsamsung.qmg",
    "system/media/bootsamsungloop.qmg",
    "system/media/shutdown.qmg",
    "system/media/sub_bootsamsung.qmg",
    "system/media/sub_bootsamsungloop.qmg",
    "system/media/sub_shutdown.qmg",
    "system/media/lcd_density.txt",
    "system/media/sub_lcd_density.txt",
)
TARGET_LIB_GLOBS = (
    "*.camera.samsung.so",
    "*.arcsoft.so",
    "libaudio*.so",
    "*_legacy.so",
    "libsecaudioinfo.so",
)


SPLIT_LIMIT = 1900 << 20


def write_tar_zst(base_dir: Path, members: list[str], out_path: Path, level: int = 3, extra_files: dict[str, bytes] | None = None) -> list[Path]:
    """Archives exact relative paths into .tar.zst, splitting under 1900 MiB if needed.
    Optional extra_files ({relpath: content}) are archived from a temporary directory so the
    source fw_dir is never mutated in place."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with tempfile.TemporaryDirectory() as extra_dir:
        tar_cmd = ["tar", "--hard-dereference", "--no-recursion"]
        if extra_files:
            extra_root = Path(extra_dir)
            for rel, content in sorted(extra_files.items()):
                target = extra_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            tar_cmd += ["-C", str(extra_root), *sorted(extra_files)]
        tar_cmd += ["-C", str(base_dir), "--null", "-T", "-", "-cf", "-"]
        tar = subprocess.Popen(tar_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        zstd = subprocess.Popen(
            ["zstd", "-q", "-T0", f"-{level}", "-o", str(tmp)],
            stdin=tar.stdout,
        )
        tar.stdout.close()
        assert tar.stdin is not None
        for member in members:
            tar.stdin.write(member.encode("utf-8", "surrogateescape") + b"\0")
        tar.stdin.close()
        if tar.wait() != 0 or zstd.wait() != 0:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"Failed creating {out_path.name}")
    if tmp.stat().st_size <= SPLIT_LIMIT:
        tmp.replace(out_path)
        return [out_path]
    # Split into <name>.00, <name>.01, ... so fetch_release.py joins them transparently.
    parts = []
    with tmp.open("rb") as src:
        idx = 0
        while True:
            part = out_path.with_name(f"{out_path.name}.{idx:02d}")
            written = 0
            with part.open("wb") as dst:
                while written < SPLIT_LIMIT:
                    buf = src.read(min(8 << 20, SPLIT_LIMIT - written))
                    if not buf:
                        break
                    dst.write(buf)
                    written += len(buf)
            if written == 0:
                part.unlink(missing_ok=True)
                break
            parts.append(part)
            idx += 1
    tmp.unlink()
    return parts


def collect_entries(base_dir: Path, rel_paths: list[str]) -> list[tuple[str, int]]:
    """Collects every directory, file, and symlink under rel_paths (with parent dirs) + file size."""
    seen = set()
    entries = []

    def add_parents(rel: str):
        parts = rel.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if parent not in seen:
                seen.add(parent)
                entries.append((parent, 0))

    def add_path(rel: str):
        full = base_dir / rel
        if not full.exists() and not full.is_symlink():
            return
        add_parents(rel)
        if full.is_dir() and not full.is_symlink():
            for folder, dirs, files in os.walk(full):
                dirs.sort()
                files.sort()
                f_rel = os.path.relpath(folder, base_dir)
                if f_rel not in seen:
                    seen.add(f_rel)
                    entries.append((f_rel, 0))
                for name in files:
                    item_rel = f"{f_rel}/{name}"
                    if item_rel in seen:
                        continue
                    seen.add(item_rel)
                    p = Path(folder) / name
                    size = 0 if p.is_symlink() else p.stat().st_size
                    entries.append((item_rel, size))
                # Include symlinked directories too (os.walk puts them in dirs).
                for name in list(dirs):
                    p = Path(folder) / name
                    if p.is_symlink():
                        item_rel = f"{f_rel}/{name}"
                        if item_rel not in seen:
                            seen.add(item_rel)
                            entries.append((item_rel, 0))
        else:
            if rel not in seen:
                seen.add(rel)
                size = 0 if full.is_symlink() else full.stat().st_size
                entries.append((rel, size))

    for rel in rel_paths:
        add_path(rel)
    return entries


def build_donor_shards(fw_dir: Path, out_dir: Path, tag_hash: str, donor_dir_name: str):
    parent = fw_dir.parent
    donor_root = fw_dir / donor_dir_name

    rel_roots = [
        f"fw/{donor_dir_name}/.extracted",
        f"fw/{donor_dir_name}/os_partitions_metadata.txt",
        f"fw/{donor_dir_name}/vendor/build.prop",
        f"fw/{donor_dir_name}/system",
        f"fw/{donor_dir_name}/product",
        f"fw/{donor_dir_name}/system_ext",
    ]
    for p in sorted(donor_root.glob("fs_config-*")) + sorted(donor_root.glob("file_context-*")):
        rel_roots.append(f"fw/{donor_dir_name}/{p.name}")
    if (fw_dir / "SM-S921B_XXV/software").is_dir():
        rel_roots.append("fw/SM-S921B_XXV/software")

    all_entries = collect_entries(parent, rel_roots)
    # Group non-directory entries by their parent directory so parallel tar extractions write to
    # disjoint subdirectories without racing on directory creation/permissions.
    by_dir: dict[str, list[tuple[str, int]]] = {}
    has_child_dir: set[str] = set()
    for rel, size in all_entries:
        full = parent / rel
        if full.is_dir() and not full.is_symlink():
            by_dir.setdefault(rel, [])
            parent_dir = os.path.dirname(rel)
            if parent_dir:
                has_child_dir.add(parent_dir)
        else:
            by_dir.setdefault(os.path.dirname(rel), []).append((rel, size))

    groups = []
    empty_dirs = []
    for d, items in by_dir.items():
        if items:
            groups.append((sum(max(sz, 4096) for _, sz in items), d, [r for r, _ in items]))
        elif d not in has_child_dir:
            # Only true leaf empty directories go into shard 0; non-leaf parents are created on
            # demand by tar so parallel shards never race on shared parent directory permissions.
            empty_dirs.append(d)

    # Greedy LPT bin-packing of directory groups by size across SHARDS shards.
    groups.sort(key=lambda g: (-g[0], g[1]))
    buckets: list[list[str]] = [[] for _ in range(SHARDS)]
    loads = [0] * SHARDS
    for weight, _, items in groups:
        idx = min(range(SHARDS), key=lambda i: loads[i])
        buckets[idx].extend(items)
        loads[idx] += weight
    # True leaf empty directories go only into shard 0 so they are created once.
    buckets[0].extend(sorted(empty_dirs))

    def pack_shard(i):
        out = out_dir / f"fw-donor-s{i}-{tag_hash}.tar.zst"
        extra = {f"fw/{donor_dir_name}/.slim": b"donor\n"} if i == 0 else None
        return write_tar_zst(parent, sorted(buckets[i]), out, level=3, extra_files=extra)

    with concurrent.futures.ThreadPoolExecutor(SHARDS) as pool:
        results = list(pool.map(pack_shard, range(SHARDS)))
    return [p for group in results for p in group]


def build_target_archives(fw_dir: Path, out_dir: Path, tag_hash: str, model: str, csc: str):
    parent = fw_dir.parent
    dir_name = f"{model}_{csc}"
    root = fw_dir / dir_name

    rel_roots = [
        f"fw/{dir_name}/.extracted",
        f"fw/{dir_name}/os_partitions_metadata.txt",
        f"fw/{dir_name}/fota",
        f"fw/{dir_name}/kernel",
        f"fw/{dir_name}/avb",
        f"fw/{dir_name}/odm",
        f"fw/{dir_name}/vendor/build.prop",
        f"fw/{dir_name}/vendor/etc/selinux/plat_sepolicy_vers.txt",
        f"fw/{dir_name}/vendor/etc/selinux/plat_pub_versioned.cil",
        f"fw/{dir_name}/product/etc/build.prop",
        f"fw/{dir_name}/system_ext/etc/build.prop",
    ]
    for p in sorted(root.glob("fs_config-*")) + sorted(root.glob("file_context-*")):
        rel_roots.append(f"fw/{dir_name}/{p.name}")
    rel_roots.append(f"fw/{dir_name}/system/system/build.prop")

    # The system blobs come from the model's firmware of the donor's Android version, if it has one.
    if (fw_dir / f"{dir_name}-system").is_dir():
        system_name = f"{dir_name}-system"
        rel_roots += [f"fw/{system_name}/.extracted", f"fw/{system_name}/product/etc/build.prop"]
        rel_roots += [f"fw/{system_name}/{kind}-{part}" for kind in ("fs_config", "file_context")
                      for part in ("system", "product")]
    else:
        system_name = dir_name
    system_root = fw_dir / system_name
    overlay_dir = system_root / "product/overlay"
    if overlay_dir.is_dir():
        for p in sorted(overlay_dir.glob("framework-res__*__auto_generated_rro_product.apk")):
            rel_roots.append(f"fw/{system_name}/product/overlay/{p.name}")
    for rel in TARGET_SYSTEM_DIRS + TARGET_SYSTEM_FILES:
        rel_roots.append(f"fw/{system_name}/system/{rel}")
    media_dir = system_root / "system/system/media"
    if media_dir.is_dir():
        for p in sorted(media_dir.glob("*.spi")):
            rel_roots.append(f"fw/{system_name}/system/system/media/{p.name}")
    for lib_dir in ("lib", "lib64"):
        d = system_root / "system/system" / lib_dir
        if d.is_dir():
            for p in sorted(d.iterdir()):
                if p.is_file() and any(fnmatch.fnmatch(p.name, pat) for pat in TARGET_LIB_GLOBS):
                    rel_roots.append(f"fw/{system_name}/system/system/{lib_dir}/{p.name}")

    target_entries = [rel for rel, _ in collect_entries(parent, rel_roots)]
    target_out = out_dir / f"fw-target-{model}-{tag_hash}.tar.zst"
    produced = write_tar_zst(parent, target_entries, target_out, level=3,
                             extra_files={f"fw/{dir_name}/.slim": b"target\n"})

    vendor_entries = [rel for rel, _ in collect_entries(parent, [f"fw/{dir_name}/vendor"])]
    vendor_out = out_dir / f"fw-vendor-{model}-{tag_hash}.tar.zst"
    produced += write_tar_zst(parent, vendor_entries, vendor_out, level=3)
    return produced


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__.splitlines()[0])
    fw_dir = Path(sys.argv[1]).resolve()
    out_dir = Path(sys.argv[2]).resolve()
    tag_hash = sys.argv[3]
    wanted = set(sys.argv[4:])

    cfg = json.loads((ROOT / "onigiri/configs/firmware.json").read_text())
    donor = cfg["donor"]
    donor_dir = f"{donor['model']}_{donor['csc']}"
    produced = []

    if not wanted or "donor" in wanted:
        if (fw_dir / donor_dir).is_dir():
            produced += build_donor_shards(fw_dir, out_dir, tag_hash, donor_dir)

    for model, spec in cfg["targets"].items():
        if wanted and model not in wanted:
            continue
        if (fw_dir / f"{model}_{spec['csc']}").is_dir():
            produced += build_target_archives(fw_dir, out_dir, tag_hash, model, spec["csc"])

    for path in produced:
        print(f"{path.name}: {path.stat().st_size >> 20} MB")


if __name__ == "__main__":
    main()
