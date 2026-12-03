#!/usr/bin/env python3
"""Sparse images for build_odin.sh and make_ota.sh: sparse_super makes the super image of an
Odin AP the way odin4 (Linux/macOS) flashes correctly, unpack_super reads the partitions back out
of one, sparse_wrap turns a raw image into a sparse one. The first two have every byte of the
partitions pass through them, so they also leave <partition>.img.blocks next to each image: the
block hashes make_ota.sh's ota_blockmap.py matches two builds by, which it would otherwise read
all 17 GB again for.

- A super sparse image with FILL chunks was acknowledged by the bootloader but landed corrupted
  ("liblp: invalid geometry magic" at boot); Samsung's own super images only use RAW and
  DONT_CARE, and so does sparse_super (lpmake --sparse turns every block of one repeated word
  into a FILL).
- odin4 pads large images to a multiple of 512 bytes, and the padding breaks the next image
  (BOOTLOADER_FAIL code=11), so the largest DONT_CARE chunk is split until the sparse file size
  is a multiple of 512 (and odin_package.py puts super last).
"""
import collections
import concurrent.futures
import hashlib
import os
import struct

SPARSE_MAGIC = 0xED26FF3A
RAW, FILL, DONT_CARE = 0xCAC1, 0xCAC2, 0xCAC3
BLOCK = 4096
# The largest RAW chunk lpmake writes: 64 MiB.
RAW_BLOCKS = 16384

LP_SECTOR = 512
LP_GEOMETRY_OFFSET = 4096
LP_GEOMETRY_MAGIC = 0x616C4467
LP_HEADER_MAGIC = 0x414C5030


def block_hashes(data):
    """The hash of each 4096-byte block of data, joined: 16 bytes of SHA-256, which the CPUs this
    runs on have instructions for (twice as fast as BLAKE2 there)."""
    return b"".join(hashlib.sha256(data[i : i + BLOCK]).digest()[:16] for i in range(0, len(data), BLOCK))


