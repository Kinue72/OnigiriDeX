#!/usr/bin/env bash

set -eo pipefail

IMAGES_ONLY=false
if [ "${1:-}" = "--images-only" ]; then
    IMAGES_ONLY=true
    shift
fi
[ "$#" -eq 0 ] || { echo "Usage: build_odin [--images-only]" >&2; exit 1; }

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

# release.sh and make_ota.sh read the model from this name. Derive the date from
# ROM_BUILD_TIMESTAMP so build (--images-only) and odin_ap produce identical names across midnight.
BUILD_DATE="$(date -u -d "@${ROM_BUILD_TIMESTAMP:-$(date +%s)}" +%Y%m%d)"
OUTPUT="$OUT_DIR/Onigiri_AP_${TARGET_MODEL}_${TARGET_FIRMWARE_VERSION%%/*}_${ROM_VERSION}_${BUILD_DATE}.tar.md5"
if ! $IMAGES_ONLY && [ -e "$OUTPUT" ]; then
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

# Check if our patched mkfs.erofs supports --reuse-from (and --reuse-trust-list for skipping
# 12 GB re-reads on files proven reflink-identical to stock firmware).
REUSE_DIR=""
HAS_TRUST=false
if python3 -c 'import shutil, sys; p = shutil.which("mkfs.erofs"); sys.exit(0 if p and b"reuse-from\0" in open(p, "rb").read() else 1)'; then
    if python3 -c 'import shutil, sys; p = shutil.which("mkfs.erofs"); sys.exit(0 if p and b"reuse-trust-list\0" in open(p, "rb").read() else 1)'; then
        HAS_TRUST=true
    fi
    if [ -n "${ONIGIRI_REUSE_IMAGES_DIR:-}" ] && [ -d "$ONIGIRI_REUSE_IMAGES_DIR" ]; then
        REUSE_DIR="$ONIGIRI_REUSE_IMAGES_DIR"
    else
        # Local builds: pick the most recent unpacked images for this model.
        for CANDIDATE in "$OUT_DIR/images/Onigiri_AP_${TARGET_MODEL}_"* "$OUT_DIR/images/${TARGET_MODEL}_"* "$OUT_DIR/images"/*; do
            if [ -f "$CANDIDATE/system.img" ]; then
                BASE="$(basename "$CANDIDATE")"
                if [[ "$BASE" == *"$TARGET_MODEL"* ]] || { [ "$TARGET_MODEL" = SM-F731B ] && [[ "$BASE" != *SM-* ]]; }; then
                    REUSE_DIR="$CANDIDATE"
                    break
                fi
            fi
        done
    fi
fi

SOURCE_FW_DIR="$FW_DIR/${SOURCE_FIRMWARE/\//_}"

# CI sets both (release.yml). A local build names the stock files by their version, sizes and
# change times (which cp -p can't put back), so an out/fw that was edited or extracted again
# doesn't match older trust lists.
LOCAL_TRUST=false
if [ -z "${ONIGIRI_FWHASH:-}" ]; then
    LOCAL_TRUST=true
    ONIGIRI_EROFS_TRUST_DIR="$OUT_DIR/cache/erofs-trust"
    ONIGIRI_FWHASH="$({ cat "$SOURCE_FW_DIR/.extracted"
        cd "$SOURCE_FW_DIR" && find system product system_ext -type f -printf '%p %s %C@\n' | LC_ALL=C sort; } | sha256sum | cut -c1-16)"
fi

# TRUST_LIST <partition> <images folder>: the list of stock files known to be in that image.
TRUST_LIST()
{
    echo "$ONIGIRI_EROFS_TRUST_DIR/erofs-trust-$({ echo "$ONIGIRI_FWHASH"; cat "$2/$1.img.blocks"; } | sha256sum | cut -c1-16).txt"
}

# RECORD_TRUST <images folder>: the images just built hold the work dir's files, so each one that
# still shares its blocks with the stock file is the stock file. The next build takes those from
# the image without compressing or reading them.
RECORD_TRUST()
{
    local PARTITION LIST
    $LOCAL_TRUST && $HAS_TRUST || return 0
    mkdir -p "$ONIGIRI_EROFS_TRUST_DIR"
    find "$ONIGIRI_EROFS_TRUST_DIR" -type f -mtime +14 -delete
    for PARTITION in system product system_ext; do
        LIST="$(TRUST_LIST "$PARTITION" "$1")"
        find "$WORK_DIR/$PARTITION" -type f -printf '%P\n' > "$STAGE/$PARTITION.files"
        python3 "$SRC_DIR/scripts/erofs_trust.py" filter "$SOURCE_FW_DIR/$PARTITION" "$WORK_DIR/$PARTITION" \
            "$STAGE/$PARTITION.files" "$LIST.new" > /dev/null
        mv "$LIST.new" "$LIST"
    done
}

for PARTITION in system product system_ext vendor odm vendor_dlkm system_dlkm; do
    if [ "$PARTITION" = vendor ] && [ -n "${ONIGIRI_CACHED_VENDOR_IMG:-}" ] && [ -f "$ONIGIRI_CACHED_VENDOR_IMG" ]; then
        LOG "- Using cached Flip5 Odin partition vendor"
        cp --reflink=auto "$ONIGIRI_CACHED_VENDOR_IMG" "$STAGE/vendor.img"
        if [ -f "${ONIGIRI_CACHED_VENDOR_IMG}.blocks" ]; then
            cp --reflink=auto "${ONIGIRI_CACHED_VENDOR_IMG}.blocks" "$STAGE/vendor.img.blocks"
        fi
    else
        LOG "- Building Flip5 Odin partition $PARTITION"
        MOUNT_POINT="$PARTITION"
        [ "$PARTITION" != system ] || MOUNT_POINT="/"
        REUSE_ARGS=""
        TRUST_OUT=""
        TRUST_FW_DIR=""
        if [ -n "$REUSE_DIR" ] && [ -f "$REUSE_DIR/$PARTITION.img" ]; then
            REUSE_ARGS="--reuse-from \"$REUSE_DIR/$PARTITION.img\""
            if $HAS_TRUST && [ -n "${ONIGIRI_EROFS_TRUST_DIR:-}" ] && [ -n "${ONIGIRI_FWHASH:-}" ] &&
                    [ -f "$REUSE_DIR/$PARTITION.img.blocks" ]; then
                case "$PARTITION" in
                    system|product|system_ext)
                        TRUST_FW_DIR="$SOURCE_FW_DIR/$PARTITION"
                        if [ -d "$TRUST_FW_DIR" ]; then
                            mkdir -p "$ONIGIRI_EROFS_TRUST_DIR"
                            TRUST_CACHE="$(TRUST_LIST "$PARTITION" "$REUSE_DIR")"
                            if [ -f "$TRUST_CACHE" ]; then
                                TRUST_STATS="$(python3 "$SRC_DIR/scripts/erofs_trust.py" filter "$TRUST_FW_DIR" "$WORK_DIR/$PARTITION" "$TRUST_CACHE" "$STAGE/$PARTITION.trust")"
                                LOG "- EROFS trust list ($PARTITION): $TRUST_STATS untouched stock files"
                                REUSE_ARGS+=" --reuse-trust-list \"$STAGE/$PARTITION.trust\""
                            else
                                REUSE_ARGS+=" --reuse-verified-out \"$STAGE/$PARTITION.verified\""
                                TRUST_OUT="$TRUST_CACHE"
                            fi
                        fi
                        ;;
                esac
            fi
        fi
        # 16 KiB clusters: One UI 9 is 1 GB larger, and with 4 KiB ones super.img.lz4 nearly reaches
        # odin_package.py's 8 GiB limit. They take 5% (300 MB) off system.
        # A fixed time and UUID (a random one would make every build's images differ even when no
        # file did) keep unchanged partitions byte-identical across builds, and so out of OTAs.
        EVAL "mkfs.erofs -z \"lz4hc,9\" -b \"4096\" -C \"16384\" $REUSE_ARGS --mount-point \"$MOUNT_POINT\" \
            --fs-config-file \"$WORK_DIR/configs/fs_config-$PARTITION\" \
            --file-contexts \"$WORK_DIR/configs/file_context-$PARTITION\" -T \"1640995200\" \
            -U \"$(python3 -c 'import sys, uuid; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1]))' "$MOUNT_POINT")\" \
            \"$STAGE/$PARTITION.img\" \"$WORK_DIR/$PARTITION\""
        if [ -n "$TRUST_OUT" ] && [ -f "$STAGE/$PARTITION.verified" ]; then
            TRUST_STATS="$(python3 "$SRC_DIR/scripts/erofs_trust.py" filter "$TRUST_FW_DIR" "$WORK_DIR/$PARTITION" "$STAGE/$PARTITION.verified" "$TRUST_OUT.new")"
            mv "$TRUST_OUT.new" "$TRUST_OUT"
            basename "$TRUST_OUT" >> "$ONIGIRI_EROFS_TRUST_DIR/.new"
            LOG "- Recorded EROFS trust list ($PARTITION): $TRUST_STATS stock files"
        fi
    fi
    SIZE="$(stat -c '%s' "$STAGE/$PARTITION.img")"
    OCCUPIED=$((OCCUPIED + SIZE))
    SUPER_COMMAND+=(--partition "$PARTITION:readonly:$SIZE:$TARGET_SUPER_GROUP_NAME")
done

if [ "$OCCUPIED" -gt "$TARGET_SUPER_GROUP_SIZE" ]; then
    LOGE "OS size exceeds the Flip5 dynamic partition group"
    exit 1
fi

# Record exact SHA-256 of every partition and boot image in parallel so async Odin AP builds can
# prove 100% byte-for-byte identity with the images used to generate the OTA. Only CI's two jobs
# compare them: a local AP is checked against the images by odin_package.py anyway.
if $IMAGES_ONLY || [ -n "${ONIGIRI_VERIFY_IMAGE_HASHES:-}" ]; then
python3 - "$STAGE" "$WORK_DIR/kernel" "$STAGE/image-hashes.sha256" << 'PY'
import concurrent.futures
import hashlib
import os
import sys
from pathlib import Path

stage, kernel, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
items = (
    [(f"{p}.img", stage / f"{p}.img") for p in ("system", "product", "system_ext", "vendor", "odm", "vendor_dlkm", "system_dlkm")]
    + [(f"{b}.img", kernel / f"{b}.img") for b in ("boot", "init_boot", "vendor_boot", "dtbo", "vbmeta", "recovery")]
)

def digest(item):
    name, path = item
    with path.open("rb") as f:
        return f"{hashlib.file_digest(f, 'sha256').hexdigest()}  {name}\n"

with concurrent.futures.ThreadPoolExecutor(min(len(items), os.cpu_count() or 4)) as pool:
    lines = list(pool.map(digest, items))
out.write_text("".join(lines))
PY
fi

if [ -n "${ONIGIRI_VERIFY_IMAGE_HASHES:-}" ]; then
    if [ ! -f "$ONIGIRI_VERIFY_IMAGE_HASHES" ]; then
        LOGE "Expected image hash manifest not found: $ONIGIRI_VERIFY_IMAGE_HASHES"
        exit 1
    fi
    if ! diff -u "$ONIGIRI_VERIFY_IMAGE_HASHES" "$STAGE/image-hashes.sha256" >&2; then
        LOGE "Odin AP images differ from the OTA build images: refusing to attach mismatched AP."
        exit 1
    fi
    LOG "- Verified all 13 partition/boot images match OTA build byte-for-byte"
fi

if $IMAGES_ONLY; then
    python3 "$SRC_DIR/scripts/sparse_image.py" hash-blocks \
        "$STAGE"/{system,product,system_ext,vendor,odm,vendor_dlkm,system_dlkm}.img
    rm -rf "$OUT_DIR/images/Onigiri_AP_${TARGET_MODEL}_"*
    IMAGES="$OUT_DIR/images/$(basename "$OUTPUT")"
    mkdir -p "$IMAGES"
    for PARTITION in system product system_ext vendor odm vendor_dlkm system_dlkm; do
        mv "$STAGE/$PARTITION.img" "$STAGE/$PARTITION.img.blocks" "$IMAGES/"
    done
    if [ -n "${ONIGIRI_VENDOR_CACHE_OUT:-}" ] && [ -f "$IMAGES/vendor.img" ]; then
        mkdir -p "$(dirname "$ONIGIRI_VENDOR_CACHE_OUT")"
        cp --reflink=auto "$IMAGES/vendor.img" "$ONIGIRI_VENDOR_CACHE_OUT"
        cp --reflink=auto "$IMAGES/vendor.img.blocks" "${ONIGIRI_VENDOR_CACHE_OUT}.blocks"
    fi
    for IMAGE in boot init_boot vendor_boot dtbo vbmeta recovery; do
        cp --reflink=auto "$WORK_DIR/kernel/$IMAGE.img" "$IMAGES/"
    done
    cp "$STAGE/image-hashes.sha256" "$IMAGES/image-hashes.sha256"
    cp "$STAGE/image-hashes.sha256" "$OUT_DIR/image-hashes.sha256"
    echo "images-only" > "$IMAGES/package.md5"
    printf '%s\n' "$OUTPUT" > "$OUT_DIR/.last_ap_path"
    LOG "- Flip5 partition images ready: $IMAGES"
    exit 0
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
if [ -n "${ONIGIRI_VENDOR_CACHE_OUT:-}" ] && [ -f "$IMAGES/vendor.img" ]; then
    mkdir -p "$(dirname "$ONIGIRI_VENDOR_CACHE_OUT")"
    cp --reflink=auto "$IMAGES/vendor.img" "$ONIGIRI_VENDOR_CACHE_OUT"
    cp --reflink=auto "$IMAGES/vendor.img.blocks" "${ONIGIRI_VENDOR_CACHE_OUT}.blocks"
fi
for IMAGE in boot init_boot vendor_boot dtbo vbmeta recovery; do
    cp --reflink=auto "$WORK_DIR/kernel/$IMAGE.img" "$IMAGES/"
done
mv "$STAGE/package.md5" "$IMAGES/"
RECORD_TRUST "$IMAGES"

LOG "- Odin AP package created: $OUTPUT"

# At 8.5 GB each they fill a disk in days. Two stay for each model: this one and the one before
# it, which is likely what the phone runs and so what a test OTA starts from. Released APs have
# their own link in out/releases.
KEEP="${ONIGIRI_KEEP_APS:-2}"
if ! [[ "$KEEP" =~ ^[1-9][0-9]*$ ]]; then
    LOGW "ONIGIRI_KEEP_APS is not a number above 0: older APs stay"
    exit 0
fi
while IFS= read -r OLD; do
    LOG "- Removing older AP: $OLD"
    rm -f "$OLD"
done < <(find "$OUT_DIR" -maxdepth 1 -type f -name "Onigiri_AP_${TARGET_MODEL}_*.tar.md5" -printf '%T@ %p\n' |
    sort -rn | tail -n "+$((KEEP + 1))" | cut -d " " -f 2-)
