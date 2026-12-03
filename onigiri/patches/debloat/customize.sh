# Batch all deletions per partition into one filesystem + metadata pass instead of rewriting
# fs_config and file_context hundreds of times with sed -i.
ODM_DEBLOAT="" PRODUCT_DEBLOAT="" SYSTEM_DEBLOAT="" SYSTEM_EXT_DEBLOAT="" VENDOR_DEBLOAT=""
source "$SRC_DIR/onigiri/debloat.sh"
export ODM_DEBLOAT PRODUCT_DEBLOAT SYSTEM_DEBLOAT SYSTEM_EXT_DEBLOAT VENDOR_DEBLOAT

python3 - "$WORK_DIR" <<'PY' || return 1
import os
import re
import shutil
import sys
from pathlib import Path

work = Path(sys.argv[1])
debloat = {
    "odm": os.environ.get("ODM_DEBLOAT", ""),
    "product": os.environ.get("PRODUCT_DEBLOAT", ""),
    "system": os.environ.get("SYSTEM_DEBLOAT", ""),
    "system_ext": os.environ.get("SYSTEM_EXT_DEBLOAT", ""),
    "vendor": os.environ.get("VENDOR_DEBLOAT", ""),
}


def escape_fc(entry: str) -> str:
    for ch in (".", "+", "[", "]", "*"):
        entry = entry.replace(ch, "\\" + ch)
    return entry


removed_sos = set()
for partition in ("odm", "product", "system", "system_ext", "vendor"):
    part_dir = work / partition
    if not part_dir.is_dir():
        continue
    targets = []
    if partition in ("product", "system", "system_ext"):
        for folder, dirs, _ in os.walk(part_dir):
            if "oat" in dirs:
                dirs.remove("oat")
                targets.append(os.path.relpath(os.path.join(folder, "oat"), part_dir))
    if partition == "system":
        targets += [
            "system/etc/boot-image.bprof",
            "system/etc/boot-image.prof",
            "system/framework/arm",
            "system/framework/arm64",
        ]
        fw_dir = part_dir / "system/framework"
        if fw_dir.is_dir():
            for p in fw_dir.rglob("*.vdex"):
                if p.is_file():
                    targets.append(str(p.relative_to(part_dir)))
    for line in debloat[partition].splitlines():
        line = line.strip().lstrip("/")
        if line:
            targets.append(line)

    exact_fs, prefix_fs = set(), []
    exact_fc, prefix_fc = set(), []
    for rel in sorted(set(targets)):
        full = part_dir / rel
        if not full.exists() and not full.is_symlink():
            continue
        is_dir = full.is_dir() and not full.is_symlink()
        if is_dir:
            shutil.rmtree(full)
        else:
            full.unlink()
            if rel.endswith(".so"):
                removed_sos.add(os.path.basename(rel))
        fs_key = rel if partition == "system" else f"{partition}/{rel}"
        fc_key = "/" + escape_fc(fs_key)
        exact_fs.add(fs_key + " ")
        exact_fc.add(fc_key + " ")
        if is_dir:
            prefix_fs.append(fs_key + "/")
            prefix_fc.append(fc_key + "/")

    if not exact_fs:
        continue
    fs_path = work / "configs" / f"fs_config-{partition}"
    if fs_path.is_file():
        pfx = tuple(prefix_fs)
        kept = [
            line for line in fs_path.read_text().splitlines(True)
            if not (line[: line.find(" ") + 1] in exact_fs or (pfx and line.startswith(pfx)))
        ]
        fs_path.write_text("".join(kept))
    fc_path = work / "configs" / f"file_context-{partition}"
    if fc_path.is_file():
        pfx = tuple(prefix_fc)
        kept = [
            line for line in fc_path.read_text().splitlines(True)
            if not (line[: line.find(" ") + 1] in exact_fc or (pfx and line.startswith(pfx)))
        ]
        fc_path.write_text("".join(kept))

if removed_sos:
    etc_dir = work / "system/system/etc"
    if etc_dir.is_dir():
        pat = re.compile("|".join(re.escape(so) for so in sorted(removed_sos)))
        for pub in sorted(etc_dir.glob("public.libraries*.txt")):
            lines = pub.read_text().splitlines(True)
            filtered = [line for line in lines if not pat.search(line)]
            if len(filtered) != len(lines):
                pub.write_text("".join(filtered))
PY
