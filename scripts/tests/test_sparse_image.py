#!/usr/bin/env python3
"""Checks for sparse_image.py and the lz4 header odin_package.py writes:
python3 scripts/tests/test_sparse_image.py"""
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from odin_package import xxh32  # noqa: E402
from sparse_image import DONT_CARE, FILL, RAW, SPARSE_MAGIC, sparse_fixed, sparse_wrap, unpack_super  # noqa: E402

BLK = 4096


def sparse(path, chunks, blocks):
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHHHIIII", SPARSE_MAGIC, 1, 0, 28, 12, BLK, blocks, len(chunks), 0))
        for kind, cb, data in chunks:
            f.write(struct.pack("<HHII", kind, 0, cb, 12 + len(data)) + data)


def unsparse(data):
    blk, count = struct.unpack_from("<I", data, 12)[0], struct.unpack_from("<I", data, 20)[0]
    out, pos = bytearray(), 28
    for _ in range(count):
        kind, _, cb, total = struct.unpack_from("<HHII", data, pos)
        body = data[pos + 12 : pos + total]
        out += body if kind == RAW else body * (cb * blk // 4) if kind == FILL else b"\0" * cb * blk
        pos += total
    assert pos == len(data)
    return bytes(out)


def super_head(partitions):
    """liblp's geometry and one metadata slot for [(name, first block, blocks)]: four blocks."""
    extents = b"".join(struct.pack("<QIQI", blocks * 8, 0, first * 8, 0) for _, first, blocks in partitions)
    entries = b"".join(struct.pack("<36sIIII", name.encode(), 1, i, 1, 0) for i, (name, _, _) in enumerate(partitions))
    tables = entries + extents
    header = struct.pack("<IHHI32sI32s" + "III" * 4, 0x414C5030, 10, 0, 128, bytes(32), len(tables),
                         hashlib.sha256(tables).digest(), 0, len(partitions), 52, len(entries), len(partitions), 24,
                         len(tables), 0, 48, len(tables), 0, 64)
    geometry = struct.pack("<II32sIII", 0x616C4467, 52, bytes(32), BLK, 1, BLK).ljust(BLK, b"\0")
    return bytes(BLK) + geometry * 2 + (header.ljust(128, b"\0") + tables).ljust(BLK, b"\0")


with tempfile.TemporaryDirectory() as tmp:
    # FILL is expanded, the image is padded to 512 bytes with DONT_CARE, contents unchanged.
    src = os.path.join(tmp, "super.img")
    sparse(src, [(RAW, 1, b"r" * BLK), (FILL, 3, b"abcd"), (DONT_CARE, 1000, b"")], 1004)
    size, pieces = sparse_fixed(src)
    out = b"".join(pieces)
    assert len(out) == size and size % 512 == 0
    assert unsparse(out) == unsparse(open(src, "rb").read())
    assert struct.unpack_from("<H", out, 28 + 12 + BLK)[0] == RAW

    # A FILL of 4 GiB becomes RAW chunks whose sizes fit 32 bits.
    sparse(src, [(FILL, 1 << 20, b"\0\0\0\0"), (DONT_CARE, 1000, b"")], (1 << 20) + 1000)
    size, pieces = sparse_fixed(src)
    assert size % 512 == 0 and size > (1 << 32)
    next(pieces)  # file header
    first = struct.unpack("<HHII", next(pieces))
    for _ in range(first[2]):
        next(pieces)
    second = struct.unpack("<HHII", next(pieces))
    assert first[0] == second[0] == RAW and first[2] + second[2] == 1 << 20

    # unpack_super finds the partitions by the metadata: "a" is raw data around a hole, "b" a FILL.
    head, tail = os.urandom(BLK), os.urandom(BLK)
    sparse(src, [(RAW, 4, super_head([("a", 5, 3), ("b", 9, 1)])), (DONT_CARE, 1, b""), (RAW, 1, head),
                 (DONT_CARE, 1, b""), (RAW, 1, tail), (DONT_CARE, 1, b""), (FILL, 1, b"wxyz"), (DONT_CARE, 2, b"")], 12)
    a, b = head + bytes(BLK) + tail, b"wxyz" * (BLK // 4)
    with open(src, "rb") as stream:
        found = unpack_super(stream, tmp)
    assert found == {"a": (len(a), hashlib.sha256(a).hexdigest()), "b": (len(b), hashlib.sha256(b).hexdigest())}
    assert Path(tmp, "a.img").read_bytes() == a and Path(tmp, "b.img").read_bytes() == b

    # sparse_wrap keeps the content and starts the data on a block, where a copy can share it.
    sparse_wrap(os.path.join(tmp, "a.img"), src)
    wrapped = Path(src).read_bytes()
    assert unsparse(wrapped) == a and wrapped[BLK:] == a

# XXH32 against its reference values and against the header checksum lz4 itself writes.
assert (xxh32(b""), xxh32(b"a"), xxh32(b"abc")) == (0x02CC5D05, 0x550D7456, 0x32D153FF)
with tempfile.NamedTemporaryFile() as file:
    file.write(os.urandom(70000))
    file.flush()
    frame = subprocess.run(["lz4", "-B6", "--content-size", "-c", "-q", file.name], check=True, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL).stdout
assert frame[14] == xxh32(frame[4:14]) >> 8 & 0xFF

print("ok")
