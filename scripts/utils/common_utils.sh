
source "$SRC_DIR/scripts/utils/log_utils.sh"

_CHECK_NON_EMPTY_PARAM()
{
    if [ ! "$2" ]; then
        echo -n -e '\033[0;31m' >&2

        local STACK_SIZE="${#FUNCNAME[@]}"
        if [[ "$STACK_SIZE" -gt "1" ]]; then
            echo -n "(" >&2
            if [[ "$STACK_SIZE" -gt "2" ]]; then
                echo -n "${BASH_SOURCE[2]//$SRC_DIR\//}:${BASH_LINENO[1]}:" >&2
            fi
            echo -n "${FUNCNAME[1]}) " >&2
        fi

        echo -n "$1 is not set!" >&2
        echo -e '\033[0m' >&2

        return 1
    fi

    return 0
}

_GET_PROP_FILES_PATH()
{
    local PARTITION="$1"
    local FILES=()

    if IS_VALID_PARTITION_NAME "$PARTITION"; then
        case "$PARTITION" in
            "system")
                FILES+=("$WORK_DIR/system/system/build.prop")
                ;;
            "vendor")
                FILES+=(
                    "$WORK_DIR/vendor/default.prop"
                    "$WORK_DIR/vendor/build.prop"
                )
                ;;
            "product")
                FILES+=("$WORK_DIR/product/etc/build.prop")
                ;;
            "system_ext")
                FILES+=(
                    "$WORK_DIR/system_ext/etc/build.prop"
                    "$WORK_DIR/system/system/system_ext/etc/build.prop"
                )
                ;;
            "odm")
                FILES+=("$WORK_DIR/odm/etc/build.prop")
                ;;
            "vendor_dlkm")
                FILES+=(
                    "$WORK_DIR/vendor_dlkm/etc/build.prop"
                    "$WORK_DIR/vendor/vendor_dlkm/etc/build.prop"
                )
                ;;
            "odm_dlkm")
                FILES+=("$WORK_DIR/vendor/odm_dlkm/etc/build.prop")
                ;;
            "system_dlkm")
                FILES+=(
                    "$WORK_DIR/system_dlkm/etc/build.prop"
                    "$WORK_DIR/system/system/system_dlkm/etc/build.prop"
                )
                ;;
        esac
    else
        FILES+=(
            "$WORK_DIR/system/system/build.prop"
            "$WORK_DIR/system_ext/etc/build.prop"
            "$WORK_DIR/system/system/system_ext/etc/build.prop"
            "$WORK_DIR/system_dlkm/etc/build.prop"
            "$WORK_DIR/system/system/system_dlkm/etc/build.prop"
            "$WORK_DIR/vendor/default.prop"
            "$WORK_DIR/vendor/build.prop"
            "$WORK_DIR/vendor_dlkm/etc/build.prop"
            "$WORK_DIR/vendor/vendor_dlkm/etc/build.prop"
            "$WORK_DIR/vendor/odm_dlkm/etc/build.prop"
            "$WORK_DIR/odm/etc/build.prop"
            "$WORK_DIR/product/etc/build.prop"
        )
    fi

    printf '%s\n' "${FILES[@]}"
}

_GET_SELINUX_LABEL()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1

    local PARTITION="$1"
    local FILE="$2"
    local FC_FILE

    case "$PARTITION" in
        "product")
            FC_FILE="$WORK_DIR/product/etc/selinux/product_file_contexts"
            ;;
        "vendor")
            FC_FILE="$WORK_DIR/vendor/etc/selinux/vendor_file_contexts"
            ;;
        "system_ext")
            FC_FILE="$WORK_DIR/system_ext/etc/selinux/system_ext_file_contexts"
            ;;
        *)
            FC_FILE="$WORK_DIR/system/system/etc/selinux/plat_file_contexts"
            ;;
    esac

    if [ ! -f "$FC_FILE" ]; then
        LOGE "File not found: ${FC_FILE//$WORK_DIR/}"
        return 1
    fi

    if [[ "${FILE:0:1}" != "/" ]]; then
        FILE="/$FILE"
    fi

    local LABEL
    LABEL=$(perl -ne '
        next if /^\s*#/ || /^\s*$/;
        s/\s+/ /g;
        my ($pattern, $label) = split(" ", $_, 3);
        if ($ARGV[0] =~ /^$pattern$/) {
            print "$label\n";
            exit;
        }
    ' - "$FILE" <<< "$(tac "$FC_FILE")")
    echo "$LABEL"
}

