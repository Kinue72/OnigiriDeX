#!/usr/bin/env bash

source "$SRC_DIR/scripts/utils/build_utils.sh" || exit 1
CHECK_BUILD_DEPENDENCIES || exit 1
"$SRC_DIR/scripts/prepare_signing_keys.sh" || exit 1

FORCE=false
BUILD_ROM=false

START_TIME="$(date +%s)"

SOURCE_FIRMWARE_PATH="${SOURCE_FIRMWARE/\//_}"
TARGET_FIRMWARE_PATH="${TARGET_FIRMWARE/\//_}"
TARGET_SYSTEM_FIRMWARE_PATH="${TARGET_SYSTEM_FIRMWARE/\//_}"

GET_WORK_DIR_HASH()
{
    {
        find "$SRC_DIR/onigiri" "$SRC_DIR/prebuilts" "$SRC_DIR/target/$TARGET_CODENAME" -type f -print0
        find "$SRC_DIR/scripts" -type f \( -name '*.sh' -o -name '*.py' \) -print0
        printf '%s\0' "$SRC_DIR/security/onigiri_platform.x509.pem" "$SRC_DIR/security/onigiri_ota.x509.pem"
        if [ -f "$OUT_DIR/target/b5q/kernel/artifacts.json" ]; then
            printf '%s\0' "$OUT_DIR/target/b5q/kernel/artifacts.json"
        fi
        if [ -f "$FW_DIR/SM-S921B_XXV/software/manifest.json" ]; then
            printf '%s\0' "$FW_DIR/SM-S921B_XXV/software/manifest.json"
        fi
    } | \
        sort -z | xargs -0 sha1sum | sha1sum | cut -d " " -f 1
}

PREPARE_SCRIPT()
{
    while [ "$#" != 0 ]; do
        if [[ "$1" == "--force" ]] || [[ "$1" == "-f" ]]; then
            FORCE=true
        else
            if [[ "$1" == "-"* ]]; then
                LOGE "Unknown option: $1"
            fi
            PRINT_USAGE
            exit 1
        fi

        shift
    done
}

PRINT_BUILD_OUTCOME()
{
    local EXIT_CODE="$?"
    local END_TIME
    local ESTIMATED

    END_TIME="$(date +%s)"
    ESTIMATED="$((END_TIME - START_TIME))"

    if [ "$EXIT_CODE" != "0" ]; then
        echo -n -e '\n\033[1;31m'"Build failed "
    else
        echo -n -e '\n\033[1;32m'"Build completed "
    fi
    echo -e "in $((ESTIMATED / 3600))hrs $(((ESTIMATED / 60) % 60))min $((ESTIMATED % 60))sec."'\033[0m\n'
}

PRINT_USAGE()
{
    echo "Usage: make_rom [options]" >&2
    echo " -f, --force : Force ROM build" >&2
}

PREPARE_SCRIPT "$@"

if $FORCE; then
    BUILD_ROM=true
else
    if [ -f "$WORK_DIR/.completed" ]; then
        if [[ "$(cat "$WORK_DIR/.completed")" != "$(GET_WORK_DIR_HASH)" ]]; then
            LOGW "Changes detected in the build environment"
            BUILD_ROM=true
        else
            LOGW "No changes have been detected in the build environment"
            BUILD_ROM=false
        fi
    else
        BUILD_ROM=true
    fi
fi

trap 'PRINT_BUILD_OUTCOME' EXIT
trap 'echo' INT
trap 'exit 143' TERM

