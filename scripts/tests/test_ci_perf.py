#!/usr/bin/env python3
"""Unit tests for the CI build-speed optimizations:
- scripts/slim_fw.py + scripts/verify_fw.py (.slim donor/target + disjoint shards)
- scripts/apk_recipe.py (deterministic recipe keys, batch mode, invalidation)
- scripts/odin_package.py (multithreaded lz4 -T0 pack + verify + unpack roundtrip)
- scripts/ota_releasetools.py (fast SparseImage.RangeSha1 + identical partition cache)
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import apk_recipe  # noqa: E402
import odin_package  # noqa: E402
import slim_fw  # noqa: E402
import sparse_image  # noqa: E402
import verify_fw  # noqa: E402


class TestSlimFw(unittest.TestCase):
    def _make_fw(self, root: Path, spec: dict, suffix: str = ""):
        model, csc, device, version = spec["model"], spec["csc"], spec["device"], spec["version"].split("/")[0]
        d = root / f"{model}_{csc}{suffix}"
        for part in ("system", "vendor", "product", "odm", "system_ext"):
            (d / part).mkdir(parents=True, exist_ok=True)
            (d / f"fs_config-{part}").write_text(f"{part} 0 0 755\n")
            (d / f"file_context-{part}").write_text(f"/{part} u:object_r:system_file:s0\n")
        (d / "system/system").mkdir(parents=True, exist_ok=True)
        (d / "system/system/build.prop").write_text(
            f"ro.build.version.incremental={version}\nro.build.version.sdk={spec['sdk']}\n"
            f"ro.product.system.model={model}\n"
        )
        (d / "vendor/build.prop").write_text(
            f"ro.product.vendor.model={model}\nro.product.vendor.device={device}\n"
        )
        (d / "product/etc").mkdir(parents=True, exist_ok=True)
        (d / "product/etc/build.prop").write_text("ro.product.product.name=test\n")
        (d / "system_ext/etc").mkdir(parents=True, exist_ok=True)
        (d / "system_ext/etc/build.prop").write_text("ro.product.system_ext.name=test\n")
        (d / "kernel").mkdir(parents=True, exist_ok=True)
        (d / "kernel/boot.img").write_bytes(b"BOOT" * 64)
        (d / "avb").mkdir(parents=True, exist_ok=True)
        (d / "avb/vbmeta_patched.img").write_bytes(b"VBMETA")
        (d / "fota/OTA/tools").mkdir(parents=True, exist_ok=True)
        (d / "fota/OTA/tools/ota_from_target_files").write_text("#!/bin/sh\n")
        (d / "os_partitions_metadata.txt").write_text(
            "super_partition_group=qti_dynamic_partitions\n"
            "super_partition_size=10000000\n"
            "super_qti_dynamic_partitions_group_size=9000000\n"
            "super_qti_dynamic_partitions_partition_list=system vendor product odm system_ext\n"
            "system_file_system=erofs\nvendor_file_system=erofs\n"
            "product_file_system=erofs\nodm_file_system=erofs\nsystem_ext_file_system=erofs\n"
        )
        (d / ".extracted").write_text(version)
        return d

    def test_slim_donor_and_target_roundtrip(self):
        cfg = json.loads((ROOT / "onigiri/configs/firmware.json").read_text())
        donor = cfg["donor"]
        target = cfg["targets"]["SM-F731B"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fw = tmp / "src/fw"
            out_archives = tmp / "archives"
            donor_d = self._make_fw(fw, donor)
            # Populate several donor system subdirs + unused vendor blob
            for i in range(6):
                p = donor_d / f"system/system/priv-app/App{i}"
                p.mkdir(parents=True)
                (p / f"App{i}.apk").write_bytes(bytes([i]) * (8192 * (i + 1)))
            (donor_d / "vendor/huge_unused.bin").write_bytes(b"X" * 65536)

            tgt_d = self._make_fw(fw, target)
            system = {**target, **target["system"]}
            sys_d = self._make_fw(fw, system, "-system")
            (tgt_d / "vendor/etc/selinux").mkdir(parents=True)
            (tgt_d / "vendor/etc/selinux/plat_sepolicy_vers.txt").write_text("35.0\n")
            (tgt_d / "vendor/etc/selinux/plat_pub_versioned.cil").write_text("(type foo)\n")
            (tgt_d / "vendor/lib64/hw").mkdir(parents=True)
            (tgt_d / "vendor/lib64/hw/camera.qcom.so").write_bytes(b"CAMHAL")
            (sys_d / "product/etc/build.prop").write_text(
                f"ro.product.build.version.incremental={system['version'].split('/')[0]}\n")
            (sys_d / "product/overlay").mkdir(parents=True)
            (sys_d / "product/overlay/framework-res__b5qxxx__auto_generated_rro_product.apk").write_bytes(b"RRO")
            (sys_d / "system/system/lib64").mkdir(parents=True)
            (sys_d / "system/system/lib64/libfoo.camera.samsung.so").write_bytes(b"CAMLIB")
            (sys_d / "system/system/priv-app/UnusedFlipApp").mkdir(parents=True)
            (sys_d / "system/system/priv-app/UnusedFlipApp/Unused.apk").write_bytes(b"BLOAT" * 10000)

            donor_archives = slim_fw.build_donor_shards(fw, out_archives, "abc123", f"{donor['model']}_{donor['csc']}")
            tgt_archives = slim_fw.build_target_archives(fw, out_archives, "abc123", target["model"], target["csc"])
            self.assertEqual(len(donor_archives), 4)
            self.assertEqual(len(tgt_archives), 2)

            # Extract all 4 donor shards and ensure no overlapping file entries across shards.
            seen_files = set()
            dst = tmp / "dst"
            dst.mkdir()
            for shard in donor_archives:
                listing = subprocess.run(
                    ["sh", "-c", f'zstd -dc "{shard}" | tar -tf -'],
                    check=True, capture_output=True, text=True,
                ).stdout.splitlines()
                for entry in listing:
                    if not entry.endswith("/"):
                        self.assertNotIn(entry, seen_files, f"Duplicate entry across shards: {entry}")
                        seen_files.add(entry)
                subprocess.run(["sh", "-c", f'zstd -dc "{shard}" | tar -x -C "{dst}"'], check=True)

            # Unused donor vendor blob must be stripped; verify_fw must pass on slim donor.
            dst_donor = dst / f"fw/{donor['model']}_{donor['csc']}"
            self.assertFalse((dst_donor / "vendor/huge_unused.bin").exists())
            verify_fw.verify_firmware(dst_donor, donor)

            # Extract ONLY fw-target (without fw-vendor): verify_fw must pass and unused Flip5 app is absent.
            subprocess.run(["sh", "-c", f'zstd -dc "{tgt_archives[0]}" | tar -x -C "{dst}"'], check=True)
            dst_tgt = dst / f"fw/{target['model']}_{target['csc']}"
            dst_sys = dst / f"fw/{target['model']}_{target['csc']}-system"
            self.assertFalse((dst_sys / "system/system/priv-app/UnusedFlipApp/Unused.apk").exists())
            self.assertTrue((dst_sys / "system/system/lib64/libfoo.camera.samsung.so").is_file())
            verify_fw.verify_system(dst_sys, system)
            self.assertTrue((dst_tgt / "vendor/etc/selinux/plat_sepolicy_vers.txt").is_file())
            self.assertFalse((dst_tgt / "vendor/lib64/hw/camera.qcom.so").exists())
            verify_fw.verify_firmware(dst_tgt, target)

            # Extracting fw-vendor restores full vendor.
            subprocess.run(["sh", "-c", f'zstd -dc "{tgt_archives[1]}" | tar -x -C "{dst}"'], check=True)
            self.assertTrue((dst_tgt / "vendor/lib64/hw/camera.qcom.so").is_file())


class TestApkRecipe(unittest.TestCase):
    def test_recipe_sensitivity_and_stability(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "src"
            work = tmp / "work"
            tools = tmp / "tools"
            fw = tmp / "fw"
            for rel in (
                "onigiri/patches/p1/smali/system/priv-app/Foo/Foo.apk",
                "onigiri/mods/m1",
                "target/b5q/patches/t1",
                "security",
                "scripts/utils",
                "scripts/internal",
            ):
                (src / rel).mkdir(parents=True)
            for script in (
                "scripts/apktool.sh",
                "scripts/apk_recipe.py",
                "scripts/utils/module_utils.sh",
                "scripts/internal/apply_modules.sh",
                "scripts/make_rom.sh",
            ):
                (src / script).write_text(f"# {script}\n")
            (src / "onigiri/patches/p1/module.prop").write_text("name=p1\n")
            (src / "onigiri/patches/p1/smali/system/priv-app/Foo/Foo.apk/0001.patch").write_text("patch-v1\n")
            (src / "onigiri/mods/m1/module.prop").write_text("name=m1\n")
            (src / "onigiri/mods/m1/unrelated.txt").write_text("v1\n")
            (src / "security/onigiri_platform.x509.pem").write_text("CERT-V1\n")

            (work / "system/system/priv-app/Foo").mkdir(parents=True)
            (work / "system/system/priv-app/Foo/Foo.apk").write_bytes(b"PK\x03\x04stock")

            (tools / "bin").mkdir(parents=True)
            for name in ("apktool.jar", "signapk.jar", "zipalign"):
                (tools / "bin" / name).write_bytes(name.encode())
            (tools / "apktool/framework").mkdir(parents=True)
            with zipfile.ZipFile(tools / "apktool/framework/1-TAG1.apk", "w") as zf:
                zf.writestr("resources.arsc", b"RES")

            env_patch = {
                "SRC_DIR": str(src),
                "WORK_DIR": str(work),
                "TOOLS_DIR": str(tools),
                "FW_DIR": str(fw),
                "TARGET_CODENAME": "b5q",
                "TARGET_PRODUCT_NAME": "b5qxxx",
                "FRAMEWORK_TAG": "TAG1",
            }
            old_env = {k: os.environ.get(k) for k in env_patch}
            os.environ.update(env_patch)
            try:
                k1 = apk_recipe.compute_recipe_key("system", "system/priv-app/Foo/Foo.apk")
                # Unrelated module edit must NOT change key.
                (src / "onigiri/mods/m1/unrelated.txt").write_text("v2\n")
                k2 = apk_recipe.compute_recipe_key("system", "system/priv-app/Foo/Foo.apk")
                self.assertEqual(k1, k2)

                # Patch edit MUST change key.
                (src / "onigiri/patches/p1/smali/system/priv-app/Foo/Foo.apk/0001.patch").write_text("patch-v2\n")
                k3 = apk_recipe.compute_recipe_key("system", "system/priv-app/Foo/Foo.apk")
                self.assertNotEqual(k1, k3)

                # Stock APK edit MUST change key.
                (work / "system/system/priv-app/Foo/Foo.apk").write_bytes(b"PK\x03\x04stock2")
                k4 = apk_recipe.compute_recipe_key("system", "system/priv-app/Foo/Foo.apk")
                self.assertNotEqual(k3, k4)

                # Pipeline script edit (e.g. apktool.sh signing/version bump) MUST change key.
                (src / "scripts/apktool.sh").write_text("# v2\n")
                k5 = apk_recipe.compute_recipe_key("system", "system/priv-app/Foo/Foo.apk")
                self.assertNotEqual(k4, k5)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class TestOdinPackageRoundtrip(unittest.TestCase):
    def test_mt_pack_verify_and_unpack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            stage = tmp / "stage"
            kernel = tmp / "kernel"
            unpacked = tmp / "unpacked"
            stage.mkdir()
            kernel.mkdir()

            blk = sparse_image.BLOCK
            part_a = os.urandom(blk * 64)
            part_b = b"B" * (blk * 2)
            (stage / "a.img").write_bytes(part_a)
            (stage / "b.img").write_bytes(part_b)
            # Precompute b.img.blocks to verify reuse path in sparse_super.
            (stage / "b.img.blocks").write_bytes(sparse_image.block_hashes(part_b))

            partitions = [("a", 5, 64), ("b", 70, 2)]
            blocks = 1200
            extents = b"".join(struct.pack("<QIQI", n * 8, 0, first * 8, 0) for _, first, n in partitions)
            entries = b"".join(struct.pack("<36sIIII", name.encode(), 1, i, 1, 0) for i, (name, _, _) in enumerate(partitions))
            tables = entries + extents + struct.pack("<QIIQ36sI", 0, 0, 0, blocks * blk, b"super", 0)
            header = struct.pack(
                "<IHHI32sI32s" + "III" * 4,
                0x414C5030, 10, 0, 128, bytes(32), len(tables),
                hashlib.sha256(tables).digest(), 0, len(partitions), 52, len(entries), len(partitions), 24,
                len(tables) - 64, 0, 48, len(tables) - 64, 1, 64,
            )
            geometry = struct.pack("<II32sIII", 0x616C4467, 52, bytes(32), blk, 1, blk).ljust(blk, b"\0")
            (stage / "super_empty.img").write_bytes(geometry + header.ljust(128, b"\0") + tables)

            for img in odin_package.BOOT_IMAGES:
                (kernel / f"{img}.img").write_bytes(os.urandom(8192))

            ap = tmp / "Onigiri_AP_test.tar.md5"
            odin_package.build(str(ap), str(stage), str(kernel))
            self.assertTrue(ap.is_file())
            self.assertTrue((stage / "a.img.blocks").is_file())
            self.assertEqual((stage / "a.img.blocks").read_bytes(), sparse_image.block_hashes(part_a))

            odin_package.unpack(str(unpacked), str(ap))
            self.assertEqual((unpacked / "a.img").read_bytes(), part_a)
            self.assertEqual((unpacked / "b.img").read_bytes(), part_b)
            self.assertEqual((unpacked / "a.img.blocks").read_bytes(), sparse_image.block_hashes(part_a))


class TestOtaReleasetoolsFastSha1(unittest.TestCase):
    def test_fast_range_sha1_matches_real_sha1(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw = os.urandom(sparse_image.BLOCK * 10)
            raw_path = tmp / "part.img"
            sp_path = tmp / "target-vendor.img"
            raw_path.write_bytes(raw)
            sparse_image.sparse_wrap(str(raw_path), str(sp_path))

            # Build minimal mock modules matching AOSP releasetools interfaces.
            mock_common = types.ModuleType("common")
            mock_common.OPTIONS = types.SimpleNamespace(worker_threads=1)
            mock_edify = types.ModuleType("edify_generator")
            mock_edify.EdifyGenerator = type("EdifyGenerator", (), {})

            class DummyRange:
                def __init__(self, data):
                    self.data = tuple(data)

            class DummySparseImage:
                def __init__(self, path, tuple5=False):
                    self.simg_f = open(path, "rb")
                    self.blocksize = sparse_image.BLOCK
                    # sparse_wrap places all data in one RAW chunk starting at byte 4096.
                    # AOSP sparse_img uses 4-tuples (start_blk, len_blks, file_pos, fill_data).
                    self.offset_map = [(0, 0, 10, sparse_image.BLOCK, None)] if tuple5 else [(0, 10, sparse_image.BLOCK, None)]

                def RangeSha1(self, ranges):
                    raise AssertionError("slow fallback should not be needed")

            class DummyBID:
                def __init__(self, tgt, src=None):
                    self.tgt, self.src = tgt, src

            mock_sparse = types.ModuleType("sparse_img")
            mock_sparse.SparseImage = DummySparseImage
            mock_bid = types.ModuleType("blockimgdiff")
            mock_bid.BlockImageDiff = DummyBID

            saved = {k: sys.modules.get(k) for k in ("common", "edify_generator", "sparse_img", "blockimgdiff", "ota_releasetools")}
            old_ident = os.environ.get("ONIGIRI_IDENTICAL_PARTITIONS")
            os.environ["ONIGIRI_IDENTICAL_PARTITIONS"] = "vendor"
            sys.modules["common"] = mock_common
            sys.modules["edify_generator"] = mock_edify
            sys.modules["sparse_img"] = mock_sparse
            sys.modules["blockimgdiff"] = mock_bid
            sys.modules.pop("ota_releasetools", None)
            try:
                import ota_releasetools  # noqa: F401
                src_img = DummySparseImage(sp_path, tuple5=False)
                tgt_img = DummySparseImage(sp_path, tuple5=True)
                try:
                    DummyBID(tgt_img, src_img)
                    r = DummyRange((1, 4, 7, 10))
                    expected = hashlib.sha1(raw[4096:4 * 4096] + raw[7 * 4096:10 * 4096]).hexdigest()
                    self.assertEqual(src_img.RangeSha1(r), expected)
                    # Shared cache hit on identical partition: even after closing tgt's fd it hits cache.
                    tgt_img.simg_f.close()
                    self.assertEqual(tgt_img.RangeSha1(r), expected)
                finally:
                    src_img.simg_f.close()
                    if not tgt_img.simg_f.closed:
                        tgt_img.simg_f.close()
            finally:
                for k, v in saved.items():
                    if v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = v
                if old_ident is None:
                    os.environ.pop("ONIGIRI_IDENTICAL_PARTITIONS", None)
                else:
                    os.environ["ONIGIRI_IDENTICAL_PARTITIONS"] = old_ident


class TestErofsTrustAndBlockHashes(unittest.TestCase):
    def test_hash_blocks_and_erofs_trust_filter(self):
        import erofs_trust
        import sparse_image

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = root / "part.img"
            data = os.urandom(sparse_image.BLOCK * 8)
            img.write_bytes(data)
            sparse_image.write_block_hashes([str(img)])
            blocks = Path(str(img) + ".blocks").read_bytes()
            self.assertEqual(len(blocks), 8 * 16)
            self.assertEqual(blocks[:16], hashlib.sha256(data[:sparse_image.BLOCK]).digest()[:16])

            # Hardlink shares same inode -> trusted; same-size buffered overwrite -> excluded.
            fw = root / "fw"
            wk = root / "wk"
            fw.mkdir()
            wk.mkdir()
            (fw / "same.bin").write_bytes(b"A" * 8192)
            os.link(fw / "same.bin", wk / "same.bin")
            (fw / "overwritten.bin").write_bytes(b"B" * 8192)
            shutil.copy2(fw / "overwritten.bin", wk / "overwritten.bin")
            # Simulate same-size buffered in-place overwrite (preserving size, modifying bytes + mtime).
            with (wk / "overwritten.bin").open("r+b") as f:
                f.write(b"C" * 8192)
            # Even if mtime is artificially restored to match fw, distinct physical extents reject it.
            st_fw = os.lstat(fw / "overwritten.bin")
            os.utime(wk / "overwritten.bin", ns=(st_fw.st_atime_ns, st_fw.st_mtime_ns))
            in_list = root / "in.txt"
            out_list = root / "out.txt"
            in_list.write_text("same.bin\n/overwritten.bin\n../escape\nmissing.bin\n")
            kept, total = erofs_trust.filter_paths(fw, wk, in_list, out_list)
            self.assertEqual((kept, total), (1, 4))
            self.assertEqual(out_list.read_text().splitlines(), ["same.bin"])


if __name__ == "__main__":
    unittest.main()