_HANDLE_SPECIAL_CHARS()
{
    local STRING="${1:?}"

    STRING="${STRING//\./\\.}"
    STRING="${STRING//\+/\\+}"
    STRING="${STRING//\[/\\[}"
    STRING="${STRING//\]/\\]}"
    STRING="${STRING//\*/\\*}"

    echo "$STRING"
}

# _ADD_METADATA <partition> <source> <entry> <is a folder: true|false> [<user> <group> <mode> [<label>]]
#
# Gives a work dir entry its fs_config and file_context lines, unless it has them: from the given
# values, else the source's own lines, else defaults (root, 644 or 755, the label of its path).
# Every step is checked here: the callers test the result, which turns set -e off inside.
_ADD_METADATA()
{
    local PARTITION="$1" SOURCE="$2" ENTRY="$3" IS_DIR="$4" USER="$5" GROUP="$6" MODE="$7" LABEL="$8"
    local FS_CONFIG="$WORK_DIR/configs/fs_config-$PARTITION"
    local FILE_CONTEXT="$WORK_DIR/configs/file_context-$PARTITION"
    local PATTERN

    if ! grep -q -F "$ENTRY " "$FS_CONFIG" 2> /dev/null; then
        if [ "$USER" ] && [ "$GROUP" ] && [ "$MODE" ]; then
            echo "$ENTRY $USER $GROUP $MODE capabilities=0x0" >> "$FS_CONFIG" || return 1
        elif grep -q -F "$ENTRY " "$SOURCE/fs_config-$PARTITION" 2> /dev/null; then
            grep -F "$ENTRY " "$SOURCE/fs_config-$PARTITION" >> "$FS_CONFIG" || return 1
        else
            LOGW "No fs_config entry found for \"$ENTRY\" in \"${SOURCE//$SRC_DIR\//}\". Using default values"

            GROUP=0
            MODE=644
            if $IS_DIR; then
                [[ "$PARTITION" == "vendor" ]] && GROUP=2000
                MODE=755
            fi

            echo "$ENTRY 0 $GROUP $MODE capabilities=0x0" >> "$FS_CONFIG" || return 1
        fi
    fi

    PATTERN="/$(_HANDLE_SPECIAL_CHARS "$ENTRY") " || return 1
    if ! grep -q -F "$PATTERN" "$FILE_CONTEXT" 2> /dev/null; then
        if [ "$LABEL" ]; then
            echo "$PATTERN$LABEL" >> "$FILE_CONTEXT" || return 1
        elif grep -q -F "$PATTERN" "$SOURCE/file_context-$PARTITION" 2> /dev/null; then
            grep -F "$PATTERN" "$SOURCE/file_context-$PARTITION" >> "$FILE_CONTEXT" || return 1
        else
            LOGW "No file_context entry found for \"$ENTRY\" in \"${SOURCE//$SRC_DIR\//}\". Using default value"

            LABEL="$(_GET_SELINUX_LABEL "$PARTITION" "/$ENTRY")" || return 1
            echo "$PATTERN$LABEL" >> "$FILE_CONTEXT" || return 1
        fi
    fi
}

