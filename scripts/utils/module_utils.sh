
source "$SRC_DIR/scripts/utils/common_utils.sh"

_GET_PROP_LOCATION()
{
    local FILES
    FILES="$(_GET_PROP_FILES_PATH "$1")"

    if IS_VALID_PARTITION_NAME "$1"; then
        shift
    fi

    _CHECK_NON_EMPTY_PARAM "PROP" "$1" || return 1

    local PROP="$1"
    local MATCHES=()
    while IFS= read -r f; do
        if grep -q "^$PROP=" "$f" 2> /dev/null; then
            MATCHES+=("$f")
        fi
    done <<< "$FILES"

    printf '%s\n' "${MATCHES[@]}"
}

ABORT()
{
    if [ "$1" ]; then
        LOGE "$1"
    fi
    return 1
}

APPLY_PATCH()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1
    _CHECK_NON_EMPTY_PARAM "PATCH" "$3" || return 1

    local PARTITION="$1"
    local FILE="$2"
    local PATCH="$3"

    if ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        return 1
    fi

    if [ ! -f "$PATCH" ]; then
        LOGE "File not found: ${PATCH//$SRC_DIR\//}"
        return 1
    fi

    while [[ "${FILE:0:1}" == "/" ]]; do
        FILE="${FILE:1}"
    done

    DECODE_APK "$PARTITION" "$FILE" || return 1

    LOG "- Applying \"$(grep "^Subject:" "$PATCH" | sed "s/.*PATCH] //")\" to /$PARTITION/$FILE"
    EVAL "LC_ALL=C git apply --directory=\"$APKTOOL_DIR/$PARTITION/${FILE//system\//}\" --verbose --unsafe-paths \"$PATCH\"" || return 1
}

# BUILD_JAVA <partition> <file> <dex folder> <project> [<source>...]
#
# Compiles a module's Java into smali in the decoded APK or JAR's <dex folder> (smali_classes5,
# say), where its smali patches find it. The sources are <project>/src, or the folders and files
# named after it. <project>/stubs holds compile-only copies of the stock classes they use, written
# by hand from the decoded smali (nothing checks them: a wrong one only fails on the phone, and a
# wrong constant is copied into our classes); a stub comes before the SDK, so it can also show an
# SDK class's hidden members. Same javac, d8 and baksmali options every time: the smali only
# changes when the Java or the JDK does.
BUILD_JAVA()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1
    _CHECK_NON_EMPTY_PARAM "DEX" "$3" || return 1
    _CHECK_NON_EMPTY_PARAM "PROJECT" "$4" || return 1

    local PARTITION="$1" FILE="$2" DEX="$3" PROJECT="$4"
    shift 4
    [ "$#" -gt 0 ] || set -- "$PROJECT/src"
    local SDK="$TOOLS_DIR/bin/android.jar"
    local JAVAC="javac -Xlint:-options -source 8 -target 8"
    local STAGE SOURCE OUTPUT

    for SOURCE in "$PROJECT/stubs" "$@"; do
        if [ ! -e "$SOURCE" ]; then
            LOGE "Java sources not found: ${SOURCE//$SRC_DIR\//}"
            return 1
        fi
    done

    DECODE_APK "$PARTITION" "$FILE" || return 1

    LOG "- Compiling ${PROJECT//$SRC_DIR\//} into /$PARTITION/$FILE"
    mkdir -p "$APKTOOL_DIR-tmp" || return 1
    STAGE="$(mktemp -d "$APKTOOL_DIR-tmp/java.XXXXXX")" || return 1
    mkdir "$STAGE/stubs" "$STAGE/classes" "$STAGE/dex" || return 1
    # In quotes: javac splits the lines of an argument file at spaces.
    (set -o pipefail; find "$PROJECT/stubs" -name "*.java" | LC_ALL=C sort | sed 's/.*/"&"/' > "$STAGE/stubs.list") || return 1
    (set -o pipefail; find "$@" -name "*.java" | LC_ALL=C sort | sed 's/.*/"&"/' > "$STAGE/sources.list") || return 1
    EVAL "$JAVAC -bootclasspath \"$SDK\" -d \"$STAGE/stubs\" @\"$STAGE/stubs.list\"" || return 1
    EVAL "$JAVAC -bootclasspath \"$STAGE/stubs:$SDK\" -d \"$STAGE/classes\" @\"$STAGE/sources.list\"" || return 1
    (set -o pipefail; find "$STAGE/classes" -name "*.class" | LC_ALL=C sort > "$STAGE/classes.list") || return 1
    EVAL "java -cp \"$TOOLS_DIR/bin/r8.jar\" com.android.tools.r8.D8 --release --min-api 35 --lib \"$SDK\" \
        --classpath \"$STAGE/stubs\" --output \"$STAGE/dex\" @\"$STAGE/classes.list\"" || return 1
    # baksmali can leave a file cut short and still exit 0 (a full disk): it only says so.
    if ! OUTPUT="$(java -cp "$TOOLS_DIR/bin/apktool.jar" com.android.tools.smali.baksmali.Main d --use-locals \
        --sequential-labels -o "$APKTOOL_DIR/$PARTITION/${FILE//system\//}/$DEX" "$STAGE/dex/classes.dex" 2>&1)" ||
        [[ "$OUTPUT" == *"Error occurred"* ]]; then
        LOGE "baksmali could not write the smali of ${PROJECT//$SRC_DIR\//}"
        echo "$OUTPUT" >&2
        return 1
    fi
    rm -rf "$STAGE" || return 1
}

