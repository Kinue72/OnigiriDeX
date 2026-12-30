#!/usr/bin/env bash
# Usage: make_ota <installed AP .tar.md5> <new AP .tar.md5> <output .zip>
#        make_ota --full <new AP .tar.md5> <output .zip>
#        make_ota --unpack <AP .tar.md5>
#
# Builds a signed incremental OTA between two Onigiri Odin packages of one Flip5 model with the
# generator Samsung ships in that model's firmware (extract_fw puts it in out/fw/<model>_<csc>/fota).
# Between two builds with little in common (another One UI) that would take hours and save next to
# nothing: it makes none and exits with status 3. --full makes the package for that case, which
# holds the whole new build (about 7 GB) and installs over any build of the model.
# The model comes from the new AP's name (Onigiri_AP_<model>_...) and both APs' vendor must be that
# model's. Phones only fetch the package named for their own build; recovery also checks every
# block the package reads against that build before it writes anything (blocks it doesn't read go
# unchecked). Needs ~20 GB free under out/tmp, plus 9 GB per AP that has to be unpacked.
#
# It works on an AP's images, unpacked in out/images/<AP file name> (scripts/odin_package.py).
# build_odin.sh leaves those of the AP it built, and --unpack makes them for another one: from
# the file, or from standard input when there is no such file, so a download doesn't have to be
# kept (scripts/release.sh --previous, while the new AP is still building). An AP whose images
# are there doesn't have to be: only its name is used then. The images are used only for the AP
# whose checksum they were saved with; the installed AP's are removed at the end.

set -eo pipefail

PARTITIONS=(system vendor product system_ext odm vendor_dlkm system_dlkm)
# Recovery is only ever flashed with Odin.
BOOT_IMAGES=(boot init_boot vendor_boot dtbo vbmeta)

# PACKAGE_MD5 <AP>: the checksum line Odin packages end with. A tar ends with at least 1024 zero
# bytes, so nothing else is in the last 1024 (further back there can be image data).
PACKAGE_MD5()
{
    tail -c 1024 "$1" | tr -d '\0'
}

# UNPACK <AP or its name>: its images in out/images/<name>, unless they are there already (with
# the boot images: what an older make_ota.sh left there has the partitions only).
UNPACK()
{
    local IMAGES="$OUT_DIR/images/$(basename "$1")"
    if [ -f "$IMAGES/package.md5" ] && [ -f "$IMAGES/boot.img" ] && { [ ! -f "$1" ] || [ "$(PACKAGE_MD5 "$1")" = "$(cat "$IMAGES/package.md5")" ]; }; then
        return 0
    fi
    rm -rf "$IMAGES"
    if [ -f "$1" ]; then
        python3 "$SRC_DIR/scripts/odin_package.py" unpack "$IMAGES" "$1"
    else
        python3 "$SRC_DIR/scripts/odin_package.py" unpack "$IMAGES"
    fi
}

if [ "${1:-}" = --unpack ] && [ "$#" -eq 2 ]; then
    UNPACK "$2"
    exit 0
fi

[ "$#" -eq 3 ] || { sed -n '2,4s/^# //p' "$0" >&2; exit 1; }
FULL=false
SOURCE=""
if [ "$1" = --full ]; then FULL=true; else SOURCE="$(realpath -m "$1")"; fi
TARGET="$(realpath -m "$2")"
OUTPUT="$(realpath "$3")"
MODEL="$(basename "$TARGET" | sed -n 's/^Onigiri_AP_\(SM-[A-Z0-9]*\)_.*/\1/p')"
CSC="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["targets"][sys.argv[2]]["csc"])' \
    "$SRC_DIR/onigiri/configs/firmware.json" "$MODEL")" || {
    echo "$(basename "$TARGET") isn't named Onigiri_AP_<model>_... for a model in firmware.json" >&2
    exit 1
}
FOTA="$FW_DIR/${MODEL}_$CSC/fota"
if [ ! -x "$FOTA/OTA/tools/ota_from_target_files" ]; then
    echo "Samsung's OTA tools are missing: re-extract the target firmware with \"extract_fw --force\"" >&2
    exit 1
