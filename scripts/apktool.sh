#!/usr/bin/env bash

source "$SRC_DIR/scripts/utils/build_utils.sh" || exit 1
CHECK_BUILD_DEPENDENCIES || exit 1

FRAMEWORK_DIR="$TOOLS_DIR/apktool/framework"
FRAMEWORK_TAG="$(GET_PROP "system" "ro.build.version.incremental")"
# apktool keeps its temporary files in Java's temp folder, whatever TMPDIR says, and leaves
# them there: 2.6 GB over a day of builds, in a /tmp that is often RAM. They go next to the
# decoded files instead, where make_rom.sh removes them.
APKTOOL_TMP="$APKTOOL_DIR-tmp"
mkdir -p "$APKTOOL_TMP"
# Decoding a file and building a decoded folder give the same result every time, so both are
# kept under a hash of what goes in: a build only decodes files it hasn't seen and only rebuilds
# the APKs and JARs whose patches changed. make_rom.sh drops what no build has used for a while.
CACHE_DIR="$OUT_DIR/cache/apktool"
mkdir -p "$CACHE_DIR"

FORCE=false
PARTITION=""
FILE=""

INPUT_FILE=""
OUTPUT_PATH=""

# Bump only when decode/build flags or output layout change in this script.
APKTOOL_CACHE_VERSION="v1"

# CACHE_KEY <text> <file>...: a hash of the text and the files' contents. The cache format version,
# apktool and the framework it resolves resources against are always part of it. The framework
# counts by what is in it: apktool stamps the file with the time it was installed, so on a machine
# that installs it again (every CI build) the file itself would never match.
CACHE_KEY()
{
    local TEXT="$1"
    local INPUT FRAMEWORK FW_HASH_FILE
    shift
    set -- "$@" "$TOOLS_DIR/bin/apktool.jar"
    for INPUT in "$@"; do
        if [ ! -f "$INPUT" ]; then
            LOGE "File not found: ${INPUT//$SRC_DIR\//}"
            return 1
        fi
    done
    FW_HASH_FILE="$APKTOOL_TMP/framework-$FRAMEWORK_TAG.hash"
    if [ -f "$FW_HASH_FILE" ]; then
        FRAMEWORK="$(cat "$FW_HASH_FILE")"
    else
        FRAMEWORK="$(python3 -c 'import sys, zipfile
print(sorted((entry.filename, entry.CRC, entry.file_size) for entry in zipfile.ZipFile(sys.argv[1]).infolist()))' \
            "$FRAMEWORK_DIR/1-$FRAMEWORK_TAG.apk")" || return 1
        printf '%s\n' "$FRAMEWORK" > "$FW_HASH_FILE.$$" && mv -f "$FW_HASH_FILE.$$" "$FW_HASH_FILE"
    fi
    { echo "$APKTOOL_CACHE_VERSION"; echo "$TEXT"; echo "$FRAMEWORK"; sha256sum "$@" | cut -d " " -f 1; } | sha256sum | cut -c1-40
}

BUILD()
{
    if [ ! -d "$OUTPUT_PATH" ]; then
        LOGE "Folder not found: ${OUTPUT_PATH//$SRC_DIR\//}"
        exit 1
    fi

    local FILE_NAME DECODED CACHED
    FILE_NAME="$(basename "$INPUT_FILE")"
    DECODED="$(python3 "$SRC_DIR/scripts/tree_hash.py" "$OUTPUT_PATH" build dist)" || exit 1
    CACHED="$CACHE_DIR/built-$(CACHE_KEY "$FILE_NAME $DECODED" "$TOOLS_DIR/bin/signapk.jar" "$TOOLS_DIR/bin/zipalign" \
        "$SRC_DIR/security/onigiri_platform.x509.pem")" || exit 1
    mkdir -p "$(dirname "$INPUT_FILE")"
    if [ -f "$CACHED" ]; then
        LOG "- Building ${INPUT_FILE//$WORK_DIR/} (unchanged, from the cache)"
        touch "$CACHED"
        cp --reflink=auto "$CACHED" "$INPUT_FILE" || exit 1
    else
        BUILD_FILE "$FILE_NAME"
        { cp --reflink=auto "$OUTPUT_PATH/dist/$FILE_NAME" "$CACHED.$$" && mv -f "$CACHED.$$" "$CACHED"; } ||
            rm -f "$CACHED.$$"
        mv -f "$OUTPUT_PATH/dist/$FILE_NAME" "$INPUT_FILE" || exit 1
        rm -rf "$OUTPUT_PATH/build" && rm -rf "$OUTPUT_PATH/dist"
    fi

    if [ -f "$OUTPUT_PATH.recipe" ]; then
        local RECIPE_CACHED
        RECIPE_CACHED="$CACHE_DIR/recipe-$(cat "$OUTPUT_PATH.recipe")"
        { cp --reflink=auto "$INPUT_FILE" "$RECIPE_CACHED.$$" && mv -f "$RECIPE_CACHED.$$" "$RECIPE_CACHED"; } ||
            rm -f "$RECIPE_CACHED.$$"
        touch "$RECIPE_CACHED" 2> /dev/null || true
        rm -f "$OUTPUT_PATH.recipe"
    fi

    if [ -d "${INPUT_FILE%/*}/oat" ]; then
        DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/oat" || exit 1
    fi
    if [ -f "${INPUT_FILE%/*}/$FILE_NAME.prof" ]; then
        DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/$FILE_NAME.prof" || exit 1
    fi
    if [ -f "${INPUT_FILE%/*}/$FILE_NAME.bprof" ]; then
        DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/$FILE_NAME.bprof" || exit 1
    fi
}

