#!/usr/bin/env python3

import argparse
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read_values(path):
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or (key in values and values[key] != value):
            raise ValueError(f"Invalid or duplicate property in {path.name}: {key}")
        values[key] = value
    return values


def verify_system(folder, spec):
    """The model's newer firmware, of which extract_fw.sh keeps only system and product."""
    system = read_values(folder / "system/system/build.prop")
    for key, value in (
        ("ro.product.system.model", spec["model"]),
        ("ro.build.version.incremental", spec["version"].split("/")[0]),
        ("ro.build.version.sdk", str(spec["sdk"])),
    ):
        if system.get(key) != value:
            raise ValueError(f"System firmware mismatch: {key} is {system.get(key)!r}, expected {value}")
    product = read_values(folder / "product/etc/build.prop")
    if product.get("ro.product.build.version.incremental") != spec["version"].split("/")[0]:
        raise ValueError("System firmware mismatch: product is from another build")
    for partition in ("system", "product"):
        for path in (folder / partition, folder / f"fs_config-{partition}", folder / f"file_context-{partition}"):
            if not path.exists():
                raise ValueError(f"Missing from the system firmware: {path.name}")


def verify_firmware(folder, spec):
    system = read_values(folder / "system/system/build.prop")
    vendor = read_values(folder / "vendor/build.prop")
    expected = (
        (vendor, "ro.product.vendor.model", spec["model"], "model"),
        (vendor, "ro.product.vendor.device", spec["device"], "device"),
        (system, "ro.build.version.incremental", spec["version"].split("/")[0], "version"),
        (system, "ro.build.version.sdk", str(spec["sdk"]), "SDK"),
    )
    for properties, key, value, description in expected:
        if properties.get(key) != value:
            raise ValueError(f"Firmware {description} mismatch: expected {value}, found {properties.get(key)!r}")

    metadata = read_values(folder / "os_partitions_metadata.txt")
    group = metadata.get("super_partition_group", "")
    if not re.fullmatch(r"[A-Za-z0-9_]+", group):
        raise ValueError("Invalid super partition geometry: group name")
    try:
        size = int(metadata["super_partition_size"])
        group_size = int(metadata[f"super_{group}_group_size"])
    except (KeyError, ValueError) as error:
        raise ValueError("Invalid super partition geometry: missing size") from error
    if not 0 < group_size < size:
        raise ValueError("Invalid super partition geometry: group exceeds partition")

    slim_marker = folder / ".slim"
    slim_role = slim_marker.read_text().strip() if slim_marker.is_file() else ""

    partitions = metadata.get(f"super_{group}_partition_list", "").split()
    required_dirs = (
        ("system", "product", "system_ext") if slim_role == "donor"
        else ("odm", "vendor") if slim_role == "target"
        else ("system", "vendor", "product", "odm", "system_ext")
    )
    for partition in ("system", "vendor", "product", "odm", "system_ext"):
        if partition not in partitions:
            raise ValueError(f"Missing extracted partition: {partition}")
        if partition in required_dirs and not (folder / partition).is_dir():
            raise ValueError(f"Missing extracted partition: {partition}")
        if metadata.get(f"{partition}_file_system") not in ("erofs", "ext4", "f2fs"):
            raise ValueError(f"Missing or unsupported {partition} filesystem metadata")
        for prefix in ("fs_config", "file_context"):
            path = folder / f"{prefix}-{partition}"
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f"Missing {partition} metadata: {path.name}")

    if slim_role != "donor":
        boot = folder / "kernel/boot.img"
        if not boot.is_file() or not boot.stat().st_size:
            raise ValueError("Missing target kernel image: boot.img")


def main():
    entries = json.loads((ROOT / "onigiri/configs/firmware.json").read_text())
    specs = {f"{spec['model']}/{spec['csc']}": spec for spec in (*entries["targets"].values(), entries["donor"])}
    specs |= {f"{spec['model']}/{spec['csc']}-system": {**spec, **spec["system"]}
              for spec in entries["targets"].values() if "system" in spec}
    parser = argparse.ArgumentParser(description="Verify original firmware identity and partition metadata")
    parser.add_argument("firmware", choices=specs)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        (verify_system if args.firmware.endswith("-system") else verify_firmware)(args.folder, specs[args.firmware])
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Verified original firmware: {args.firmware}")


if __name__ == "__main__":
    main()
