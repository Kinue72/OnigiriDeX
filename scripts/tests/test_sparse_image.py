#!/usr/bin/env python3
"""Checks for sparse_image.py and the lz4 header odin_package.py writes:
python3 scripts/tests/test_sparse_image.py"""
import hashlib
import io
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from odin_package import xxh32  # noqa: E402
from sparse_image import DONT_CARE, FILL, RAW, SPARSE_MAGIC, block_hashes, sparse_super, sparse_wrap, unpack_super  # noqa: E402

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


def super_metadata(partitions, blocks):
    """What lpmake writes for [(name, first block, blocks)] on a super of that many blocks: the
    geometry (one metadata slot, a block long), then the header and tables."""
    extents = b"".join(struct.pack("<QIQI", blocks * 8, 0, first * 8, 0) for _, first, blocks in partitions)
    entries = b"".join(struct.pack("<36sIIII", name.encode(), 1, i, 1, 0) for i, (name, _, _) in enumerate(partitions))
    tables = entries + extents + struct.pack("<QIIQ36sI", 0, 0, 0, blocks * BLK, b"super", 0)
    header = struct.pack("<IHHI32sI32s" + "III" * 4, 0x414C5030, 10, 0, 128, bytes(32), len(tables),
                         hashlib.sha256(tables).digest(), 0, len(partitions), 52, len(entries), len(partitions), 24,
                         len(tables) - 64, 0, 48, len(tables) - 64, 1, 64)
    geometry = struct.pack("<II32sIII", 0x616C4467, 52, bytes(32), BLK, 1, BLK).ljust(BLK, b"\0")
    return geometry + header.ljust(128, b"\0") + tables


with tempfile.TemporaryDirectory() as tmp:
    src = os.path.join(tmp, "super.img")
    head, tail = os.urandom(BLK), os.urandom(BLK)
    a, b = head + bytes(BLK) + tail, b"wxyz" * (BLK // 4)
    sums = {"a": (len(a), hashlib.sha256(a).hexdigest()), "b": (len(b), hashlib.sha256(b).hexdigest())}
    metadata = super_metadata([("a", 5, 3), ("b", 9, 1)], 1100)

    # sparse_super puts the images where the metadata says, behind the metadata and its backup,
    # as RAW and DONT_CARE only (lpmake would FILL "b" and the middle of "a"), padded to 512 bytes.
    Path(tmp, "a.img").write_bytes(a)
    Path(tmp, "b.img").write_bytes(b)
    Path(tmp, "super_empty.img").write_bytes(metadata)
    size, pieces, read = sparse_super(os.path.join(tmp, "super_empty.img"), tmp)
    out = b"".join(pieces)
    assert len(out) == size and size % 512 == 0
    slot = metadata[BLK:].ljust(BLK, b"\0")
    assert unsparse(out) == (bytes(BLK) + metadata[:BLK] * 2 + slot * 2 + a + bytes(BLK) + b).ljust(1100 * BLK, b"\0")
    assert {name: (length, digest.hexdigest()) for name, (length, digest) in read.items()} == sums
    assert unpack_super(io.BytesIO(out)) == sums
    assert Path(tmp, "a.img.blocks").read_bytes() == block_hashes(a) and len(block_hashes(a)) == 48
    pos = 28
    for _ in range(struct.unpack_from("<I", out, 20)[0]):
        kind, _, _, total = struct.unpack_from("<HHII", out, pos)
        assert kind in (RAW, DONT_CARE)
        pos += total

    # unpack_super finds the partitions by the metadata, in any sparse image: here "a" is raw
    # data around a hole and "b" a FILL.
    for name in ("a.img", "b.img", "a.img.blocks", "b.img.blocks"):
        os.remove(os.path.join(tmp, name))
    sparse(src, [(RAW, 4, bytes(BLK) + metadata[:BLK] * 2 + slot), (DONT_CARE, 1, b""), (RAW, 1, head),
                 (DONT_CARE, 1, b""), (RAW, 1, tail), (DONT_CARE, 1, b""), (FILL, 1, b"wxyz"), (DONT_CARE, 2, b"")], 12)
    with open(src, "rb") as stream:
        assert unpack_super(stream, tmp) == sums
    assert Path(tmp, "a.img").read_bytes() == a and Path(tmp, "b.img").read_bytes() == b
    assert Path(tmp, "a.img.blocks").read_bytes() == block_hashes(a) and Path(tmp, "b.img.blocks").read_bytes() == block_hashes(b)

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
