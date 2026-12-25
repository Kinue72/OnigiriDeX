#!/bin/bash


BUILD()
(
    local PDR
    PDR="$(pwd)"

    local NAME="$1"; shift
    local DIR="$1"; shift
    local CMDS=("$@")

    LOG "- Building $NAME..."

    # Not checked out yet, or still at the commit an older checkout pinned.
    if [ "$(git -C "$DIR" rev-parse HEAD)" != "$(git -C "$SRC_DIR" rev-parse ":external/$NAME")" ]; then
        git -C "$SRC_DIR" submodule update --init --recursive --depth 1 "$DIR" || exit 1
    fi
    cd "$DIR" || exit 1
    source "$SRC_DIR/scripts/utils/source_patches.sh" || exit 1
    trap 'status=$?; restore_source_patches || status=1; exit "$status"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    require_clean_source "$DIR" || exit 1
    case "$NAME" in
        android-tools)
            local folder patches vendor
            for folder in "$DIR"/patches/*; do
                vendor="${folder##*/}"
                patches=("$folder"/*.patch)
                case "$vendor" in
                    libbase) patches+=("$SRC_DIR/external/patches/android-tools/0007-Include-fixed-width-integer-types.patch"
                                       "$SRC_DIR/external/patches/android-tools/0008-Keep-libbase-logging-macros-with-newer-protobuf.patch") ;;
                    libziparchive) patches+=("$SRC_DIR/external/patches/android-tools/0002-Include-fixed-width-types-in-zip-writer.patch") ;;
                esac
                apply_source_patches "$DIR/vendor/$vendor" "${patches[@]}" || exit 1
            done
            ;;
        apktool)
            apply_source_patches "$DIR" "$SRC_DIR"/external/patches/apktool/*.patch || exit 1
            ;;
        erofs-utils)
            apply_source_patches "$DIR" "$SRC_DIR"/external/patches/erofs-utils/*.patch || exit 1
            apply_source_patches "$DIR/src/logging" "$SRC_DIR"/external/patches/erofs-utils/logging/*.patch || exit 1
            ;;
    esac
    for CMD in "${CMDS[@]}"; do
        local OUT
        OUT="$(eval "$CMD" 2>&1)"
        if [ $? -ne 0 ]; then
            echo -e    '\033[1;31m'"BUILD FAILED!"'\033[0m\n' >&2
            echo -e    '\033[0;31m'"$CMD"'\033[0m\n' >&2
            echo -n -e '\033[0;33m' >&2
            echo -n    "$OUT" >&2
            echo -e    '\033[0m' >&2
            exit 1
        fi
    done
    cd "$PDR"
    TOOL_STAMP "$NAME" > "$TOOLS_DIR/.$NAME.stamp" || exit 1

    return 0
)

# Bump when the build commands below change what they produce.
TOOLS_VERSION=1

# TOOL_STAMP <name>: a hash of what a tool is built from, its submodule's commit and our patches.
TOOL_STAMP()
(
    set -o pipefail
    {
        echo "$TOOLS_VERSION"
        git -C "$SRC_DIR" rev-parse ":external/$1" || exit 1
        [ ! -d "$SRC_DIR/external/patches/$1" ] ||
            find "$SRC_DIR/external/patches/$1" -type f -name '*.patch' -print0 | LC_ALL=C sort -z | xargs -0 cat || exit 1
    } | sha256sum | cut -c1-16
)

# TOOL_IS_CURRENT <name> <executable>...: they are all there, built from today's sources.
TOOL_IS_CURRENT()
{
    local NAME="$1" STAMP
    shift
    CHECK_TOOLS "$@" && STAMP="$(TOOL_STAMP "$NAME")" &&
        [ "$(cat "$TOOLS_DIR/.$NAME.stamp" 2> /dev/null)" = "$STAMP" ]
}

CHECK_TOOLS()
{
    local EXECUTABLES=("$@")

    local EXISTS=true
    for i in "${EXECUTABLES[@]}"; do
        [ ! -f "$TOOLS_DIR/bin/$i" ] && EXISTS=false
    done

    $EXISTS
}

GET_CMAKE_FLAGS()
{
    local FLAGS

    FLAGS+="-DCMAKE_SYSTEM_NAME=\"$(uname -s)\" "
    FLAGS+="-DCMAKE_SYSTEM_PROCESSOR=\"$(uname -m)\" "
    FLAGS+="-DCMAKE_BUILD_TYPE=\"Release\" "
    # Without the checkout's path in them, zipalign is the same in every worktree: the APK cache
    # goes by its hash.
    FLAGS+="-DCMAKE_C_FLAGS=\"-ffile-prefix-map=$SRC_DIR=.\" "
    FLAGS+="-DCMAKE_CXX_FLAGS=\"-ffile-prefix-map=$SRC_DIR=.\" "
    if type ccache &> /dev/null; then
        FLAGS+="-DCMAKE_C_COMPILER_LAUNCHER=\"ccache\" "
        FLAGS+="-DCMAKE_CXX_COMPILER_LAUNCHER=\"ccache\" "
    fi
    FLAGS+="-DCMAKE_C_COMPILER=\"clang\" "
    FLAGS+="-DCMAKE_CXX_COMPILER=\"clang++\""

    echo "$FLAGS"
}

IS_WSL()
{
    if [ -e "/proc/sys/fs/binfmt_misc/WSLInterop" ] || [ -e "/run/WSL" ]; then
        echo "ON"
    else
        echo "OFF"
    fi
}

SRC_DIR="${SRC_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}"
source "$SRC_DIR/scripts/utils/log_utils.sh" || exit 1
OUT_DIR="$SRC_DIR/out"
TOOLS_DIR="$OUT_DIR/tools"

mkdir -p "$TOOLS_DIR/bin"

ANDROID_TOOLS=true
APKTOOL=true
EROFS_UTILS=true
SIGNAPK=true
DOWNLOADS=true

ANDROID_TOOLS_EXEC=(
    "adb" "append2simg" "avbtool" "e2fsdroid"
    "ext2simg" "fastboot" "fec" "gki/generate_gki_certificate.py"
    "img2simg" "lpadd" "lpdump" "lpflash" "lpmake"
    "lpunpack" "make_f2fs" "mkbootfs" "mkbootimg" "mkdtboimg"
    "mke2fs.android" "repack_bootimg" "simg2img" "sload_f2fs" "unpack_bootimg" "zipalign"
)
TOOL_IS_CURRENT android-tools "${ANDROID_TOOLS_EXEC[@]}" && ANDROID_TOOLS=false
APKTOOL_EXEC=(
    "apktool" "apktool.jar"
)
TOOL_IS_CURRENT apktool "${APKTOOL_EXEC[@]}" && APKTOOL=false
EROFS_UTILS_EXEC=(
    "dump.erofs" "extract.erofs" "fsck.erofs" "fuse.erofs" "mkfs.erofs"
)
TOOL_IS_CURRENT erofs-utils "${EROFS_UTILS_EXEC[@]}" && EROFS_UTILS=false
SIGNAPK_EXEC=(
    "signapk" "signapk.jar"
)
TOOL_IS_CURRENT signapk "${SIGNAPK_EXEC[@]}" && SIGNAPK=false
CHECK_TOOLS magiskboot busybox r8.jar android.jar && DOWNLOADS=false

if [[ "$1" == "--check-tools" ]]; then
    if ! $ANDROID_TOOLS && \
            ! $APKTOOL && \
            ! $EROFS_UTILS && \
            ! $SIGNAPK && \
            ! $DOWNLOADS; then
        exit 0
    else
        exit 1
    fi
elif [ "$1" ]; then
    echo "Usage: $(basename "$0" | sed 's/build_dependencies.sh/build_dependencies/')" >&2
    echo "This script does not accept any arguments." >&2
    exit 1
fi

if $DOWNLOADS; then
    python3 - "$TOOLS_DIR/bin" <<'PY' || exit 1
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

# (URL, SHA-256, {file in out/tools/bin: its path in the downloaded ZIP, or None for the download itself})
DOWNLOADS = (
    ("https://storage.googleapis.com/r8-releases/raw/9.4.24/r8.jar",
     "f24d7ae8332eecd5329906656aa687022c111b1e31992c04a154f649377be3f2", {"r8.jar": None}),
    ("https://github.com/topjohnwu/Magisk/releases/download/v30.7/Magisk-v30.7.apk",
     "e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5",
     {"magiskboot": "lib/x86_64/libmagiskboot.so", "busybox": "lib/x86_64/libbusybox.so"}),
    # The SDK that the modules' Java is compiled against (BUILD_JAVA in utils/module_utils.sh).
    ("https://dl.google.com/android/repository/platform-35_r02.zip",
     "0988cacad01b38a18a47bac14a0695f246bc76c1b06c0eeb8eb0dc825ab0c8e0", {"android.jar": "android-35/android.jar"}),
)
tools = Path(sys.argv[1])
for url, checksum, files in DOWNLOADS:
    if all((tools / name).is_file() for name in files):
        continue
    data = urllib.request.urlopen(url, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise SystemExit("Checksum mismatch: " + url)
    for name, member in files.items():
        temp = tools / (name + ".new")
        temp.write_bytes(data if member is None else zipfile.ZipFile(io.BytesIO(data)).read(member))
        temp.chmod(0o644 if name.endswith(".jar") else 0o755)
        temp.replace(tools / name)
PY
fi

if $ANDROID_TOOLS; then
    ANDROID_TOOLS_CMDS=(
        "cmake -B \"build\" $(GET_CMAKE_FLAGS) -DANDROID_TOOLS_PATCH_VENDOR=OFF -DANDROID_TOOLS_USE_BUNDLED_LIBUSB=ON"
        "make -C \"build\" -j\"$(nproc)\""
        "find \"build/vendor\" -maxdepth 1 -type f -exec test -x {} \; -exec cp -aft \"$TOOLS_DIR/bin\" {} +"
        "cp -a \"vendor/avb/avbtool.py\" \"$TOOLS_DIR/bin/avbtool\""
        "cp -a \"vendor/mkbootimg/mkbootimg.py\" \"$TOOLS_DIR/bin/mkbootimg\""
        "cp -a \"vendor/mkbootimg/repack_bootimg.py\" \"$TOOLS_DIR/bin/repack_bootimg\""
        "cp -a \"vendor/mkbootimg/unpack_bootimg.py\" \"$TOOLS_DIR/bin/unpack_bootimg\""
        "cp -a \"vendor/libufdt/utils/src/mkdtboimg.py\" \"$TOOLS_DIR/bin/mkdtboimg\""
        "mkdir -p \"$TOOLS_DIR/bin/gki\""
        "cp -a \"vendor/mkbootimg/gki/generate_gki_certificate.py\" \"$TOOLS_DIR/bin/gki/generate_gki_certificate.py\""
    )

    BUILD "android-tools" "$SRC_DIR/external/android-tools" "${ANDROID_TOOLS_CMDS[@]}" || exit 1
fi
if $APKTOOL; then
    APKTOOL_CMDS=(
        "./gradlew --no-daemon shadowJar"
        "cp -a \"scripts/linux/apktool\" \"$TOOLS_DIR/bin\""
        "cp -a \"brut.apktool/apktool-cli/build/libs/apktool-cli.jar\" \"$TOOLS_DIR/bin/apktool.jar\""
    )

    BUILD "apktool" "$SRC_DIR/external/apktool" "${APKTOOL_CMDS[@]}" || exit 1
fi
if $EROFS_UTILS; then
    EROFS_UTILS_CMDS=(
        "cmake -S \"build/cmake\" -B \"out\" $(GET_CMAKE_FLAGS) -DRUN_ON_WSL=\"$(IS_WSL)\" -DENABLE_FULL_LTO=\"ON\" -DMAX_BLOCK_SIZE=\"4096\""
        "make -C \"out\" -j\"$(nproc)\""
        "find \"out/erofs-tools\" -maxdepth 1 -type f -exec test -x {} \; -exec cp -aft \"$TOOLS_DIR/bin\" {} +"
    )

    BUILD "erofs-utils" "$SRC_DIR/external/erofs-utils" "${EROFS_UTILS_CMDS[@]}" || exit 1
fi
if $SIGNAPK; then
    SIGNAPK_CMDS=(
        "./gradlew --no-daemon shadowJar"
        "cp -a \"scripts/linux/signapk\" \"$TOOLS_DIR/bin\""
        "cp -a \"signapk/build/libs/signapk-all.jar\" \"$TOOLS_DIR/bin/signapk.jar\""
    )

    BUILD "signapk" "$SRC_DIR/external/signapk" "${SIGNAPK_CMDS[@]}" || exit 1
fi

exit 0