if $BUILD_ROM; then
    rm -rf "$APKTOOL_DIR" "$APKTOOL_DIR-tmp"
    [ -f "$WORK_DIR/.completed" ] && rm -f "$WORK_DIR/.completed"

    if [ ! -f "$FW_DIR/$SOURCE_FIRMWARE_PATH/.extracted" ] || [ ! -f "$FW_DIR/$TARGET_FIRMWARE_PATH/.extracted" ] || \
            [ ! -f "$FW_DIR/$TARGET_SYSTEM_FIRMWARE_PATH/.extracted" ]; then
        LOG_STEP_IN true "Extracting required firmwares"
        "$SRC_DIR/scripts/extract_fw.sh" || exit 1
        LOG_STEP_OUT
    fi

    "$SRC_DIR/scripts/internal/gen_config_file.sh" || exit 1
    set -o allexport
    source "$OUT_DIR/config.sh"
    set +o allexport
    if [[ "$TARGET_SUPER_PARTITION_SIZE" == "none" || "$TARGET_OS_FILE_SYSTEM" == "none" ]]; then
        LOGE "Flip5 partition metadata is required before building."
        exit 1
    fi

    LOG_STEP_IN true "Creating work dir"
    "$SRC_DIR/scripts/internal/create_work_dir.sh" || exit 1
    LOG_STEP_OUT

    "$SRC_DIR/scripts/prepare_kernel.sh" || exit 1

    # Modules decode an APK or JAR the first time they patch it, one after another, which took
    # a quarter of the build. The ones they touch are known up front: check recipe caches first so
    # unchanged APKs/JARs skip decoding, patching and rebuilding completely, and decode only the
    # cache misses together. DECODE_APK redoes any whose file a module has replaced by the time it
    # gets there.
    LOG_STEP_IN true "Decoding APKs/JARs"
    # One apktool per core, as long as they fit in the memory that is free now: each JVM may take
    # 1 GB of heap (its -Xmx) and about a quarter more around it.
    APKTOOL_JOBS="$(awk -v cores="$(nproc)" '/^MemAvailable:/ { jobs = int($2 / 1310720) }
        END { print jobs < 1 ? 1 : jobs < cores ? jobs : cores }' /proc/meminfo)"
    "$SRC_DIR/scripts/apktool.sh" install-framework || exit 1
    FW_TAG="$(GET_PROP "system" "ro.build.version.incremental")"
    mkdir -p "$APKTOOL_DIR"
    printf '%s\n' "$FW_TAG" > "$APKTOOL_DIR/.fw-tag"
    CANDIDATES=()
    while IFS= read -r f; do
        PARTITION="${f%%/*}"
        [[ "$PARTITION" == "system" ]] || f="${f#*/}"
        [ -f "$WORK_DIR/$PARTITION/$f" ] || continue
        CANDIDATES+=("$PARTITION $f")
    done < <({
        for MODULE in "$SRC_DIR/onigiri/patches"/* "$SRC_DIR/target/$TARGET_CODENAME/patches"/* "$SRC_DIR/onigiri/mods"/*; do
            [ -d "$MODULE/smali" ] && [ ! -f "$MODULE/disable" ] || continue
            find "$MODULE/smali" -type d \( -name "*.apk" -o -name "*.jar" \) -printf '%P\n'
        done
        [ -f "$SRC_DIR/onigiri/mods/callsounds/disable" ] || echo "system/priv-app/Telecom/Telecom.apk"
        [ -f "$SRC_DIR/onigiri/mods/knoxpatch/disable" ] || echo "system/priv-app/KmxService/KmxService.apk"
        [ -f "$SRC_DIR/target/$TARGET_CODENAME/patches/00_hardware/disable" ] || echo "system/framework/ssrm.jar"
        [ -f "$SRC_DIR/target/$TARGET_CODENAME/patches/thermal/disable" ] || echo "system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk"
    } | sort -u)

    DECODE=()
    CACHED_HITS=0
    if [ "${#CANDIDATES[@]}" -gt 0 ]; then
        while IFS= read -r LINE; do
            RECIPE_KEY="${LINE%% *}"
            REST="${LINE#* }"
            PARTITION="${REST%% *}"
            f="${REST#* }"
            DECODED="$APKTOOL_DIR/$PARTITION/${f//system\//}"
            mkdir -p "$(dirname "$DECODED")"
            # Touched now, not when it is copied: another worktree's build may prune meanwhile.
            if touch -c "$APK_CACHE_DIR/recipe-$RECIPE_KEY" && [ -s "$APK_CACHE_DIR/recipe-$RECIPE_KEY" ]; then
                { echo "$APK_CACHE_DIR/recipe-$RECIPE_KEY"; sha256sum "$WORK_DIR/$PARTITION/$f" | cut -d " " -f 1; } > "$DECODED.cached"
                CACHED_HITS=$((CACHED_HITS + 1))
            else
                printf '%s\n' "$RECIPE_KEY" > "$DECODED.recipe"
                sha256sum "$WORK_DIR/$PARTITION/$f" > "$DECODED.predecoded"
                DECODE+=("$PARTITION $f")
            fi
        done < <(printf '%s\n' "${CANDIDATES[@]}" | FRAMEWORK_TAG="$FW_TAG" python3 "$SRC_DIR/scripts/apk_recipe.py" --batch)
    fi
    LOG "- Recipe cache: $CACHED_HITS unchanged (skipped decode/patch/build), ${#DECODE[@]} to decode"
    if [ "${#DECODE[@]}" -gt 0 ]; then
        if [ -n "${ONIGIRI_DECODED_ARCHIVE:-}" ] && [ ! -f "$APK_CACHE_DIR/.decoded-fetched" ]; then
            mkdir -p "$APK_CACHE_DIR"
            touch "$APK_CACHE_DIR/.decoded-fetched"
            LOG "- Fetching decoded apktool cache ($ONIGIRI_DECODED_ARCHIVE)"
            DECODED_STAGE="$(mktemp -d "$APK_CACHE_DIR/.decoded-stage.XXXXXX")"
            if "$SRC_DIR/.github/fetch-release-archive.sh" build-cache "$ONIGIRI_DECODED_ARCHIVE" "$DECODED_STAGE"; then
                find "$DECODED_STAGE" -maxdepth 1 -type f -name 'decoded-*.tar.zst' -exec mv -f -t "$APK_CACHE_DIR" {} +
            else
                touch "$APK_CACHE_DIR/.decoded-fetch-failed"
                LOGW "Could not fetch decoded apktool cache: decoding from scratch."
            fi
            rm -rf "$DECODED_STAGE"
        fi
        printf '%s\n' "${DECODE[@]}" | xargs -P "$APKTOOL_JOBS" -L 1 "$SRC_DIR/scripts/apktool.sh" d || exit 1
    fi
    LOG_STEP_OUT

    LOG_STEP_IN true "Applying ROM patches"
    "$SRC_DIR/scripts/internal/apply_modules.sh" "$SRC_DIR/onigiri/patches" || exit 1
    LOG_STEP_OUT
    LOG_STEP_IN true "Applying device patches"
    "$SRC_DIR/scripts/internal/apply_modules.sh" "$SRC_DIR/target/$TARGET_CODENAME/patches" || exit 1
    LOG_STEP_OUT
    LOG_STEP_IN true "Applying ROM mods"
    "$SRC_DIR/scripts/internal/apply_modules.sh" "$SRC_DIR/onigiri/mods" || exit 1
    LOG_STEP_OUT

    # Decoded ahead but never patched: leave the original file as it is instead of rebuilding it.
    while IFS= read -r f; do
        rm -rf "${f%.predecoded}" "${f%.predecoded}.recipe" "$f"
    done < <(find "$APKTOOL_DIR" -type f -name "*.predecoded" 2> /dev/null)

    # Apply APKs/JARs satisfied directly by the recipe cache, then build only what changed.
    LOG_STEP_IN true "Building APKs/JARs"
    while IFS= read -r MARKER; do
        REL="${MARKER#"$APKTOOL_DIR/"}"
        REL="${REL%.cached}"
        PARTITION="${REL%%/*}"
        FILE="${REL#*/}"
        [[ "$PARTITION" != "system" ]] || FILE="system/$FILE"
        { read -r CACHED_FILE; read -r EXPECTED_SUM; } < "$MARKER"
        rm -f "$MARKER"
        # Its patches were skipped, so without the cached file the stock one would ship.
        if [ ! -s "$CACHED_FILE" ]; then
            LOGE "The cached /$PARTITION/$FILE is gone: run make_rom again."
            exit 1
        fi
        INPUT_FILE="$WORK_DIR/$PARTITION/$FILE"
        if [ ! -f "$INPUT_FILE" ] || [ "$(sha256sum "$INPUT_FILE" | cut -d " " -f 1)" != "$EXPECTED_SUM" ]; then
            LOGE "Stock file changed while cached marker was active: /$PARTITION/$FILE"
            exit 1
        fi
        FILE_NAME="$(basename "$INPUT_FILE")"
        LOG "- Using cached /$PARTITION/$FILE (unchanged recipe)"
        cp --reflink=auto "$CACHED_FILE" "$INPUT_FILE" || exit 1
        if [ -d "${INPUT_FILE%/*}/oat" ]; then
            DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/oat" || exit 1
        fi
        if [ -f "${INPUT_FILE%/*}/$FILE_NAME.prof" ]; then
            DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/$FILE_NAME.prof" || exit 1
        fi
        if [ -f "${INPUT_FILE%/*}/$FILE_NAME.bprof" ]; then
            DELETE_FROM_WORK_DIR "$PARTITION" "${FILE%/*}/$FILE_NAME.bprof" || exit 1
        fi
    done < <(find "$APKTOOL_DIR" -type f -name "*.cached" 2> /dev/null | sort)

    TO_BUILD="$(find "$APKTOOL_DIR" -type d \( -name "*.apk" -o -name "*.jar" \) -printf '%P\n' 2> /dev/null |
        sed 's|^system/|system system/|; t; s|/| |')"
    if [ -n "$TO_BUILD" ]; then
        printf '%s\n' "$TO_BUILD" | xargs -P "$APKTOOL_JOBS" -L 1 "$SRC_DIR/scripts/apktool.sh" b || exit 1
    fi
    rm -rf "$APKTOOL_DIR-tmp"
    # What apktool.sh keeps of decoded and built files is touched when used: drop what no build
    # has needed for two weeks.
    find "$APK_CACHE_DIR" -type f -mtime +14 -delete
    LOG_STEP_OUT

    echo -n "$(GET_WORK_DIR_HASH)" > "$WORK_DIR/.completed"
fi

exit 0
