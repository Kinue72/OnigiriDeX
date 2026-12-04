#!/usr/bin/env bash
# Build and upload split zstd firmware archives to the private GitHub "firmware" draft release.
# Layout matches .github/workflows/release.yml:
#   - onigiri-fw.tar.zst.NN        (donor + SM-F731B + verified SM-S921B_XXV/software)
#   - onigiri-fw-<MODEL>.tar.zst.NN (each additional Flip5 target model != SM-F731B)
# Usage: scripts/upload_ci_firmware.sh --all
#
# Performs a staged replacement: all archives are uploaded and verified on a fresh staging draft
# before swapping tags with the existing "firmware" draft. Requires a single-operator exclusive
# window across all hosts (do not run release.yml, concurrent uploads, or release edits/publishes
# while swapping). All GitHub release and asset mutations are bound to inspected numeric release
# IDs via `gh api` + `curl`, serialized locally with flock when available, verified against
# repo-wide "firmware" ownership before promotion and rollback, and never pass `draft=true` on
# PATCH (so a PATCH can never unpublish a release). The script never deletes GitHub releases
# automatically (GitHub Releases has no conditional If-Draft precondition), preserving superseded
# backup drafts and incomplete staging drafts for explicit operator cleanup.
set -euo pipefail

SRC_DIR="${SRC_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}"
OUT_DIR="${OUT_DIR:-$SRC_DIR/out}"
REPO="${ONIGIRI_REPO:-Kinue72/OnigiriDeX}"
SPLIT_SIZE="${ONIGIRI_FW_SPLIT_SIZE:-1900M}"
RETRY_WAIT="${ONIGIRI_RETRY_WAIT:-2}"

usage() {
    echo "Usage: $0 --all" >&2
    echo "Performs a staged replacement of the private '$REPO' 'firmware' draft release." >&2
}

if [ "$#" -eq 1 ] && { [ "$1" = "-h" ] || [ "$1" = "--help" ]; }; then
    usage
    exit 0
fi
if [ "$#" -ne 1 ] || [ "$1" != "--all" ]; then
    usage
    exit 2
fi

STAGE=""
CFG_TMP=""
STAGING_RELEASE_ID=""
STAGING_TAG=""

FOUND_ID=""
OWNER_COUNT=""
OWNER_SUMMARY=""
SOLE_OWNER_ID=""
SOLE_OWNER_DRAFT=""
HAS_PUBLISHED_OWNER=""
CHECK_ID_DRAFT=""
CHECK_ID_TAG=""
INSPECT_DRAFT=""
INSPECT_TAG=""
INSPECT_UPLOADED_ASSETS=""
GH_UPLOAD_TOKEN=""

load_upload_token() {
    if [ -z "$GH_UPLOAD_TOKEN" ]; then
        GH_UPLOAD_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-$(gh auth token 2>/dev/null || true)}}"
    fi
    if [ -z "$GH_UPLOAD_TOKEN" ]; then
        echo "Missing GitHub authentication token (login with 'gh auth login' or set GH_TOKEN)." >&2
        exit 1
    fi
}

# Inspect all releases tagged "firmware" in $REPO (paginated), retrying up to 3 times on transient errors.
# Optional $1 (CHECK_ID) also reports that release's draft/tag from the exact same paginated snapshot.
# Populates OWNER_COUNT, OWNER_SUMMARY, SOLE_OWNER_ID, SOLE_OWNER_DRAFT, HAS_PUBLISHED_OWNER,
# CHECK_ID_DRAFT, and CHECK_ID_TAG.
inspect_firmware_owners_retry() {
    local CHECK_ID="${1:-}"
    local ATTEMPT RAW PARSED
    OWNER_COUNT=""
    OWNER_SUMMARY=""
    SOLE_OWNER_ID=""
    SOLE_OWNER_DRAFT=""
    HAS_PUBLISHED_OWNER=""
    CHECK_ID_DRAFT=""
    CHECK_ID_TAG=""
    for ATTEMPT in 1 2 3; do
        if RAW="$(gh api --paginate "repos/$REPO/releases?per_page=100")"; then
            PARSED="$(python3 -c '
import json, sys

check_id_raw = sys.argv[1]
check_id = int(check_id_raw) if check_id_raw else None
raw = sys.stdin.read()
dec = json.JSONDecoder()
pos = 0
releases = []
while pos < len(raw):
    while pos < len(raw) and raw[pos].isspace():
        pos += 1
    if pos >= len(raw):
        break
    chunk, pos = dec.raw_decode(raw, pos)
    if isinstance(chunk, list):
        releases.extend(chunk)
    elif isinstance(chunk, dict):
        releases.append(chunk)

matches = [r for r in releases if r.get("tag_name") == "firmware"]
summary_parts = []
has_pub = "false"
for r in matches:
    rid = r.get("id")
    if not isinstance(rid, int) or isinstance(rid, bool):
        sys.exit(f"Unexpected firmware release id: {rid!r}")
    is_draft = r.get("draft") is True
    if not is_draft:
        has_pub = "true"
    kind = "draft" if is_draft else "published"
    summary_parts.append(f"{rid}:{kind}")

check_draft = "-"
check_tag = "-"
if check_id is not None:
    rel = next((r for r in releases if not isinstance(r.get("id"), bool) and r.get("id") == check_id), None)
    if rel is not None:
        check_draft = "true" if rel.get("draft") is True else "false"
        check_tag = rel.get("tag_name") or ""

sole_id = str(matches[0]["id"]) if len(matches) == 1 else "-"
sole_draft = ("true" if matches[0].get("draft") is True else "false") if len(matches) == 1 else "-"
summary = ",".join(summary_parts) if summary_parts else "-"
print(f"{len(matches)} {sole_id} {sole_draft} {has_pub} {summary} {check_draft} {check_tag}")
' "$CHECK_ID" <<< "$RAW")" || return 1
            read -r OWNER_COUNT SOLE_OWNER_ID SOLE_OWNER_DRAFT HAS_PUBLISHED_OWNER OWNER_SUMMARY CHECK_ID_DRAFT CHECK_ID_TAG <<< "$PARSED"
            if [ "$SOLE_OWNER_ID" = "-" ]; then
                SOLE_OWNER_ID=""
                SOLE_OWNER_DRAFT=""
            fi
            if [ "$OWNER_SUMMARY" = "-" ]; then
                OWNER_SUMMARY=""
            fi
            if [ "$CHECK_ID_DRAFT" = "-" ]; then
                CHECK_ID_DRAFT=""
                CHECK_ID_TAG=""
            fi
            return 0
        fi
        if [ "$ATTEMPT" -lt 3 ]; then
            sleep "$RETRY_WAIT"
        fi
    done
    echo "Failed to list releases in $REPO after 3 attempts." >&2
    return 1
}