DECODE_APK()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1

    local DECODED="$APKTOOL_DIR/$1/${2//system\/}"

    # make_rom.sh decoded this one ahead of the modules: only good if none changed the file since.
    if [ -f "$DECODED.predecoded" ]; then
        sha256sum --status -c "$DECODED.predecoded" || rm -rf "$DECODED" || return 1
        rm -f "$DECODED.predecoded" || return 1
    fi

    if [ ! -d "$DECODED" ]; then
        "$SRC_DIR/scripts/apktool.sh" d "$1" "$2"
        return $?
    fi

    return 0
}

SET_FLOATING_FEATURE_CONFIG()
{
    _CHECK_NON_EMPTY_PARAM "CONFIG" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "VALUE" "$2" || return 1

    local CONFIG="$1"
    local VALUE="$2"
    local FILE="$WORK_DIR/system/system/etc/floating_feature.xml"

    if [ ! -f "$FILE" ]; then
        LOGE "File not found: ${FILE//$WORK_DIR/}"
        return 1
    fi

    if grep -q "$CONFIG" "$FILE"; then
        if [[ "$VALUE" == "-d" ]] || [[ "$VALUE" == "--delete" ]]; then
            LOG "- Deleting \"$CONFIG\" config in /system/system/etc/floating_feature.xml"
            sed -i "/<$CONFIG>/d" "$FILE"
        else
            LOG "- Replacing \"$CONFIG\" config with \"$VALUE\" in /system/system/etc/floating_feature.xml"
            sed -i "$(sed -n "/<${CONFIG}>/=" "$FILE") c\ \ \ \ <${CONFIG}>${VALUE}</${CONFIG}>" "$FILE"
        fi
    elif [[ "$VALUE" != "-d" ]] && [[ "$VALUE" != "--delete" ]]; then
        LOG "- Adding \"$CONFIG\" config with \"$VALUE\" in /system/system/etc/floating_feature.xml"
        sed -i "/<\/SecFloatingFeatureSet>/d" "$FILE"
        echo "    <${CONFIG}>${VALUE}</${CONFIG}>" >> "$FILE"
        echo "</SecFloatingFeatureSet>" >> "$FILE"
    fi

    return 0
}