ADD_TO_WORK_DIR()
{
    _CHECK_NON_EMPTY_PARAM "SOURCE" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$2" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$3" || return 1

    local SOURCE="$1"
    local PARTITION="$2"
    local FILE="$3"
    local USER="$4"
    local GROUP="$5"
    local MODE="$6"
    local LABEL="$7"

    if [ ! -d "$SOURCE" ]; then
        if [ "$(cut -d "/" -f 2 -s <<< "$SOURCE")" ]; then
            SOURCE="$FW_DIR/$(cut -d "/" -f 1 <<< "$SOURCE")_$(cut -d "/" -f 2 <<< "$SOURCE")"
        else
            SOURCE="$SRC_DIR/prebuilts/samsung/$SOURCE"
        fi
    fi

    if [ ! -d "$SOURCE" ]; then
        LOGE "Folder not found: ${SOURCE//$SRC_DIR\//}"
        return 1
    fi

    if ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        return 1
    fi

    while [[ "${FILE:0:1}" == "/" ]]; do
        FILE="${FILE:1}"
    done

    local SOURCE_FILE="$SOURCE"
    local TARGET_FILE="$WORK_DIR"
    if [[ "$PARTITION" == "system" ]]; then
        if [ -d "$SOURCE/system/system" ]; then
            SOURCE_FILE+="/system/$FILE"
            TARGET_FILE+="/system/$FILE"
        else
            SOURCE_FILE+="/system/${FILE//system\//}"
            TARGET_FILE+="/system/system/${FILE//system\//}"
        fi
    else
        SOURCE_FILE+="/$PARTITION/$FILE"
        TARGET_FILE+="/$PARTITION/$FILE"
    fi

    if [ ! -e "$SOURCE_FILE" ] && [ ! -L "$SOURCE_FILE" ]; then
        if [ -e "$SOURCE_FILE.00" ]; then
            LOG "- Adding $(sed -e "s|$WORK_DIR||" -e "s|/\.||" <<< "$TARGET_FILE") from ${SOURCE//$SRC_DIR\//}"
            mkdir -p "$(dirname "$TARGET_FILE")"
            EVAL "cat \"$SOURCE_FILE.\"* > \"$TARGET_FILE\"" || exit 1
        else
            LOGE "File not found: ${SOURCE_FILE//$SRC_DIR\//}"
            return 1
        fi
    else
        LOG "- Adding $(sed -e "s|$WORK_DIR||" -e "s|/\.||" <<< "$TARGET_FILE") from ${SOURCE//$SRC_DIR\//}"
        if [ ! -d "$SOURCE_FILE" ]; then
            mkdir -p "$(dirname "$TARGET_FILE")"
        else
            mkdir -p "$TARGET_FILE"
        fi
        EVAL "cp -a --reflink=auto -T \"$SOURCE_FILE\" \"$TARGET_FILE\"" || exit 1
    fi

    local ENTRY="${TARGET_FILE//$WORK_DIR\//}"
    [[ "$PARTITION" == "system" ]] && ENTRY="${ENTRY//system\/system\//system/}"
    ENTRY="${ENTRY%/.}"

    local IS_DIR=false
    [ -d "$TARGET_FILE" ] && IS_DIR=true
    _ADD_METADATA "$PARTITION" "$SOURCE" "$ENTRY" "$IS_DIR" "$USER" "$GROUP" "$MODE" "$LABEL" || return 1

    if $IS_DIR; then
        # Everything in the folder. Sorted: the lines land in the same order in every build, on
        # any machine.
        local FILES
        FILES="$(set -o pipefail; find "${SOURCE_FILE%/.}" | LC_ALL=C sort)" || return 1
        FILES="${FILES//$SOURCE\//}"
        [[ "$PARTITION" == "system" ]] && FILES="${FILES//system\/system\//system/}"

        while IFS= read -r f; do
            IS_VALID_PARTITION_NAME "$f" && continue

            IS_DIR=false
            { [ -d "$SOURCE/$f" ] || [ -d "$SOURCE/system/$f" ] || [ -d "$SOURCE/${f//system\//}" ]; } && IS_DIR=true
            _ADD_METADATA "$PARTITION" "$SOURCE" "$f" "$IS_DIR" || return 1
        done <<< "$FILES"
    else
        # The folders above the file.
        local TMP="${TARGET_FILE%/.}"
        TMP="$(dirname "${TMP//$WORK_DIR\//}")"
        [[ "$PARTITION" == "system" ]] && TMP="${TMP//system\/system\//system/}"

        while [[ "$TMP" != "." ]]; do
            IS_VALID_PARTITION_NAME "$TMP" && break

            _ADD_METADATA "$PARTITION" "$SOURCE" "$TMP" true || return 1
            TMP="$(dirname "$TMP")"
        done
    fi

    return 0
}

DELETE_FROM_WORK_DIR()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1

    local PARTITION="$1"
    local FILE="$2"

    if ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        return 1
    fi

    while [[ "${FILE:0:1}" == "/" ]]; do
        FILE="${FILE:1}"
    done

    local FILE_PATH="$WORK_DIR/$PARTITION/$FILE"

    if [ ! -e "$FILE_PATH" ] && [ ! -L "$FILE_PATH" ]; then
        LOGW "File not found: ${FILE_PATH//$WORK_DIR/}"
        return 0
    fi

    local IS_DIR=false
    [ -d "$FILE_PATH" ] && IS_DIR=true

    LOG "- Deleting ${FILE_PATH//$WORK_DIR/}"
    rm -rf "$FILE_PATH" || return 1

    # One at a time: make_rom.sh builds the APKs in parallel and each deletes its .prof here, and
    # sed -i writes the list back as it read it, undoing a deletion made in between.
    (
        flock 9 || exit 1

        PATTERN="${FILE//\//\\/}"
        [ "$PARTITION" != "system" ] && PATTERN="$PARTITION\/$PATTERN"
        sed -i "/^$PATTERN /d" "$WORK_DIR/configs/fs_config-$PARTITION" || exit 1
        if $IS_DIR; then
            sed -i "/^$PATTERN\//d" "$WORK_DIR/configs/fs_config-$PARTITION" || exit 1
        fi

        PATTERN="$(_HANDLE_SPECIAL_CHARS "$FILE")" || exit 1
        PATTERN="${PATTERN//\\/\\\\}"
        PATTERN="${PATTERN//\//\\/}"
        [ "$PARTITION" != "system" ] && PATTERN="$PARTITION\/$PATTERN"
        sed -i "/^\/$PATTERN /d" "$WORK_DIR/configs/file_context-$PARTITION" || exit 1
        if $IS_DIR; then
            sed -i "/^\/$PATTERN\//d" "$WORK_DIR/configs/file_context-$PARTITION" || exit 1
        fi
    ) 9< "$WORK_DIR/configs" || return 1

    if [[ "$FILE" == *".so" ]]; then
        while IFS= read -r f; do
            sed -i "/$(basename "$FILE")/d" "$f" || return 1
        done < <(grep -l "$(basename "$FILE")" "$WORK_DIR/system/system/etc/public.libraries"*.txt)
    fi

    return 0
}

