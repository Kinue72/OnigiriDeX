#!/usr/bin/env python3
"""Usage: apk_recipe.py <partition> <file>

Computes a deterministic cache key for the final built APK/JAR of (<partition>, <file>) from its
stock input file, every enabled module that modifies it, the signing/build tools and the installed
framework-res. When out/cache/apktool/recipe-<key> already exists, make_rom.sh can skip decoding,
patching, Java compilation, tree hashing and rebuilding that APK/JAR completely.
"""
import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

CACHE_VERSION = "apk-recipe-v1"

# Extra host scripts or firmware manifests read by customize.sh when modifying an APK/JAR.
EXTRA_MODULE_INPUTS = {
    "target/b5q/patches/thermal": ("scripts/prepare_cooler_policy.py",),
}


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hash_tree(hasher, root: Path, label: str, skip=()):
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        files.sort()
        if Path(folder) == root:
            dirs[:] = [d for d in dirs if d not in skip]
            files = [f for f in files if f not in skip]
        rel_dir = os.path.relpath(folder, root)
        for name in dirs:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            hasher.update(f"D {label}/{rel}\n".encode())
        for name in files:
            full = Path(folder) / name
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if full.is_symlink():
                hasher.update(f"L {label}/{rel} {os.readlink(full)}\n".encode())
            else:
                hasher.update(f"F {label}/{rel} {sha256_file(full)}\n".encode())


def enabled_modules(src_dir: Path, target_codename: str):
    roots = (
        src_dir / "onigiri/patches",
        src_dir / "target" / target_codename / "patches",
        src_dir / "onigiri/mods",
    )
    modules = []
    for root in roots:
        if not root.is_dir():
            continue
        for mod in sorted(p for p in root.iterdir() if p.is_dir()):
            if (mod / "module.prop").is_file() and not (mod / "disable").exists():
                modules.append(mod)
    return modules


def smali_relpath(partition: str, rel_file: str) -> str:
    rel_file = rel_file.lstrip("/")
    if partition == "system":
        return rel_file
    return f"{partition}/{rel_file}"


def customize_touches_target(customize: Path, partition: str, rel_file: str, basename: str, product_name: str) -> bool:
    if not customize.is_file():
        return False
    text = customize.read_text(errors="replace")
    if basename in text:
        return True
    # Cover overlay is referenced with ${TARGET_PRODUCT_NAME} in customize.sh.
    if product_name and product_name in basename:
        templated = basename.replace(product_name, "${TARGET_PRODUCT_NAME}")
        if templated in text:
            return True
    return False


def framework_digest(framework_apk: Path) -> str:
    with zipfile.ZipFile(framework_apk) as zf:
        entries = sorted((e.filename, e.CRC, e.file_size) for e in zf.infolist())
    return hashlib.sha256(repr(entries).encode()).hexdigest()


def javac_version() -> str:
    out = subprocess.run(["javac", "-version"], capture_output=True, text=True, check=True)
    return (out.stdout or out.stderr).strip()


def _base_context():
    src_dir = Path(os.environ["SRC_DIR"])
    work_dir = Path(os.environ["WORK_DIR"])
    tools_dir = Path(os.environ["TOOLS_DIR"])
    fw_dir = Path(os.environ["FW_DIR"])
    target_codename = os.environ["TARGET_CODENAME"]
    target_product = os.environ.get("TARGET_PRODUCT_NAME", "")
    framework_tag = os.environ["FRAMEWORK_TAG"]

    framework_apk = tools_dir / "apktool/framework" / f"1-{framework_tag}.apk"
    if not framework_apk.is_file():
        raise SystemExit(f"Installed framework not found: {framework_apk}")

    tool_lines = [
        f"framework {framework_digest(framework_apk)}\n",
        *(
            f"tool {tool.name} {sha256_file(tool)}\n"
            for tool in (
                tools_dir / "bin/apktool.jar",
                tools_dir / "bin/signapk.jar",
                tools_dir / "bin/zipalign",
                src_dir / "security/onigiri_platform.x509.pem",
                src_dir / "scripts/apktool.sh",
                src_dir / "scripts/apk_recipe.py",
                src_dir / "scripts/utils/module_utils.sh",
                src_dir / "scripts/internal/apply_modules.sh",
                src_dir / "scripts/make_rom.sh",
            )
        ),
    ]
    modules = enabled_modules(src_dir, target_codename)
    return {
        "src_dir": src_dir,
        "work_dir": work_dir,
        "tools_dir": tools_dir,
        "fw_dir": fw_dir,
        "target_product": target_product,
        "framework_tag": framework_tag,
        "tool_blob": "".join(tool_lines).encode(),
        "modules": modules,
        "java_blob": None,
        "mod_hash_cache": {},
    }