fi

mkdir -p "$OUT_DIR/tmp"
WORK="$(mktemp -d "$OUT_DIR/tmp/ota.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# TARGET_FILES <AP> <dir>: the target-files layout ota_from_target_files reads, around an AP's
# images.
TARGET_FILES()
{
    local TF="$2"
    local IMAGES="$OUT_DIR/images/$(basename "$1")"
    local IMAGE PARTITION PROP
    UNPACK "$1"
    mkdir -p "$TF/IMAGES" "$TF/META" "$TF/OTA/bin" "$TF/RECOVERY/RAMDISK/system/etc"
    for IMAGE in "${BOOT_IMAGES[@]}"; do
        ln -s "$IMAGES/$IMAGE.img" "$TF/IMAGES/"
    done
    for PARTITION in "${PARTITIONS[@]}"; do
        mkdir "$TF/${PARTITION^^}"
        case "$PARTITION" in
            system) PROP=/system/build.prop ;;
            vendor) PROP=/build.prop ;;
            *) PROP=/etc/build.prop ;;
        esac
        dump.erofs --cat --path="$PROP" "$IMAGES/$PARTITION.img" > "$TF/${PARTITION^^}/build.prop"
    done
    cp "$FOTA/META/misc_info.txt" "$FOTA/META/dynamic_partitions_info.txt" "$TF/META/"
    cp "$FOTA/RECOVERY/RAMDISK/system/etc/recovery.fstab" "$TF/RECOVERY/RAMDISK/system/etc/"
    cp "$FOTA/OTA/bin/updater" "$TF/OTA/bin/"
}

BUILDS=(target)
if ! $FULL; then
    BUILDS=(source target)
    echo "- Unpacking $(basename "$SOURCE")"
    TARGET_FILES "$SOURCE" "$WORK/source"
fi
echo "- Unpacking $(basename "$TARGET")"
TARGET_FILES "$TARGET" "$WORK/target"
for TF in "${BUILDS[@]}"; do
    FOUND="$(sed -n 's/^ro.product.vendor.model=//p' "$WORK/$TF/VENDOR/build.prop")"
    [ "$FOUND" = "$MODEL" ] || { echo "The $TF AP is a $FOUND build, not $MODEL" >&2; exit 1; }
done

# Recovery can't write vbmeta. It is Samsung's, so it only changes with the Flip5 firmware.
if ! $FULL && ! cmp -s "$WORK"/{source,target}/IMAGES/vbmeta.img; then
    echo "vbmeta changed: this build can only be flashed with Odin" >&2
    exit 1
fi

# Without block maps the generator diffs each image block by block at the same offsets, so data
# that only moved (behind a new or grown file) would ship again in full. The maps name the
# unchanged runs, and it only reads the maps of sparse images.
# MATCH <partition>
MATCH()
{
    local SOURCE_IMAGE="$OUT_DIR/images/$(basename "$SOURCE")/$1.img"
    local TARGET_IMAGE="$OUT_DIR/images/$(basename "$TARGET")/$1.img"
    local MATCHED
    if $FULL; then
        # One run over the whole image: everything ships, in order.
        echo "$1|0-$(($(stat -c %s "$TARGET_IMAGE") / 4096 - 1))" > "$WORK/target/IMAGES/$1.map"
        python3 "$SRC_DIR/scripts/sparse_image.py" wrap "$TARGET_IMAGE" "$WORK/sparse/target-$1.img"
        return 0
    fi
    if [ "$(stat -c %s "$SOURCE_IMAGE")" = "$(stat -c %s "$TARGET_IMAGE")" ] &&
            [ -f "$SOURCE_IMAGE.blocks" ] && [ -f "$TARGET_IMAGE.blocks" ] &&
            cmp -s "$SOURCE_IMAGE.blocks" "$TARGET_IMAGE.blocks"; then
        echo "$1" > "$WORK/sparse/identical-$1"
    fi
    MATCHED="$(python3 "$SRC_DIR/scripts/ota_blockmap.py" "$SOURCE_IMAGE" "$TARGET_IMAGE" \
        "$WORK"/{source,target}/IMAGES/"$1".map)"
    python3 "$SRC_DIR/scripts/sparse_image.py" wrap "$SOURCE_IMAGE" "$WORK/sparse/source-$1.img"
    python3 "$SRC_DIR/scripts/sparse_image.py" wrap "$TARGET_IMAGE" "$WORK/sparse/target-$1.img"
    echo "- Matching $1: $MATCHED"
    echo "${MATCHED%% *} $(($(stat -c %s "$TARGET_IMAGE") >> 20))" > "$WORK/sparse/unchanged-$1"
}
mkdir "$WORK/sparse"
MATCHING=()
for PARTITION in "${PARTITIONS[@]}"; do
    MATCH "$PARTITION" &
    MATCHING+=("$!")
