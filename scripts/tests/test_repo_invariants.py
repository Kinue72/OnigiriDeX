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
        donor = cfg["donor"]
        for key, entry in cfg["targets"].items():
            with self.subTest(target=key):
                self.assertEqual(entry["model"], key)
                self.assertEqual(entry["device"], "b5q")
                # The bootloader, vendor and kernel stay on One UI 7: later bootloaders drop OEM unlock.
                self.assertEqual(entry["sdk"], 35)
                if "system" in entry:
                    self.assertEqual(entry["system"]["sdk"], donor["sdk"])
                    self.assertRegex(entry["system"]["md5"], md5_re)
                    self.assertEqual(len(entry["system"]["version"].split("/")), 3)
                self.assertTrue(entry["csc"])
                self.assertRegex(entry["md5"], md5_re)
                self.assertEqual(len(entry["version"].split("/")), 3)

        self.assertEqual(donor["device"], "q5q")
        self.assertEqual(donor["sdk"], 37)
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
            expected_pins[prefix] |= set(entry.get("system", {}).get("version", "").split("/")) - {""}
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