# Inspect all releases tagged "firmware" in $REPO (paginated) and refuse published or duplicate drafts.
# Sets FOUND_ID (empty when missing and ALLOW_MISSING=true).
find_firmware_release() {
    local ALLOW_MISSING="$1"
    inspect_firmware_owners_retry || exit 1
    if [ "$HAS_PUBLISHED_OWNER" = "true" ]; then
        echo "Refusing to modify published release 'firmware' ($OWNER_SUMMARY) in $REPO." >&2
        exit 1
    fi
    if [ "$OWNER_COUNT" -gt 1 ]; then
        echo "Refusing to modify ambiguous 'firmware' draft releases ($OWNER_SUMMARY) in $REPO; clean up duplicates first." >&2
        exit 1
    fi
    if [ "$OWNER_COUNT" -eq 0 ]; then
        if [ "$ALLOW_MISSING" = "true" ]; then
            FOUND_ID=""
            return 0
        fi
        echo "No draft 'firmware' release found in $REPO." >&2
        exit 1
    fi
    FOUND_ID="$SOLE_OWNER_ID"
}

# Fetch a release by exact numeric ID (retrying up to 3 times on transient gh api errors).
# Sets INSPECT_DRAFT ("true"|"false"), INSPECT_TAG, and INSPECT_UPLOADED_ASSETS ("name size" per uploaded asset).
inspect_release_by_id_retry() {
    local REL_ID="$1"
    local ATTEMPT RAW PARSED
    INSPECT_DRAFT=""
    INSPECT_TAG=""
    INSPECT_UPLOADED_ASSETS=""
    for ATTEMPT in 1 2 3; do
        if RAW="$(gh api "repos/$REPO/releases/$REL_ID")"; then
            PARSED="$(python3 -c '
import json, sys

rel_id = int(sys.argv[1])
rel = json.loads(sys.stdin.read())
if isinstance(rel.get("id"), bool) or rel.get("id") != rel_id:
    sys.exit(1)
draft = "true" if rel.get("draft") is True else "false"
tag = rel.get("tag_name") or ""
print(f"{draft} {tag}")
for asset in rel.get("assets") or []:
    name = asset.get("name")
    size = asset.get("size")
    if isinstance(name, str) and asset.get("state") == "uploaded" and isinstance(size, int) and not isinstance(size, bool):
        print(f"{name} {size}")
' "$REL_ID" <<< "$RAW")" || return 1
            {
                IFS=' ' read -r INSPECT_DRAFT INSPECT_TAG
                INSPECT_UPLOADED_ASSETS="$(cat)"
            } <<< "$PARSED"
            return 0
        fi
        if [ "$ATTEMPT" -lt 3 ]; then
            sleep "$RETRY_WAIT"
        fi
    done
    echo "Failed to inspect release id=$REL_ID in $REPO after 3 attempts." >&2
    return 1
}

# Verify a release by exact numeric ID is draft == true and tag_name == EXPECTED_TAG.
# Exits 1 immediately on safety violations; returns 1 only on transient API failure.
check_release_draft_by_id() {
    local REL_ID="$1"
    local EXPECTED_TAG="$2"
    local RAW
    if ! RAW="$(gh api "repos/$REPO/releases/$REL_ID")"; then
        echo "Failed to inspect release id=$REL_ID in $REPO." >&2
        return 1
    fi
    python3 -c '
import json, sys

rel_id = int(sys.argv[1])
expected_tag = sys.argv[2]
repo = sys.argv[3]
rel = json.loads(sys.stdin.read())
if isinstance(rel.get("id"), bool) or rel.get("id") != rel_id:
    sys.exit(f"Release id mismatch in {repo}: expected {rel_id}, got {rel.get('\''id'\'')!r}.")
if rel.get("draft") is not True:
    sys.exit(f"Refusing to modify published release '\''{rel.get('\''tag_name'\'')}'\'' (id={rel_id}) in {repo}.")
if rel.get("tag_name") != expected_tag:
    sys.exit(f"Refusing to modify release id={rel_id} in {repo}: tag_name changed ({expected_tag} -> {rel.get('\''tag_name'\'')!r}).")
' "$REL_ID" "$EXPECTED_TAG" "$REPO" <<< "$RAW" || exit 1
}

cleanup() {
    if [ -n "$STAGE" ]; then
        rm -rf "$STAGE"
    fi
    if [ -n "$CFG_TMP" ]; then
        rm -rf "$CFG_TMP"
    fi
    if [ -n "$STAGING_RELEASE_ID" ]; then
        echo "Preserving incomplete staging draft release id=$STAGING_RELEASE_ID ('$STAGING_TAG') for explicit cleanup (never deleted automatically)." >&2
        print_inspect_releases "$STAGING_RELEASE_ID"
    fi
}
trap cleanup EXIT

upload_asset_to_id() {
    local REL_ID="$1"
    local EXPECTED_TAG="$2"
    local UPLOAD_BASE="$3"
    local FILE="$4"
    local NAME RESP
    NAME="$(basename "$FILE")"
    check_release_draft_by_id "$REL_ID" "$EXPECTED_TAG" || exit 1
    if ! RESP="$(
        printf 'header = "Authorization: Bearer %s"\n' "$GH_UPLOAD_TOKEN" |
            curl --fail-with-body -sS --config - \
                -X POST \
                -H "Accept: application/vnd.github+json" \
                -H "X-GitHub-Api-Version: 2022-11-28" \
                -H "Content-Type: application/octet-stream" \
                -H "Expect:" \
                --upload-file "$FILE" \
                "${UPLOAD_BASE}?name=${NAME}"
    )"; then
        echo "Failed to upload $NAME to release id=$REL_ID: $RESP" >&2
        exit 1
    fi
}