def _java_blob(ctx) -> bytes:
    if ctx["java_blob"] is None:
        tools_dir = ctx["tools_dir"]
        lines = [
            f"javac {javac_version()}\n",
            *(
                f"java_tool {tool.name} {sha256_file(tool)}\n"
                for tool in (tools_dir / "bin/r8.jar", tools_dir / "bin/android.jar")
            ),
        ]
        ctx["java_blob"] = "".join(lines).encode()
    return ctx["java_blob"]


def compute_recipe_key(partition: str, rel_file: str, ctx=None) -> str:
    if ctx is None:
        ctx = _base_context()
    src_dir = ctx["src_dir"]
    work_dir = ctx["work_dir"]
    fw_dir = ctx["fw_dir"]
    target_product = ctx["target_product"]
    framework_tag = ctx["framework_tag"]

    rel_file = rel_file.lstrip("/")
    input_file = work_dir / partition / rel_file
    if not input_file.is_file():
        raise SystemExit(f"Input APK/JAR not found: {input_file}")

    basename = input_file.name
    smali_rel = smali_relpath(partition, rel_file)

    hasher = hashlib.sha256()
    hasher.update(f"{CACHE_VERSION}\n{partition}/{rel_file}\n{framework_tag}\n".encode())
    hasher.update(ctx["tool_blob"])
    hasher.update(f"input {sha256_file(input_file)}\n".encode())

    uses_java = False
    for mod in ctx["modules"]:
        mod_rel = str(mod.relative_to(src_dir))
        smali_dir = mod / "smali" / smali_rel
        customize = mod / "customize.sh"
        custom_hit = customize_touches_target(customize, partition, rel_file, basename, target_product)

        if custom_hit:
            cached_mod = ctx["mod_hash_cache"].get(mod_rel)
            if cached_mod is None:
                mh = hashlib.sha256()
                hash_tree(mh, mod, f"mod:{mod_rel}", skip=("smali",))
                for extra in EXTRA_MODULE_INPUTS.get(mod_rel, ()):
                    extra_path = src_dir / extra
                    if extra_path.is_file():
                        mh.update(f"extra {extra} {sha256_file(extra_path)}\n".encode())
                if mod_rel == "onigiri/mods/eureka":
                    manifest = fw_dir / "SM-S921B_XXV/software/manifest.json"
                    if manifest.is_file():
                        mh.update(f"eureka {sha256_file(manifest)}\n".encode())
                cached_mod = (mh.hexdigest(), "BUILD_JAVA" in customize.read_text(errors="replace"))
                ctx["mod_hash_cache"][mod_rel] = cached_mod
            hasher.update(f"modhash {mod_rel} {cached_mod[0]}\n".encode())
            if cached_mod[1]:
                uses_java = True
        if smali_dir.is_dir():
            hash_tree(hasher, smali_dir, f"smali:{mod_rel}/{smali_rel}")

    if uses_java:
        hasher.update(_java_blob(ctx))

    return hasher.hexdigest()[:40]


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--batch":
        ctx = _base_context()
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            partition, rel_file = line.split(" ", 1)
            print(f"{compute_recipe_key(partition, rel_file, ctx)} {partition} {rel_file}")
    elif len(sys.argv) == 3:
        print(compute_recipe_key(sys.argv[1], sys.argv[2]))
    else:
        sys.exit(__doc__.splitlines()[0])