EVAL()
{
    _CHECK_NON_EMPTY_PARAM "CMD" "$1" || return 1

    local CMD="$1"

    local OUT
    OUT="$(eval "$CMD" 2>&1)"
    if [ $? -ne 0 ]; then
        LOGE "Command returned a non-zero exit code\n"
        echo -e    '\033[0;31m'"$CMD"'\033[0m\n' >&2
        echo -n -e '\033[0;33m' >&2
        echo -n    "$OUT" >&2
        echo -e    '\033[0m' >&2
        return 1
    fi

    return 0
}

GET_PROP()
{
    local FILES
    if [[ "$1" == *".prop" ]]; then
        FILES="$1"
        shift
    else
        FILES="$(_GET_PROP_FILES_PATH "$1")"
        if IS_VALID_PARTITION_NAME "$1"; then
            shift
        fi
    fi

    _CHECK_NON_EMPTY_PARAM "PROP" "$1" || return 1

    local PROP="$1"
    cat $FILES 2> /dev/null | sed -n "s/^$PROP=//p" | head -n 1
}

IS_SPARSE_IMAGE()
{
    _CHECK_NON_EMPTY_PARAM "FILE" "$1" || exit 1

    local FILE="$1"

    if [ ! -f "$FILE" ]; then
        LOGE "File not found: ${FILE//$SRC_DIR\//}"
        return 1
    fi

    [[ "$(READ_BYTES_AT "$FILE" "0" "4")" == "ed26ff3a" ]]
}

IS_VALID_PARTITION_NAME()
{
    local PARTITION="$1"
    [[ "$PARTITION" == "system" ]] || [[ "$PARTITION" == "vendor" ]] || [[ "$PARTITION" == "product" ]] || \
        [[ "$PARTITION" == "system_ext" ]] || [[ "$PARTITION" == "odm" ]] || [[ "$PARTITION" == "vendor_dlkm" ]] || \
        [[ "$PARTITION" == "odm_dlkm" ]] || [[ "$PARTITION" == "system_dlkm" ]]
}

SET_METADATA()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "ENTRY" "$2" || return 1
    _CHECK_NON_EMPTY_PARAM "USER" "$3" || return 1
    _CHECK_NON_EMPTY_PARAM "GROUP" "$4" || return 1
    _CHECK_NON_EMPTY_PARAM "MODE" "$5" || return 1
    _CHECK_NON_EMPTY_PARAM "LABEL" "$6" || return 1

    local PARTITION="$1"
    local ENTRY="$2"
    local USER="$3"
    local GROUP="$4"
    local MODE="$5"
    local LABEL="$6"

    if ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        return 1
    fi

    while [[ "${ENTRY:0:1}" == "/" ]]; do
        ENTRY="${ENTRY:1}"
    done

    [ "$PARTITION" != "system" ] && [[ "$ENTRY" != "$PARTITION/"* ]] && ENTRY="$PARTITION/$ENTRY"

    LOG "- Adding metadata for /$ENTRY (uid:$USER gid:$GROUP mode:$MODE selabel:$LABEL)"

    local PATTERN
    PATTERN="${ENTRY//\//\\/}"
    sed -i "/^$PATTERN /d" "$WORK_DIR/configs/fs_config-$PARTITION"

    echo "$ENTRY $USER $GROUP $MODE capabilities=0x0" >> "$WORK_DIR/configs/fs_config-$PARTITION"

    PATTERN="$(_HANDLE_SPECIAL_CHARS "$ENTRY")"
    PATTERN="${PATTERN//\\/\\\\}"
    PATTERN="${PATTERN//\//\\/}"
    sed -i "/^\/$PATTERN /d" "$WORK_DIR/configs/file_context-$PARTITION"

    echo "/$(_HANDLE_SPECIAL_CHARS "$ENTRY") $LABEL" >> "$WORK_DIR/configs/file_context-$PARTITION"

    return 0
}