verify_staged_assets_uploaded() {
    local REL_ID="$1"
    local EXPECTED_TAG="$2"
    inspect_release_by_id_retry "$REL_ID" || return 1
    if [ "$INSPECT_DRAFT" != "true" ]; then
        echo "Refusing to promote published release id=$REL_ID in $REPO." >&2
        return 1
    fi
    if [ "$INSPECT_TAG" != "$EXPECTED_TAG" ]; then
        echo "Refusing to promote release id=$REL_ID in $REPO: tag_name changed ($EXPECTED_TAG -> $INSPECT_TAG)." >&2
        return 1
    fi
    local FILE NAME SIZE
    for FILE in "$STAGE"/onigiri-fw*.tar.zst.*; do
        NAME="$(basename "$FILE")"
        SIZE="$(wc -c < "$FILE" | tr -d '[:space:]')"
        if ! grep -qxF -- "$NAME $SIZE" <<< "$INSPECT_UPLOADED_ASSETS"; then
            echo "Staged part $NAME ($SIZE bytes) is missing, size-mismatched, or not in 'uploaded' state on release id=$REL_ID." >&2
            return 1
        fi
    done
}

print_inspect_releases() {
    local ID
    for ID in "$@"; do
        echo "  gh api repos/$REPO/releases/$ID" >&2
    done
    echo "  gh api --paginate 'repos/$REPO/releases?per_page=100'" >&2
}

# Safely restore OLD_REL from BACKUP back to "firmware", checking NEW_REL, all repo-wide "firmware"
# owners, and OLD_REL before every attempt, then confirming OLD_REL is the sole unpublished owner.
# Returns:
#   0: OLD_REL restored and verified as the sole unpublished "firmware" draft.
#   1: Restore did not apply after 3 attempts; OLD_REL is still unpublished BACKUP and no "firmware" owner exists.
#   2: Stopped for safety (another release owns "firmware", state changed, or state unknown).
restore_old_draft() {
    local OLD_REL="$1"
    local BACKUP="$2"
    local NEW_REL="$3"
    local ATTEMPT OLD_DRAFT OLD_TAG
    for ATTEMPT in 1 2 3; do
        if ! inspect_release_by_id_retry "$NEW_REL"; then
            echo "Cannot confirm state of staged draft id=$NEW_REL during rollback; stopping to avoid duplicate 'firmware' drafts." >&2
            return 2
        fi
        if [ "$INSPECT_TAG" = "firmware" ]; then
            echo "Release id=$NEW_REL already owns 'firmware' (draft=$INSPECT_DRAFT) during rollback; stopping without restoring id=$OLD_REL." >&2
            return 2
        fi
        if ! inspect_firmware_owners_retry; then
            echo "Cannot confirm repo-wide 'firmware' owners during rollback; stopping to avoid duplicate 'firmware' drafts." >&2
            return 2
        fi
        if [ "$OWNER_COUNT" -gt 0 ]; then
            if [ "$OWNER_COUNT" -eq 1 ] && [ "$SOLE_OWNER_ID" = "$OLD_REL" ] && [ "$SOLE_OWNER_DRAFT" = "true" ]; then
                echo "Restored previous draft id=$OLD_REL to 'firmware'; preserved staged release id=$NEW_REL." >&2
                return 0
            fi
            echo "Another release already owns 'firmware' ($OWNER_SUMMARY) during rollback; stopping without restoring id=$OLD_REL." >&2
            return 2
        fi
        if ! inspect_release_by_id_retry "$OLD_REL"; then
            echo "Cannot confirm state of previous draft id=$OLD_REL during rollback; stopping." >&2
            return 2
        fi
        if [ "$INSPECT_DRAFT" != "true" ] || [ "$INSPECT_TAG" != "$BACKUP" ]; then
            echo "Previous release id=$OLD_REL changed state (draft=$INSPECT_DRAFT, tag='$INSPECT_TAG') during rollback; stopping without modifying it." >&2
            return 2
        fi

        gh api -X PATCH "repos/$REPO/releases/$OLD_REL" -f tag_name=firmware >/dev/null || true

        if ! inspect_release_by_id_retry "$OLD_REL"; then
            echo "Cannot confirm state of previous draft id=$OLD_REL after restore attempt $ATTEMPT; stopping." >&2
            return 2
        fi
        OLD_DRAFT="$INSPECT_DRAFT"
        OLD_TAG="$INSPECT_TAG"
        if [ "$OLD_DRAFT" = "true" ] && [ "$OLD_TAG" = "firmware" ]; then
            if ! inspect_firmware_owners_retry; then
                echo "Restored previous draft id=$OLD_REL to 'firmware', but could not confirm sole ownership across $REPO; inspect releases manually." >&2
                return 2
            fi
            if [ "$OWNER_COUNT" -eq 1 ] && [ "$SOLE_OWNER_ID" = "$OLD_REL" ] && [ "$SOLE_OWNER_DRAFT" = "true" ]; then
                echo "Restored previous draft id=$OLD_REL to 'firmware'; preserved staged release id=$NEW_REL." >&2
                return 0
            fi
            echo "Conflict during rollback: multiple or unexpected 'firmware' releases exist ($OWNER_SUMMARY) after restoring id=$OLD_REL; resolve manually." >&2
            return 2
        fi
        if [ "$OLD_DRAFT" != "true" ] || [ "$OLD_TAG" != "$BACKUP" ]; then
            echo "Previous release id=$OLD_REL moved to unexpected state (draft=$OLD_DRAFT, tag='$OLD_TAG') during rollback; stopping." >&2
            return 2
        fi
        if [ "$ATTEMPT" -lt 3 ]; then
            sleep "$RETRY_WAIT"
        fi
    done
    return 1
}

