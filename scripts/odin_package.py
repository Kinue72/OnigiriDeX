#!/usr/bin/env python3
"""Usage: odin_package.py build <output .tar.md5> <stage folder> <kernel folder>
       odin_package.py unpack <folder> [<AP .tar.md5>]

build makes the Odin AP for build_odin.sh from the stage folder's partition images and
super_empty.img (lpmake's metadata for them) and the kernel folder's boot images, then checks the
finished file against those images. It reads the images once, writes the 8 GB once and reads it
back once: super is put together (sparse_image.py) and compressed straight into its place in the
tar, and one read of the result gives the Odin md5, the .sha256 file and the partitions as the
phone will find them.

unpack is the reverse, for make_ota.sh: every image of an AP (from standard input when no file is
given, so a download never has to land on disk first) into a folder, raw, plus package.md5, the
checksum line the AP ends with.
"""
import concurrent.futures
import contextlib
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sparse_image import sparse_super, unpack_super

BOOT_IMAGES = ("boot", "init_boot", "vendor_boot", "dtbo", "vbmeta", "recovery")
LZ4_MAGIC = b"\x04\x22\x4d\x18"
# The partitions inside super are already lz4hc, so there is little left to gain: level 12 took
# four times as long as level 2 for an AP 2% smaller (8.3 instead of 8.5 GB).
SUPER_LEVEL = "-2"


