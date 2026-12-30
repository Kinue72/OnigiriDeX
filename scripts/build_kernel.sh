#!/usr/bin/env bash

set -eo pipefail

SRC_DIR="${SRC_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}"
KERNEL_DIR="$SRC_DIR/external/kernel"
KERNEL_REVISION="$(git -C "$SRC_DIR" rev-parse :external/kernel)"
PATCHES=("$SRC_DIR"/external/patches/kernel/{,build/}*.patch)

source "$SRC_DIR/onigiri/configs/version.sh"
export SRC_DIR ROM_VERSION KERNEL_RELEASE
export LOCALVERSION="-$KERNEL_VERSION"
unset BUILD_NUMBER

source "$SRC_DIR/scripts/utils/source_patches.sh"
if [[ -e "$KERNEL_DIR/.git" ]]; then
    # The camera and video drivers rewrite these tracked headers with build time and host.
    git -C "$KERNEL_DIR" checkout -- ':(glob)vendor/**/*_generated_h'
    require_clean_source "$KERNEL_DIR"
else
    git -C "$SRC_DIR" submodule update --init --depth 1 external/kernel
fi
[[ "$(git -C "$KERNEL_DIR" rev-parse HEAD)" = "$KERNEL_REVISION" ]]
trap 'status=$?; restore_source_patches || status=1; exit "$status"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
apply_source_patches "$KERNEL_DIR" "${PATCHES[@]}"
export PATH="${TOOLS_DIR:-$SRC_DIR/out/tools}/bin:$PATH"
# extract-cert and sign-file use OpenSSL's ENGINE API, which OpenSSL 4 removed. Hosts on
# OpenSSL 4 (Arch, CachyOS) keep OpenSSL 3 beside it, so link the kernel tools against that.
if [[ -z "${PKG_CONFIG_PATH:-}" && -d /usr/lib/openssl-3/pkgconfig ]]; then
    export PKG_CONFIG_PATH=/usr/lib/openssl-3/pkgconfig
fi

"$KERNEL_DIR/build.sh" ksu oneui
"$SRC_DIR/scripts/package_kernel.sh"