# Validate that PKG_REL under OUT_DIR is a real directory tree (no symlink components) and that
# every explicitly checked required entry (plus its parent folders) is a real non-symlink
# directory, non-empty regular file, valid XML file, or non-empty executable regular file.
# Other paths inside stock system/vendor partitions may legitimately contain Android symlinks.
verify_packaged_tree() {
    local PKG_REL="$1"
    shift
    python3 - "$OUT_DIR" "$PKG_REL" "$@" <<'PY'
import os
import stat
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

out_dir = Path(sys.argv[1])
pkg_rel = sys.argv[2]
specs = sys.argv[3:]

pkg_parts = PurePosixPath(pkg_rel).parts
if not pkg_parts or PurePosixPath(pkg_rel).is_absolute() or any(p in ("", ".", "..") for p in pkg_parts):
    sys.exit(f"Invalid packaged path: {pkg_rel}")

cur = out_dir
for part in pkg_parts:
    cur = cur / part
    try:
        lst = os.lstat(cur)
    except OSError as exc:
        sys.exit(f"Missing packaged directory {cur}: {exc}")
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
        sys.exit(f"Packaged path {cur} must be a real directory (not a symlink or file).")

pkg_root = cur

for spec in specs:
    kind, _, rel = spec.partition(":")
    parts = PurePosixPath(rel).parts
    if not parts or PurePosixPath(rel).is_absolute() or any(p in ("", ".", "..") for p in parts):
        sys.exit(f"Invalid verification path in {pkg_rel}: {rel}")

    node = pkg_root
    for parent_part in parts[:-1]:
        node = node / parent_part
        try:
            plst = os.lstat(node)
        except OSError as exc:
            sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel}: missing parent ({exc})")
        if stat.S_ISLNK(plst.st_mode) or not stat.S_ISDIR(plst.st_mode):
            sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel}: parent '{parent_part}' must be a real directory (not a symlink)")

    target = node / parts[-1]
    try:
        lst = os.lstat(target)
        st = os.stat(target)
    except OSError as exc:
        sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel}: missing or unreadable ({exc})")

    if stat.S_ISLNK(lst.st_mode) or (st.st_dev, st.st_ino) != (lst.st_dev, lst.st_ino):
        sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel} must not be a symlink")

    if kind == "dir":
        if not stat.S_ISDIR(st.st_mode):
            sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel} must be a directory")
    elif kind in ("file", "exec", "xml"):
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
            sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel} must be a non-empty regular file")
        if kind == "exec" and (not (st.st_mode & 0o111) or not os.access(target, os.X_OK)):
            sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel} must be an executable regular file")
        if kind == "xml":
            try:
                ET.parse(target).getroot()
            except (OSError, ET.ParseError) as exc:
                sys.exit(f"Invalid packaged entry in {pkg_rel}: {rel} is not readable valid XML ({exc})")
    else:
        sys.exit(f"Unknown verification spec: {spec}")
PY
}

verify_stock_fw() {
    local MODEL="$1"
    local CSC="$2"
    local ROLE="$3"
    local PINNED_VER="$4"
    local PKG_REL="fw/${MODEL}_${CSC}"
    local FOLDER="$OUT_DIR/$PKG_REL"
    [ -d "$FOLDER" ] || {
        echo "Missing $FOLDER (run onigiri extract_fw first)." >&2
        exit 1
    }
    if [ -e "$FOLDER/.slim" ] || [ -L "$FOLDER/.slim" ]; then
        echo "Refusing to upload slimmed cache shard $FOLDER (.slim marker present); extract full stock firmware first." >&2
        exit 1
    fi
    if [ ! -f "$FOLDER/.extracted" ]; then
        echo "Missing $FOLDER/.extracted (run onigiri extract_fw first)." >&2
        exit 1
    fi
    if [ "$(cat "$FOLDER/.extracted")" != "$PINNED_VER" ]; then
        echo "Mismatched $FOLDER/.extracted (expected '$PINNED_VER'; preserve or move $FOLDER aside before running onigiri extract_fw)." >&2
        exit 1
    fi

    local -a REQ_SPECS=(
        "file:.extracted"
        "file:system/system/build.prop"
        "xml:system/system/etc/floating_feature.xml"
        "file:os_partitions_metadata.txt"
        "dir:system"
        "dir:vendor"
        "dir:product"
        "dir:odm"
        "dir:system_ext"
        "file:fs_config-system"
        "file:file_context-system"
        "file:fs_config-vendor"
        "file:file_context-vendor"
        "file:fs_config-product"
        "file:file_context-product"
        "file:fs_config-odm"
        "file:file_context-odm"
        "file:fs_config-system_ext"
        "file:file_context-system_ext"
        "file:kernel/boot.img"
    )
    if [ "$ROLE" = "donor" ]; then
        DONOR_PKG_REL="$PKG_REL"
        REQ_SPECS+=(
            "file:vendor/build.prop"
            "dir:system/system/saiv/textrecognition"
            "dir:system_ext/etc/selinux/mapping"
            "file:system_ext/etc/selinux/system_ext_sepolicy.cil"
            "file:system/system/etc/selinux/plat_sepolicy.cil"
            "file:system/system/etc/selinux/plat_file_contexts"
            "file:system/system/etc/init/init.rilcommon.rc"
            "file:system/system/etc/init/hw/init.rc"
            "file:system/system/apex/com.android.btservices.apex"
            "file:system/system/bin/surfaceflinger"
            "file:system/system/priv-app/KnoxDesktopLauncher/KnoxDesktopLauncher.apk"
            "file:system/system/priv-app/DesktopModeUiService/DesktopModeUiService.apk"
            "file:system/system/priv-app/DesktopSystemUI/DesktopSystemUI.apk"
            "file:system/system/etc/permissions/privapp-permissions-com.sec.android.app.desktoplauncher.xml"
            "file:system/system/etc/permissions/privapp-permissions-com.sec.android.desktopmode.uiservice.xml"
            "file:system/system/etc/permissions/privapp-permissions-com.sec.android.dexsystemui.xml"
            "file:system/system/framework/framework-res.apk"
            "file:system/system/framework/ssrm.jar"
            "file:system/system/framework/services.jar"
            "file:system/system/priv-app/Telecom/Telecom.apk"
            "file:system/system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk"
        )
        # onigiri/mods/knoxpatch/customize.sh conditionally patches KmxService.apk when present.
        if [ -e "$FOLDER/system/system/priv-app/KmxService/KmxService.apk" ] || [ -L "$FOLDER/system/system/priv-app/KmxService/KmxService.apk" ]; then
            REQ_SPECS+=("file:system/system/priv-app/KmxService/KmxService.apk")
        fi
        local DONOR_SMALI_RAW
        local -a DONOR_SMALI_SPECS=()
        DONOR_SMALI_RAW="$(python3 - "$SRC_DIR" <<'PY'
import sys
from pathlib import Path

src = Path(sys.argv[1])
# Files supplied by S24 adaptive display or prebuilts/samsung/e1qzcx rather than the donor Fold5 tree.
non_donor = {
    "system/priv-app/EnvironmentAdaptiveDisplay/EnvironmentAdaptiveDisplay.apk",
    "system/priv-app/SmartManagerCN/SmartManagerCN.apk",
}
targets = set()
for root in (src / "onigiri/patches", src / "target/b5q/patches", src / "onigiri/mods"):
    if not root.is_dir():
        continue
    for mod in sorted(p for p in root.iterdir() if p.is_dir()):
        if not (mod / "module.prop").is_file() or (mod / "disable").is_file():
            continue
        sm = mod / "smali"
        if not sm.is_dir():
            continue
        # Match make_rom.sh:137 and apply_modules.sh:45: discover every *.apk / *.jar directory
        # under smali/ (including stubs.txt-only targets such as samsungkeystoreutils.jar and StorageManager.apk).
        for entry in sm.rglob("*"):
            if not entry.is_dir() or not entry.name.endswith((".apk", ".jar")):
                continue
            rel = entry.relative_to(sm).as_posix()
            if rel in non_donor:
                continue
            if rel.startswith("system/"):
                targets.add("file:system/" + rel)
            else:
                targets.add("file:" + rel)
for spec in sorted(targets):
    print(spec)
PY
)" || exit 1
        if [ -n "$DONOR_SMALI_RAW" ]; then
            mapfile -t DONOR_SMALI_SPECS <<< "$DONOR_SMALI_RAW"
            REQ_SPECS+=("${DONOR_SMALI_SPECS[@]}")
        fi
    elif [ "$ROLE" = "target" ]; then
        verify_packaged_tree "$PKG_REL" \
            "file:vendor/build.prop" \
            "file:vendor/etc/selinux/plat_sepolicy_vers.txt" || exit 1
        local PRODUCT_NAME CIL_NAME
        PRODUCT_NAME="$(python3 - "$FOLDER/vendor/build.prop" <<'PY'
