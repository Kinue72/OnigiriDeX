#!/usr/bin/env bash

set -eo pipefail

source "$SRC_DIR/scripts/utils/build_utils.sh"
CHECK_BUILD_DEPENDENCIES
"$SRC_DIR/scripts/make_rom.sh"
set -o allexport
source "$OUT_DIR/config.sh"
set +o allexport

[ "$TARGET_CODENAME" = b5q ]
[ "$TARGET_OS_FILE_SYSTEM" = erofs ]
# The super layout is the model's own (the SM-F7310's is 585 MB smaller), checked by
# gen_config_file.sh when it read it from the stock super.
[[ "$TARGET_SUPER_PARTITION_SIZE" =~ ^[0-9]+$ && "$TARGET_SUPER_GROUP_SIZE" =~ ^[0-9]+$ ]]
[ -f "$WORK_DIR/.completed" ]

# release.sh and make_ota.sh read the model from this name.
OUTPUT="$OUT_DIR/Onigiri_AP_${TARGET_MODEL}_${TARGET_FIRMWARE_VERSION%%/*}_${ROM_VERSION}_$(date +%Y%m%d).tar.md5"
if [ -e "$OUTPUT" ]; then
    LOGE "Output already exists: $OUTPUT"
    exit 1
fi

mkdir -p "$OUT_DIR/tmp"
STAGE="$(mktemp -d "$OUT_DIR/tmp/odin.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

SUPER_COMMAND=(lpmake --metadata-size 65536 --super-name super --metadata-slots 2
    --device "super:$TARGET_SUPER_PARTITION_SIZE"
    --group "$TARGET_SUPER_GROUP_NAME:$TARGET_SUPER_GROUP_SIZE"
    --output "$STAGE/super_empty.img")
OCCUPIED=0

for PARTITION in system product system_ext vendor odm vendor_dlkm system_dlkm; do
    LOG "- Building Flip5 Odin partition $PARTITION"
    MOUNT_POINT="$PARTITION"
    [ "$PARTITION" != system ] || MOUNT_POINT="/"
    # A fixed time and UUID (a random one would make every build's images differ even when no
    # file did) keep unchanged partitions byte-identical across builds, and so out of OTAs.
    EVAL "mkfs.erofs -z \"lz4hc,9\" -b \"4096\" --mount-point \"$MOUNT_POINT\" \
        --fs-config-file \"$WORK_DIR/configs/fs_config-$PARTITION\" \
        --file-contexts \"$WORK_DIR/configs/file_context-$PARTITION\" -T \"1640995200\" \
        -U \"$(python3 -c 'import sys, uuid; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1]))' "$MOUNT_POINT")\" \
        \"$STAGE/$PARTITION.img\" \"$WORK_DIR/$PARTITION\""
    SIZE="$(stat -c '%s' "$STAGE/$PARTITION.img")"
    OCCUPIED=$((OCCUPIED + SIZE))
    SUPER_COMMAND+=(--partition "$PARTITION:readonly:$SIZE:$TARGET_SUPER_GROUP_NAME")
done

if [ "$OCCUPIED" -gt "$TARGET_SUPER_GROUP_SIZE" ]; then
    LOGE "OS size exceeds the Flip5 dynamic partition group"
    exit 1
fi

# lpmake only lays super out (given no images it writes just the metadata): the images are put
# in place and compressed straight into the package, which is then read back once, for the Odin
# md5 and the .sha256 file, and to check every image in it, the partitions as the phone will find
# them in super, against the files here (scripts/odin_package.py).
LOG "- Creating and verifying Odin AP archive"
"${SUPER_COMMAND[@]}"
python3 "$SRC_DIR/scripts/odin_package.py" build "$OUTPUT" "$STAGE" "$WORK_DIR/kernel"

# The package was just checked against these images, so make_ota.sh can take them for this AP
# (matched by the checksum at its end), with their block hashes, instead of unpacking 9 GB again.
# Only the model's last build keeps them.
rm -rf "$OUT_DIR/images/Onigiri_AP_${TARGET_MODEL}_"*
IMAGES="$OUT_DIR/images/$(basename "$OUTPUT")"
mkdir -p "$IMAGES"
for PARTITION in system product system_ext vendor odm vendor_dlkm system_dlkm; do
    mv "$STAGE/$PARTITION.img" "$STAGE/$PARTITION.img.blocks" "$IMAGES/"
done
for IMAGE in boot init_boot vendor_boot dtbo vbmeta recovery; do
    cp --reflink=auto "$WORK_DIR/kernel/$IMAGE.img" "$IMAGES/"
done
mv "$STAGE/package.md5" "$IMAGES/"

LOG "- Odin AP package created: $OUTPUT"
