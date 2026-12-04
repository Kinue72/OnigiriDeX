#!/usr/bin/env python3
"""Mechanically enforced repository invariants distilled from architecture/spec docs.

Runs automatically in .github/workflows/check.yml via `for TEST in scripts/tests/test_*.py`.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
VALID_PARTITIONS = {"odm", "product", "system", "system_ext", "vendor"}
LEGACY_ROOTMOD_PATTERNS = ("neozygisk", "tricky_addon", "tricky-addon", "hybrid_mount", "hybrid-mount")


def git(*args):
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def read_properties(path: Path) -> dict[str, str]:
    props = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        props[key.strip()] = value.strip()
    return props


def sha256_asset(base_dir: Path, rel_path: str) -> tuple[int, str]:
    """Hash a single asset file or its split .00/.01... parts in sorted order."""
    path = base_dir / rel_path
    if path.is_file():
        parts = [path]
    else:
        parts = sorted(path.parent.glob(f"{path.name}.[0-9][0-9]"))
    if not parts:
        raise FileNotFoundError(f"Missing asset {rel_path} under {base_dir}")
    digest = hashlib.sha256()
    total = 0
    for part in parts:
        with part.open("rb") as f:
            while chunk := f.read(1 << 20):
                digest.update(chunk)
                total += len(chunk)
    return total, digest.hexdigest()


def contains_pem_private_key(stream) -> bool:
    """Stream-scan a non-binary file of arbitrary size for any PEM private-key block.

    Carries begin/body/end state across chunk boundaries so arbitrarily large keys (e.g. 16 KiB+
    OpenSSH/RSA keys) cannot escape by spanning a chunk boundary, while also catching single-line
    escaped `\\n` PEM blocks.
    """
    inline_re = re.compile(
        rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:\\n|[\sA-Za-z0-9+/=:,-]){40,}-----END [A-Z0-9 ]*PRIVATE KEY-----"
    )
    begin_re = re.compile(rb"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----")
    end_re = re.compile(rb"-----END ([A-Z0-9 ]*PRIVATE KEY)-----")
    body_re = re.compile(rb"^[A-Za-z0-9+/=\s:,-]*$")

    head = stream.read(8192)
    if b"\x00" in head:
        return False  # binary asset (APK, ZIP, image)

    # Carry begin-delimiter state across lines of arbitrary total length.
    active_kind = None
    body_chars = 0
    pending = b""

    def scan_chunk(chunk: bytes) -> bool:
        nonlocal active_kind, body_chars, pending
        data = pending + chunk
        if inline_re.search(data):
            return True
        lines = data.splitlines(keepends=True)
        if lines and not lines[-1].endswith((b"\n", b"\r")):
            pending = lines.pop()
        else:
            pending = b""
        for line in lines:
            if active_kind is None:
                m = begin_re.search(line)
                if m:
                    active_kind = m.group(1)
                    body_chars = 0
            else:
                em = end_re.search(line)
                if em and em.group(1) == active_kind:
                    if body_chars >= 40:
                        return True
                    active_kind = None
                    body_chars = 0
                elif body_re.match(line):
                    body_chars += len(line.strip())
                else:
                    active_kind = None
                    body_chars = 0
        return False

    if scan_chunk(head):
        return True
    while chunk := stream.read(1 << 20):
        if scan_chunk(chunk):
            return True
    if pending:
        if scan_chunk(b"\n"):
            return True
    return False


class RepoInvariantsTest(unittest.TestCase):
    def test_no_secrets_or_keyboxes_tracked_and_gitignore_enforced(self):
        tracked = git("ls-files").splitlines()
        allowlisted_pem = {
            "onigiri/mods/pif/smali/system/framework/framework.jar/0002-Introduce-KeyStoreHooks.patch",
        }
        for rel in tracked:
            lower = rel.lower()
            self.assertFalse(lower.endswith(".pk8"), f"Private key tracked in git: {rel}")
            self.assertFalse(
                re.fullmatch(r"security/onigiri_.*\.x509\.pem", rel),
                f"Signing certificate tracked in git: {rel}",
            )
            self.assertFalse(
                Path(rel).parent == Path("onigiri/mods/essential") and "keybox" in lower,
                f"Keybox artifact tracked in git: {rel}",
            )
            self.assertFalse(
                "keybox" in Path(rel).name.lower() and lower.endswith(".xml"),
                f"XML keybox tracked in git: {rel}",
            )
            if rel.startswith("scripts/tests/") or rel in allowlisted_pem:
                continue
            path = ROOT / rel
            if path.is_file():
                with path.open("rb") as f:
                    self.assertFalse(
                        contains_pem_private_key(f),
                        f"Tracked file contains a private key PEM block: {rel}",
                    )

        # Self-test the PEM scanner on large (>16 KiB) chunk-spanning keys and indented/encrypted keys.
        import io
        big_key = (
            b"x" * (1 << 20)
            + b"\n  -----BEGIN OPENSSH PRIVATE KEY-----\n"
            + (b"  " + b"A" * 70 + b"\n") * 220
            + b"  -----END OPENSSH PRIVATE KEY-----\n"
        )
        self.assertTrue(contains_pem_private_key(io.BytesIO(big_key)))
        enc_key = (
            b"-----BEGIN ENCRYPTED PRIVATE KEY-----\n"
            + b"MIIFHDBOBgkqhkiG9w0BBQ0wQTApBgkqhkiG9w0BBQwwHAQIfakeBase64BodyHere123456\n"
            + b"-----END ENCRYPTED PRIVATE KEY-----\n"
        )
        self.assertTrue(contains_pem_private_key(io.BytesIO(enc_key)))

        must_ignore = [
            "security/onigiri_platform.pk8",
            "security/onigiri_platform.x509.pem",
            "security/onigiri_ota.pk8",
            "security/onigiri_ota.x509.pem",
            "onigiri/mods/essential/tee-keybox.xml",
        ]
        for path in must_ignore:
            proc = subprocess.run(
                ["git", "-C", str(ROOT), "check-ignore", "-q", path],
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, f"{path} is not git-ignored")

    def test_prepare_signing_keys_generates_verifies_and_rejects_mismatch(self):
        if shutil.which("openssl") is None:
            self.skipTest("openssl not available")
        with tempfile.TemporaryDirectory(prefix="onigiri-keys-") as tmp:
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SRC_DIR": tmp}
            script = str(ROOT / "scripts/prepare_signing_keys.sh")
            gen = subprocess.run(["bash", script], env=env, check=True, capture_output=True, text=True)
            self.assertIn("generated new Onigiri platform signing key pair", gen.stderr)
            self.assertIn("generated new Onigiri ota signing key pair", gen.stderr)
            sec = Path(tmp) / "security"
            for name in ("onigiri_platform", "onigiri_ota"):
                self.assertTrue((sec / f"{name}.pk8").is_file())
                self.assertTrue((sec / f"{name}.x509.pem").is_file())
                self.assertEqual((sec / f"{name}.pk8").stat().st_mode & 0o777, 0o600)
            # Idempotent on matching pairs (and does not warn about generating new keys).
            reuse = subprocess.run(["bash", script], env=env, check=True, capture_output=True, text=True)
            self.assertEqual(reuse.stderr, "")
            # Mismatched cert/key pair must fail closed.
            shutil.copyfile(sec / "onigiri_ota.x509.pem", sec / "onigiri_platform.x509.pem")
            bad = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("does not match", bad.stderr)
            # Incomplete pair must fail closed.
            (sec / "onigiri_platform.x509.pem").unlink()
            incomplete = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
            self.assertNotEqual(incomplete.returncode, 0)
            self.assertIn("Incomplete", incomplete.stderr)

    def test_firmware_json_schema_and_buildenv_agreement(self):
        cfg = json.loads((ROOT / "onigiri/configs/firmware.json").read_text(encoding="utf-8"))
        self.assertIn("targets", cfg)
        self.assertIn("donor", cfg)
        self.assertIn("SM-F731B", cfg["targets"], "Base kernel model SM-F731B must be present")

        md5_re = re.compile(r"^[0-9a-f]{32}$")
        for key, entry in cfg["targets"].items():
            with self.subTest(target=key):
                self.assertEqual(entry["model"], key)
                self.assertEqual(entry["device"], "b5q")
                self.assertEqual(entry["sdk"], 35)
                self.assertTrue(entry["csc"])
                self.assertRegex(entry["md5"], md5_re)
                self.assertEqual(len(entry["version"].split("/")), 3)

        donor = cfg["donor"]
        self.assertEqual(donor["device"], "q5q")
        self.assertEqual(donor["sdk"], 35)
        self.assertRegex(donor["md5"], md5_re)
        self.assertEqual(len(donor["version"].split("/")), 3)

        # buildenv.sh must reject the Fold5 donor model with a clear message.
        proc = subprocess.run(
            ["bash", "-c", f'source "{ROOT}/buildenv.sh" "{donor["model"]}"'],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0, "buildenv.sh must reject donor model")
        self.assertIn("Onigiri supports", proc.stderr)

    def test_upload_ci_firmware_script(self):
        cfg = json.loads((ROOT / "onigiri/configs/firmware.json").read_text(encoding="utf-8"))
        donor = cfg["donor"]
        uploader = str(ROOT / "scripts/upload_ci_firmware.sh")

        with tempfile.TemporaryDirectory(prefix="onigiri-fw-upload-") as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "out"
            base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SRC_DIR": str(ROOT), "OUT_DIR": str(out_dir)}

            help_run = subprocess.run(["bash", uploader, "--help"], env=base_env, capture_output=True, text=True)
            self.assertEqual(help_run.returncode, 0)
            for bad_arg in (donor["model"], "SM-F731B", "SM-F731N"):
                bad_run = subprocess.run(["bash", uploader, bad_arg], env=base_env, capture_output=True, text=True)
                self.assertEqual(bad_run.returncode, 2)
                self.assertIn("Usage:", bad_run.stderr)
            self.assertFalse((out_dir / "tmp").exists(), "Invalid upload args must not create out/tmp")

            if shutil.which("zstd") is None:
                self.skipTest("zstd is required to test upload_ci_firmware.sh archive creation")

            spec = importlib.util.spec_from_file_location("extract_adaptive_display", ROOT / "scripts/extract_adaptive_display.py")
            ead = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ead)

            def make_stock_tree(folder: Path, entry: dict, *, is_target: bool = True, version_override: str | None = None):
                version = version_override or entry["version"].split("/")[0]
                (folder / "system/system/etc").mkdir(parents=True, exist_ok=True)
                (folder / "system/system/build.prop").write_text(
                    f"ro.build.version.incremental={version}\nro.build.version.sdk={entry['sdk']}\n"
                )
                (folder / "system/system/etc/floating_feature.xml").write_text(
                    "<?xml version='1.0' encoding='UTF-8'?>\n"
                    "<SecFloatingFeatureSet>\n"
                    "  <SEC_FLOATING_FEATURE_SYSTEM_CONFIG_SIOP_POLICY_FILENAME>siop_b5q_sm8550</SEC_FLOATING_FEATURE_SYSTEM_CONFIG_SIOP_POLICY_FILENAME>\n"
                    "</SecFloatingFeatureSet>\n"
                )
                (folder / "vendor").mkdir(parents=True, exist_ok=True)
                vendor_lines = [
                    f"ro.product.vendor.model={entry['model']}",
                    f"ro.product.vendor.device={entry['device']}",
                ]
                product_name = "b5qxxx"
                if is_target:
                    vendor_lines.append(f"ro.product.vendor.name={product_name}")
                (folder / "vendor/build.prop").write_text("\n".join(vendor_lines) + "\n")
                parts = ("system", "vendor", "product", "odm", "system_ext")
                meta_lines = [
                    "super_partition_group=qti_dynamic_partitions",
                    "super_partition_size=1000000",
                    "super_qti_dynamic_partitions_group_size=900000",
                    f"super_qti_dynamic_partitions_partition_list={' '.join(parts)}",
                ]
                for part in parts:
                    (folder / part).mkdir(parents=True, exist_ok=True)
                    meta_lines.append(f"{part}_file_system=erofs")
                    (folder / f"fs_config-{part}").write_text(f"{part} 0 0 0755\n")
                    (folder / f"file_context-{part}").write_text(f"/{part} u:object_r:system_file:s0\n")
                (folder / "os_partitions_metadata.txt").write_text("\n".join(meta_lines) + "\n")
                (folder / ".extracted").write_text(entry["version"])
                (folder / "kernel").mkdir(parents=True, exist_ok=True)
                (folder / "kernel/boot.img").write_bytes(b"ANDROID!boot")
                if not is_target:
                    (folder / "system/system/saiv/textrecognition").mkdir(parents=True, exist_ok=True)
                    (folder / "system_ext/etc/selinux/mapping").mkdir(parents=True, exist_ok=True)
                    (folder / "system_ext/etc/selinux/mapping/35.0.cil").write_text("(typeattributeset foo (bar))\n")
                    (folder / "system_ext/etc/selinux/system_ext_sepolicy.cil").write_text("(type system_ext_file)\n")
                    (folder / "system/system/etc/selinux").mkdir(parents=True, exist_ok=True)
                    (folder / "system/system/etc/selinux/plat_sepolicy.cil").write_text("(type plat_file)\n")
                    (folder / "system/system/etc/selinux/plat_file_contexts").write_text("/system u:object_r:system_file:s0\n")
                    donor_files = {
                        "system/system/etc/init/init.rilcommon.rc",
                        "system/system/etc/init/hw/init.rc",
                        "system/system/apex/com.android.btservices.apex",
                        "system/system/bin/surfaceflinger",
                        "system/system/priv-app/KnoxDesktopLauncher/KnoxDesktopLauncher.apk",
                        "system/system/priv-app/DesktopModeUiService/DesktopModeUiService.apk",
                        "system/system/priv-app/DesktopSystemUI/DesktopSystemUI.apk",
                        "system/system/etc/permissions/privapp-permissions-com.sec.android.app.desktoplauncher.xml",
                        "system/system/etc/permissions/privapp-permissions-com.sec.android.desktopmode.uiservice.xml",
                        "system/system/etc/permissions/privapp-permissions-com.sec.android.dexsystemui.xml",
                        "system/system/framework/framework-res.apk",
                        "system/system/framework/ssrm.jar",
                        "system/system/framework/services.jar",
                        "system/system/priv-app/Telecom/Telecom.apk",
                        "system/system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk",
                    }
                    non_donor = {
                        "system/priv-app/EnvironmentAdaptiveDisplay/EnvironmentAdaptiveDisplay.apk",
                        "system/priv-app/SmartManagerCN/SmartManagerCN.apk",
                    }
                    for mod_root in (ROOT / "onigiri/patches", ROOT / "target/b5q/patches", ROOT / "onigiri/mods"):
                        if not mod_root.is_dir():
                            continue
                        for mod in sorted(p for p in mod_root.iterdir() if p.is_dir()):
                            if not (mod / "module.prop").is_file() or (mod / "disable").is_file():
                                continue
                            sm = mod / "smali"
                            if not sm.is_dir():
                                continue
                            for entry_dir in sm.rglob("*"):
                                if not entry_dir.is_dir() or not entry_dir.name.endswith((".apk", ".jar")):
                                    continue
                                rel = entry_dir.relative_to(sm).as_posix()
                                if rel in non_donor:
                                    continue
                                donor_files.add("system/" + rel if rel.startswith("system/") else rel)
                    for donor_rel in sorted(donor_files):
                        p = folder / donor_rel
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(b"PK\x03\x04donor")
                if is_target:
                    (folder / "product/etc").mkdir(parents=True, exist_ok=True)
                    (folder / "product/etc/build.prop").write_text(f"ro.product.product.model={entry['model']}\n")
                    (folder / "system_ext/etc").mkdir(parents=True, exist_ok=True)
                    (folder / "system_ext/etc/build.prop").write_text(f"ro.product.system_ext.model={entry['model']}\n")
                    (folder / "product/overlay").mkdir(parents=True, exist_ok=True)
                    (folder / f"product/overlay/framework-res__{product_name}__auto_generated_rro_product.apk").write_bytes(b"PK\x03\x04rro")
                    (folder / "system/system/cameradata").mkdir(parents=True, exist_ok=True)
                    (folder / "system/system/cameradata/camera-feature.xml").write_text("<resources/>\n")
                    (folder / "system/system/saiv").mkdir(parents=True, exist_ok=True)
                    for rel_sys, content in (
                        ("system/system/etc/vintf/compatibility_matrix.device.xml", b"<compatibility-matrix/>\n"),
                        ("system/system/etc/init/digitalkey_init_ble_tss2.rc", b"service dk /system/bin/true\n"),
                        ("system/system/etc/public.libraries-camera.samsung.txt", b"libcam.so\n"),
                        ("system/system/etc/public.libraries-arcsoft.txt", b"libarc.so\n"),
                        ("system/system/etc/libnfc-nci.conf", b"NFC_DEBUG_ENABLED=0\n"),
                        ("system/system/bin/lpm", b"\x7fELFlpm"),
                        ("system/system/media/bootsamsung.qmg", b"QMG1"),
                        ("system/system/media/bootsamsungloop.qmg", b"QMG2"),
                        ("system/system/media/shutdown.qmg", b"QMG3"),
                        ("system/system/media/sub_bootsamsung.qmg", b"QMG4"),
                        ("system/system/media/sub_bootsamsungloop.qmg", b"QMG5"),
                        ("system/system/media/sub_shutdown.qmg", b"QMG6"),
                        ("system/system/media/lcd_density.txt", b"420\n"),
                        ("system/system/media/sub_lcd_density.txt", b"320\n"),
                        ("vendor/etc/ueventd.rc", b"/dev/null 0666 root root\n"),
                        ("vendor/etc/init/hw/init.samsung.display.rc", b"\tchmod 0660 /sys/class/mdnie/mdnie1/whiteRGB\n"),
                        ("vendor/lib64/hw/camera.qcom.so", b"\x7fELFcam"),
                        ("vendor/etc/selinux/vendor_sepolicy.cil", b"(type vendor_file)\n"),
                        ("vendor/etc/selinux/plat_sepolicy_vers.txt", b"35.0\n"),
                        ("vendor/etc/selinux/plat_pub_versioned.cil", b"(type system_file)\n"),
                    ):
                        p = folder / rel_sys
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(content)
                    for img in ("dtbo.img", "init_boot.img", "vendor_boot.img", "recovery.img"):
                        (folder / "kernel" / img).write_bytes(f"ANDROID!{img}".encode())
                    (folder / "avb").mkdir(parents=True, exist_ok=True)
                    (folder / "avb/vbmeta_patched.img").write_bytes(b"AVB0patched")
                    for rel_fota, content in (
                        ("fota/META/misc_info.txt", b"blocksize=4096\n"),
                        ("fota/META/dynamic_partitions_info.txt", b"super_partition_groups=qti_dynamic_partitions\n"),
                        ("fota/RECOVERY/RAMDISK/system/etc/recovery.fstab", b"/system erofs system ro\n"),
                        ("fota/OTA/bin/updater", b"\x7fELFupdater"),
                        ("fota/OTA/tools/signapk.jar", b"PK\x03\x04signapk"),
                    ):
                        p = folder / rel_fota
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(content)
                    fota_tool = folder / "fota/OTA/tools/ota_from_target_files"
                    fota_tool.parent.mkdir(parents=True, exist_ok=True)
                    fota_tool.write_text("#!/bin/sh\nexit 0\n")
                    fota_tool.chmod(0o755)

            fw_root = out_dir / "fw"
            make_stock_tree(fw_root / f"{donor['model']}_{donor['csc']}", donor, is_target=False)
            for entry in cfg["targets"].values():
                make_stock_tree(fw_root / f"{entry['model']}_{entry['csc']}", entry, is_target=True)

            # Stateful mock GitHub Releases REST API (gh + curl) bound to numeric release/asset IDs.
            fake_bin = tmp_path / "bin"
            fake_bin.mkdir()
            api_db = tmp_path / "gh_api.json"
            assets_dir = tmp_path / "gh_assets"
            assets_dir.mkdir()

            def write_db(releases, *, next_id=100, next_asset_id=500, hooks=None):
                api_db.write_text(json.dumps({
                    "releases": releases,
                    "next_id": next_id,
                    "next_asset_id": next_asset_id,
                    "hooks": hooks or [],
                    "calls": [],
                }))

            def read_db():
                return json.loads(api_db.read_text())

            def make_release(rel_id, tag, draft=True, assets=None):
                return {
                    "id": rel_id,
                    "tag_name": tag,
                    "draft": draft,
                    "upload_url": f"https://uploads.github.com/repos/Kinue72/OnigiriDeX/releases/{rel_id}/assets{{?name,label}}",
                    "assets": assets or [],
                }

            fake_gh = fake_bin / "gh"
            fake_gh.write_text(
                f"#!{sys.executable}\n"
                "import json, os, re, sys\n"
                "from pathlib import Path\n"
                "db_path = Path(os.environ['FAKE_GH_DB'])\n"
                "assets_dir = Path(os.environ['FAKE_GH_ASSETS'])\n"
                "args = sys.argv[1:]\n"
                "if args == ['auth', 'token']:\n"
                "    print('ghs_mock_token_12345')\n"
                "    sys.exit(0)\n"
                "if not args or args[0] != 'api':\n"
                "    sys.exit(f'Unexpected gh command (must use gh api): {args}')\n"
                "db = json.loads(db_path.read_text())\n"
                "method = 'GET'\n"
                "fields = {}\n"
                "endpoint = None\n"
                "i = 1\n"
                "while i < len(args):\n"
                "    a = args[i]\n"
                "    if a in ('-X', '--method'):\n"
                "        method = args[i + 1]; i += 2\n"
                "    elif a in ('-f', '-F'):\n"
                "        k, _, v = args[i + 1].partition('=')\n"
                "        if a == '-F' and v in ('true', 'false'):\n"
                "            v = (v == 'true')\n"
                "        fields[k] = v; i += 2\n"
                "    elif a == '--paginate':\n"
                "        i += 1\n"
                "    else:\n"
                "        endpoint = a; i += 1\n"
                "db['calls'].append(f'{method} {endpoint}')\n"
                "# Sequential hook engine: inspect only the first matching hook per call.\n"
                "call_key = f'{method} {endpoint}'\n"
                "drop_after_apply = False\n"
                "hooks = db.get('hooks', [])\n"
                "for idx, h in enumerate(hooks):\n"
                "    if h.get('on') != call_key:\n"
                "        continue\n"
                "    if h.get('after_count', 0) > 0:\n"
                "        h['after_count'] -= 1\n"
                "        break\n"
                "    hooks.pop(idx)\n"
                "    act = h['action']\n"
                "    if act == 'publish':\n"
                "        for r in db['releases']:\n"
                "            if r['id'] == h['id']: r['draft'] = False\n"
                "    elif act == 'retag':\n"
                "        for r in db['releases']:\n"
                "            if r['id'] == h['id']: r['tag_name'] = h['tag']\n"
                "    elif act == 'add_firmware':\n"
                "        db['releases'].append({\n"
                "            'id': h['id'], 'tag_name': 'firmware', 'draft': True,\n"
                "            'upload_url': f\"https://uploads.github.com/repos/Kinue72/OnigiriDeX/releases/{h['id']}/assets{{?name,label}}\",\n"
                "            'assets': [],\n"
                "        })\n"
                "    elif act == 'mark_starter':\n"
                "        for r in db['releases']:\n"
                "            if r['id'] == h['id'] and r['assets']:\n"
                "                r['assets'][-1]['state'] = 'starter'\n"
                "    elif act == 'corrupt_size':\n"
                "        for r in db['releases']:\n"
                "            if r['id'] == h['id'] and r['assets']:\n"
                "                r['assets'][-1]['size'] = max(0, r['assets'][-1]['size'] - 1)\n"
                "    elif act == 'fail':\n"
                "        db['hooks'] = hooks\n"
                "        db_path.write_text(json.dumps(db))\n"
                "        print('HTTP 502', file=sys.stderr)\n"
                "        sys.exit(1)\n"
                "    elif act == 'apply_then_fail':\n"
                "        drop_after_apply = True\n"
                "    break\n"
                "db['hooks'] = hooks\n"
                "if method == 'DELETE':\n"
                "    db_path.write_text(json.dumps(db))\n"
                "    sys.exit(f'Unexpected DELETE call (uploader must never delete releases/assets automatically): {endpoint}')\n"
                "if method == 'GET' and endpoint.startswith('repos/') and '/releases?' in endpoint:\n"
                "    db_path.write_text(json.dumps(db))\n"
                "    print(json.dumps(db['releases']))\n"
                "    sys.exit(0)\n"
                "if method == 'POST' and endpoint.endswith('/releases'):\n"
                "    rid = db['next_id']; db['next_id'] += 1\n"
                "    rel = {\n"
                "        'id': rid, 'tag_name': fields['tag_name'], 'draft': bool(fields.get('draft', False)),\n"
                "        'upload_url': f'https://uploads.github.com/repos/Kinue72/OnigiriDeX/releases/{rid}/assets{{?name,label}}',\n"
                "        'assets': [],\n"
                "    }\n"
                "    db['releases'].append(rel)\n"
                "    db_path.write_text(json.dumps(db))\n"
                "    if drop_after_apply:\n"
                "        print('HTTP 502 (created then dropped)', file=sys.stderr)\n"
                "        sys.exit(1)\n"
                "    print(json.dumps(rel))\n"
                "    sys.exit(0)\n"
                "m = re.fullmatch(r'repos/[^/]+/[^/]+/releases/(\\d+)', endpoint or '')\n"
                "if m:\n"
                "    rid = int(m.group(1))\n"
                "    rel = next((r for r in db['releases'] if r['id'] == rid), None)\n"
                "    if rel is None:\n"
                "        db_path.write_text(json.dumps(db))\n"
                "        print('404 Not Found', file=sys.stderr); sys.exit(1)\n"
                "    if method == 'GET':\n"
                "        db_path.write_text(json.dumps(db))\n"
                "        print(json.dumps(rel)); sys.exit(0)\n"
                "    if method == 'PATCH':\n"
                "        if 'tag_name' in fields: rel['tag_name'] = fields['tag_name']\n"
                "        if 'draft' in fields: rel['draft'] = bool(fields['draft'])\n"
                "        db_path.write_text(json.dumps(db))\n"
                "        if drop_after_apply:\n"
                "            print('HTTP 502 (applied then dropped)', file=sys.stderr)\n"
                "            sys.exit(1)\n"
                "        print(json.dumps(rel)); sys.exit(0)\n"
                "sys.exit(f'Unhandled gh api call: {method} {endpoint}')\n"
            )
            fake_gh.chmod(0o755)

            fake_curl = fake_bin / "curl"
            fake_curl.write_text(
                f"#!{sys.executable}\n"
                "import json, os, re, shutil, sys\n"
                "from pathlib import Path\n"
                "from urllib.parse import parse_qs, urlsplit\n"
                "db_path = Path(os.environ['FAKE_GH_DB'])\n"
                "assets_dir = Path(os.environ['FAKE_GH_ASSETS'])\n"
                "args = sys.argv[1:]\n"
                "# Token must be supplied via stdin config, never on argv.\n"
                "if any('ghs_mock_token' in a for a in args):\n"
                "    sys.exit('Auth token leaked onto curl argv')\n"
                "cfg_text = sys.stdin.read()\n"
                "if 'Authorization: Bearer ghs_mock_token_12345' not in cfg_text:\n"
                "    sys.exit('Missing Bearer token in curl --config stdin')\n"
                "upload_file = None\n"
                "url = None\n"
                "method = 'PUT'\n"
                "i = 0\n"
                "while i < len(args):\n"
                "    if args[i] in ('--upload-file', '-T'):\n"
                "        upload_file = Path(args[i + 1]); i += 2\n"
                "    elif args[i] == '-X':\n"
                "        method = args[i + 1]; i += 2\n"
                "    elif args[i] in ('--config', '-K', '-H'):\n"
                "        i += 2\n"
                "    elif args[i].startswith('https://'):\n"
                "        url = args[i]; i += 1\n"
                "    else:\n"
                "        i += 1\n"
                "if method != 'POST':\n"
                "    sys.exit(f'Unexpected curl method (must only POST assets): {method}')\n"
                "parsed = urlsplit(url)\n"
                "m = re.fullmatch(r'/repos/[^/]+/[^/]+/releases/(\\d+)/assets', parsed.path)\n"
                "if not m:\n"
                "    sys.exit(f'Unexpected upload URL: {url}')\n"
                "rid = int(m.group(1))\n"
                "name = parse_qs(parsed.query)['name'][0]\n"
                "db = json.loads(db_path.read_text())\n"
                "rel = next((r for r in db['releases'] if r['id'] == rid), None)\n"
                "if rel is None:\n"
                "    sys.exit(f'Upload target release {rid} not found')\n"
                "if any(a['name'] == name for a in rel['assets']):\n"
                "    print('422 already_exists', file=sys.stderr); sys.exit(22)\n"
                "aid = db['next_asset_id']; db['next_asset_id'] += 1\n"
                "shutil.copyfile(upload_file, assets_dir / str(aid))\n"
                "rel['assets'].append({'id': aid, 'name': name, 'state': 'uploaded', 'size': upload_file.stat().st_size})\n"
                "db_path.write_text(json.dumps(db))\n"
                "print(json.dumps({'id': aid, 'name': name}))\n"
            )
            fake_curl.chmod(0o755)

            mock_env = {
                **base_env,
                "PATH": f"{fake_bin}:{base_env['PATH']}",
                "FAKE_GH_DB": str(api_db),
                "FAKE_GH_ASSETS": str(assets_dir),
                "ONIGIRI_RETRY_WAIT": "0",
            }
            def run_uploader(extra_env=None):
                env = {**mock_env, **extra_env} if extra_env else mock_env
                proc = subprocess.run(["bash", uploader, "--all"], env=env, capture_output=True, text=True)
                calls = read_db()["calls"]
                self.assertFalse(
                    any(c.startswith("DELETE ") for c in calls),
                    f"Uploader must never attempt DELETE; calls={calls}",
                )
                return proc

            extra_model = next(m for m in cfg["targets"] if m != "SM-F731B")
            extra_spec = cfg["targets"][extra_model]

            # 0a) --all must fail BEFORE touching GitHub when SM-S921B_XXV/software is missing.
            write_db([make_release(42, "firmware", draft=True)])
            missing_s24 = run_uploader()
            self.assertNotEqual(missing_s24.returncode, 0)
            self.assertIn("SM-S921B_XXV/software", missing_s24.stderr)
            self.assertEqual(read_db()["calls"], [], "Missing S24 must fail before any GitHub API call")

            # Populate a genuinely verifiable SM-S921B_XXV/software tree + a leftover sibling staging dir.
            s24_sw = fw_root / "SM-S921B_XXV/software"
            s24_manifest = {}
            for rel_name in ead.FILES:
                p = s24_sw / rel_name
                p.parent.mkdir(parents=True, exist_ok=True)
                if rel_name == "system/build.prop":
                    body = (
                        b"ro.product.system.model=SM-S921B\n"
                        b"ro.build.version.incremental=S921BXXS9BYH1\n"
                        b"ro.build.version.sdk=35\n"
                        b"ro.build.version.oneui=70000\n"
                    )
                else:
                    body = f"dummy-{rel_name}\n".encode()
                p.write_bytes(body)
                s24_manifest[rel_name] = {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            (s24_sw / "manifest.json").write_text(json.dumps({"files": s24_manifest}))
            leftover = fw_root / "SM-S921B_XXV/.s24-software-junk"
            leftover.mkdir(parents=True)
            (leftover / "junk.bin").write_bytes(b"should-not-be-archived")

            # 0b) Stale/mismatched stock firmware and missing target build inputs must fail BEFORE GitHub.
            extra_dir = fw_root / f"{extra_spec['model']}_{extra_spec['csc']}"
            make_stock_tree(extra_dir, extra_spec, version_override="STALE99999")
            write_db([make_release(42, "firmware", draft=True)])
            stale_run = run_uploader()
            self.assertNotEqual(stale_run.returncode, 0)
            self.assertIn("verification failed", stale_run.stderr)
            self.assertEqual(read_db()["calls"], [], "Stale stock fw must not touch GitHub")
            make_stock_tree(extra_dir, extra_spec)

            # Slimmed cache shards (.slim) and missing/mismatched .extracted markers must fail BEFORE GitHub.
            (extra_dir / ".slim").write_text("target\n")
            write_db([make_release(42, "firmware", draft=True)])
            slim_run = run_uploader()
            self.assertNotEqual(slim_run.returncode, 0)
            self.assertIn(".slim", slim_run.stderr)
            self.assertEqual(read_db()["calls"], [])
            (extra_dir / ".slim").unlink()

            saved_ext = (extra_dir / ".extracted").read_text()
            (extra_dir / ".extracted").write_text("WRONG/VERSION/PIN")
            write_db([make_release(42, "firmware", draft=True)])
            ext_run = run_uploader()
            self.assertNotEqual(ext_run.returncode, 0)
            self.assertIn(".extracted", ext_run.stderr)
            self.assertIn("preserve or move", ext_run.stderr)
            self.assertNotIn("--force", ext_run.stderr)
            self.assertEqual(read_db()["calls"], [])
            (extra_dir / ".extracted").write_text(saved_ext)

            # Every required target ROM/hardware/stock_blobs/selinux/boot/OTA input must be verified before touching GitHub.
            for req_rel in (
                "system/system/etc/floating_feature.xml",
                "product/etc/build.prop",
                "system_ext/etc/build.prop",
                "product/overlay/framework-res__b5qxxx__auto_generated_rro_product.apk",
                "system/system/etc/vintf/compatibility_matrix.device.xml",
                "system/system/etc/init/digitalkey_init_ble_tss2.rc",
                "system/system/etc/public.libraries-camera.samsung.txt",
                "system/system/etc/public.libraries-arcsoft.txt",
                "system/system/etc/libnfc-nci.conf",
                "system/system/bin/lpm",
                "system/system/media/bootsamsung.qmg",
                "system/system/media/bootsamsungloop.qmg",
                "system/system/media/shutdown.qmg",
                "system/system/media/sub_bootsamsung.qmg",
                "system/system/media/sub_bootsamsungloop.qmg",
                "system/system/media/sub_shutdown.qmg",
                "system/system/media/lcd_density.txt",
                "system/system/media/sub_lcd_density.txt",
                "system/system/cameradata/camera-feature.xml",
                "vendor/etc/ueventd.rc",
                "vendor/etc/init/hw/init.samsung.display.rc",
                "vendor/lib64/hw/camera.qcom.so",
                "vendor/etc/selinux/vendor_sepolicy.cil",
                "vendor/etc/selinux/plat_sepolicy_vers.txt",
                "vendor/etc/selinux/plat_pub_versioned.cil",
                "kernel/boot.img",
                "kernel/dtbo.img",
                "kernel/init_boot.img",
                "kernel/vendor_boot.img",
                "kernel/recovery.img",
                "avb/vbmeta_patched.img",
                "fota/META/misc_info.txt",
                "fota/META/dynamic_partitions_info.txt",
                "fota/RECOVERY/RAMDISK/system/etc/recovery.fstab",
                "fota/OTA/bin/updater",
                "fota/OTA/tools/signapk.jar",
            ):
                req_path = extra_dir / req_rel
                saved = req_path.read_bytes()
                req_path.unlink()
                write_db([make_release(42, "firmware", draft=True)])
                miss_run = run_uploader()
                self.assertNotEqual(miss_run.returncode, 0, f"Missing {req_rel} must fail")
                self.assertIn(Path(req_rel).name, miss_run.stderr)
                self.assertEqual(read_db()["calls"], [], f"Missing {req_rel} must fail before GitHub")
                req_path.write_bytes(saved)

            # Missing required hardware/stock_blobs/selinux directories and donor selinux files must fail before GitHub.
            donor_dir = fw_root / f"{donor['model']}_{donor['csc']}"
            for req_dir in (
                extra_dir / "system/system/cameradata",
                extra_dir / "system/system/saiv",
                donor_dir / "system/system/saiv/textrecognition",
                donor_dir / "system_ext/etc/selinux/mapping",
            ):
                moved_dir = tmp_path / f"saved_{req_dir.name}"
                req_dir.rename(moved_dir)
                write_db([make_release(42, "firmware", draft=True)])
                miss_dir = run_uploader()
                self.assertNotEqual(miss_dir.returncode, 0, f"Missing {req_dir.name} must fail")
                self.assertIn(req_dir.name, miss_dir.stderr)
                self.assertEqual(read_db()["calls"], [], f"Missing {req_dir.name} must fail before GitHub")
                moved_dir.rename(req_dir)

            for donor_file in (
                donor_dir / "system_ext/etc/selinux/mapping/35.0.cil",
                donor_dir / "system_ext/etc/selinux/system_ext_sepolicy.cil",
                donor_dir / "system/system/etc/selinux/plat_sepolicy.cil",
                donor_dir / "system/system/etc/selinux/plat_file_contexts",
                donor_dir / "system/system/apex/com.android.btservices.apex",
                donor_dir / "system/system/bin/surfaceflinger",
                donor_dir / "system/system/framework/framework-res.apk",
                donor_dir / "system/system/framework/ssrm.jar",
                donor_dir / "system/system/framework/services.jar",
                donor_dir / "system/system/framework/samsungkeystoreutils.jar",
                donor_dir / "system/system/priv-app/SecSettings/SecSettings.apk",
                donor_dir / "system_ext/priv-app/SystemUI/SystemUI.apk",
                donor_dir / "system_ext/priv-app/StorageManager/StorageManager.apk",
                donor_dir / "system/system/priv-app/Telecom/Telecom.apk",
                donor_dir / "system/system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk",
            ):
                saved = donor_file.read_bytes()
                donor_file.unlink()
                write_db([make_release(42, "firmware", draft=True)])
                miss_df = run_uploader()
                self.assertNotEqual(miss_df.returncode, 0, f"Missing {donor_file.name} must fail")
                self.assertIn(donor_file.name, miss_df.stderr)
                self.assertEqual(read_db()["calls"], [], f"Missing {donor_file.name} must fail before GitHub")
                donor_file.write_bytes(saved)

            # Invalid plat_sepolicy_vers.txt must fail before touching GitHub.
            severs = extra_dir / "vendor/etc/selinux/plat_sepolicy_vers.txt"
            saved_severs = severs.read_bytes()
            severs.write_bytes(b"35.0\r\n")
            write_db([make_release(42, "firmware", draft=True)])
            bad_severs = run_uploader()
            self.assertNotEqual(bad_severs.returncode, 0)
            self.assertIn("plat_sepolicy_vers.txt", bad_severs.stderr)
            self.assertEqual(read_db()["calls"], [])
            severs.write_bytes(saved_severs)

            # Missing/invalid/trailing-whitespace/CR ro.product.vendor.name must fail before touching GitHub
            # (matching gen_config_file.sh's raw sed extraction and prepare_kernel.sh's ^b5q[a-z]+$ check).
            vprop = extra_dir / "vendor/build.prop"
            saved_vprop = vprop.read_bytes()
            for bad_val in (b"bad/name", b"b5qxxx ", b"b5qxxx\r"):
                vprop.write_bytes(saved_vprop.replace(b"ro.product.vendor.name=b5qxxx", b"ro.product.vendor.name=" + bad_val))
                write_db([make_release(42, "firmware", draft=True)])
                bad_pname = run_uploader()
                self.assertNotEqual(bad_pname.returncode, 0, f"ro.product.vendor.name={bad_val!r} must fail")
                self.assertIn("ro.product.vendor.name", bad_pname.stderr)
                self.assertEqual(read_db()["calls"], [])
            vprop.write_bytes(saved_vprop)

            # Target os_partitions_metadata.txt rejected by gen_config_file.sh or build_odin.sh (trailing space,
            # duplicate key, or non-erofs filesystem) must fail preflight BEFORE touching GitHub even when
            # buildenv.sh has already exported stale valid TARGET_* variables into the shell environment.
            exported_buildenv = {
                "TARGET_CODENAME": "b5q",
                "TARGET_PRODUCT_NAME": "b5qxxx",
                "TARGET_SUPER_PARTITION_SIZE": "1000000",
                "TARGET_SUPER_GROUP_NAME": "qti_dynamic_partitions",
                "TARGET_SUPER_GROUP_SIZE": "900000",
                "TARGET_OS_FILE_SYSTEM": "erofs",
            }
            meta_file = extra_dir / "os_partitions_metadata.txt"
            saved_meta = meta_file.read_text()
            for mutated_meta, expected_msg in (
                (
                    saved_meta.replace("super_partition_size=1000000\n", "super_partition_size=1000000 \n"),
                    "Invalid Flip5 super partition metadata",
                ),
                (
                    saved_meta + "super_partition_size=1000000\n",
                    "Invalid Flip5 super partition metadata",
                ),
                (
                    saved_meta.replace("system_file_system=erofs\n", "system_file_system=ext4\n"),
                    "build_odin.sh requires erofs",
                ),
                (
                    saved_meta.replace("system_file_system=erofs\n", "system_file_system=f2fs\n"),
                    "build_odin.sh requires erofs",
                ),
            ):
                meta_file.write_text(mutated_meta)
                write_db([make_release(42, "firmware", draft=True)])
                bad_meta = run_uploader(exported_buildenv)
                self.assertNotEqual(bad_meta.returncode, 0, "gen_config_file.sh / build_odin.sh mismatch must fail preflight")
                self.assertIn(expected_msg, bad_meta.stderr)
                self.assertNotIn("unbound variable", bad_meta.stderr)
                self.assertNotIn("No such file or directory", bad_meta.stderr)
                self.assertEqual(read_db()["calls"], [])
            meta_file.write_text(saved_meta)

            # Conditional optional inputs (target alsa.conf and donor KmxService.apk) must fail if empty or symlinked.
            for opt_path in (
                extra_dir / "system/system/usr/share/alsa/alsa.conf",
                donor_dir / "system/system/priv-app/KmxService/KmxService.apk",
            ):
                opt_path.parent.mkdir(parents=True, exist_ok=True)
                opt_path.write_bytes(b"")
                write_db([make_release(42, "firmware", draft=True)])
                empty_opt = run_uploader()
                self.assertNotEqual(empty_opt.returncode, 0, f"Empty {opt_path.name} must fail")
                self.assertIn(opt_path.name, empty_opt.stderr)
                self.assertEqual(read_db()["calls"], [])
                opt_path.unlink()
                opt_path.symlink_to("/nonexistent/target")
                write_db([make_release(42, "firmware", draft=True)])
                sym_opt = run_uploader()
                self.assertNotEqual(sym_opt.returncode, 0, f"Symlink {opt_path.name} must fail")
                self.assertIn(opt_path.name, sym_opt.stderr)
                self.assertEqual(read_db()["calls"], [])
                opt_path.unlink()

            # When target system/system/etc/saiv exists, stock_blobs requires both aic_*_cnn.info files.
            etc_saiv = extra_dir / "system/system/etc/saiv"
            etc_saiv.mkdir(parents=True, exist_ok=True)
            write_db([make_release(42, "firmware", draft=True)])
            empty_saiv = run_uploader()
            self.assertNotEqual(empty_saiv.returncode, 0)
            self.assertIn("aic_classifier_cnn.info", empty_saiv.stderr)
            self.assertEqual(read_db()["calls"], [])
            cls_info = etc_saiv / "image_understanding/db/aic_classifier/aic_classifier_cnn.info"
            cls_info.parent.mkdir(parents=True, exist_ok=True)
            cls_info.write_text("classifier\n")
            write_db([make_release(42, "firmware", draft=True)])
            half_saiv = run_uploader()
            self.assertNotEqual(half_saiv.returncode, 0)
            self.assertIn("aic_detector_cnn.info", half_saiv.stderr)
            self.assertEqual(read_db()["calls"], [])
            shutil.rmtree(etc_saiv)

            # Malformed floating_feature.xml must fail XML validation before touching GitHub.
            ff_path = extra_dir / "system/system/etc/floating_feature.xml"
            saved_ff = ff_path.read_bytes()
            ff_path.write_text("<SecFloatingFeatureSet><unclosed>")
            write_db([make_release(42, "firmware", draft=True)])
            bad_xml = run_uploader()
            self.assertNotEqual(bad_xml.returncode, 0)
            self.assertIn("valid XML", bad_xml.stderr)
            self.assertEqual(read_db()["calls"], [])
            ff_path.write_bytes(saved_ff)

            # Directory or symlink (even in-tree or unopenable `/.` link) masquerading as a required boot image
            # must fail before touching GitHub so CI's kernel-only extraction can never see a broken link.
            vboot = extra_dir / "kernel/vendor_boot.img"
            saved_vboot = vboot.read_bytes()
            vboot.unlink()
            vboot.mkdir()
            write_db([make_release(42, "firmware", draft=True)])
            dir_vboot = run_uploader()
            self.assertNotEqual(dir_vboot.returncode, 0)
            self.assertIn("vendor_boot.img", dir_vboot.stderr)
            self.assertEqual(read_db()["calls"], [])
            vboot.rmdir()

            # In-tree cross-subtree symlink (breaks when CI extracts only kernel/) and `/.` unopenable symlink.
            vboot_real = extra_dir / "kernel/vendor_boot.real"
            vboot_real.write_bytes(saved_vboot)
            for bad_link in ("../avb/vbmeta_patched.img", "vendor_boot.real/."):
                vboot.symlink_to(bad_link)
                write_db([make_release(42, "firmware", draft=True)])
                sym_vboot = run_uploader()
                self.assertNotEqual(sym_vboot.returncode, 0, f"Symlink {bad_link} on vendor_boot.img must fail")
                self.assertIn("vendor_boot.img", sym_vboot.stderr)
                self.assertEqual(read_db()["calls"], [])
                vboot.unlink()
            vboot_real.unlink()
            vboot.write_bytes(saved_vboot)

            # Non-executable or zero-byte FOTA tool must fail before touching GitHub.
            fota_tool = extra_dir / "fota/OTA/tools/ota_from_target_files"
            saved_fota = fota_tool.read_bytes()
            fota_tool.chmod(0o644)
            write_db([make_release(42, "firmware", draft=True)])
            no_fota = run_uploader()
            self.assertNotEqual(no_fota.returncode, 0)
            self.assertIn("ota_from_target_files", no_fota.stderr)
            self.assertEqual(read_db()["calls"], [])
            fota_tool.write_bytes(b"")
            fota_tool.chmod(0o755)
            write_db([make_release(42, "firmware", draft=True)])
            empty_fota = run_uploader()
            self.assertNotEqual(empty_fota.returncode, 0)
            self.assertIn("ota_from_target_files", empty_fota.stderr)
            self.assertEqual(read_db()["calls"], [])
            fota_tool.write_bytes(saved_fota)
            fota_tool.chmod(0o755)

            # S24 adaptive-display entries resolving outside the packaged tree (relative or absolute symlinks)
            # or symlinked packaged root must fail before touching GitHub.
            s24_svc = s24_sw / "system/framework/services.jar"
            saved_svc = s24_svc.read_bytes()
            outside_svc = tmp_path / "outside_services.jar"
            outside_svc.write_bytes(saved_svc)
            for link_target in (os.path.relpath(outside_svc, s24_svc.parent), str(outside_svc)):
                s24_svc.unlink()
                s24_svc.symlink_to(link_target)
                write_db([make_release(42, "firmware", draft=True)])
                sym_run = run_uploader()
                self.assertNotEqual(sym_run.returncode, 0, f"Symlink {link_target} must fail")
                self.assertIn("services.jar", sym_run.stderr)
                self.assertEqual(read_db()["calls"], [])
            s24_svc.unlink()
            s24_svc.write_bytes(saved_svc)

            real_s24_moved = tmp_path / "moved_s24_software"
            s24_sw.rename(real_s24_moved)
            s24_sw.symlink_to(real_s24_moved)
            write_db([make_release(42, "firmware", draft=True)])
            sym_root = run_uploader()
            self.assertNotEqual(sym_root.returncode, 0)
            self.assertIn("real directory", sym_root.stderr)
            self.assertEqual(read_db()["calls"], [])
            s24_sw.unlink()
            real_s24_moved.rename(s24_sw)

            # Concurrent local invocation serialized via flock must fail fast before touching GitHub.
            import fcntl
            lock_path = out_dir / "tmp/.upload_ci_firmware.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with lock_path.open("w") as lock_fh:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    write_db([make_release(42, "firmware", draft=True)])
                    locked_run = run_uploader()
                    self.assertNotEqual(locked_run.returncode, 0)
                    self.assertIn("already in progress", locked_run.stderr)
                    self.assertEqual(read_db()["calls"], [])
                finally:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

            # 0c) Must refuse published "firmware" release and duplicate drafts.
            write_db([make_release(42, "firmware", draft=False)])
            pub_run = run_uploader()
            self.assertNotEqual(pub_run.returncode, 0)
            self.assertIn("published release", pub_run.stderr)

            write_db([make_release(42, "firmware", draft=True), make_release(43, "firmware", draft=True)])
            dup_run = run_uploader()
            self.assertNotEqual(dup_run.returncode, 0)
            self.assertIn("ambiguous", dup_run.stderr)

            # 0d) --all when no firmware draft exists yet: creates draft cleanly and promotes to "firmware".
            write_db([])
            create_run = run_uploader()
            self.assertEqual(create_run.returncode, 0, create_run.stderr)
            rels = read_db()["releases"]
            self.assertEqual(len(rels), 1)
            self.assertEqual(rels[0]["tag_name"], "firmware")
            self.assertTrue(rels[0]["draft"])

            # 0e) --all absent -> newly created race: refuses to overwrite and preserves staging draft (never deletes).
            write_db([], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 2,
                "action": "add_firmware",
                "id": 77,
            }])
            appear_run = run_uploader()
            self.assertNotEqual(appear_run.returncode, 0)
            self.assertIn("newly created", appear_run.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", appear_run.stderr)
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [77])
            self.assertIn(100, {r["id"] for r in read_db()["releases"]})

            # 0f) --all mid-run publish of OLD_ID right before swap: OLD_ID stays untouched & staging is preserved (never deleted).
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 2,
                "action": "publish",
                "id": 42,
            }])
            pub_race = run_uploader()
            self.assertNotEqual(pub_race.returncode, 0)
            self.assertIn("published release", pub_race.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", pub_race.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertFalse(rels_by_id[42]["draft"])
            self.assertEqual(rels_by_id[42]["tag_name"], "firmware")
            self.assertIn(100, rels_by_id)

            # 0g) --all staging draft published mid-upload: cleanup MUST NEVER delete any release!
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": 0,
                "action": "publish",
                "id": 100,
            }])
            pub_staging = run_uploader()
            self.assertNotEqual(pub_staging.returncode, 0)
            self.assertIn("published release", pub_staging.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", pub_staging.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertIn(100, rels_by_id, "Cleanup trap must never delete a published staging release")
            self.assertFalse(rels_by_id[100]["draft"])
            self.assertEqual(rels_by_id[42]["tag_name"], "firmware")

            # 0h) Starter asset on staging draft NEW_ID fails pre-swap verification; OLD_ID stays untouched & NEW_ID preserved.
            num_archives = len(cfg["targets"])  # base + (len(targets) - 1) extra models
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": num_archives,
                "action": "mark_starter",
                "id": 100,
            }])
            starter_run = run_uploader()
            self.assertNotEqual(starter_run.returncode, 0)
            self.assertIn("not in 'uploaded' state", starter_run.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", starter_run.stderr)
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [42])
            self.assertIn(100, {r["id"] for r in read_db()["releases"]})

            # 0i) Lost HTTP response on backup rename (PATCH 42 applies on server then returns 502):
            # reconciler re-reads 42, sees backup tag applied, completes promotion of 100, and preserves 42 under backup tag.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "PATCH repos/Kinue72/OnigiriDeX/releases/42",
                "after_count": 0,
                "action": "apply_then_fail",
            }])
            lost_backup = run_uploader()
            self.assertEqual(lost_backup.returncode, 0, lost_backup.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [100])
            self.assertTrue(rels_by_id[100]["draft"])
            self.assertTrue(rels_by_id[42]["tag_name"].startswith("firmware-prev-"))

            # 0j) Genuine backup rename failure (PATCH 42 fails without applying):
            # reconciler sees 42 still owns "firmware", leaves 42 live, and preserves staging draft 100.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "PATCH repos/Kinue72/OnigiriDeX/releases/42",
                "after_count": 0,
                "action": "fail",
            }])
            fail_backup = run_uploader()
            self.assertNotEqual(fail_backup.returncode, 0)
            self.assertIn("did not take effect", fail_backup.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", fail_backup.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [42])
            self.assertTrue(rels_by_id[42]["draft"])
            self.assertIn(100, rels_by_id)

            # 0k) Lost HTTP response on promotion (PATCH 100 applies on server then returns 502):
            # reconciler re-reads 100, confirms 100 owns "firmware", does NOT restore 42, and preserves 42 under backup tag.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "PATCH repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": 0,
                "action": "apply_then_fail",
            }])
            lost_promo = run_uploader()
            self.assertEqual(lost_promo.returncode, 0, lost_promo.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [100])
            self.assertTrue(rels_by_id[100]["draft"])
            self.assertTrue(rels_by_id[42]["tag_name"].startswith("firmware-prev-"))

            # 0l) Genuine promotion failure (PATCH 100 fails without applying):
            # reconciler confirms 100 is still staged, restores 42 to "firmware", and preserves 100.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "PATCH repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": 0,
                "action": "fail",
            }])
            promo_fail = run_uploader()
            self.assertNotEqual(promo_fail.returncode, 0)
            self.assertIn("Restored previous draft id=42 to 'firmware'", promo_fail.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/100", promo_fail.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual(rels_by_id[42]["tag_name"], "firmware", "Previous draft 42 must be restored to 'firmware'")
            self.assertTrue(rels_by_id[42]["draft"])
            self.assertIn(100, rels_by_id, "Uploaded staging draft 100 should be preserved for manual recovery")

            # 0m) Post-promotion GET retries exhausted (3 consecutive 502s after PATCH 100):
            # exercises all 3 retries of inspect_release_by_id_retry, does NOT unconditionally restore 42
            # (preventing duplicate "firmware" drafts), and preserves both releases.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/100", "after_count": num_archives + 2, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
            ])
            unreach_promo = run_uploader()
            self.assertNotEqual(unreach_promo.returncode, 0)
            self.assertIn("after 3 attempts", unreach_promo.stderr)
            self.assertIn("avoid duplicate 'firmware' drafts", unreach_promo.stderr)
            db_unreach = read_db()
            get_100 = [c for c in db_unreach["calls"] if c == "GET repos/Kinue72/OnigiriDeX/releases/100"]
            # num_archives upload pre-checks + 1 pre-swap asset check + 1 pre-promo check + 3 failed retries.
            self.assertEqual(len(get_100), num_archives + 5, f"Expected 3 post-promotion retries; calls={db_unreach['calls']}")
            fw_tagged = [r["id"] for r in db_unreach["releases"] if r["tag_name"] == "firmware"]
            self.assertEqual(fw_tagged, [100], "Must not restore 42 into a duplicate 'firmware' draft when 100 is unreachable")

            # 0n) OLD_ID published under BACKUP_TAG during backup reconciliation:
            # firmware has no owner, so cleanup MUST preserve staged draft 100 instead of deleting it!
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/42",
                "after_count": 1,
                "action": "publish",
                "id": 42,
            }])
            pub_backup = run_uploader()
            self.assertNotEqual(pub_backup.returncode, 0)
            self.assertIn("Preserving staged draft id=100", pub_backup.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", pub_backup.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/100", pub_backup.stderr)
            self.assertIn("releases?per_page=100", pub_backup.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertIn(100, rels_by_id, "Staged draft 100 must be preserved when 'firmware' has no owner")
            self.assertFalse(rels_by_id[42]["draft"])

            # 0o) Staging draft 100 repurposed to another tag right before promotion:
            # promotion is REFUSED (repurposed tag preserved) and OLD_ID 42 is restored to "firmware".
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": num_archives + 1,
                "action": "retag",
                "id": 100,
                "tag": "repurposed-tag",
            }])
            repurp_run = run_uploader()
            self.assertNotEqual(repurp_run.returncode, 0)
            self.assertIn("Refusing to promote release id=100", repurp_run.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual(rels_by_id[100]["tag_name"], "repurposed-tag", "Must not promote a repurposed release")
            self.assertEqual(rels_by_id[42]["tag_name"], "firmware", "Previous draft 42 must be restored")

            # 0p) OLD_ID renamed to "retained-backup" between restore retry attempt 1 and attempt 2:
            # restore loop MUST stop immediately without overwriting "retained-backup".
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "PATCH repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
                {"on": "PATCH repos/Kinue72/OnigiriDeX/releases/42", "after_count": 1, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/42", "after_count": 3, "action": "retag", "id": 42, "tag": "retained-backup"},
            ])
            retain_run = run_uploader()
            self.assertNotEqual(retain_run.returncode, 0)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual(rels_by_id[42]["tag_name"], "retained-backup", "Restore loop must not overwrite retained-backup")

            # 0q) Concurrent promotion of NEW_ID 100 to "firmware" during restore retry:
            # restore loop MUST stop without creating duplicate "firmware" drafts!
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "PATCH repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/100", "after_count": num_archives + 3, "action": "retag", "id": 100, "tag": "firmware"},
            ])
            conc_run = run_uploader()
            self.assertNotEqual(conc_run.returncode, 0)
            self.assertIn("already owns 'firmware'", conc_run.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", conc_run.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/100", conc_run.stderr)
            self.assertIn("releases?per_page=100", conc_run.stderr)
            self.assertNotIn("Restore with:", conc_run.stderr)
            fw_tagged = [r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"]
            self.assertEqual(fw_tagged, [100], "Must not restore 42 into a duplicate 'firmware' draft")

            # 0r) Third draft 77 claims "firmware" after OLD_ID 42 moves to BACKUP_TAG and before promoting 100:
            # refuses promotion, does NOT restore 42, preserves both 42 and 100, and leaves 77 as sole owner.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 3,
                "action": "add_firmware",
                "id": 77,
            }])
            third_pre_promo = run_uploader()
            self.assertNotEqual(third_pre_promo.returncode, 0)
            self.assertIn("another release already owns 'firmware'", third_pre_promo.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [77])
            self.assertIn(42, rels_by_id)
            self.assertIn(100, rels_by_id)
            self.assertTrue(rels_by_id[42]["tag_name"].startswith("firmware-prev-"))
            self.assertTrue(rels_by_id[100]["tag_name"].startswith("firmware-staging-"))

            # 0s) Third draft 77 appears as a duplicate "firmware" owner during promotion of 100:
            # script MUST fail (never report success) and MUST retain backup draft 42!
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 4,
                "action": "add_firmware",
                "id": 77,
            }])
            third_post_promo = run_uploader()
            self.assertNotEqual(third_post_promo.returncode, 0)
            self.assertIn("conflicting 'firmware' releases exist", third_post_promo.stderr)
            self.assertIn("retaining backup id=42", third_post_promo.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertIn(42, rels_by_id, "Backup draft 42 must be retained when duplicate owners exist")
            self.assertTrue(rels_by_id[42]["tag_name"].startswith("firmware-prev-"))

            # 0t) Promotion of 100 fails AND third draft 77 claims "firmware" before rollback:
            # rollback MUST stop without restoring 42 (zero duplicates!) and without printing blind restore hint.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "PATCH repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100", "after_count": 4, "action": "add_firmware", "id": 77},
            ])
            third_pre_rb = run_uploader()
            self.assertNotEqual(third_pre_rb.returncode, 0)
            self.assertIn("Another release already owns 'firmware'", third_pre_rb.stderr)
            self.assertNotIn("Restore with:", third_pre_rb.stderr)
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [77])

            # 0u) Promotion of 100 fails, 42 restores, AND third draft 77 appears before post-rollback sole-owner check:
            # rollback MUST report conflict instead of claiming clean restoration.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "PATCH repos/Kinue72/OnigiriDeX/releases/100", "after_count": 0, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100", "after_count": 5, "action": "add_firmware", "id": 77},
            ])
            third_post_rb = run_uploader()
            self.assertNotEqual(third_post_rb.returncode, 0)
            self.assertIn("Conflict during rollback", third_post_rb.stderr)
            self.assertNotIn("Restored previous draft id=42 to 'firmware'; preserved", third_post_rb.stderr)

            # 0v) First-time creation published mid-promotion: fails without suggesting PATCH draft=true.
            write_db([], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": num_archives + 2,
                "action": "publish",
                "id": 100,
            }])
            first_pub = run_uploader()
            self.assertNotEqual(first_pub.returncode, 0)
            self.assertIn("no longer a draft", first_pub.stderr)
            self.assertNotIn("-F draft=true", first_pub.stderr)

            # 0w) First-time creation with concurrent third owner after promotion: fails reporting conflict.
            write_db([], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 3,
                "action": "add_firmware",
                "id": 77,
            }])
            first_dup = run_uploader()
            self.assertNotEqual(first_dup.returncode, 0)
            self.assertIn("conflicting 'firmware' releases exist", first_dup.stderr)

            # 0x) Unknown backup state (3 consecutive GET failures on OLD_ID after backup rename):
            # must preserve both drafts and print inspection guidance WITHOUT an unconditional PATCH command.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/42", "after_count": 1, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/42", "after_count": 0, "action": "fail"},
                {"on": "GET repos/Kinue72/OnigiriDeX/releases/42", "after_count": 0, "action": "fail"},
            ])
            unreach_backup = run_uploader()
            self.assertNotEqual(unreach_backup.returncode, 0)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", unreach_backup.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/100", unreach_backup.stderr)
            self.assertIn("releases?per_page=100", unreach_backup.stderr)
            self.assertNotIn("-X PATCH", unreach_backup.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertIn(42, rels_by_id)
            self.assertIn(100, rels_by_id)

            # 0y) Uploaded staged asset with a 1-byte size mismatch fails pre-swap verification,
            # preserves staging draft 100 (never deletes), and leaves OLD_ID 42 untouched.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases/100",
                "after_count": num_archives,
                "action": "corrupt_size",
                "id": 100,
            }])
            bad_size = run_uploader()
            self.assertNotEqual(bad_size.returncode, 0)
            self.assertIn("size-mismatched", bad_size.stderr)
            self.assertIn("Preserving incomplete staging draft release id=100", bad_size.stderr)
            self.assertEqual([r["id"] for r in read_db()["releases"] if r["tag_name"] == "firmware"], [42])
            self.assertIn(100, {r["id"] for r in read_db()["releases"]})

            # 0z) Lost HTTP response on staging draft creation (POST applies on server then returns 502):
            # leaves OLD_ID 42 untouched as "firmware" and prints the attempted staging tag + paginated inspect command.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "POST repos/Kinue72/OnigiriDeX/releases",
                "after_count": 0,
                "action": "apply_then_fail",
            }])
            lost_create = run_uploader()
            self.assertNotEqual(lost_create.returncode, 0)
            self.assertIn("firmware-staging-", lost_create.stderr)
            self.assertIn("releases?per_page=100", lost_create.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertEqual(rels_by_id[42]["tag_name"], "firmware")
            self.assertIn(100, rels_by_id)

            # 0za) OLD_ID published or retagged before final snapshot: never deletes 42, prints inspection commands, reports OK.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "GET repos/Kinue72/OnigiriDeX/releases?per_page=100",
                "after_count": 4,
                "action": "publish",
                "id": 42,
            }])
            keep_old = run_uploader()
            self.assertEqual(keep_old.returncode, 0, keep_old.stderr)
            self.assertIn("leaving previous release id=42 untouched", keep_old.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", keep_old.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertFalse(rels_by_id[42]["draft"])
            self.assertEqual(rels_by_id[100]["tag_name"], "firmware")

            # 0zb) Concurrent publish of OLD_ID right at the backup-rename PATCH write boundary:
            # PATCH omits draft=true so 42 is NEVER unpublished back into a draft; uploader detects
            # draft=false immediately, refuses to promote 100, exits non-zero, and prints inspect commands.
            write_db([make_release(42, "firmware", draft=True)], next_id=100, hooks=[{
                "on": "PATCH repos/Kinue72/OnigiriDeX/releases/42",
                "after_count": 0,
                "action": "publish",
                "id": 42,
            }])
            pub_at_patch = run_uploader()
            self.assertNotEqual(pub_at_patch.returncode, 0)
            self.assertIn("was published during backup rename", pub_at_patch.stderr)
            self.assertIn("check its git tag", pub_at_patch.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", pub_at_patch.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/100", pub_at_patch.stderr)
            rels_by_id = {r["id"]: r for r in read_db()["releases"]}
            self.assertFalse(rels_by_id[42]["draft"], "Backup PATCH must never unpublish a concurrently published release")
            self.assertTrue(rels_by_id[100]["tag_name"].startswith("firmware-staging-"), "Must not promote 100 after publish race")

            # 1) Happy-path --all replacing an existing draft (with valid optional SAIV, ALSA, and KmxService
            # inputs plus a hard-linked boot.img -> fota file): verifies exact archive layout, contents,
            # zero DELETE calls, preserved backup draft, and CI slim extraction.
            opt_saiv_dir = extra_dir / "system/system/etc/saiv"
            for rel_opt, payload in (
                (opt_saiv_dir / "image_understanding/db/aic_classifier/aic_classifier_cnn.info", b"cls\n"),
                (opt_saiv_dir / "image_understanding/db/aic_detector/aic_detector_cnn.info", b"det\n"),
                (extra_dir / "system/system/usr/share/alsa/alsa.conf", b"defaults.pcm.card 0\n"),
                (donor_dir / "system/system/priv-app/KmxService/KmxService.apk", b"PK\x03\x04kmx"),
            ):
                rel_opt.parent.mkdir(parents=True, exist_ok=True)
                rel_opt.write_bytes(payload)
            f731b_spec = cfg["targets"]["SM-F731B"]
            f731b_dir = fw_root / f"SM-F731B_{f731b_spec['csc']}"
            f731b_boot = f731b_dir / "kernel/boot.img"
            saved_f731b_boot = f731b_boot.read_bytes()
            f731b_boot.unlink()
            os.link(f731b_dir / "fota/META/misc_info.txt", f731b_boot)
            write_db([make_release(42, "firmware", draft=True)], next_id=100)
            all_run = run_uploader()
            f731b_boot.unlink()
            f731b_boot.write_bytes(saved_f731b_boot)
            self.assertEqual(all_run.returncode, 0, all_run.stderr)
            self.assertIn("Promoted 'firmware' draft release", all_run.stdout)
            self.assertIn("Preserved previous draft id=42 under backup tag", all_run.stderr)
            self.assertIn("gh api repos/Kinue72/OnigiriDeX/releases/42", all_run.stderr)
            db = read_db()
            self.assertFalse(any(c.startswith("DELETE ") for c in db["calls"]), f"Uploader must never DELETE: {db['calls']}")
            self.assertEqual(db["calls"][-1], "GET repos/Kinue72/OnigiriDeX/releases?per_page=100")
            rels_by_id = {r["id"]: r for r in db["releases"]}
            self.assertEqual(set(rels_by_id), {42, 100})
            self.assertTrue(rels_by_id[42]["tag_name"].startswith("firmware-prev-"))
            self.assertTrue(rels_by_id[42]["draft"])
            fw_rel = rels_by_id[100]
            self.assertEqual(fw_rel["tag_name"], "firmware")
            self.assertTrue(fw_rel["draft"])
            uploaded = {a["name"]: a["id"] for a in fw_rel["assets"]}
            self.assertIn("onigiri-fw.tar.zst.00", uploaded)
            for m in cfg["targets"]:
                if m == "SM-F731B":
                    self.assertNotIn(f"onigiri-fw-{m}.tar.zst.00", uploaded)
                else:
                    self.assertIn(f"onigiri-fw-{m}.tar.zst.00", uploaded)

            # Base archive must include donor, SM-F731B, SM-S921B_XXV/software and exclude junk/extra targets,
            # and slim_fw.py + CI's kernel-only extraction must succeed even when boot.img was hard-linked.
            base_blob = assets_dir / str(uploaded["onigiri-fw.tar.zst.00"])
            base_list = subprocess.run(
                ["sh", "-c", f'zstd -dc "{base_blob}" | tar -tf -'],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertIn(f"fw/{donor['model']}_{donor['csc']}/os_partitions_metadata.txt", base_list)
            self.assertIn("fw/SM-F731B_", base_list)
            self.assertIn("fw/SM-S921B_XXV/software/manifest.json", base_list)
            self.assertNotIn(".s24-software-junk", base_list)
            for m in cfg["targets"]:
                if m != "SM-F731B":
                    self.assertNotIn(f"fw/{m}_", base_list)

            ci_extract = tmp_path / "ci_extract"
            ci_slim = tmp_path / "ci_slim"
            ci_kernel = tmp_path / "ci_kernel"
            ci_extract.mkdir()
            ci_slim.mkdir()
            ci_kernel.mkdir()
            subprocess.run(["sh", "-c", f'zstd -dc "{base_blob}" | tar -C "{ci_extract}" -xf -'], check=True)
            ext_f731b = ci_extract / f"fw/SM-F731B_{f731b_spec['csc']}"
            # Verify upload_ci_firmware.sh's own --hard-dereference broke the input hard link into distinct inodes.
            self.assertNotEqual(
                (ext_f731b / "kernel/boot.img").stat().st_ino,
                (ext_f731b / "fota/META/misc_info.txt").stat().st_ino,
                "upload_ci_firmware.sh must dereference cross-subtree hard links in uploaded archives",
            )
            # Also create a fresh cross-subtree hardlink inside extracted tree to verify slim_fw.py --hard-dereference directly.
            (ext_f731b / "kernel/boot.img").unlink()
            os.link(ext_f731b / "fota/META/misc_info.txt", ext_f731b / "kernel/boot.img")
            subprocess.run(
                [sys.executable, str(ROOT / "scripts/slim_fw.py"), str(ci_extract / "fw"), str(ci_slim), "deadbeef", "SM-F731B"],
                check=True,
                capture_output=True,
                text=True,
            )
            target_slim = ci_slim / "fw-target-SM-F731B-deadbeef.tar.zst"
            subprocess.run(
                ["sh", "-c", f'zstd -dc "{target_slim}" | tar -C "{ci_kernel}" -xf - "fw/SM-F731B_{f731b_spec["csc"]}/kernel"'],
                check=True,
            )
            self.assertTrue((ci_kernel / f"fw/SM-F731B_{f731b_spec['csc']}/kernel/boot.img").is_file())

    def test_submodules_and_external_patches_discipline(self):
        gitmodules = (ROOT / ".gitmodules").read_text(encoding="utf-8")
        submodules = re.findall(r"^\s*path\s*=\s*(\S+)\s*$", gitmodules, re.M)
        self.assertIn("external/kernel", submodules)

        for sub in submodules:
            entry = git("ls-files", "--stage", sub).strip()
            self.assertTrue(entry.startswith("160000 "), f"{sub} is not a gitlink submodule")

        patches_root = ROOT / "external/patches"
        for dep_dir in sorted(p for p in patches_root.iterdir() if p.is_dir()):
            seen_nums = []
            for patch in sorted(dep_dir.glob("*.patch")):
                m = re.match(r"^(\d{4})-[A-Za-z0-9._-]+\.patch$", patch.name)
                self.assertIsNotNone(m, f"External patch must use NNNN-name.patch: {patch.relative_to(ROOT)}")
                seen_nums.append(int(m.group(1)))
            self.assertEqual(
                len(seen_nums),
                len(set(seen_nums)),
                f"Duplicate numeric prefix in {dep_dir.relative_to(ROOT)}",
            )

    def test_module_layout_and_smali_patch_ordering(self):
        module_roots = [ROOT / "onigiri/mods", ROOT / "onigiri/patches", ROOT / "target/b5q/patches"]
        for base in module_roots:
            for mod in sorted(p for p in base.iterdir() if p.is_dir()):
                rel_mod = mod.relative_to(ROOT)
                prop = mod / "module.prop"
                self.assertTrue(prop.is_file(), f"Missing module.prop in {rel_mod}")
                meta = read_properties(prop)
                self.assertTrue(meta.get("name"), f"Missing name= in {rel_mod}/module.prop")
                self.assertTrue(meta.get("author"), f"Missing author= in {rel_mod}/module.prop")

                for prop_file in sorted(mod.glob("*.prop")):
                    if prop_file.name == "module.prop":
                        continue
                    part = prop_file.stem
                    self.assertIn(part, VALID_PARTITIONS, f"Unknown partition prop {prop_file.relative_to(ROOT)}")
                    for lineno, raw in enumerate(prop_file.read_text(encoding="utf-8").splitlines(), 1):
                        if not raw or raw.startswith("#"):
                            continue
                        self.assertIn("=", raw, f"Malformed prop line {prop_file.relative_to(ROOT)}:{lineno}")

                smali = mod / "smali"
                if smali.is_dir():
                    for part_dir in sorted(p for p in smali.iterdir() if p.is_dir()):
                        self.assertIn(
                            part_dir.name,
                            VALID_PARTITIONS,
                            f"Invalid smali partition {part_dir.relative_to(ROOT)}",
                        )
                    for target_dir in sorted(smali.rglob("*")):
                        if target_dir.is_dir() and target_dir.suffix in (".apk", ".jar"):
                            patches = sorted(p.name for p in target_dir.glob("*.patch"))
                            prefixes = [p.split("-", 1)[0] for p in patches]
                            self.assertEqual(
                                len(prefixes),
                                len(set(prefixes)),
                                f"Duplicate smali patch prefix in {target_dir.relative_to(ROOT)}: {patches}",
                            )

    def test_prebuilt_manifests_and_no_legacy_rootmods(self):
        rootmods_dir = ROOT / "prebuilts/rootmods"
        manifest = json.loads((rootmods_dir / "manifest.json").read_text(encoding="utf-8"))
        assets = manifest["assets"]
        manifest_paths = {a["path"] for a in assets}

        # Every file in system/etc/onigiri-rootmods must be listed in manifest.json, and no legacy
        # first-boot installer archives may linger.
        actual_paths = {
            p.relative_to(rootmods_dir).as_posix()
            for p in (rootmods_dir / "system/etc/onigiri-rootmods").glob("*")
        }
        self.assertEqual(actual_paths, manifest_paths)
        for path in actual_paths:
            lower = path.lower()
            for banned in LEGACY_ROOTMOD_PATTERNS:
                self.assertNotIn(banned, lower, f"Legacy rootmod archive found: {path}")

        by_url = {}
        for asset in assets:
            size, digest = sha256_asset(rootmods_dir, asset["path"])
            self.assertEqual(size, asset["bytes"], f"Size mismatch for {asset['path']}")
            self.assertEqual(digest, asset["sha256"], f"SHA-256 mismatch for {asset['path']}")
            by_url[asset["url"]] = asset

        bundled = read_properties(rootmods_dir / "bundled.properties")
        updates = read_properties(rootmods_dir / "updates.properties")
        for comp in ("hma", "tee", "brene"):
            url = bundled[f"{comp}.url"]
            self.assertIn(url, by_url, f"bundled.properties URL missing from manifest.json: {comp}")
            self.assertEqual(bundled[f"{comp}.sha256"], by_url[url]["sha256"])
            self.assertEqual(int(bundled[f"{comp}.bytes"]), by_url[url]["bytes"])
            for field in ("adapter", "version", "code", "module", "url", "sha256", "bytes"):
                self.assertTrue(updates.get(f"{comp}.{field}"), f"Missing {comp}.{field} in updates.properties")
            parsed = urlsplit(updates[f"{comp}.url"])
            self.assertEqual(parsed.scheme, "https")
            self.assertIn(parsed.hostname, {"github.com", "raw.githubusercontent.com"})

        apps_dir = ROOT / "prebuilts/apps"
        apps_manifest = json.loads((apps_dir / "manifest.json").read_text(encoding="utf-8"))
        for asset in apps_manifest["assets"]:
            size, digest = sha256_asset(apps_dir, asset["path"])
            self.assertEqual(size, asset["bytes"], f"Size mismatch for prebuilts/apps/{asset['path']}")
            self.assertEqual(digest, asset["sha256"], f"SHA-256 mismatch for prebuilts/apps/{asset['path']}")

    def test_essential_cross_file_contract(self):
        # hma-oss.json configVersion must match the version build_essential.py enforces.
        hma_cfg = json.loads((ROOT / "onigiri/mods/essential/hma-oss.json").read_text(encoding="utf-8"))
        build_ess = (ROOT / "scripts/build_essential.py").read_text(encoding="utf-8")
        m = re.search(r"\['configVersion'\]\s*!=\s*(\d+)", build_ess)
        self.assertIsNotNone(m, "build_essential.py must validate HMA configVersion")
        self.assertEqual(hma_cfg["configVersion"], int(m.group(1)))

        fetch_py = (ROOT / "scripts/fetch_keybox.py").read_text(encoding="utf-8")
        keybox_java = (ROOT / "onigiri/mods/essential/java/moe/foss/onigiri/KeyboxUpdate.java").read_text(
            encoding="utf-8"
        )
        py_mirror = re.search(r"MIRROR\s*=\s*'([^']+)'", fetch_py).group(1)
        java_mirror = re.search(r'MIRROR\s*=\s*"([^"]+)"', keybox_java).group(1)
        self.assertEqual(py_mirror, java_mirror, "fetch_keybox.py and KeyboxUpdate.java MIRROR diverged")
        host = urlsplit(java_mirror).hostname
        self.assertIn(f'singletonList("{host}")', keybox_java)

        # Parse init RC service blocks to verify timeouts, inet group, and update error recovery.
        rc_text = (ROOT / "onigiri/mods/essential/system/etc/init/onigiri-essential.rc").read_text(encoding="utf-8")
        services = {}
        current = None
        for line in rc_text.splitlines():
            if line.startswith("service "):
                current = line.split()[1]
                services[current] = []
            elif line.startswith("on "):
                current = None
            elif current and line.strip():
                services[current].append(line.strip())

        for boot_svc in ("onigiri-essential-prepare", "onigiri-brene"):
            self.assertIn(boot_svc, services)
            self.assertTrue(
                any(l.startswith("timeout_period ") for l in services[boot_svc]),
                f"{boot_svc} must define timeout_period so boot cannot hang",
            )
            self.assertIn(f"exec_start {boot_svc}", rc_text)

        for net_svc in ("onigiri-tee", "onigiri-keybox", "onigiri-update-hma", "onigiri-update-tee", "onigiri-update-brene"):
            self.assertIn(net_svc, services)
            self.assertTrue(
                any(l.startswith("group ") and "inet" in l.split() for l in services[net_svc]),
                f"{net_svc} needs inet group for network access",
            )
        self.assertTrue(any(l.startswith("timeout_period ") for l in services["onigiri-keybox"]))

        for comp in ("hma", "tee", "brene"):
            svc = f"onigiri-update-{comp}"
            self.assertTrue(any(l.startswith("timeout_period ") for l in services[svc]))
            self.assertIn(f"on property:sys.onigiri.{comp}.update=requested", rc_text)
            self.assertIn(
                f"on property:init.svc.{svc}=stopped && property:sys.onigiri.{comp}.update=checking",
                rc_text,
            )
            self.assertIn(f"setprop sys.onigiri.{comp}.update error", rc_text)

        customize = (ROOT / "onigiri/mods/essential/customize.sh").read_text(encoding="utf-8")
        self.assertIn("(type onigiri_essential_file)", customize)
        self.assertIn("(allow system_server system_server (process (execmem)))", customize)
        self.assertIn("/data/system/onigiri-essential(/.*)? u:object_r:onigiri_essential_file:s0", customize)

    def test_thermal_cooler_cross_file_contract(self):
        sdhms_patches = sorted((ROOT / "target/b5q/patches/thermal/smali").rglob("*.patch"))
        self.assertTrue(sdhms_patches, "Expected SDHMS thermal patch under target/b5q/patches/thermal/smali")
        sdhms_text = "\n".join(p.read_text(encoding="utf-8") for p in sdhms_patches)

        settings_patches = sorted(
            p
            for p in (ROOT / "onigiri/mods/settings/smali").rglob("*.patch")
            if "OverclockingPreferenceController" in p.read_text(encoding="utf-8")
        )
        self.assertTrue(settings_patches, "Expected High performance SecSettings patch")
        settings_text = "\n".join(p.read_text(encoding="utf-8") for p in settings_patches)
        customize = (ROOT / "target/b5q/patches/thermal/customize.sh").read_text(encoding="utf-8")

        for name, text in (("sdhms", sdhms_text), ("settings", settings_text)):
            self.assertIn("persist.sys.onigiri.overclocking", text, f"{name} must use overclocking prop")
            self.assertNotIn("persist.sys.onigiri.cooler", text, f"{name} must not use legacy cooler prop")
            self.assertIn("siop_b5q_sm8550", text, f"{name} must gate on Flip5 siop_b5q_sm8550 policy")

        self.assertIn("onigiri-cooler.xml", sdhms_text)
        self.assertIn("assets/onigiri-cooler.xml", customize)
        self.assertIn("res/values/strings.xml", settings_text)
        self.assertIn("res/values-vi/strings.xml", settings_text)

    def test_release_workflow_and_odin_packaging_invariants(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        for excluded in ("!candidate-*", "!dry-run-*", "!firmware", "!build-cache"):
            self.assertIn(excluded, workflow, f"release.yml must exclude {excluded} tag")
        self.assertIn("uses: ./.github/workflows/check.yml", workflow)
        self.assertRegex(workflow, r"paths-ignore:[\s\S]*docs/\*\*")
        self.assertRegex(workflow, r"paths-ignore:[\s\S]*\*\*\.md")

        # Every ONIGIRI_SIGNING_KEYS extraction step must verify all four flat key files exist.
        extract_steps = [
            step for step in re.split(r"(?m)^(?:  [A-Za-z0-9_-]+:|\s+-\s+(?:name|uses|run|id):)", workflow)
            if "tar -xz -C security" in step
        ]
        self.assertGreaterEqual(len(extract_steps), 2)
        for step in extract_steps:
            for fname in (
                "onigiri_platform.pk8",
                "onigiri_platform.x509.pem",
                "onigiri_ota.pk8",
                "onigiri_ota.x509.pem",
            ):
                self.assertIn(fname, step, f"Missing post-extract check for {fname} in release.yml")

        odin_spec = importlib.util.spec_from_file_location("odin_package", ROOT / "scripts/odin_package.py")
        odin_package = importlib.util.module_from_spec(odin_spec)
        odin_spec.loader.exec_module(odin_package)

        self.assertTrue(odin_package.BOOT_IMAGES)
        self.assertNotIn("metadata", [img.lower() for img in odin_package.BOOT_IMAGES])

        release_sh = (ROOT / "scripts/release.sh").read_text(encoding="utf-8")
        # Evaluate OTA_LIMIT and OTA_NAME behaviorally via bash (formatting-independent).
        ota_check = subprocess.run(
            [
                "bash",
                "-c",
                r'''
eval "$(sed -n '/^OTA_LIMIT=/p' "$1")"
eval "$(sed -n '/^OTA_NAME()/,/^}/p' "$1")"
printf '%s\n%s\n%s\n' "$OTA_LIMIT" "$(OTA_NAME SM-F731B abc1234)" "$(OTA_NAME SM-F731N abc1234)"
''',
                "_",
                str(ROOT / "scripts/release.sh"),
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        self.assertEqual(len(ota_check), 3)
        self.assertLessEqual(int(ota_check[0]), 400 * 1024 * 1024)
        self.assertEqual(ota_check[1], "Onigiri_OTA_abc1234.zip")
        self.assertEqual(ota_check[2], "Onigiri_OTA_SM-F731N_abc1234.zip")
        self.assertIn("CLEAN_TREE()", release_sh)

    def test_markdown_links_and_firmware_pin_sync(self):
        cfg = json.loads((ROOT / "onigiri/configs/firmware.json").read_text(encoding="utf-8"))
        expected_pins: dict[str, set[str]] = {}
        for entry in [*cfg["targets"].values(), cfg["donor"]]:
            prefix = entry["model"].removeprefix("SM-")
            expected_pins[prefix] = set(entry["version"].split("/"))
        s24_script = (ROOT / "scripts/extract_adaptive_display.py").read_text(encoding="utf-8")
        expected_pins["S921B"] = {re.search(r"AP_(S921B[A-Z0-9]+)_", s24_script).group(1)}

        link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        pin_re = re.compile(r"\b(" + "|".join(re.escape(k) for k in expected_pins) + r")[A-Z0-9]{6,}\b")

        for rel in git("ls-files", "*.md").splitlines():
            path = ROOT / rel
            text = path.read_text(encoding="utf-8")
            for raw_target in link_re.findall(text):
                target = raw_target.split("#", 1)[0].strip()
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                resolved = (path.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative link in {rel}: {raw_target}",
                )
            for match in pin_re.finditer(text):
                prefix = match.group(1)
                found = match.group(0)
                self.assertIn(
                    found,
                    expected_pins[prefix],
                    f"Stale firmware pin in {rel}: {found} not in {sorted(expected_pins[prefix])}",
                )

    def test_posix_sh_scripts_have_valid_sh_syntax(self):
        sh_bin = shutil.which("sh")
        self.assertIsNotNone(sh_bin, "POSIX /bin/sh not found")
        for rel in git("ls-files", "*.sh").splitlines():
            path = ROOT / rel
            first_line = path.read_text(encoding="utf-8").splitlines()[0].strip() if path.stat().st_size else ""
            if first_line in ("#!/system/bin/sh", "#!/bin/sh"):
                proc = subprocess.run([sh_bin, "-n", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"POSIX sh -n failed for {rel}: {proc.stderr}")

    def test_no_dangling_doc_references(self):
        doc_ref_re = re.compile(r"\b((?:docs/[A-Za-z0-9._-]+|security/README)\.md)\b")
        checked_files = (
            git("ls-files", "*.md", "*.yml", "*.yaml", "*.py", "*.sh", ".gitignore", "NOTICE").splitlines()
        )
        for rel in checked_files:
            if rel == "scripts/tests/test_repo_invariants.py":
                continue
            text = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
            for ref in doc_ref_re.findall(text):
                self.assertTrue(
                    (ROOT / ref).is_file(),
                    f"Dangling documentation reference in {rel}: {ref}",
                )


if __name__ == "__main__":
    unittest.main()