import re, sys
from pathlib import Path

path = Path(sys.argv[1])
# Match scripts/internal/gen_config_file.sh's `sed -n 's/^ro.product.vendor.name=//p'` exactly:
# split on LF only without stripping trailing whitespace or CR.
vals = []
for line in path.read_bytes().decode("utf-8", "surrogateescape").split("\n"):
    if line.startswith("ro.product.vendor.name="):
        vals.append(line.split("=", 1)[1])
if len(vals) != 1 or not re.fullmatch(r"b5q[a-z]+", vals[0]):
    sys.exit(f"Invalid or missing ro.product.vendor.name in {path}: {vals!r}")
print(vals[0])
PY
)" || exit 1
        CIL_NAME="$(python3 - "$FOLDER/vendor/etc/selinux/plat_sepolicy_vers.txt" <<'PY'
import re, sys
from pathlib import Path

path = Path(sys.argv[1])
first = path.read_bytes().decode("utf-8", "surrogateescape").split("\n", 1)[0]
if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", first):
    sys.exit(f"Invalid plat_sepolicy_vers.txt in {path}: {first!r}")
print(first)
PY
)" || exit 1
        REQ_SPECS+=(
            "file:product/etc/build.prop"
            "file:system_ext/etc/build.prop"
            "file:product/overlay/framework-res__${PRODUCT_NAME}__auto_generated_rro_product.apk"
            "dir:system/system/cameradata"
            "file:system/system/cameradata/camera-feature.xml"
            "dir:system/system/saiv"
            "file:system/system/etc/vintf/compatibility_matrix.device.xml"
            "file:system/system/etc/init/digitalkey_init_ble_tss2.rc"
            "file:system/system/etc/public.libraries-camera.samsung.txt"
            "file:system/system/etc/public.libraries-arcsoft.txt"
            "file:system/system/etc/libnfc-nci.conf"
            "file:system/system/bin/lpm"
            "file:system/system/media/bootsamsung.qmg"
            "file:system/system/media/bootsamsungloop.qmg"
            "file:system/system/media/shutdown.qmg"
            "file:system/system/media/sub_bootsamsung.qmg"
            "file:system/system/media/sub_bootsamsungloop.qmg"
            "file:system/system/media/sub_shutdown.qmg"
            "file:system/system/media/lcd_density.txt"
            "file:system/system/media/sub_lcd_density.txt"
            "file:vendor/etc/ueventd.rc"
            "file:vendor/etc/init/hw/init.samsung.display.rc"
            "file:vendor/lib64/hw/camera.qcom.so"
            "file:vendor/etc/selinux/vendor_sepolicy.cil"
            "file:vendor/etc/selinux/plat_pub_versioned.cil"
            "file:kernel/dtbo.img"
            "file:kernel/init_boot.img"
            "file:kernel/vendor_boot.img"
            "file:kernel/recovery.img"
            "file:avb/vbmeta_patched.img"
            "file:fota/META/misc_info.txt"
            "file:fota/META/dynamic_partitions_info.txt"
            "file:fota/RECOVERY/RAMDISK/system/etc/recovery.fstab"
            "file:fota/OTA/bin/updater"
            "file:fota/OTA/tools/signapk.jar"
            "exec:fota/OTA/tools/ota_from_target_files"
        )
        # stock_blobs/customize.sh conditionally requires both SAIV CNN info files whenever etc/saiv exists.
        if [ -d "$FOLDER/system/system/etc/saiv" ] || [ -L "$FOLDER/system/system/etc/saiv" ]; then
            REQ_SPECS+=(
                "dir:system/system/etc/saiv"
                "file:system/system/etc/saiv/image_understanding/db/aic_classifier/aic_classifier_cnn.info"
                "file:system/system/etc/saiv/image_understanding/db/aic_detector/aic_detector_cnn.info"
            )
        fi
        # onigiri/patches/stock_blobs/customize.sh conditionally copies alsa.conf when present.
        if [ -e "$FOLDER/system/system/usr/share/alsa/alsa.conf" ] || [ -L "$FOLDER/system/system/usr/share/alsa/alsa.conf" ]; then
            REQ_SPECS+=("file:system/system/usr/share/alsa/alsa.conf")
        fi
    fi
    verify_packaged_tree "$PKG_REL" "${REQ_SPECS[@]}" || exit 1
    if [ "$ROLE" = "target" ]; then
        verify_packaged_tree "$DONOR_PKG_REL" "file:system_ext/etc/selinux/mapping/${CIL_NAME}.cil" || exit 1
    fi

    python3 "$SRC_DIR/scripts/verify_fw.py" "${MODEL}/${CSC}" "$FOLDER" >/dev/null || {
        echo "Stock firmware verification failed for ${MODEL}/${CSC} at $FOLDER." >&2
        exit 1
    }
    if [ "$ROLE" = "target" ]; then
        # Run the build's own gen_config_file.sh and enforce prepare_kernel.sh / build_odin.sh guards.
        CFG_TMP="$(mktemp -d)"
        if ! (
            set -uo pipefail
            unset TARGET_CODENAME TARGET_PRODUCT_NAME TARGET_SUPER_PARTITION_SIZE \
                TARGET_SUPER_GROUP_NAME TARGET_SUPER_GROUP_SIZE TARGET_OS_FILE_SYSTEM
            env TARGET_MODEL="$MODEL" SRC_DIR="$SRC_DIR" FW_DIR="$OUT_DIR/fw" OUT_DIR="$CFG_TMP" \
                bash "$SRC_DIR/scripts/internal/gen_config_file.sh" || exit 1
            [ -f "$CFG_TMP/config.sh" ] || exit 1
            # shellcheck disable=SC1091
            source "$CFG_TMP/config.sh" || exit 1
            [[ "$TARGET_CODENAME" = b5q && "$TARGET_PRODUCT_NAME" = "$PRODUCT_NAME" ]] || {
                echo "Invalid TARGET_PRODUCT_NAME '$TARGET_PRODUCT_NAME' generated for $MODEL." >&2
                exit 1
            }
            if [ "$TARGET_OS_FILE_SYSTEM" != "erofs" ]; then
                echo "Unsupported TARGET_OS_FILE_SYSTEM '$TARGET_OS_FILE_SYSTEM' generated for $MODEL (build_odin.sh requires erofs)." >&2
                exit 1
            fi
            if ! [[ "$TARGET_SUPER_PARTITION_SIZE" =~ ^[0-9]+$ && "$TARGET_SUPER_GROUP_SIZE" =~ ^[0-9]+$ ]] ||
                [ "$TARGET_SUPER_GROUP_NAME" = "none" ]; then
                echo "Invalid Flip5 super partition metadata generated for $MODEL." >&2
                exit 1
            fi
        ); then
            echo "Build config generation failed for ${MODEL}/${CSC} at $FOLDER." >&2
            exit 1
        fi
        rm -rf "$CFG_TMP"
        CFG_TMP=""
    fi
}