SET_PROP()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "PROP" "$2" || return 1

    local PARTITION="$1"
    local PROP="$2"
    local VALUE="$3"

    if ! IS_VALID_PARTITION_NAME "$PARTITION"; then
        LOGE "\"$PARTITION\" is not a valid partition name"
        return 1
    fi

    if [ "$(GET_PROP "$PARTITION" "$PROP")" ]; then
        local FILES
        FILES="$(_GET_PROP_LOCATION "$PARTITION" "$PROP")"

        while IFS= read -r f; do
            if [[ "$VALUE" == "-d" ]] || [[ "$VALUE" == "--delete" ]]; then
                LOG "- Deleting \"$PROP\" prop in ${f//$WORK_DIR/}"
                sed -i "/^$PROP/d" "$f"
            else
                LOG "- Replacing \"$PROP\" prop with \"$VALUE\" in ${f//$WORK_DIR/}"

                local LINES
                LINES="$(sed -n "/^${PROP}\b/=" "$f")"
                for l in $LINES; do
                    sed -i "$l c${PROP}=${VALUE}" "$f"
                done
            fi
        done <<< "$FILES"
    elif [[ "$VALUE" != "-d" ]] && [[ "$VALUE" != "--delete" ]]; then
        local FILE

        case "$PARTITION" in
            "system")
                FILE="$WORK_DIR/system/system/build.prop"
                ;;
            "system_ext")
                FILE="$WORK_DIR/system_ext/etc/build.prop"
                ;;
            "system_dlkm")
                FILE="$WORK_DIR/system_dlkm/etc/build.prop"
                ;;
            "vendor")
                FILE="$WORK_DIR/vendor/build.prop"
                ;;
            "vendor_dlkm")
                FILE="$WORK_DIR/vendor_dlkm/etc/build.prop"
                ;;
            "odm_dlkm")
                FILE="$WORK_DIR/vendor/odm_dlkm/etc/build.prop"
                ;;
            "odm")
                FILE="$WORK_DIR/odm/etc/build.prop"
                ;;
            "product")
                FILE="$WORK_DIR/product/etc/build.prop"
                ;;
        esac

        if [ ! -f "$FILE" ]; then
            LOGW "File not found: ${FILE//$WORK_DIR/}"
            return 0
        fi

        LOG "- Adding \"$PROP\" prop with \"$VALUE\" in ${FILE//$WORK_DIR/}"
        echo "$PROP=$VALUE" >> "$FILE"
    fi

    return 0
}

# STUB_METHODS <partition> <file> <list>
#
# Empties methods of stock classes in a decoded APK or JAR. The list (a package's stubs.txt, next
# to its patches and applied before them) names a class as com/android/Foo, found in whichever dex
# holds it, and under it, indented, its methods as smali writes them: isFoo(I)Z. Each then only
# returns false, 0 or null (true or 1 with "=true" after it; nothing if it is void). Unlike a
# patch, the list does not hold the stock code, so it still applies when Samsung changes a method.
STUB_METHODS()
{
    _CHECK_NON_EMPTY_PARAM "PARTITION" "$1" || return 1
    _CHECK_NON_EMPTY_PARAM "FILE" "$2" || return 1
    _CHECK_NON_EMPTY_PARAM "LIST" "$3" || return 1

    DECODE_APK "$1" "$2" || return 1

    LOG "- Emptying the methods in ${3//$SRC_DIR\//}"
    python3 - "$APKTOOL_DIR/$1/${2//system\//}" "$3" <<'PY' || return 1
import re
import sys
from pathlib import Path

decoded, stubs = map(Path, sys.argv[1:])
for line in stubs.read_text().splitlines():
    if not line.strip() or line.lstrip().startswith("#"):
        continue
    if not line[0].isspace():
        found = list(decoded.glob(f"smali*/{line}.smali"))
        if len(found) != 1:
            sys.exit(f"{stubs}: {len(found)} classes named {line}")
        smali = found[0]
        continue
    method, _, value = line.strip().partition("=")
    kind = method[method.index(")") + 1]
    if kind in "JD" or value not in ("", "true") or value and kind in "VL[F":
        sys.exit(f"{stubs}: cannot make {method} return {value or 'a constant'}")
    body = ("    .locals 0\n\n    return-void\n" if kind == "V" else
            f"    .locals 1\n\n    const/4 v0, 0x{int(bool(value))}\n\n    return{'-object' * (kind in 'L[')} v0\n")
    text, count = re.subn(rf"^(\.method (?:.* )?{re.escape(method)}\n)(?s:.*?)^(?=\.end method$)",
                          lambda match: match[1] + body, smali.read_text(), flags=re.M)
    if count != 1:
        sys.exit(f"{stubs}: {count} methods named {method} in {smali.name}")
    smali.write_text(text)
PY
}