done
for PID in "${MATCHING[@]}"; do
    wait "$PID"
done
if ! $FULL && awk '{ same += $1; all += $2 } END { exit !(same < all / 2) }' "$WORK"/sparse/unchanged-*; then
    echo "- Most of the new build is new data: no incremental OTA"
    rm -rf "${OUT_DIR:?}/images/$(basename "${SOURCE:?}")"
    exit 3
fi
IDENTICAL_PARTITIONS="$(cat "$WORK"/sparse/identical-* 2> /dev/null | xargs || true)"
# The generator only makes a full package of a build that puts Samsung's recovery back at boot
# (Onigiri doesn't); it just looks for the file.
$FULL && : > "$WORK/target/VENDOR/recovery-from-boot.p" && : > "$WORK/target/SYSTEM/recovery-from-boot.p"
# The generator takes target-files as zips and unpacks them again: the images go in as links,
# not 9 GB four times over.
for TF in "${BUILDS[@]}"; do
    for PARTITION in "${PARTITIONS[@]}"; do
        ln -s "$WORK/sparse/$TF-$PARTITION.img" "$WORK/$TF/IMAGES/$PARTITION.img"
    done
    (cd "$WORK/$TF" && zip -q -0 -r --symlinks "$WORK/$TF.zip" .)
done

# The generator expects an AOSP host-tools layout.
mkdir -p "$WORK/host/framework"
ln -s "$FOTA/OTA/tools" "$WORK/host/bin"
ln -s "$FOTA/OTA/tools" "$WORK/host/lib64"
ln -s "$FOTA/OTA/tools/signapk.jar" "$WORK/host/framework/signapk.jar"

echo "- Generating $(basename "$OUTPUT")"
INCREMENTAL=()
$FULL || INCREMENTAL=(-i "$WORK/source.zip")
# No VINTF metadata in these target-files; both builds share Samsung's vendor anyway.
ONIGIRI_IDENTICAL_PARTITIONS="$IDENTICAL_PARTITIONS" ONIGIRI_MODEL="$MODEL" \
    PATH="$FOTA/OTA/tools:$PATH" LD_LIBRARY_PATH="$FOTA/OTA/tools" TMPDIR="$WORK" \
    ota_from_target_files --skip_compatibility_check -p "$WORK/host" \
    -s "$SRC_DIR/scripts/ota_releasetools.py" -k "$SRC_DIR/security/onigiri_ota" \
    "${INCREMENTAL[@]}" "$WORK/target.zip" "$OUTPUT" > "$WORK/ota.log" 2>&1 || {
        tail -n 40 "$WORK/ota.log" >&2
        exit 1
    }
# The new AP's images stay for the next build_odin, which takes unchanged files from them.
$FULL || rm -rf "$OUT_DIR/images/$(basename "$SOURCE")"
echo "- OTA package created: $OUTPUT ($(du -h "$OUTPUT" | cut -f 1))"