BASE_SPECS_RAW="$(python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
donor = cfg["donor"]
b = cfg["targets"]["SM-F731B"]
print("donor " + donor["model"] + " " + donor["csc"] + " " + donor["version"])
print("target " + b["model"] + " " + b["csc"] + " " + b["version"])
' "$SRC_DIR/onigiri/configs/firmware.json")"
EXTRA_SPECS_RAW="$(python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
for m, t in cfg["targets"].items():
    if m != "SM-F731B":
        print(m + " " + t["csc"] + " " + t["version"])
' "$SRC_DIR/onigiri/configs/firmware.json")"

mapfile -t BASE_SPECS <<< "$BASE_SPECS_RAW"
EXTRA_SPECS=()
if [ -n "$EXTRA_SPECS_RAW" ]; then
    mapfile -t EXTRA_SPECS <<< "$EXTRA_SPECS_RAW"
fi

BASE_FOLDERS=()
DONOR_PKG_REL=""
for SPEC in "${BASE_SPECS[@]}"; do
    read -r ROLE MODEL CSC PINNED_VER <<< "$SPEC"
    verify_stock_fw "$MODEL" "$CSC" "$ROLE" "$PINNED_VER"
    BASE_FOLDERS+=("fw/${MODEL}_${CSC}")
done

# Every ROM build requires verified S24 adaptive-display inputs (onigiri/mods/eureka/customize.sh).
EAD_REL="fw/SM-S921B_XXV/software"
EAD_SOURCE="$OUT_DIR/$EAD_REL"
EAD_SPECS_RAW="$(python3 - "$SRC_DIR/scripts" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from extract_adaptive_display import FILES

print("file:manifest.json")
for rel in FILES:
    print(f"file:{rel}")
PY
)"
mapfile -t EAD_SPECS <<< "$EAD_SPECS_RAW"
verify_packaged_tree "$EAD_REL" "${EAD_SPECS[@]}" || {
    echo "Missing or invalid $EAD_SOURCE (run python3 scripts/extract_adaptive_display.py <s24.zip> first)." >&2
    exit 1
}
python3 - "$SRC_DIR/scripts" "$EAD_SOURCE" <<'PY' || {
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from extract_adaptive_display import verify_imported_software

verify_imported_software(Path(sys.argv[2]))
PY
    echo "Missing or invalid $EAD_SOURCE (run python3 scripts/extract_adaptive_display.py <s24.zip> first)." >&2
    exit 1
}
BASE_FOLDERS+=("$EAD_REL")

for SPEC in "${EXTRA_SPECS[@]}"; do
    read -r MODEL CSC PINNED_VER <<< "$SPEC"
    verify_stock_fw "$MODEL" "$CSC" "target" "$PINNED_VER"
done

mkdir -p "$OUT_DIR/tmp"
if command -v flock >/dev/null 2>&1; then
    LOCK_FILE="$OUT_DIR/tmp/.upload_ci_firmware.lock"
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
        echo "Another upload_ci_firmware.sh run is already in progress ($LOCK_FILE)." >&2
        exit 1
    fi
else
    echo "Warning: 'flock' is not installed; skipping local concurrency lock (do not run concurrent uploads)." >&2
fi

find_firmware_release true
OLD_ID="$FOUND_ID"

STAGE="$(mktemp -d "${OUT_DIR}/tmp/fw-upload.XXXXXX")"

tar --hard-dereference -C "$OUT_DIR" -cf - "${BASE_FOLDERS[@]}" | zstd -T0 -10 | split -b "$SPLIT_SIZE" -d -a 2 - "$STAGE/onigiri-fw.tar.zst."
for SPEC in "${EXTRA_SPECS[@]}"; do
    read -r MODEL CSC _ <<< "$SPEC"
    tar --hard-dereference -C "$OUT_DIR" -cf - "fw/${MODEL}_${CSC}" | zstd -T0 -10 | split -b "$SPLIT_SIZE" -d -a 2 - "$STAGE/onigiri-fw-${MODEL}.tar.zst."
done

# Re-verify current "firmware" state before creating a staging draft on GitHub.
find_firmware_release true
if [ -n "$OLD_ID" ]; then
    if [ "$FOUND_ID" != "$OLD_ID" ]; then
        echo "Refusing to modify 'firmware' in $REPO: release identity changed ($OLD_ID -> ${FOUND_ID:-missing})." >&2
        exit 1
    fi
elif [ -n "$FOUND_ID" ]; then
    echo "Refusing to overwrite newly created 'firmware' release (id=$FOUND_ID); re-run." >&2
    exit 1
fi

load_upload_token