# BUILD_FILE <file name>: the decoded folder as dist/<file name>, signed (APK) or aligned (JAR).
BUILD_FILE()
{
    local FILE_NAME="$1"

    LOG "- Building ${INPUT_FILE//$WORK_DIR/}"

    mkdir -p "$OUTPUT_PATH/build/apk"
    cp -a "$OUTPUT_PATH/original/META-INF" "$OUTPUT_PATH/build/apk/META-INF"

    EVAL "apktool \"-JDjava.io.tmpdir=$APKTOOL_TMP\" b -j \"$(nproc)\" -p \"$FRAMEWORK_DIR\" -srp \"$OUTPUT_PATH\"" || exit 1

    if [[ "$INPUT_FILE" == *".apk" ]]; then
        LOG "- Signing ${INPUT_FILE//$WORK_DIR/}"
        EVAL "signapk \"$SRC_DIR/security/onigiri_platform.x509.pem\" \"$SRC_DIR/security/onigiri_platform.pk8\" \"$OUTPUT_PATH/dist/$FILE_NAME\" \"$OUTPUT_PATH/dist/temp.apk\"" || exit 1
        mv -f "$OUTPUT_PATH/dist/temp.apk" "$OUTPUT_PATH/dist/$FILE_NAME"
    else
        # apktool stamps every entry with the build time and adds the dex files in the order its
        # parallel assemblers finish (signapk resets the time and sorts the entries of APKs). A
        # fixed time and dex order keep an unchanged jar byte-identical across builds, and so out
        # of OTAs.
        python3 - "$OUTPUT_PATH/dist/$FILE_NAME" "$OUTPUT_PATH/dist/fixed" << 'PY' || exit 1
import re
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1]) as source, zipfile.ZipFile(sys.argv[2], "w") as output:
    entries = source.infolist()
    dex = [entry for entry in entries if re.fullmatch(r"classes\d*\.dex", entry.filename)]
    ordered = iter(sorted(dex, key=lambda entry: int(entry.filename[7:-4] or 1)))
    for entry in entries:
        if entry in dex:
            entry = next(ordered)
        data = source.read(entry)
        entry.date_time = (2008, 1, 1, 0, 0, 0)
        output.writestr(entry, data)
PY
        mv -f "$OUTPUT_PATH/dist/fixed" "$OUTPUT_PATH/dist/$FILE_NAME"
        LOG "- Zipaligning ${INPUT_FILE//$WORK_DIR/}"
        EVAL "zipalign -p 4 \"$OUTPUT_PATH/dist/$FILE_NAME\" \"$OUTPUT_PATH/dist/temp\"" || exit 1
        mv -f "$OUTPUT_PATH/dist/temp" "$OUTPUT_PATH/dist/$FILE_NAME"
    fi
}