def sparse_super(metadata, directory):
    """Size, byte generator and {partition: [size, sha256]} of the sparse super image for
    lpmake's metadata (the file it writes when given no images: the geometry block, then the
    header and tables) and the partitions' images, <directory>/<partition>.img. It holds what
    lpmake --sparse puts in the file it builds from the same images, but that file (9 GB, written
    only to be read once) never exists: the images go straight to whoever reads the generator,
    and are hashed on the way, so the sums are final once the generator is spent."""
    with open(metadata, "rb") as source:
        geometry, tables = source.read(BLOCK), source.read()
    magic, _, _, slot_size, slots, logical = struct.unpack_from("<II32sIII", geometry)
    if magic != LP_GEOMETRY_MAGIC or logical != BLOCK or slot_size % BLOCK or not 0 < len(tables) <= slot_size:
        raise SystemExit(f"{metadata}: not lpmake's metadata")
    # A reserved block, the geometry twice, the metadata slots and then their backups.
    head = bytes(LP_GEOMETRY_OFFSET) + geometry * 2 + tables.ljust(slot_size, b"\0") * slots * 2
    device, partitions = _lp_layout(head)

    # (blocks, what): the head's bytes, a partition's name or None for a hole (DONT_CARE).
    layout = [(1, head[:BLOCK]), (len(head) // BLOCK - 1, head[BLOCK:])]
    position = len(head)
    sums = {}
    for first, size, name in sorted((*runs[0], name) for name, runs in partitions if len(runs) == 1):
        if first < position or first % BLOCK or size % BLOCK or os.path.getsize(f"{directory}/{name}.img") != size:
            raise SystemExit(f"{metadata}: {name}.img doesn't fit its place in super")
        if first > position:
            layout.append(((first - position) // BLOCK, None))
        layout += [(min(RAW_BLOCKS, size // BLOCK - start), name) for start in range(0, size // BLOCK, RAW_BLOCKS)]
        position = first + size
        sums[name] = [size, hashlib.sha256()]
    if len(sums) != len(partitions) or device < position or device % BLOCK:
        raise SystemExit(f"{metadata}: unexpected super layout")
    if device > position:
        layout.append(((device - position) // BLOCK, None))

    size = 28 + sum(12 + (0 if what is None else blocks * BLOCK) for blocks, what in layout)
    extra = next(x for x in range(512) if (size + 12 * x) % 512 == 0)
    if extra:
        big = max((i for i, (_, what) in enumerate(layout) if what is None), key=lambda i: layout[i][0], default=None)
        if big is None or layout[big][0] <= extra:
            raise SystemExit(f"{metadata}: no hole large enough to align the image")
        pieces = [layout[big][0] // (extra + 1)] * extra
        layout[big : big + 1] = [(piece, None) for piece in pieces + [layout[big][0] - sum(pieces)]]

    def generate():
        yield struct.pack("<IHHHHIIII", SPARSE_MAGIC, 1, 0, 28, 12, BLOCK, device // BLOCK, len(layout), 0)
        images = {}
        pending = collections.deque()
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            def drain(limit=0):
                while len(pending) > limit:
                    target, future = pending.popleft()
                    target.write(future.result())

            for blocks, what in layout:
                if what is None:
                    yield struct.pack("<HHII", DONT_CARE, 0, blocks, 12)
                    continue
                yield struct.pack("<HHII", RAW, 0, blocks, 12 + blocks * BLOCK)
                if isinstance(what, bytes):
                    yield what
                    continue
                if what not in images:
                    img_path = f"{directory}/{what}.img"
                    blk_path = f"{directory}/{what}.img.blocks"
                    expected_blk = 16 * (sums[what][0] // BLOCK)
                    # Reuse precomputed block hashes (e.g. from cached vendor.img) instead of rehashing.
                    if os.path.exists(blk_path) and os.path.getsize(blk_path) == expected_blk:
                        images[what] = open(img_path, "rb"), None
                    else:
                        images[what] = open(img_path, "rb"), open(blk_path, "wb")
                image, hashes = images[what]
                left = blocks * BLOCK
                while left:
                    data = image.read(min(left, 1 << 23))
                    if len(data) != min(left, 1 << 23):
                        raise SystemExit(f"{what}.img: truncated")
                    sums[what][1].update(data)
                    if hashes is not None:
                        pending.append((hashes, pool.submit(block_hashes, data)))
                        drain(4)
                    yield data
                    left -= len(data)
            drain(0)
        for image, hashes in images.values():
            image.close()
            if hashes is not None:
                hashes.close()

    return size + 12 * extra, generate(), sums


def sparse_wrap(image, output):
    """Writes a raw image as a sparse one holding the same blocks: Samsung's OTA generator only
    reads the block maps of sparse images. Empty DONT_CARE chunks pad the headers so the data
    starts on a block, which lets a filesystem that shares blocks (XFS, Btrfs) take it without
    copying; img2simg read and wrote every image again."""
    block = BLOCK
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


def _lp_layout(head):
    """(size of super, [(partition, [(first byte, bytes)])]) from the start of a super image
    (liblp's on-disk format)."""
    start = LP_GEOMETRY_OFFSET + 2 * 4096
    header = struct.unpack_from("<IHHI32sI32s" + "III" * 4, head, start)
    if struct.unpack_from("<I", head, LP_GEOMETRY_OFFSET)[0] != LP_GEOMETRY_MAGIC or header[0] != LP_HEADER_MAGIC:
        raise SystemExit("Not a super image: no liblp metadata")
    header_size, tables_size, tables_checksum = header[3], header[5], header[6]
    tables = head[start + header_size : start + header_size + tables_size]
    if hashlib.sha256(tables).digest() != tables_checksum:
        raise SystemExit("Super metadata checksum mismatch")
    (p_offset, p_count, p_size), (e_offset, e_count, e_size) = header[7:10], header[10:13]
    d_offset, d_count, d_size = header[16:19]
    device = sum(struct.unpack_from("<QIIQ", tables, d_offset + i * d_size)[3] for i in range(d_count))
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
    return device, partitions


def unpack_super(stream, directory=None):
    """Reads a sparse super image once, front to back, and returns {partition: (size, sha256)}.
    With a directory it also writes each partition there as <partition>.img, with its block
    hashes. It replaces simg2img + lpunpack, which wrote the 9 GB twice more."""
    head = bytearray()
    runs = None  # [(first byte, bytes, partition)], by first byte
    current = 0
    found = {}
    pending = collections.deque()
    pool = concurrent.futures.ThreadPoolExecutor(1)

    def drain(limit=0):
        while len(pending) > limit:
            target, future = pending.popleft()
            result = future.result()
            if target is not None:
                target.write(result)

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
                if data is None:
                    piece = bytes(step)
                elif step == len(data) and isinstance(data, bytes):
                    piece = data
                else:
                    piece = bytes(data[:step])
                entry = found[name]
                entry[0] += step
                if entry[2]:
                    entry[1].update(piece)
                    if step % BLOCK:
                        raise SystemExit(f"Unexpected super layout: {name}")
                    entry[2].write(piece)
                    pending.append((entry[3], pool.submit(block_hashes, piece)))
                    drain(4)
                else:
                    # Verify-only mode: overlap SHA-256 hashing with streaming from lz4 -dc.
                    pending.append((None, pool.submit(entry[1].update, piece)))
                    drain(4)
            offset, length = offset + step, length - step
            if data is not None:
                data = b"" if step == len(data) else data[step:]

    try:
        for offset, data, length in _sparse_data(stream):
            if runs is not None:
                feed(offset, data, length)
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
            for name, extents in _lp_layout(head)[1]:
                found[name] = [0, hashlib.sha256()] + (
                    [open(f"{directory}/{name}.img", "wb"), open(f"{directory}/{name}.img.blocks", "wb")] if directory
                    else [None, None])
                runs += [(first, size, name) for first, size in extents]
            if runs != sorted(runs):
                raise SystemExit("Unexpected super partition order")
            feed(0, memoryview(head), len(head))
            feed(offset, None if data is None else memoryview(data), length)
        drain(0)
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
        for _, _, output, hashes in found.values():
            if output:
                output.close()
            if hashes:
                hashes.close()
    if runs is None:
        raise SystemExit("Not a super image: too short")
    result = {}
    for name, (size, digest, _, _) in found.items():
        if size != sum(length for _, length, owner in runs if owner == name):
            raise SystemExit(f"Truncated super partition: {name}")
        result[name] = (size, digest.hexdigest())
    return result


def write_block_hashes(paths):
    """Writes <path>.blocks (4 KiB SHA-256 per block) for every image path lacking a valid one,
    hashing chunks across CPU cores so build_odin --images-only stays fast."""
    todo = []
    for p in paths:
        size = os.path.getsize(p)
        blocks_path = p + ".blocks"
        if os.path.isfile(blocks_path) and os.path.getsize(blocks_path) == (size // BLOCK) * 16:
            continue
        todo.append((p, blocks_path, size))
    if not todo:
        return

    chunk_size = 8 << 20
    workers = max(1, os.cpu_count() or 1)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for img_path, blocks_path, _ in todo:
            pending = collections.deque()
            with open(img_path, "rb") as src, open(blocks_path, "wb") as dst:
                while chunk := src.read(chunk_size):
                    pending.append(pool.submit(block_hashes, chunk))
                    while len(pending) > workers * 2:
                        dst.write(pending.popleft().result())
                while pending:
                    dst.write(pending.popleft().result())


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) == 4 and sys.argv[1] == "wrap":
        sparse_wrap(*sys.argv[2:])
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "unpack":
        json.dump(unpack_super(sys.stdin.buffer, *sys.argv[2:]), sys.stdout, indent=1)
    elif len(sys.argv) >= 3 and sys.argv[1] == "hash-blocks":
        write_block_hashes(sys.argv[2:])
    else:
        sys.exit("Usage: sparse_image.py unpack [<folder>] < sparse super image\n"
                 "       sparse_image.py wrap <raw image> <sparse image>\n"
                 "       sparse_image.py hash-blocks <raw image>...")