# Stage all new archives onto a fresh draft release first so upload failures never touch CI's draft.
STAGING_TAG="firmware-staging-$$-$(date +%s)"
if ! CREATED_RAW="$(gh api -X POST "repos/$REPO/releases" \
    -f "tag_name=$STAGING_TAG" \
    -F draft=true \
    -f "name=Firmware for CI (never publish)" \
    -f "body=Pre-extracted pinned Samsung firmware for .github/workflows/release.yml.")"; then
    echo "Failed to confirm creation of staging draft '$STAGING_TAG' in $REPO (an orphan draft may exist on GitHub). Inspect releases:" >&2
    print_inspect_releases
    exit 1
fi
if ! CREATED_META="$(python3 -c '
import json, sys

repo = sys.argv[1]
rel = json.loads(sys.stdin.read())
rel_id = rel.get("id")
upload_base = (rel.get("upload_url") or "").split("{", 1)[0]
if rel.get("draft") is not True or not isinstance(rel_id, int) or isinstance(rel_id, bool) or not upload_base.endswith(f"/releases/{rel_id}/assets"):
    sys.exit(f"Failed to create staging draft release in {repo}: id={rel_id!r}, draft={rel.get('\''draft'\'')!r}")
print(f"{rel_id} {upload_base}")
' "$REPO" <<< "$CREATED_RAW")"; then
    echo "Staging draft '$STAGING_TAG' returned unusable metadata in $REPO (an orphan draft may exist on GitHub). Inspect releases:" >&2
    print_inspect_releases
    exit 1
fi
read -r NEW_ID NEW_UPLOAD_BASE <<< "$CREATED_META"
STAGING_RELEASE_ID="$NEW_ID"

for FILE in "$STAGE"/onigiri-fw*.tar.zst.*; do
    upload_asset_to_id "$NEW_ID" "$STAGING_TAG" "$NEW_UPLOAD_BASE" "$FILE"
done

# Verify every staged part is present, size-matched, and in "uploaded" state before starting the tag swap.
verify_staged_assets_uploaded "$NEW_ID" "$STAGING_TAG" || exit 1

if [ -n "$OLD_ID" ]; then
    find_firmware_release false
    if [ "$FOUND_ID" != "$OLD_ID" ]; then
        echo "Refusing to replace 'firmware' in $REPO: release identity changed ($OLD_ID -> $FOUND_ID)." >&2
        exit 1
    fi
    check_release_draft_by_id "$OLD_ID" "firmware" || exit 1

    # Disarm generic staging-preservation trap before two-ID swap handlers take over.
    STAGING_RELEASE_ID=""
    BACKUP_TAG="firmware-prev-$$-$(date +%s)"

    # Step 1: Move OLD_ID to BACKUP_TAG without setting draft=true (so a concurrent publish can
    # never be turned back into a draft), then re-read OLD_ID to learn its true state.
    gh api -X PATCH "repos/$REPO/releases/$OLD_ID" -f "tag_name=$BACKUP_TAG" >/dev/null || true
    if ! inspect_release_by_id_retry "$OLD_ID"; then
        echo "Could not confirm state of previous draft id=$OLD_ID after backup rename; preserving both id=$OLD_ID and staged id=$NEW_ID." >&2
        echo "Inspect both releases and all 'firmware' owners before making any change:" >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        echo "Only restore id=$OLD_ID after confirming it is still an unpublished '$BACKUP_TAG' draft and no release owns 'firmware'." >&2
        exit 1
    fi
    if [ "$INSPECT_DRAFT" != "true" ]; then
        if [ "$INSPECT_TAG" = "firmware" ]; then
            echo "Previous release id=$OLD_ID was published during backup rename (tag='$INSPECT_TAG'); aborting without modifying it." >&2
            STAGING_RELEASE_ID="$NEW_ID"
        else
            echo "Previous release id=$OLD_ID was published during backup rename and now has tag '$INSPECT_TAG' (check its git tag); aborting promotion." >&2
            echo "Preserving staged draft id=$NEW_ID ('$STAGING_TAG') because 'firmware' currently has no confirmed owner." >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
        fi
        exit 1
    fi
    if [ "$INSPECT_TAG" = "firmware" ]; then
        echo "Backup rename of previous draft id=$OLD_ID did not take effect; leaving it live and preserving staging draft id=$NEW_ID." >&2
        STAGING_RELEASE_ID="$NEW_ID"
        exit 1
    fi
    if [ "$INSPECT_TAG" != "$BACKUP_TAG" ]; then
        echo "Previous draft id=$OLD_ID moved to unexpected tag '$INSPECT_TAG'; preserving both id=$OLD_ID and staged id=$NEW_ID." >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi

    # Step 2: Recheck NEW_ID and confirm no third release now owns "firmware" before promoting NEW_ID.
    if ! inspect_release_by_id_retry "$NEW_ID"; then
        echo "Could not confirm state of staged draft id=$NEW_ID before promotion; preserving both id=$OLD_ID ('$BACKUP_TAG') and id=$NEW_ID." >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi
    if [ "$INSPECT_DRAFT" != "true" ] || [ "$INSPECT_TAG" != "$STAGING_TAG" ]; then
        echo "Refusing to promote release id=$NEW_ID: state changed (draft=$INSPECT_DRAFT, tag='$INSPECT_TAG') before promotion." >&2
        if [ "$INSPECT_TAG" != "firmware" ]; then
            RESTORE_RC=0
            restore_old_draft "$OLD_ID" "$BACKUP_TAG" "$NEW_ID" || RESTORE_RC=$?
            if [ "$RESTORE_RC" -eq 0 ]; then
                print_inspect_releases "$NEW_ID"
            elif [ "$RESTORE_RC" -eq 1 ]; then
                echo "Inspect both releases and all 'firmware' owners before restoring id=$OLD_ID:" >&2
                print_inspect_releases "$OLD_ID" "$NEW_ID"
                echo "Only restore id=$OLD_ID after freshly confirming it is still an unpublished '$BACKUP_TAG' draft and no release owns 'firmware'." >&2
            else
                echo "Inspect both releases and all 'firmware' owners before making any change:" >&2
                print_inspect_releases "$OLD_ID" "$NEW_ID"
            fi
        else
            echo "Inspect both releases and all 'firmware' owners before making any change:" >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
        fi
        exit 1
    fi
    if ! inspect_firmware_owners_retry; then
        echo "Could not confirm repo-wide 'firmware' owners before promotion; preserving both id=$OLD_ID ('$BACKUP_TAG') and staged id=$NEW_ID ('$STAGING_TAG')." >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi
    if [ "$OWNER_COUNT" -ne 0 ]; then
        echo "Refusing to promote staged draft id=$NEW_ID: another release already owns 'firmware' ($OWNER_SUMMARY); preserving id=$OLD_ID ('$BACKUP_TAG') and id=$NEW_ID ('$STAGING_TAG')." >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi

    gh api -X PATCH "repos/$REPO/releases/$NEW_ID" -f tag_name=firmware >/dev/null || true
    if ! inspect_release_by_id_retry "$NEW_ID"; then
        echo "Could not confirm state of promoted draft id=$NEW_ID; preserving both id=$OLD_ID ('$BACKUP_TAG') and id=$NEW_ID to avoid duplicate 'firmware' drafts." >&2
        echo "Inspect both releases and all 'firmware' owners before making any change:" >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi
    NEW_DRAFT="$INSPECT_DRAFT"
    NEW_TAG="$INSPECT_TAG"

    if [ "$NEW_DRAFT" = "true" ] && [ "$NEW_TAG" = "firmware" ]; then
        # Confirm NEW_ID is the sole unpublished "firmware" owner; previous draft OLD_ID is always
        # preserved under BACKUP_TAG (never deleted automatically) for explicit operator cleanup.
        if ! inspect_firmware_owners_retry "$OLD_ID"; then
            echo "Promoted draft id=$NEW_ID to 'firmware', but could not confirm sole ownership across $REPO; retaining backup id=$OLD_ID ('$BACKUP_TAG')." >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
            exit 1
        fi
        if [ "$OWNER_COUNT" -ne 1 ] || [ "$SOLE_OWNER_ID" != "$NEW_ID" ] || [ "$SOLE_OWNER_DRAFT" != "true" ]; then
            echo "Promoted draft id=$NEW_ID to 'firmware', but conflicting 'firmware' releases exist ($OWNER_SUMMARY); retaining backup id=$OLD_ID ('$BACKUP_TAG')." >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
            exit 1
        fi
        if [ "$CHECK_ID_DRAFT" = "true" ] && [ "$CHECK_ID_TAG" = "$BACKUP_TAG" ]; then
            echo "Preserved previous draft id=$OLD_ID under backup tag '$BACKUP_TAG' for explicit cleanup after verifying CI." >&2
        else
            echo "Promoted id=$NEW_ID to 'firmware', leaving previous release id=$OLD_ID untouched (state changed)." >&2
        fi
        print_inspect_releases "$OLD_ID" "$NEW_ID"
    elif [ "$NEW_DRAFT" = "true" ] && [ "$NEW_TAG" = "$STAGING_TAG" ]; then
        echo "Promotion of staged draft id=$NEW_ID did not apply; restoring previous draft id=$OLD_ID to 'firmware'..." >&2
        RESTORE_RC=0
        restore_old_draft "$OLD_ID" "$BACKUP_TAG" "$NEW_ID" || RESTORE_RC=$?
        if [ "$RESTORE_RC" -eq 0 ]; then
            print_inspect_releases "$NEW_ID"
        elif [ "$RESTORE_RC" -eq 1 ]; then
            echo "Failed to restore previous draft id=$OLD_ID; preserving both id=$OLD_ID ('$BACKUP_TAG') and staged id=$NEW_ID ('$STAGING_TAG')." >&2
            echo "Inspect both releases and all 'firmware' owners before restoring id=$OLD_ID:" >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
            echo "Only restore id=$OLD_ID after freshly confirming it is still an unpublished '$BACKUP_TAG' draft and no release owns 'firmware'." >&2
        else
            echo "Inspect both releases and all 'firmware' owners before making any change:" >&2
            print_inspect_releases "$OLD_ID" "$NEW_ID"
        fi
        exit 1
    else
        echo "Unexpected state for release id=$NEW_ID (draft=$NEW_DRAFT, tag='$NEW_TAG'); preserving both id=$OLD_ID and id=$NEW_ID." >&2
        print_inspect_releases "$OLD_ID" "$NEW_ID"
        exit 1
    fi