DECODE()
{
    if [ ! -f "$INPUT_FILE" ]; then
        LOGE "File not found: ${INPUT_FILE//$WORK_DIR/}"
        exit 1
    elif [ -d "$OUTPUT_PATH" ]; then
        if $FORCE; then
            rm -rf "$OUTPUT_PATH"
        else
            LOGE "Output directory already exists (${OUTPUT_PATH//$SRC_DIR\//}). Use --force flag if you want to overwrite it."
            exit 1
        fi
    fi

    if [[ "$(READ_BYTES_AT "$INPUT_FILE" "0" "4")" != "04034b50" ]]; then
        LOGE "File not valid: ${INPUT_FILE//$WORK_DIR/}"
        exit 1
    fi

    # apktool writes the framework's tag and the file's name into apktool.yml, for the build.
    local CACHED
    CACHED="$CACHE_DIR/decoded-$(CACHE_KEY "$FRAMEWORK_TAG $(basename "$INPUT_FILE")" "$INPUT_FILE").tar.zst" || exit 1
    if [ -f "$CACHED" ]; then
        LOG "- Decoding ${INPUT_FILE//$WORK_DIR/} (from the cache)"
        touch "$CACHED"
        mkdir -p "$OUTPUT_PATH"
        EVAL "set -o pipefail; zstd -dc \"$CACHED\" | tar -x -C \"$OUTPUT_PATH\"" || exit 1
        return 0
    fi

    LOG "- Decoding ${INPUT_FILE//$WORK_DIR/}"

    EVAL "apktool \"-JDjava.io.tmpdir=$APKTOOL_TMP\" d --no-debug-info -j \"$(nproc)\" -o \"$OUTPUT_PATH\" -p \"$FRAMEWORK_DIR\" -t \"$FRAMEWORK_TAG\" \"$INPUT_FILE\"" || exit 1

    if [[ "$INPUT_FILE" == *"framework.jar" ]]; then
        if unzip -l "$INPUT_FILE" | grep -q "debian.mime.types"; then
            unzip -q "$INPUT_FILE" "res/*" -d "$OUTPUT_PATH/unknown"
        fi
    fi

    EVAL "set -o pipefail; tar -C \"$OUTPUT_PATH\" -cf - . | zstd -q -T0 -3 -o \"$CACHED.$$\" && mv -f \"$CACHED.$$\" \"$CACHED\"" &&
        touch "$CACHE_DIR/.decoded-dirty" ||
        rm -f "$CACHED.$$"
}

PREPARE_SCRIPT()
{
    if [[ "$#" == 0 ]]; then
        PRINT_USAGE
        exit 1
    fi

    ACTION="$1"
    if [[ "$ACTION" == "install-framework" ]]; then
        return 0
    fi
    if [[ "$ACTION" != "decode" ]] && [[ "$ACTION" != "d" ]] && \
            [[ "$ACTION" != "build" ]] && [[ "$ACTION" != "b" ]]; then
        PRINT_USAGE
        exit 1
    fi

    shift

    if [[ "$1" == "--force" ]] || [[ "$1" == "-f" ]]; then
        FORCE=true
        shift
    fi

    PARTITION="$1"
    if [ ! "$PARTITION" ]; then
        PRINT_USAGE
        exit 1
    elif ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        exit 1
    fi

    shift

    if [ ! "$1" ]; then
        PRINT_USAGE
        exit 1
    fi

    FILE="$1"
    while [[ "${FILE:0:1}" == "/" ]]; do
        FILE="${FILE:1}"
    done

    INPUT_FILE="$WORK_DIR/$PARTITION/$FILE"
    OUTPUT_PATH="$APKTOOL_DIR/$PARTITION/${FILE//system\//}"
}

PRINT_USAGE()
{
    echo "Usage: apktool d[ecode]/b[uild] [options] <partition> <file>" >&2
    echo " -f, --force : Force delete output directory" >&2
}

ACTION=""

PREPARE_SCRIPT "$@"

if [ ! "$FRAMEWORK_TAG" ]; then
    LOGE "Work dir needs to be set up before using this script"
    exit 1
elif [ ! -f "$FRAMEWORK_DIR/1-$FRAMEWORK_TAG.apk" ]; then
    LOGW "framework-res.apk for \"$FRAMEWORK_TAG\" not found, installing"
    EVAL "apktool \"-JDjava.io.tmpdir=$APKTOOL_TMP\" if -p \"$FRAMEWORK_DIR\" -t \"$FRAMEWORK_TAG\" \"$WORK_DIR/system/system/framework/framework-res.apk\"" || exit 1
fi

case "$ACTION" in
    "install-framework")
        ;;
    "d" | "decode")
        DECODE
        ;;
    "b" | "build")
        BUILD
        ;;
esac

exit 0
