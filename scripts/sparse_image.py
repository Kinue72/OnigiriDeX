#!/usr/bin/env python3
"""Sparse super images for build_odin.sh and make_ota.sh: sparse_fixed shapes one the way odin4
(Linux/macOS) flashes correctly, unpack_super reads the partitions back out of one.

- A super sparse image with FILL chunks was acknowledged by the bootloader but landed corrupted
  ("liblp: invalid geometry magic" at boot); Samsung's own super images only use RAW and
  DONT_CARE, so FILL chunks are expanded to RAW.
- odin4 pads large images to a multiple of 512 bytes, and the padding breaks the next image
  (BOOTLOADER_FAIL code=11), so the largest DONT_CARE chunk is split until the sparse file size
  is a multiple of 512 (and build_odin.sh puts super last).
"""
import hashlib
import os
import struct

SPARSE_MAGIC = 0xED26FF3A
RAW, FILL, DONT_CARE = 0xCAC1, 0xCAC2, 0xCAC3


def sparse_fixed(path):
    """Size and byte generator of the sparse image at path, FILL expanded and 512-aligned."""
    src = open(path, "rb")
    magic, major, minor, fhs, chs, blk, blocks, count, _ = struct.unpack("<IHHHHIIII", src.read(28))
    if magic != SPARSE_MAGIC or fhs != 28 or chs != 12:
        raise SystemExit(f"{path}: not an Android sparse image")
    # (kind, blocks, output size with header, input data offset); a FILL becomes RAW chunks small
    # enough for the 32-bit chunk size field.
    chunks = []
    for _ in range(count):
        kind, _, cb, total = struct.unpack("<HHII", src.read(chs))
        if kind == FILL:
            for start in range(0, cb, (0xFFFFFFFF - chs) // blk):
                n = min(cb - start, (0xFFFFFFFF - chs) // blk)
                chunks.append((FILL, n, chs + n * blk, src.tell()))
        else:
            chunks.append((kind, cb, total, src.tell()))
        src.seek(total - chs, 1)
    size = 28 + sum(total for _, _, total, _ in chunks)
    extra = next(x for x in range(512) if (size + chs * x) % 512 == 0)
    holes = [i for i, c in enumerate(chunks) if c[0] == DONT_CARE]
    big = max(holes, key=lambda i: chunks[i][1], default=None)
    if extra and (big is None or chunks[big][1] <= extra):
        raise SystemExit(f"{path}: no DONT_CARE chunk large enough to align the image")

    def generate():
        yield struct.pack("<IHHHHIIII", magic, major, minor, fhs, chs, blk, blocks, len(chunks) + extra, 0)
        for i, (kind, cb, total, offset) in enumerate(chunks):
            src.seek(offset)
            if kind == FILL:
                block = src.read(4) * (blk // 4)
                yield struct.pack("<HHII", RAW, 0, cb, total)
                for _ in range(cb):
                    yield block
            elif i == big and extra:
                pieces = [cb // (extra + 1)] * extra
                for piece in pieces + [cb - sum(pieces)]:
                    yield struct.pack("<HHII", DONT_CARE, 0, piece, chs)
            else:
                yield struct.pack("<HHII", kind, 0, cb, total)
                left = total - chs
                while left:
                    data = src.read(min(left, 1 << 24))
                    if not data:
                        raise SystemExit(f"{path}: truncated chunk")
                    yield data
                    left -= len(data)
        src.close()

    return size + chs * extra, generate()


def sparse_wrap(image, output):
    """Writes a raw image as a sparse one holding the same blocks: Samsung's OTA generator only
    reads the block maps of sparse images. Empty DONT_CARE chunks pad the headers so the data
    starts on a block, which lets a filesystem that shares blocks (XFS, Btrfs) take it without
    copying; img2simg read and wrote every image again."""
    block = 4096
    blocks, rest = divmod(os.path.getsize(image), block)
    if rest:
        raise SystemExit(f"{image}: not a whole number of blocks")
    most = (0xFFFFFFFF - 12) // block  # a chunk's size field is 32-bit
    runs = [min(most, blocks - start) for start in range(0, blocks, most)]
    # 28 + 12 * 339 and 12 * 1024 are whole blocks.
    padding = [338] + [1023] * (len(runs) - 1)
    with open(image, "rb") as source, open(output, "wb", buffering=0) as target:
        target.write(struct.pack("<IHHHHIIII", SPARSE_MAGIC, 1, 0, 28, 12, block, blocks, sum(padding) + len(runs), 0))
        offset = 0
        for pad, run in zip(padding, runs):
            target.write(struct.pack("<HHII", DONT_CARE, 0, 0, 12) * pad + struct.pack("<HHII", RAW, 0, run, 12 + run * block))
            left = run * block
            while left:
                try:
                    copied = os.copy_file_range(source.fileno(), target.fileno(), left, offset, target.tell())
                except OSError:
                    copied = os.pwrite(target.fileno(), os.pread(source.fileno(), min(left, 1 << 23), offset), target.tell())
                if not copied:
                    raise SystemExit(f"{image}: truncated")
                os.lseek(target.fileno(), copied, os.SEEK_CUR)
                offset, left = offset + copied, left - copied


LP_SECTOR = 512
LP_GEOMETRY_OFFSET = 4096
LP_GEOMETRY_MAGIC = 0x616C4467
LP_HEADER_MAGIC = 0x414C5030


def _sparse_data(stream):
    """(offset, bytes or None, length) runs of the image a sparse stream holds, in order; None is
    a hole (DONT_CARE)."""
    def read(n):
        data = stream.read(n)
        if len(data) != n:
            raise SystemExit("Truncated sparse image")
        return data

    magic, _, _, fhs, chs, blk, _, count, _ = struct.unpack("<IHHHHIIII", read(28))
    if magic != SPARSE_MAGIC or fhs != 28 or chs != 12:
        raise SystemExit("Not an Android sparse image")
    offset = 0
    for _ in range(count):
        kind, _, blocks, total = struct.unpack("<HHII", read(chs))
        length = blocks * blk
        if kind == RAW and total == chs + length:
            left = length
            while left:
                data = read(min(left, 1 << 23))
                yield offset + length - left, data, len(data)
                left -= len(data)
        elif kind == FILL and total == chs + 4:
            block = read(4) * (blk // 4)
            for start in range(0, length, blk):
                yield offset + start, block, blk
        elif kind == DONT_CARE and total == chs:
            yield offset, None, length
        else:
            raise SystemExit(f"Unexpected sparse chunk {kind:#x}")
        offset += length


def _lp_partitions(head):
    """[(name, [(first byte, bytes)])] from the start of a super image (liblp's on-disk format)."""
    start = LP_GEOMETRY_OFFSET + 2 * 4096
    header = struct.unpack_from("<IHHI32sI32s" + "III" * 4, head, start)
    if struct.unpack_from("<I", head, LP_GEOMETRY_OFFSET)[0] != LP_GEOMETRY_MAGIC or header[0] != LP_HEADER_MAGIC:
        raise SystemExit("Not a super image: no liblp metadata")
    header_size, tables_size, tables_checksum = header[3], header[5], header[6]
    tables = head[start + header_size : start + header_size + tables_size]
    if hashlib.sha256(tables).digest() != tables_checksum:
        raise SystemExit("Super metadata checksum mismatch")
    (p_offset, p_count, p_size), (e_offset, e_count, e_size) = header[7:10], header[10:13]
    extents = [struct.unpack_from("<QIQI", tables, e_offset + i * e_size) for i in range(e_count)]
    partitions = []
    for i in range(p_count):
        name, _, first, count, _ = struct.unpack_from("<36sIIII", tables, p_offset + i * p_size)
        runs = []
        for sectors, kind, sector, _ in extents[first : first + count]:
            if kind != 0:
                raise SystemExit("Unsupported super extent type")
            runs.append((sector * LP_SECTOR, sectors * LP_SECTOR))
        partitions.append((name.rstrip(b"\0").decode(), runs))
    return partitions


def unpack_super(stream, directory=None):
    """Reads a sparse super image once, front to back, and returns {partition: (size, sha256)}.
    With a directory it also writes each partition there as <partition>.img. It replaces
    simg2img + lpunpack, which wrote the 9 GB twice more."""
    head = bytearray()
    runs = None  # [(first byte, bytes, partition)], by first byte
    current = 0
    found = {}

    def feed(offset, data, length):
        nonlocal current
        while length:
            while current < len(runs) and offset >= runs[current][0] + runs[current][1]:
                current += 1
            if current == len(runs):
                return
            first, size, name = runs[current]
            if offset < first:
                step = min(length, first - offset)
            else:
                # A hole inside a partition reads as zeros, a piece at a time.
                step = min(length, first + size - offset, 1 << 23)
                piece = bytes(step) if data is None else data[:step]
                entry = found[name]
                entry[0] += step
                entry[1].update(piece)
                if entry[2]:
                    entry[2].write(piece)
            offset, length = offset + step, length - step
            if data is not None:
                data = data[step:]

    for offset, data, length in _sparse_data(stream):
        if runs is not None:
            feed(offset, None if data is None else memoryview(data), length)
            continue
        # The geometry (two copies) and the first metadata slot come before any partition.
        metadata = LP_GEOMETRY_OFFSET + 2 * 4096
        if len(head) >= metadata:
            metadata += struct.unpack_from("<I", head, LP_GEOMETRY_OFFSET + 40)[0]
        if len(head) < metadata:
            if data is None or offset != len(head):
                raise SystemExit("Not a super image: no liblp metadata")
            head += data
            continue
        runs = []
        for name, extents in _lp_partitions(head):
            found[name] = [0, hashlib.sha256(), open(f"{directory}/{name}.img", "wb") if directory else None]
            runs += [(first, size, name) for first, size in extents]
        if runs != sorted(runs):
            raise SystemExit("Unexpected super partition order")
        feed(0, memoryview(head), len(head))
        feed(offset, None if data is None else memoryview(data), length)
    if runs is None:
        raise SystemExit("Not a super image: too short")
    result = {}
    for name, (size, digest, output) in found.items():
        if output:
            output.close()
        if size != sum(length for _, length, owner in runs if owner == name):
            raise SystemExit(f"Truncated super partition: {name}")
        result[name] = (size, digest.hexdigest())
    return result


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) == 4 and sys.argv[1] == "wrap":
        sparse_wrap(*sys.argv[2:])
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "unpack":
        json.dump(unpack_super(sys.stdin.buffer, *sys.argv[2:]), sys.stdout, indent=1)
    else:
        sys.exit("Usage: sparse_image.py unpack [<folder>] < sparse super image\n"
                 "       sparse_image.py wrap <raw image> <sparse image>")