else
    find_firmware_release true
    if [ -n "$FOUND_ID" ]; then
        echo "Refusing to overwrite newly created 'firmware' release (id=$FOUND_ID); re-run." >&2
        exit 1
    fi
    check_release_draft_by_id "$NEW_ID" "$STAGING_TAG" || exit 1
    STAGING_RELEASE_ID=""
    gh api -X PATCH "repos/$REPO/releases/$NEW_ID" -f tag_name=firmware >/dev/null || true
    if ! inspect_release_by_id_retry "$NEW_ID"; then
        echo "Uploaded draft id=$NEW_ID but could not confirm promotion to 'firmware'; inspect releases before making any change:" >&2
        print_inspect_releases "$NEW_ID"
        exit 1
    fi
    if [ "$INSPECT_DRAFT" != "true" ]; then
        echo "Uploaded release id=$NEW_ID is no longer a draft (draft=$INSPECT_DRAFT, tag='$INSPECT_TAG'); refusing to modify a published release." >&2
        print_inspect_releases "$NEW_ID"
        exit 1
    fi
    if [ "$INSPECT_TAG" != "firmware" ]; then
        echo "Uploaded draft id=$NEW_ID did not promote to 'firmware' (tag='$INSPECT_TAG')." >&2
        echo "Inspect id=$NEW_ID and all 'firmware' owners before finishing manually:" >&2
        print_inspect_releases "$NEW_ID"
        echo "Only promote id=$NEW_ID after freshly confirming it is still an unpublished '$STAGING_TAG' draft and no release owns 'firmware'." >&2
        exit 1
    fi
    if ! inspect_firmware_owners_retry; then
        echo "Promoted draft id=$NEW_ID to 'firmware', but could not confirm sole ownership across $REPO; inspect releases manually." >&2
        print_inspect_releases "$NEW_ID"
        exit 1
    fi
    if [ "$OWNER_COUNT" -ne 1 ] || [ "$SOLE_OWNER_ID" != "$NEW_ID" ] || [ "$SOLE_OWNER_DRAFT" != "true" ]; then
        echo "Promoted draft id=$NEW_ID to 'firmware', but conflicting 'firmware' releases exist ($OWNER_SUMMARY); resolve duplicates manually." >&2
        print_inspect_releases "$NEW_ID"
        exit 1
    fi
fi

echo "Promoted 'firmware' draft release id=$NEW_ID in $REPO."