def lz4_mt_flags():
    """lz4 1.10+ supports -T0 for multithreaded compression of independent -B6 blocks."""
    probe = subprocess.run(["lz4", "-T0", "-q", "-c"], input=b"", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return ["-T0"] if probe.returncode == 0 else []


def xxh32(data):
    """XXH32 of fewer than 16 bytes, seed 0: the checksum of an lz4 frame header."""
    mask = 0xFFFFFFFF
    rotl = lambda value, bits: ((value << bits) | (value >> (32 - bits))) & mask
    result = (374761393 + len(data)) & mask
    for i in range(0, len(data) - 3, 4):
        result = rotl((result + int.from_bytes(data[i : i + 4], "little") * 3266489917) & mask, 17) * 668265263 & mask
    for byte in data[len(data) & ~3 :]:
        result = rotl((result + byte * 374761393) & mask, 11) * 2654435761 & mask
    result ^= result >> 15
    result = result * 2246822519 & mask
    result ^= result >> 13
    result = result * 3266489917 & mask
    return result ^ result >> 16


def file_sha256(path):
    with open(path, "rb") as stream:
        return os.path.getsize(path), hashlib.file_digest(stream, "sha256").hexdigest()


def tar_header(name, size, mtime):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mtime, entry.mode = size, mtime, 0o644
    return entry.tobuf(tarfile.GNU_FORMAT)


def pack(package, stage, kernel, mtime):
    """Writes the tar, without the md5 line Odin packages end with. Returns the size of the super
    image in it and {partition: (size, sha256)} of the images it was made of."""
    def compress_boot(image):
        return subprocess.run(
            ["lz4", "-q", "-B6", "--content-size", "-12", "-c", str(kernel / (image + ".img"))],
            check=True, stdout=subprocess.PIPE).stdout

    with concurrent.futures.ThreadPoolExecutor(len(BOOT_IMAGES)) as pool:
        boot_data = list(pool.map(compress_boot, BOOT_IMAGES))

    with open(package, "w+b", buffering=0) as output:
        for image, data in zip(BOOT_IMAGES, boot_data):
            output.write(tar_header(image + ".img.lz4", len(data), mtime) + data + bytes(-len(data) % 512))

        # Super goes last (odin4 pads large images, which would break the next one). lz4 can't
        # record the size of what it reads from a pipe, and Odin wants it in the frame header:
        # leave room for the 8 bytes, let lz4 write after them and put the header in afterwards.
        header = output.tell()
        start = header + 512
        os.lseek(output.fileno(), start + 8, os.SEEK_SET)
        size, pieces, sums = sparse_super(stage / "super_empty.img", stage)
        lz4 = subprocess.Popen(["lz4", "-q", "-B6", SUPER_LEVEL, *lz4_mt_flags(), "-c"],
                               stdin=subprocess.PIPE, stdout=output)
        for piece in pieces:
            lz4.stdin.write(piece)
        lz4.stdin.close()
        if lz4.wait():
            raise SystemExit("lz4 failed on the super image")
        end = os.lseek(output.fileno(), 0, os.SEEK_END)
        # From 8 GiB a tar header holds the size in another form, which no Odin has been tried on.
        if end - start >= 8 << 30:
            raise SystemExit("super.img.lz4 is over 8 GiB: raise SUPER_LEVEL or test such an AP with Odin first")
        flags, block = os.pread(output.fileno(), 7, start + 8)[4:6]
        if os.pread(output.fileno(), 4, start + 8) != LZ4_MAGIC or flags != 0x64 or block != 0x60:
            raise SystemExit("Unexpected lz4 frame header")
        descriptor = bytes([flags | 0x08, block]) + size.to_bytes(8, "little")
        os.pwrite(output.fileno(), LZ4_MAGIC + descriptor + bytes([xxh32(descriptor) >> 8 & 0xFF]), start)
        os.pwrite(output.fileno(), tar_header("super.img.lz4", end - start, mtime), header)
        # The end of a tar: two empty blocks, in GNU tar's 10240-byte records.
        os.pwrite(output.fileno(), bytes(-end % 512 + 1024 + -(end + -end % 512 + 1024) % 10240), end)
    return size, {name: (length, digest.hexdigest()) for name, (length, digest) in sums.items()}


def checksums(package):
    """Computes md5 and sha256 in parallel while reading the AP once from disk."""
    md5, sha256 = hashlib.md5(), hashlib.sha256()
    with open(package, "rb") as stream, concurrent.futures.ThreadPoolExecutor(2) as pool:
        while block := stream.read(1 << 23):
            f_md5 = pool.submit(md5.update, block)
            f_sha = pool.submit(sha256.update, block)
            f_md5.result()
            f_sha.result()
    return md5, sha256


def read_images(archive):
    """(image name, size its lz4 header declares, stream of its content) for each image of an AP."""
    for entry in archive:
        if not entry.isfile() or not entry.name.endswith(".img.lz4"):
            raise SystemExit("Unexpected file in the AP: " + entry.name)
        member = archive.extractfile(entry)
        head = member.read(15)
        if head[:5] != LZ4_MAGIC + b"\x6c" or head[5] not in (0x40, 0x50, 0x60):
            raise SystemExit("Invalid lz4 image header: " + entry.name)
        lz4 = subprocess.Popen(["lz4", "-dc", "-q"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

        def feed(member=member, head=head, lz4=lz4):
            try:
                lz4.stdin.write(head)
                shutil.copyfileobj(member, lz4.stdin, 1 << 23)
            except BrokenPipeError:
                pass
            finally:
                # Also when the AP ends early: lz4 then sees the end and fails instead of waiting.
                with contextlib.suppress(BrokenPipeError):
                    lz4.stdin.close()

        # A daemon: when the reader gives up on an image, nothing is left waiting on this one.
        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        yield entry.name.removesuffix(".img.lz4"), int.from_bytes(head[6:14], "little"), lz4.stdout
        lz4.stdout.read()
        feeder.join()
        if lz4.wait():
            raise SystemExit("Corrupt lz4 image: " + entry.name)


class _HashingReader:
    """Wraps a sequential binary stream to compute md5 and sha256 concurrently in a single pass.
    Buffers small tarfile reads into 8 MiB chunks before dispatching to hashing threads so Python
    per-call future overhead stays negligible over 8.5 GB packages."""

    _CHUNK = 8 << 20

    def __init__(self, stream):
        self._stream = stream
        self.md5 = hashlib.md5()
        self.sha256 = hashlib.sha256()
        self._md5_pool = concurrent.futures.ThreadPoolExecutor(1)
        self._sha_pool = concurrent.futures.ThreadPoolExecutor(1)
        self._pending = []
        self._buf = bytearray()

    def _drain(self, limit=0):
        while len(self._pending) > limit:
            f_md5, f_sha = self._pending.pop(0)
            f_md5.result()
            f_sha.result()

    def _flush_buf(self):
        if not self._buf:
            return
        chunk = bytes(self._buf)
        self._buf.clear()
        self._pending.append((
            self._md5_pool.submit(self.md5.update, chunk),
            self._sha_pool.submit(self.sha256.update, chunk),
        ))
        self._drain(4)

    def read(self, size=-1):
        data = self._stream.read(size)
        if data:
            if not self._buf and len(data) >= self._CHUNK:
                self._pending.append((
                    self._md5_pool.submit(self.md5.update, data),
                    self._sha_pool.submit(self.sha256.update, data),
                ))
                self._drain(4)
            else:
                self._buf.extend(data)
                if len(self._buf) >= self._CHUNK:
                    self._flush_buf()
        return data

    def finish(self):
        while self.read(self._CHUNK):
            pass
        self._flush_buf()
        self._drain(0)
        self._md5_pool.shutdown(wait=True)
        self._sha_pool.shutdown(wait=True)
        return self.md5, self.sha256


def verify(package, kernel, super_size, partitions):
    """Every image in the finished package against what it was made from: the boot images' files
    and the partitions as pack read them. The partitions are read out of super the way the phone
    will, by its own metadata. Reads the finished package only once, hashing md5/sha256 in flight."""
    with concurrent.futures.ThreadPoolExecutor() as pool:
        expected = {image: pool.submit(file_sha256, kernel / (image + ".img")) for image in BOOT_IMAGES}
        found = {}
        with open(package, "rb") as raw:
            reader = _HashingReader(raw)
            try:
                with tarfile.open(fileobj=reader, mode="r|") as archive:
                    for image, declared, stream in read_images(archive):
                        if image == "super":
                            if declared != super_size:
                                raise SystemExit("lz4 image size mismatch: super")
                            found.update(unpack_super(stream))
                        else:
                            found[image] = (declared, hashlib.file_digest(stream, "sha256").hexdigest())
                md5, sha256 = reader.finish()
            except BaseException:
                reader._md5_pool.shutdown(wait=False, cancel_futures=True)
                reader._sha_pool.shutdown(wait=False, cancel_futures=True)
                raise
        if found != {image: result.result() for image, result in expected.items()} | partitions:
            raise SystemExit("The AP's images don't match the files they were made from")
        return md5, sha256


def build(output, stage, kernel):
    output, stage, kernel = Path(output), Path(stage), Path(kernel)
    package = stage / output.name
    super_size, partitions = pack(package, stage, kernel, int(os.environ.get("ROM_BUILD_TIMESTAMP", 0)))
    md5, sha256 = verify(package, kernel, super_size, partitions)
    trailer = f"{md5.hexdigest()}  {output.name.removesuffix('.md5')}\n".encode()
    with package.open("ab") as stream:
        stream.write(trailer)
    sha256.update(trailer)
    package.rename(output)
    output.with_name(output.name + ".sha256").write_text(f"{sha256.hexdigest()}  {output.name}\n")
    (stage / "package.md5").write_bytes(trailer)


def unpack(directory, package=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stream = open(package, "rb") if package else sys.stdin.buffer
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for image, _, content in read_images(archive):
            if image == "super":
                unpack_super(content, directory)
            else:
                with open(directory / (image + ".img"), "wb") as output:
                    shutil.copyfileobj(content, output, 1 << 23)
    # What follows the tar is padding and the checksum line. Written last, so a half-unpacked AP
    # is never taken for a whole one.
    trailer = stream.read().replace(b"\0", b"").splitlines()
    if not trailer:
        raise SystemExit("The AP doesn't end with an Odin checksum")
    (directory / "package.md5").write_bytes(trailer[-1] + b"\n")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "build":
        build(*sys.argv[2:])
    elif len(sys.argv) in (3, 4) and sys.argv[1] == "unpack":
        unpack(*sys.argv[2:])
    else:
        sys.exit(__doc__.split("\n\n")[0])
