#!/usr/bin/env python3
"""Usage: erofs_trust.py filter <fw_partition_dir> <work_partition_dir> <in_list> <out_list>

Filters a list of relative paths (one per line) to those where <work_partition_dir>/<path>
is proven via Linux FS_IOC_FIEMAP to share the exact same committed physical extents and size
as <fw_partition_dir>/<path> (i.e. an unmodified XFS/Btrfs reflink of the stock firmware file).

Used with `mkfs.erofs --reuse-from` + `--reuse-verified-out` / `--reuse-trust-list`:
1. First run against a previous partition image: mkfs.erofs byte-verifies every file and writes
   all verified paths to --reuse-verified-out; `erofs_trust.py filter` intersects that with files
   still reflink-identical to stock firmware, proving prev_img[p] == stock[p].
2. Subsequent runs against the same (FWHASH, prev_img.blocks): `erofs_trust.py filter` checks
   which of those paths are STILL reflink-identical to stock firmware in work_dir, proving
   work_dir[p] == stock[p] == prev_img[p] without reading 12 GB of unchanged file data.
Any file modified by any patch/mod/apktool gets new CoW extents and is excluded automatically.
"""
import concurrent.futures
import fcntl
import os
import stat
import struct
import sys
from pathlib import Path

FS_IOC_FIEMAP = 0xC020660B
FIEMAP_FLAG_SYNC = 0x00000001
FIEMAP_FMT = "<QQIIII"
FIEMAP_SIZE = struct.calcsize(FIEMAP_FMT)  # 32
EXTENT_FMT = "<QQQQQIIII"
EXTENT_SIZE = struct.calcsize(EXTENT_FMT)  # 56

FIEMAP_EXTENT_LAST = 0x00000001
# Reject UNKNOWN | DELALLOC | ENCODED | DATA_INLINE | DATA_TAIL | UNWRITTEN
FIEMAP_EXTENT_UNSAFE = 0x00000002 | 0x00000004 | 0x00000008 | 0x00000200 | 0x00000400 | 0x00000800


def file_extents(path: Path) -> list[tuple[int, int, int]] | None:
    """Returns committed (logical, physical, length) extents via synced FS_IOC_FIEMAP, or None."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        extents: list[tuple[int, int, int]] = []
        start = 0
        max_ext = 64
        buf = bytearray(FIEMAP_SIZE + max_ext * EXTENT_SIZE)
        while True:
            # FIEMAP_FLAG_SYNC flushes dirty CoW pages on XFS so buffered in-place overwrites
            # never masquerade as the original shared reflink extent.
            struct.pack_into(FIEMAP_FMT, buf, 0, start, (1 << 63) - 1, FIEMAP_FLAG_SYNC, 0, max_ext, 0)
            fcntl.ioctl(fd, FS_IOC_FIEMAP, buf, True)
            _, _, _, mapped, _, _ = struct.unpack_from(FIEMAP_FMT, buf, 0)
            if mapped == 0:
                return None
            last = False
            for i in range(mapped):
                logical, physical, length, _, _, flags, _, _, _ = struct.unpack_from(
                    EXTENT_FMT, buf, FIEMAP_SIZE + i * EXTENT_SIZE
                )
                if flags & FIEMAP_EXTENT_UNSAFE or physical == 0 or length == 0:
                    return None
                extents.append((logical, physical, length))
                if flags & FIEMAP_EXTENT_LAST:
                    last = True
            if last:
                return extents
            start = extents[-1][0] + extents[-1][2]
    except OSError:
        return None
    finally:
        os.close(fd)


def same_physical_file(fw_path: Path, work_path: Path) -> bool:
    try:
        st_fw = os.lstat(fw_path)
        st_wk = os.lstat(work_path)
    except OSError:
        return False
    if not (stat.S_ISREG(st_fw.st_mode) and stat.S_ISREG(st_wk.st_mode)):
        return False
    if st_fw.st_size != st_wk.st_size or st_fw.st_size == 0:
        return False
    if st_fw.st_mtime_ns != st_wk.st_mtime_ns:
        return False
    if st_fw.st_dev != st_wk.st_dev:
        return False
    if st_fw.st_ino == st_wk.st_ino:
        return True
    ext_fw = file_extents(fw_path)
    if not ext_fw:
        return False
    ext_wk = file_extents(work_path)
    return ext_fw == ext_wk


def filter_paths(fw_dir: Path, work_dir: Path, in_list: Path, out_list: Path) -> tuple[int, int]:
    paths = [line.strip().lstrip("/") for line in in_list.read_text().splitlines() if line.strip()]
    if not paths:
        out_list.write_text("")
        return 0, 0

    def check(rel: str) -> str | None:
        if not rel or ".." in Path(rel).parts:
            return None
        return rel if same_physical_file(fw_dir / rel, work_dir / rel) else None

    workers = min(8, (os.cpu_count() or 2) * 2)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        kept = [p for p in pool.map(check, paths, chunksize=64) if p is not None]
    out_list.write_text("".join(p + "\n" for p in kept))
    return len(kept), len(paths)


def main():
    if len(sys.argv) != 6 or sys.argv[1] != "filter":
        sys.exit(__doc__.splitlines()[0])
    fw_dir, work_dir, in_list, out_list = map(Path, sys.argv[2:6])
    kept, total = filter_paths(fw_dir, work_dir, in_list, out_list)
    print(f"{kept}/{total}")


if __name__ == "__main__":
    main()
