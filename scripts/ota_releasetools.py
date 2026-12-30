# Device hooks for Samsung's ota_from_target_files (scripts/make_ota.sh passes this file with -s).
# Stock non-A/B OTA code only patches boot; the Flip5 kernel also lives in these images. They
# are small, so a changed one is shipped whole.
import filecmp
import hashlib
import os

import common
import edify_generator

IMAGES = ("init_boot", "vendor_boot", "dtbo")

# Recovery reports Samsung's own Android 13 recovery fingerprint, and every Onigiri build keeps
# the stock one anyway, so the check can never pass or mean anything. The block hashes the
# script verifies before changing anything are what pin the source build.
edify_generator.EdifyGenerator.AssertSomeFingerprint = lambda self, *fingerprints: None
# Likewise the check against installing an older build: the date it reads is recovery's.
edify_generator.EdifyGenerator.AssertOlderBuild = lambda self, *build: None


def _install_perf_hooks():
    """Speeds up Samsung's Python ota_from_target_files without altering its output:
    1. Use all CPU cores for worker_threads (default is half or 1).
    2. Fast-path SparseImage.RangeSha1 using large pread chunks + memoization, and avoid
       re-hashing byte-identical partitions or matched unchanged runs twice."""
    cpus = os.cpu_count() or 1
    if getattr(common.OPTIONS, "worker_threads", 0) < cpus:
        common.OPTIONS.worker_threads = cpus

    try:
        import sparse_img
    except ImportError:
        return

    orig_range_sha1 = getattr(sparse_img.SparseImage, "RangeSha1", None)
    if orig_range_sha1 is None:
        return

    def fast_range_sha1(self, ranges):
        cache = getattr(self, "_onigiri_sha1_cache", None)
        if cache is None:
            cache = {}
            self._onigiri_sha1_cache = cache
        key = ranges.data if hasattr(ranges, "data") else tuple(ranges)
        cached = cache.get(key)
        if cached is not None:
            return cached

        # Fast path for standard file-backed SparseImage (offset_map + simg_f):
        # stream directly in 8 MiB chunks instead of iterating 4 KiB blocks in Python.
        simg_f = getattr(self, "simg_f", None)
        offset_map = getattr(self, "offset_map", None)
        blocksize = getattr(self, "blocksize", None)
        if simg_f is not None and offset_map is not None and blocksize and hasattr(ranges, "data"):
            try:
                import bisect
                fd = simg_f.fileno()
                # AOSP sparse_img.py stores 4-tuples (start_blk, len_blks, file_pos, fill_data);
                # some forks prepend chunk_idx (5-tuples). Normalize both.
                def _entry(item):
                    return item[1:] if len(item) == 5 else item

                starts = getattr(self, "_onigiri_map_starts", None)
                if starts is None or len(starts) != len(offset_map):
                    starts = [_entry(item)[0] for item in offset_map]
                    self._onigiri_map_starts = starts
                sha = hashlib.sha1()
                chunk_bytes = 8 << 20
                data_pairs = ranges.data
                map_len = len(offset_map)
                ok = True
                for i in range(0, len(data_pairs), 2):
                    s, e = data_pairs[i], data_pairs[i + 1]
                    map_idx = max(0, bisect.bisect_right(starts, s) - 1)
                    while s < e:
                        while map_idx < map_len:
                            m_start, m_len, fpos, fill = _entry(offset_map[map_idx])
                            if m_start + m_len > s:
                                break
                            map_idx += 1
                        if map_idx >= map_len:
                            ok = False
                            break
                        m_start, m_len, fpos, fill = _entry(offset_map[map_idx])
                        if m_start > s:
                            ok = False
                            break
                        take = min(e, m_start + m_len) - s
                        if fpos is not None:
                            off = fpos + (s - m_start) * blocksize
                            left = take * blocksize
                            while left:
                                n = min(left, chunk_bytes)
                                buf = os.pread(fd, n, off)
                                if len(buf) != n:
                                    ok = False
                                    break
                                sha.update(buf)
                                off += n
                                left -= n
                            if not ok:
                                break
                        elif fill is not None:
                            blk = fill * (blocksize // len(fill))
                            for _ in range(take):
                                sha.update(blk)
                        else:
                            zeros = bytes(min(take * blocksize, chunk_bytes))
                            left = take * blocksize
                            while left:
                                n = min(left, len(zeros))
                                sha.update(zeros if n == len(zeros) else zeros[:n])
                                left -= n
                        s += take
                    if not ok:
                        break
                if ok:
                    digest = sha.hexdigest()
                    cache[key] = digest
                    return digest
            except Exception:
                pass

        digest = orig_range_sha1(self, ranges)
        cache[key] = digest
        return digest

    sparse_img.SparseImage.RangeSha1 = fast_range_sha1

    # When two partitions are byte-for-byte identical (proven by make_ota.sh from exact size +
    # SHA-256 block hashes), share RangeSha1 cache between src and tgt so BlockImageDiff skips
    # reading and hashing unchanged partitions (vendor 2 GB, product 700 MB, etc.) twice.
    identical = {p for p in os.environ.get("ONIGIRI_IDENTICAL_PARTITIONS", "").split() if p}
    if not identical:
        return
    try:
        import blockimgdiff
    except ImportError:
        return

    orig_init = getattr(blockimgdiff.BlockImageDiff, "__init__", None)
    if orig_init is None:
        return

    def fast_bid_init(self, tgt, src=None, *args, **kwargs):
        if src is not None:
            tgt_name = os.path.basename(getattr(getattr(tgt, "simg_f", None), "name", ""))
            # make_ota.sh names sparse images target-<partition>.img / source-<partition>.img
            part = tgt_name.removeprefix("target-").removesuffix(".img")
            if part in identical:
                shared = getattr(src, "_onigiri_sha1_cache", None)
                if shared is None:
                    shared = {}
                    src._onigiri_sha1_cache = shared
                tgt._onigiri_sha1_cache = shared
        orig_init(self, tgt, src, *args, **kwargs)

    blockimgdiff.BlockImageDiff.__init__ = fast_bid_init


_install_perf_hooks()


def _write_image(info, name, image):
    common.ZipWrite(info.output_zip, image, name + ".img")
    info.script.Print("Writing %s..." % name)
    # A bare package_extract_file() call ignores a failed write; abort so it isn't reported as installed.
    info.script.AppendExtra('package_extract_file("%s.img", "/dev/block/bootdevice/by-name/%s") || '
                            'abort("E9001: Failed to write %s.");' % (name, name, name))


def IncrementalOTA_InstallEnd(info):
    for name in IMAGES:
        target = os.path.join(info.target_tmp, "IMAGES", name + ".img")
        if not filecmp.cmp(target, os.path.join(info.source_tmp, "IMAGES", name + ".img"), shallow=False):
            _write_image(info, name, target)


def FullOTA_Assertions(info):
    # Nothing else in a full package tells the models apart (all are b5q), and it reads no blocks
    # that would. Recovery comes from the same AP as the build, so its model is the phone's.
    model = os.environ["ONIGIRI_MODEL"]
    info.script.AppendExtra('getprop("ro.product.vendor.model") == "%s" || '
                            'abort("E3004: This package is for the %s.");' % (model, model))


def FullOTA_InstallEnd(info):
    # Samsung's generator writes boot with such a bare call.
    script = info.script.script
    boot = 'package_extract_file("boot.img", "/dev/block/bootdevice/by-name/boot");'
    script[script.index(boot)] = boot[:-1] + ' || abort("E9001: Failed to write boot.");'
    for name in IMAGES:
        _write_image(info, name, os.path.join(info.input_tmp, "IMAGES", name + ".img"))
