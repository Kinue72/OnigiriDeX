#!/usr/bin/env bash
# Usage: release <tag> <AP .tar.md5 built from this commit>...
#        release --begin <draft> | --previous <model> | --model <draft> <AP .tar.md5>
#        release --model-ota <draft> <AP name or path> | --check-ota-ready <draft>
#        release --attach-ap <tag|draft> <AP .tar.md5> | --finalize-ap <tag|draft>
#        release --publish <tag> [<draft>] | --ready <draft> | --candidate
#
# Publishes a GitHub release with one Odin AP per Flip5 model (named Onigiri_AP_<model>_..., split
# into parts under GitHub's 2 GiB asset limit), per model OTAs, update.json and version.txt, which
# Settings > Onigiri Software > Software update reads (version.txt for builds before update.json).
# A model's OTAs are one from the previous release, when that release has the model's AP, and
# that one chained after each of the previous release's OTAs (scripts/ota_chain.py), so builds
# several releases back update in one go too. The SM-F731B OTAs keep the name older builds look
# for (Onigiri_OTA_<from>.zip); other models get Onigiri_OTA_<model>_<from>.zip. When too much
# changed for that (a new One UI), the release has a complete build instead, in parts
# (Onigiri_Full_<model>_<version>.zip.N): phones on the previous release install it, and the
# previous release's OTAs come along unchanged to get older builds that far. Released APs are
# kept in out/releases as the base of the next OTA; one that is missing there is read straight
# from the previous release (its images are all an OTA needs, scripts/make_ota.sh).
#
# It works in three steps, so that .github/workflows/release.yml can give each model its own
# machine: --begin starts a draft release, which phones can't see; --model makes one model's
# OTAs and uploads them and its AP to the draft; --publish adds update.json and version.txt,
# checks that everything arrived and makes the release public. With ONIGIRI_DRY_RUN=true it
# deletes the draft instead. Without an option, all three run here. --previous is optional: it
# fetches and unpacks the previous release's AP of a model ahead of --model, which the workflow
# does while the new AP is still building.
#
# The draft carries all --publish needs, so it can be made long before its tag: the workflow
# builds every push to main into the draft candidate-<commit> and, once the checks and every
# model have passed, marks it with --ready (which removes older candidates). A tag on that commit
# only publishes it under its own name, "--publish <tag> <draft>", in seconds. --candidate prints
# that draft when it is ready, was made against what is still the latest release (its OTAs start
# there) and with the signing keys and keybox a build gets now (ONIGIRI_SECRETS, a hash of them:
# a keybox the mirror replaced since is not in the candidate), and nothing otherwise.

set -eo pipefail

case "${1:-}" in
    --begin|--previous|--ready|--finalize-ap|--check-ota-ready) STEP="${1#--}"; [ "$#" -eq 2 ] || STEP="" ;;
    --publish) STEP=publish; [ "$#" -eq 2 ] || [ "$#" -eq 3 ] || STEP="" ;;
    --model|--model-ota|--attach-ap) STEP="${1#--}"; [ "$#" -eq 3 ] || STEP="" ;;
    --candidate) STEP=candidate; [ "$#" -eq 1 ] || STEP="" ;;
    -*) STEP="" ;;
    *) STEP=all; [ "$#" -ge 2 ] || STEP="" ;;
esac
if [ -z "$STEP" ]; then
    sed -n '2,6s/^# //p' "$0" >&2
    exit 1
fi
[ "$STEP" = all ] || shift
# The tag or draft, or for --previous the model.
TAG="${1:-}"
[ "$#" -eq 0 ] || shift

REPO="${ONIGIRI_REPO:-Kinue72/OnigiriDeX}"
RELEASES="$OUT_DIR/releases"
# Builds up to 2026.12.09 download OTAs to /cache (779 MB, which recovery also needs for patching).
# Newer ones can take any size, but past this an OTA saves little over a complete build.
OTA_LIMIT=$((400 * 1024 * 1024))

# RETRY <command>...: GitHub's asset servers drop a request now and then, and one shouldn't cost
# a build that took the better part of an hour.
RETRY()
{
    local WAIT
    for WAIT in 10 30 60; do
        "$@" && return 0
        echo "- Failed, trying again in $WAIT s: $*" >&2
        sleep "$WAIT"
    done
    "$@"
}

# ro.onigiri.version is what phones report and OTAs are named after, so it must be a real commit.
CLEAN_TREE()
{
    if [ -n "$(git -C "$SRC_DIR" status --porcelain --untracked-files=no --ignore-submodules=dirty)" ]; then
        echo "Commit or stash local changes first: a release is named after its commit." >&2
        exit 1
    fi
}

# OTA_NAME <model> <from version>
OTA_NAME()
{
    if [ "$1" = SM-F731B ]; then echo "Onigiri_OTA_$2.zip"; else echo "Onigiri_OTA_${1}_$2.zip"; fi
}

# WORK_DIR_FOR_STEP: WORK, a scratch folder removed at exit, and in it STATE: what each model's
# step leaves for the publish step, which travels in the draft as state-<model>.tar. Its packages
# for update.json (<model>.updates.json), its part of the release notes (<model>.notes.md), the
# files it uploaded (<model>.assets) and the release its OTA starts from (<model>.previous).
WORK_DIR_FOR_STEP()
{
    mkdir -p "$RELEASES" "$OUT_DIR/tmp"
    WORK="$(mktemp -d "$OUT_DIR/tmp/release.XXXXXX")"
    trap 'for _p in "${UPLOADS[@]}"; do kill "$_p" 2> /dev/null || true; done; rm -rf "$WORK"' EXIT
    STATE="$WORK/state"
    mkdir "$STATE"
}

# LOAD_STATE <draft>: the draft's uploaded files in $WORK/draft and every model's state in STATE.
LOAD_STATE()
{
    local FILE
    RETRY gh release view "$1" --repo "$REPO" --json assets --jq '.assets[] | select(.state == "uploaded") | .name' > "$WORK/draft"
    grep -q '^state-.*\.tar$' "$WORK/draft" || return 0
    RETRY gh release download "$1" --repo "$REPO" --pattern 'state-*.tar' --clobber --dir "$WORK"
    # Extract base state first, then overlay state-final-*.tar so folded AP state overrides base
    # OTA state without ever clobbering state-<model>.tar on the draft.
    for FILE in "$WORK"/state-*.tar; do
        [ -f "$FILE" ] || continue
        case "$(basename "$FILE")" in
            state-final-*.tar) continue ;;
        esac
        tar -xf "$FILE" -C "$STATE"
    done
    for FILE in "$WORK"/state-final-*.tar; do
        [ -f "$FILE" ] || continue
        tar -xf "$FILE" -C "$STATE"
    done
}

# What marks a draft ready, for jq: the whole file, not what an upload that failed left behind.
READY_MARK='any(.assets[]; .name == "state-ready.tar" and .state == "uploaded")'

# CANDIDATES [ready]: the drafts of release candidates, or only those marked ready.
CANDIDATES()
{
    local MARKED=true
    [ -z "${1:-}" ] || MARKED="$READY_MARK"
    gh api "repos/$REPO/releases?per_page=100" \
        --jq ".[] | select(.draft and (.tag_name | startswith(\"candidate-\")) and $MARKED) | .tag_name"
}

# REMOVE_DRAFT <draft>: deletes a draft. One marked ready is unmarked first, and fails here when
# that can't be done. Removing the mark is what only one run can do: a tag taking the candidate
# removes it too before it publishes, so whichever comes second stops, and no run removes a
# release that another has made public.
REMOVE_DRAFT()
{
    local MARKED
    MARKED="$(gh release view "$1" --repo "$REPO" --json assets --jq "$READY_MARK")" || return 1
    if [ "$MARKED" = true ]; then
        gh release delete-asset "$1" state-ready.tar --repo "$REPO" --yes || return 1
    fi
    gh release delete "$1" --repo "$REPO" --yes
}

# MODELS: every model, in firmware.json order.
MODELS()
{
    python3 -c 'import json, sys; print(*json.load(open(sys.argv[1]))["targets"])' \
        "$SRC_DIR/onigiri/configs/firmware.json"
}

# The latest published release: PREVIOUS_TAG, its build (PREVIOUS), its uploaded asset names
# ($WORK/assets), its body ($WORK/previous_body.md) and its update.json (PREVIOUS_JSON).
# Honors ONIGIRI_PREVIOUS_TAG when set (e.g. from setup before publish updates releases/latest).
PREVIOUS_RELEASE()
{
    # Preserve an explicitly set ONIGIRI_PREVIOUS_TAG (including empty for a confirmed 404
    # first release) so post-publish jobs never re-query releases/latest and resolve themselves.
    if [ "${ONIGIRI_PREVIOUS_TAG+x}" = x ]; then
        PREVIOUS_TAG="$ONIGIRI_PREVIOUS_TAG"
    elif ! PREVIOUS_TAG="$(gh api "repos/$REPO/releases/latest" --jq .tag_name 2> "$WORK/error")"; then
        grep -q "HTTP 404" "$WORK/error" || { cat "$WORK/error" >&2; exit 1; }
        PREVIOUS_TAG=""
    fi
    PREVIOUS=""
    PREVIOUS_JSON=""
    : > "$WORK/assets"
    : > "$WORK/previous_body.md"
    if [ -n "$PREVIOUS_TAG" ]; then
        RETRY gh release view "$PREVIOUS_TAG" --repo "$REPO" --json assets \
            --jq '.assets[] | select(.state == "uploaded") | .name' > "$WORK/assets"
        RETRY gh release view "$PREVIOUS_TAG" --repo "$REPO" --json body --jq .body > "$WORK/previous_body.md"
        if grep -qx version.txt "$WORK/assets"; then
            # To a file: on stdout, what a failed attempt printed would run into the next one's.
            RETRY gh release download "$PREVIOUS_TAG" --repo "$REPO" --pattern version.txt --clobber --output "$WORK/previous.txt"
            PREVIOUS="$(cut -d " " -f 1 "$WORK/previous.txt")"
            [[ "$PREVIOUS" =~ ^[0-9a-f]{7,40}$ ]] || { echo "Unexpected version.txt in $PREVIOUS_TAG: $PREVIOUS" >&2; exit 1; }
        fi
        if grep -qx update.json "$WORK/assets"; then
            PREVIOUS_JSON="$WORK/previous.json"
            RETRY gh release download "$PREVIOUS_TAG" --repo "$REPO" --pattern update.json --clobber --output "$PREVIOUS_JSON"
        fi
    fi
}

# HAS_COMPLETE_AP <model>: true when $WORK/assets holds both .0 and the final .sha256 commit marker.
HAS_COMPLETE_AP()
{
    local NAME
    NAME="$(sed -n "s/^\(Onigiri_AP_${1}_.*\.tar\.md5\)\.0$/\1/p" "$WORK/assets" | head -n 1)"
    [ -n "$NAME" ] && grep -qxF "$NAME.sha256" "$WORK/assets"
}

# PREVIOUS_AP <model>: the previous release's AP of a model as KEPT, with its images ready for
# make_ota.sh. An AP that isn't kept in out/releases is unpacked straight from the download and
# never lands on disk (KEPT then only names its images). Fails when that release has none for the
# model (or is this very build). Stops loudly if the previous release still has an unfinished AP.
PREVIOUS_AP()
{
    local NAME IMAGES
    # out/releases/<commit>.tar.md5 is the SM-F731B AP (from before other models were built).
    KEPT="$RELEASES/$PREVIOUS.tar.md5"
    [ "$1" = SM-F731B ] || KEPT="$RELEASES/${1}_$PREVIOUS.tar.md5"
    [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$ROM_VERSION" ] || return 1
    # With the AP or its images (what make_ota.sh's UNPACK takes for them) nothing is fetched.
    IMAGES="$OUT_DIR/images/$(basename "$KEPT")"
    [ ! -f "$KEPT" ] && { [ ! -f "$IMAGES/package.md5" ] || [ ! -f "$IMAGES/boot.img" ]; } || return 0
    if ! HAS_COMPLETE_AP "$1"; then
        if awk -v start="<!-- AP_NOTES:$1 -->" -v end="<!-- /AP_NOTES:$1 -->" '
                index($0, start) { inside = 1 }
                inside && index($0, "will attach to this release shortly") { found = 1 }
                index($0, end) { inside = 0 }
                END { exit(found ? 0 : 1) }
            ' "$WORK/previous_body.md"; then
            echo "Previous release $PREVIOUS_TAG still has an unfinished Odin AP for $1: refusing to build without an OTA base." >&2
            echo "Re-run failed jobs on that workflow within the 14-day artifact window, or remove the <!-- AP_NOTES:$1 --> placeholder from the release notes to treat $1 as AP-only." >&2
            exit 1
        fi
        return 1
    fi
    NAME="$(sed -n "s/^\(Onigiri_AP_${1}_.*\.tar\.md5\)\.0$/\1/p" "$WORK/assets" | head -n 1)"
    echo "- Downloading and unpacking the $PREVIOUS_TAG $1 AP"
    # Callers test this function, which turns "set -e" off inside it: stop by hand.
    ONIGIRI_REPO="$REPO" python3 "$SRC_DIR/scripts/fetch_release.py" "$PREVIOUS_TAG" "$NAME" |
        "$SRC_DIR/scripts/make_ota.sh" --unpack "$KEPT" || exit 1
}

# FETCH_PREVIOUS <model>
FETCH_PREVIOUS()
{
    WORK_DIR_FOR_STEP
    PREVIOUS_RELEASE
    if PREVIOUS_AP "$1"; then
        "$SRC_DIR/scripts/make_ota.sh" --unpack "$KEPT"
    else
        echo "- No earlier $1 AP to update from"
    fi
}

BEGIN()
{
    CLEAN_TREE
    local DRAFT
    if DRAFT="$(gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft 2> /dev/null)"; then
        if [ "$DRAFT" != true ]; then
            echo "Release $TAG already exists." >&2
            exit 1
        fi
        # A draft is what a run that failed left behind, or the candidate this one replaces.
        REMOVE_DRAFT "$TAG"
    fi
    gh release create "$TAG" --repo "$REPO" --draft --target "$(git -C "$SRC_DIR" rev-parse HEAD)" \
        --title "Onigiri $TAG" --notes ""
}

# Marks the draft as a candidate a tag can become: state-ready.tar, which travels and goes like
# the models' state and says which signing keys and keybox the build had. Older candidates go only now, so the
# last good one stays usable while its successor builds; one already gone (its tag took it, its
# run was cancelled) is no reason to fail.
READY()
{
    local DRAFT OLDER
    WORK_DIR_FOR_STEP
    echo "${ONIGIRI_SECRETS:-}" > "$STATE/ready"
    tar -cf "$WORK/state-ready.tar" -C "$STATE" ready
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-ready.tar"
    # The candidate is ready: a failure tidying up is no reason to fail its run.
    OLDER="$(CANDIDATES)" || OLDER=""
    for DRAFT in $OLDER; do
        [ "$DRAFT" = "$TAG" ] || REMOVE_DRAFT "$DRAFT" || true
    done
}

# Prints the draft holding this commit's candidate, when a tag can simply become it.
CANDIDATE()
{
    local DRAFT MODEL MODELS
    DRAFT="candidate-$(git -C "$SRC_DIR" rev-parse HEAD)"
    [ "$(gh release view "$DRAFT" --repo "$REPO" --json isDraft,assets --jq ".isDraft and $READY_MARK" 2> /dev/null)" = true ] || return 0
    WORK_DIR_FOR_STEP
    PREVIOUS_RELEASE
    LOAD_STATE "$DRAFT"
    [ -n "${ONIGIRI_SECRETS:-}" ] && [ -f "$STATE/ready" ] && [ "$(cat "$STATE/ready")" = "$ONIGIRI_SECRETS" ] || return 0
    MODELS="$(MODELS)"
    for MODEL in $MODELS; do
        local CUR_HAS_AP=false
        HAS_COMPLETE_AP "$MODEL" && CUR_HAS_AP=true
        # A model's state is the last thing its step uploads. Reject candidates built before the
        # previous release's AP finished attaching (so a tag never ships without OTAs).
        [ -f "$STATE/$MODEL.previous" ] && [ "$(cat "$STATE/$MODEL.previous")" = "${PREVIOUS_TAG}:${CUR_HAS_AP}" ] || return 0
    done
    echo "$DRAFT"
}

# SPLIT <file>: its parts of at most 1900 MiB (GitHub takes files under 2 GiB) in $WORK, as
# reflinks where the file system has them: <name>.0, <name>.1...
SPLIT()
{
    python3 - "$1" "$WORK/$(basename "$1")." << 'PY'
import os
import sys

PART = 1900 << 20
with open(sys.argv[1], "rb") as source:
    size = os.fstat(source.fileno()).st_size
    for index, offset in enumerate(range(0, size, PART)):
        with open(sys.argv[2] + str(index), "wb") as part:
            end = min(offset + PART, size)
            while offset < end:
                copied = os.copy_file_range(source.fileno(), part.fileno(), end - offset, offset)
                if not copied:
                    raise SystemExit("The file changed while it was being split")
                offset += copied
PY
}

# SPLIT_AND_UPLOAD_AP <target-release> <AP path>: splits the AP and uploads every part in parallel, populating PARTS, UPLOADS, UPLOAD_LOGS.
# The caller uploads <AP>.sha256 ONLY AFTER WAIT_UPLOADS succeeds so .sha256 acts as an atomic
# completion marker for the whole AP.
SPLIT_AND_UPLOAD_AP()
{
    local TARGET_REL="$1" AP_PATH="$2" AP_NAME PART
    AP_NAME="$(basename "$AP_PATH")"
    SPLIT "$AP_PATH"
    # Clear any stale completion marker from an earlier failed attempt before replacing AP parts
    # so readers never observe .0 + .sha256 while parts are being re-uploaded.
    RETRY gh release view "$TARGET_REL" --repo "$REPO" --json assets --jq '.assets[].name' > "$WORK/existing-assets"
    if grep -qxF "$AP_NAME.sha256" "$WORK/existing-assets"; then
        RETRY gh release delete-asset "$TARGET_REL" "$AP_NAME.sha256" --repo "$REPO" --yes
    fi
    PARTS=("$WORK/$AP_NAME".[0-9])
    for PART in "${PARTS[@]}"; do
        UPLOAD_LOGS+=("$WORK/upload-$(basename "$PART").log")
        RETRY gh release upload "$TARGET_REL" --repo "$REPO" --clobber "$PART" \
            > "$WORK/upload-$(basename "$PART").log" 2>&1 &
        UPLOADS+=("$!")
    done
}

WAIT_UPLOADS()
{
    local UPLOAD_FAILED=false idx
    for idx in "${!UPLOADS[@]}"; do
        if ! wait "${UPLOADS[$idx]}"; then
            cat "${UPLOAD_LOGS[$idx]}" >&2
            UPLOAD_FAILED=true
        fi
    done
    UPLOADS=()
    UPLOAD_LOGS=()
    ! $UPLOAD_FAILED || exit 1
}

AP_NOTES_BLOCK()
{
    local MODEL="$1" NAME="$2"
    shift 2
    local JOIN
    JOIN="$(printf '%s+' "$@")"
    cat << EOF
<!-- AP_NOTES:$MODEL -->
**$MODEL, new install or any other build:** download every \`$NAME.N\` part, join them and flash the result as AP with Odin (see [flashing](https://github.com/$REPO/blob/main/docs/flashing.md)):
- macOS / Linux: \`cat $NAME.? > $NAME\`
- Windows: \`copy /b ${JOIN%+} $NAME\`

Check it against \`$NAME.sha256\`.
<!-- /AP_NOTES:$MODEL -->
EOF
}

# BUILD_MODEL_OTAS <model> <AP path>: builds the direct OTA and chains + signs older OTAs in
# parallel (bounded to nproc JVMs), or a complete build when the OTA would be too big, populating
# ASSETS, OTAS, HAD_PREV_AP and appending to NOTES.
BUILD_MODEL_OTAS()
{
    local MODEL="$1" AP_PATH="$2"
    local OTA FULL CHAIN CHAINED FROM FROM_TAGS PREFIX PART PID MAX_SIGN STEPS SIZE STATUS=0
    local DL_PIDS=() CHAIN_FROMS=() STEP_FROMS=() SIGN_PIDS=()
    HAD_PREV_AP=false
    OTA="$WORK/$(OTA_NAME "$MODEL" "$PREVIOUS")"
    FULL=""

    PREVIOUS_AP "$MODEL" || return 0
    HAD_PREV_AP=true
    "$SRC_DIR/scripts/make_ota.sh" "$KEPT" "$AP_PATH" "$OTA" || STATUS=$?
    # 3: the builds have too little in common.
    [ "$STATUS" = 0 ] || [ "$STATUS" = 3 ] || exit "$STATUS"
    if [ "$STATUS" = 0 ] && [ "$(stat -c %s "$OTA")" -le "$OTA_LIMIT" ]; then
        ASSETS+=("$OTA")
        OTAS+=("$PREVIOUS:$OTA")
    else
        FULL="$WORK/Onigiri_Full_${MODEL}_$ROM_VERSION.zip"
        "$SRC_DIR/scripts/make_ota.sh" --full "$AP_PATH" "$FULL"
        SIZE="$(numfmt --to=si --format=%.1f --suffix=B "$(stat -c %s "$FULL")")"
        SPLIT "$FULL"
        rm "${FULL:?}"
        for PART in "$FULL".[0-9]; do
            ASSETS+=("$PART")
            OTAS+=("full:$PART")
        done
    fi

    # Each OTA of the previous release, with this one after it, takes its build here in one go. A
    # complete build can't follow another package, so then they stay what they are, a step to the
    # previous release, and so does one that already was such a step or that gets too big.
    CHAINED=0
    PREFIX="$(OTA_NAME "$MODEL" "")"
    STEPS="$(python3 "$SRC_DIR/scripts/ota_manifest.py" steps "$PREVIOUS_JSON" "$MODEL")"
    mkdir -p "$WORK/chain"
    for FROM in $(sed -n "s/^${PREFIX%.zip}\([0-9a-f]\{7,40\}\)\.zip$/\1/p" "$WORK/assets"); do
        [ "$FROM" != "$ROM_VERSION" ] || continue
        CHAIN="$(OTA_NAME "$MODEL" "$FROM")"
        RETRY gh release download "$PREVIOUS_TAG" --repo "$REPO" --pattern "$CHAIN" --clobber --dir "$WORK/chain" &
        DL_PIDS+=("$!")
        if [ -n "$FULL" ] || [[ " $STEPS " == *" $FROM "* ]]; then STEP_FROMS+=("$FROM"); else CHAIN_FROMS+=("$FROM"); fi
    done
    for PID in "${DL_PIDS[@]}"; do
        wait "$PID"
    done
    # Chain and sign older OTAs in parallel, capped at nproc JVMs to avoid OOM on 16 GB runners.
    MAX_SIGN="$(nproc 2> /dev/null || echo 2)"
    for FROM in "${CHAIN_FROMS[@]}"; do
        while [ "${#SIGN_PIDS[@]}" -ge "$MAX_SIGN" ]; do
            wait "${SIGN_PIDS[0]}"
            SIGN_PIDS=("${SIGN_PIDS[@]:1}")
        done
        CHAIN="$(OTA_NAME "$MODEL" "$FROM")"
        (
            python3 "$SRC_DIR/scripts/ota_chain.py" "$WORK/chain/unsigned-$FROM.zip" "$WORK/chain/$CHAIN" "$OTA"
            signapk -w "$SRC_DIR/security/onigiri_ota.x509.pem" "$SRC_DIR/security/onigiri_ota.pk8" \
                "$WORK/chain/unsigned-$FROM.zip" "$WORK/$CHAIN"
            rm "${WORK:?}/chain/unsigned-$FROM.zip"
        ) &
        SIGN_PIDS+=("$!")
    done
    for PID in "${SIGN_PIDS[@]}"; do
        wait "$PID"
    done
    for FROM in "${CHAIN_FROMS[@]}"; do
        CHAIN="$(OTA_NAME "$MODEL" "$FROM")"
        if [ "$(stat -c %s "$WORK/$CHAIN")" -le "$OTA_LIMIT" ]; then
            ASSETS+=("$WORK/$CHAIN")
            OTAS+=("$FROM:$WORK/$CHAIN")
            CHAINED=$((CHAINED + 1))
        else
            STEP_FROMS+=("$FROM")
        fi
    done
    for FROM in "${STEP_FROMS[@]}"; do
        CHAIN="$WORK/chain/$(OTA_NAME "$MODEL" "$FROM")"
        ASSETS+=("$CHAIN")
        OTAS+=("step:$FROM:$CHAIN")
    done

    if [ -n "$FULL" ]; then
        echo "- $MODEL: complete build ($SIZE) for $PREVIOUS_TAG, which older builds update to first"
        NOTES+="**$MODEL, updating from $PREVIOUS_TAG:** Settings > Onigiri Software > Software update. So much changed that it downloads a complete build ($SIZE, so use Wi-Fi), asks before it restarts and installs it in recovery; your data stays. An older build gets a small update to $PREVIOUS_TAG first: check again after that one."$'\n\n'
    else
        echo "- $MODEL: OTA from $PREVIOUS_TAG, chained for $CHAINED older builds"
        FROM_TAGS="$PREVIOUS_TAG"
        [ "$CHAINED" = 0 ] || FROM_TAGS+=" or earlier"
        NOTES+="**$MODEL, updating from $FROM_TAGS:** Settings > Onigiri Software > Software update. It downloads only what changed and installs it in recovery; your data stays.${STEP_FROMS[0]:+ Some older builds take more than one update to get here: check again after the first.}"$'\n\n'
    fi
}

# MODEL <AP>
MODEL()
{
    CLEAN_TREE
    local AP NAME MODEL KEPT
    local ASSETS=() OTAS=() PARTS=() UPLOADS=() UPLOAD_LOGS=() NOTES=""
    AP="$(realpath "$1")"
    NAME="$(basename "$AP")"
    if [[ "$NAME" != *"_${ROM_VERSION}_"* ]]; then
        echo "$AP was not built from this commit ($ROM_VERSION)." >&2
        exit 1
    fi
    MODEL="$(sed -n 's/^Onigiri_AP_\(SM-[A-Z0-9]*\)_.*/\1/p' <<< "$NAME")"
    WORK_DIR_FOR_STEP
    LOAD_STATE "$TAG"
    if [ -z "$MODEL" ] || [ -e "$STATE/$MODEL.assets" ]; then
        echo "$NAME: expected one Onigiri_AP_<model>_... per model." >&2
        exit 1
    fi
    PREVIOUS_RELEASE

    # The AP is most of the upload and nothing below changes it: send it while the OTAs are made.
    SPLIT_AND_UPLOAD_AP "$TAG" "$AP"
    BUILD_MODEL_OTAS "$MODEL" "$AP"
    NOTES+="$(AP_NOTES_BLOCK "$MODEL" "$NAME" "${PARTS[@]##*/}")"$'\n\n'

    WAIT_UPLOADS
    # Upload .sha256 last, after every AP part succeeded, as the atomic AP completion marker.
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$AP.sha256" "${ASSETS[@]}"

    python3 "$SRC_DIR/scripts/ota_manifest.py" updates "$STATE/$MODEL.updates.json" "$MODEL" "${OTAS[@]}"
    printf '%s' "$NOTES" > "$STATE/$MODEL.notes.md"
    printf '%s\n' "$NAME.sha256" "${PARTS[@]##*/}" "${ASSETS[@]##*/}" > "$STATE/$MODEL.assets"
    echo "${PREVIOUS_TAG}:${HAD_PREV_AP}" > "$STATE/$MODEL.previous"
    # Last: with it in the draft, this model is complete.
    tar -cf "$WORK/state-$MODEL.tar" -C "$STATE" "$MODEL.updates.json" "$MODEL.notes.md" "$MODEL.assets" "$MODEL.previous"
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-$MODEL.tar"

    KEPT="$RELEASES/$ROM_VERSION.tar.md5"
    [ "$MODEL" = SM-F731B ] || KEPT="$RELEASES/${MODEL}_$ROM_VERSION.tar.md5"
    ln -f "$AP" "$KEPT"
    echo "- $MODEL: uploaded to the $TAG draft"
}

# MODEL_OTA <AP name or path>: OTA-first release step for CI. Uses the unpacked partition images
# built by `build_odin --images-only` (skipping the 8.5 GB Odin AP pack + upload so OTAs ship in
# ~2-3 minutes); the Odin AP attaches asynchronously via `--attach-ap` + `--finalize-ap`.
MODEL_OTA()
{
    CLEAN_TREE
    local AP NAME MODEL KEPT
    local ASSETS=() OTAS=() UPLOADS=() UPLOAD_LOGS=() NOTES=""
    AP="$(realpath -m "$1")"
    NAME="$(basename "$AP")"
    if [[ "$NAME" != *"_${ROM_VERSION}_"* ]]; then
        echo "$AP was not built from this commit ($ROM_VERSION)." >&2
        exit 1
    fi
    MODEL="$(sed -n 's/^Onigiri_AP_\(SM-[A-Z0-9]*\)_.*/\1/p' <<< "$NAME")"
    WORK_DIR_FOR_STEP
    LOAD_STATE "$TAG"
    if [ -z "$MODEL" ] || [ -e "$STATE/$MODEL.assets" ]; then
        echo "$NAME: expected one Onigiri_AP_<model>_... per model." >&2
        exit 1
    fi
    PREVIOUS_RELEASE

    BUILD_MODEL_OTAS "$MODEL" "$AP"
    NOTES+="$(cat << EOF
<!-- AP_NOTES:$MODEL -->
**$MODEL, new install or any other build:** full Odin AP is building in the background and will attach to this release shortly.
<!-- /AP_NOTES:$MODEL -->
EOF
)"$'\n\n'

    [ "${#ASSETS[@]}" = 0 ] || RETRY gh release upload "$TAG" --repo "$REPO" --clobber "${ASSETS[@]}"

    python3 "$SRC_DIR/scripts/ota_manifest.py" updates "$STATE/$MODEL.updates.json" "$MODEL" "${OTAS[@]}"
    printf '%s' "$NOTES" > "$STATE/$MODEL.notes.md"
    if [ "${#ASSETS[@]}" -gt 0 ]; then
        printf '%s\n' "${ASSETS[@]##*/}" > "$STATE/$MODEL.assets"
    else
        : > "$STATE/$MODEL.assets"
    fi
    echo "${PREVIOUS_TAG}:${HAD_PREV_AP}" > "$STATE/$MODEL.previous"
    tar -cf "$WORK/state-$MODEL.tar" -C "$STATE" "$MODEL.updates.json" "$MODEL.notes.md" "$MODEL.assets" "$MODEL.previous"
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-$MODEL.tar"
    echo "- $MODEL: OTA uploaded to the $TAG draft"
}

# CHECK_OTA_READY: succeeds only when every model in firmware.json has at least one OTA uploaded
# in the draft. When any model is AP-only (its first release), publish waits for odin_ap.
CHECK_OTA_READY()
{
    local MODEL MODELS
    WORK_DIR_FOR_STEP
    if [ "${ONIGIRI_DRY_RUN:-}" != true ] &&
            [ "$(RETRY gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft)" = false ]; then
        return 0
    fi
    LOAD_STATE "$TAG"
    MODELS="$(MODELS)"
    for MODEL in $MODELS; do
        if [ ! -f "$STATE/$MODEL.assets" ] || ! grep -Eq '\.zip(\.[0-9])?$' "$STATE/$MODEL.assets"; then
            echo "- $MODEL has no OTA in $TAG: deferring publish until Odin APs attach." >&2
            return 1
        fi
    done
    return 0
}

# ATTACH_AP <AP .tar.md5>: attaches one model's Odin AP parts and checksum to an existing draft
# or already-published release TAG, leaving state-ap-<model>.tar for --finalize-ap.
ATTACH_AP()
{
    CLEAN_TREE
    local AP NAME MODEL
    local PARTS=() UPLOADS=() UPLOAD_LOGS=()
    AP="$(realpath "$1")"
    NAME="$(basename "$AP")"
    if [[ "$NAME" != *"_${ROM_VERSION}_"* ]]; then
        echo "$AP was not built from this commit ($ROM_VERSION)." >&2
        exit 1
    fi
    MODEL="$(sed -n 's/^Onigiri_AP_\(SM-[A-Z0-9]*\)_.*/\1/p' <<< "$NAME")"
    [ -n "$MODEL" ] || { echo "$NAME: expected Onigiri_AP_<model>_..." >&2; exit 1; }
    WORK_DIR_FOR_STEP

    SPLIT_AND_UPLOAD_AP "$TAG" "$AP"
    WAIT_UPLOADS
    # Upload .sha256 only after all AP parts are completely uploaded.
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$AP.sha256"

    AP_NOTES_BLOCK "$MODEL" "$NAME" "${PARTS[@]##*/}" > "$STATE/$MODEL.ap-notes.md"
    printf '%s\n' "$NAME.sha256" "${PARTS[@]##*/}" > "$STATE/$MODEL.ap-assets"
    tar -cf "$WORK/state-ap-$MODEL.tar" -C "$STATE" "$MODEL.ap-notes.md" "$MODEL.ap-assets"
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-ap-$MODEL.tar"
    echo "- $MODEL: Odin AP attached to $TAG"
}

# FINALIZE_AP: folds all attached state-ap-*.tar into TAG (updating release notes on a published
# release, or writing state-final-<model>.tar on a candidate/deferred draft, or deleting a dry-run draft).
# Idempotent across retries even if an earlier attempt partially deleted state-ap-*.tar.
FINALIZE_AP()
{
    local FILE MODEL MODELS IS_DRAFT AP_COUNT=0
    WORK_DIR_FOR_STEP
    IS_DRAFT="$(RETRY gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft)"
    RETRY gh release view "$TAG" --repo "$REPO" --json assets --jq '.assets[] | select(.state == "uploaded") | .name' > "$WORK/draft"
    if grep -q '^state-ap-.*\.tar$' "$WORK/draft"; then
        RETRY gh release download "$TAG" --repo "$REPO" --pattern 'state-ap-*.tar' --clobber --dir "$WORK"
        for FILE in "$WORK"/state-ap-*.tar; do
            tar -xf "$FILE" -C "$STATE"
        done
    fi

    MODELS="$(MODELS)"
    sort -u "$WORK/draft" > "$WORK/uploaded"
    [ "$IS_DRAFT" != true ] || LOAD_STATE "$TAG"
    [ "$IS_DRAFT" = true ] || RETRY gh release view "$TAG" --repo "$REPO" --json body --jq .body > "$WORK/body.md"

    # Verify every model either has state-ap-<model>.tar (with all listed assets uploaded) OR was
    # already finalized in an earlier attempt (complete AP uploaded + no pending placeholder).
    for MODEL in $MODELS; do
        if [ -f "$STATE/$MODEL.ap-assets" ]; then
            while IFS= read -r ASSET; do
                [ -n "$ASSET" ] || continue
                grep -qxF "$ASSET" "$WORK/uploaded" || { echo "Missing AP asset on $TAG: $ASSET" >&2; exit 1; }
                AP_COUNT=$((AP_COUNT + 1))
            done < "$STATE/$MODEL.ap-assets"
        else
            local AP_BASE
            AP_BASE="$(sed -n "s/^\(Onigiri_AP_${MODEL}_.*\.tar\.md5\)\.0$/\1/p" "$WORK/uploaded" | head -n 1)"
            if [ -z "$AP_BASE" ] || ! grep -qxF "$AP_BASE.sha256" "$WORK/uploaded"; then
                echo "Missing state-ap-$MODEL.tar and complete AP on $TAG" >&2
                exit 1
            fi
            if [ "$IS_DRAFT" = true ]; then
                [ -f "$STATE/$MODEL.assets" ] && grep -qxF "$AP_BASE.sha256" "$STATE/$MODEL.assets" || {
                    echo "Missing state-ap-$MODEL.tar before candidate/draft fold on $TAG" >&2
                    exit 1
                }
            elif awk -v start="<!-- AP_NOTES:$MODEL -->" -v end="<!-- /AP_NOTES:$MODEL -->" '
                    index($0, start) { inside = 1 }
                    inside && index($0, "will attach to this release shortly") { found = 1 }
                    index($0, end) { inside = 0 }
                    END { exit(found ? 0 : 1) }
                ' "$WORK/body.md"; then
                echo "Missing state-ap-$MODEL.tar while placeholder still present on $TAG" >&2
                exit 1
            fi
        fi
    done

    if [ "${ONIGIRI_DRY_RUN:-}" = true ]; then
        echo "- Dry run: Odin AP assets verified on $TAG ($AP_COUNT AP files); deleting draft."
        gh release delete "$TAG" --repo "$REPO" --yes
        return 0
    fi

    if [ "$IS_DRAFT" = true ]; then
        # Candidate or deferred AP-only draft: fold AP notes & assets into state-final-<model>.tar
        # idempotently (sort -u) without clobbering state-<model>.tar so retries stay recoverable.
        for MODEL in $MODELS; do
            [ -f "$STATE/$MODEL.ap-assets" ] && [ -f "$STATE/$MODEL.assets" ] || continue
            { cat "$STATE/$MODEL.assets"; cat "$STATE/$MODEL.ap-assets"; } | sort -u > "$STATE/$MODEL.assets.new"
            mv "$STATE/$MODEL.assets.new" "$STATE/$MODEL.assets"
            python3 - "$STATE/$MODEL.notes.md" "$STATE/$MODEL.ap-notes.md" "$MODEL" << 'PY'
import re, sys
from pathlib import Path
notes_p, ap_p, model = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
notes = notes_p.read_text()
ap_block = ap_p.read_text().strip()
pat = re.compile(rf"<!-- AP_NOTES:{re.escape(model)} -->.*?<!-- /AP_NOTES:{re.escape(model)} -->", re.S)
updated = pat.sub(lambda _: ap_block, notes) if pat.search(notes) else notes + "\n" + ap_block + "\n"
notes_p.write_text(updated)
PY
            tar -cf "$WORK/state-final-$MODEL.tar" -C "$STATE" "$MODEL.updates.json" "$MODEL.notes.md" "$MODEL.assets" "$MODEL.previous"
            RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-final-$MODEL.tar"
        done
    else
        # Published release: replace the AP placeholder blocks in the live release body.
        if ls "$STATE"/*.ap-notes.md > /dev/null 2>&1; then
            python3 - "$WORK/body.md" "$STATE" << 'PY'
import re, sys
from pathlib import Path
body_p, state_dir = Path(sys.argv[1]), Path(sys.argv[2])
body = body_p.read_text()
for ap_p in sorted(state_dir.glob("*.ap-notes.md")):
    model = ap_p.name.removesuffix(".ap-notes.md")
    ap_block = ap_p.read_text().strip()
    pat = re.compile(rf"<!-- AP_NOTES:{re.escape(model)} -->.*?<!-- /AP_NOTES:{re.escape(model)} -->", re.S)
    if pat.search(body):
        body = pat.sub(lambda _: ap_block, body)
    else:
        body = body.rstrip() + "\n\n" + ap_block + "\n"
body_p.write_text(body)
PY
            RETRY gh release edit "$TAG" --repo "$REPO" --notes-file "$WORK/body.md"
        fi
    fi

    for FILE in "$WORK"/state-ap-*.tar; do
        [ -f "$FILE" ] || continue
        RETRY gh release delete-asset "$TAG" "$(basename "$FILE")" --repo "$REPO" --yes
    done
    echo "- Finalized Odin AP notes on $TAG"
}

# PUBLISH [<draft>]: the draft (the one named after the tag unless given) becomes release TAG.
PUBLISH()
{
    local DRAFT="${1:-$TAG}"
    local MODEL MODELS FILE OLDER IS_DRAFT CURRENT_LATEST=""
    WORK_DIR_FOR_STEP
    if [ "${ONIGIRI_DRY_RUN:-}" != true ] && [ "$DRAFT" = "$TAG" ]; then
        IS_DRAFT="$(RETRY gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft)"
        if [ "$IS_DRAFT" = false ]; then
            # Retry after --draft=false already succeeded: finish removing any leftover state-*.tar.
            RETRY gh release view "$TAG" --repo "$REPO" --json assets --jq '.assets[].name' > "$WORK/leftover"
            while IFS= read -r FILE; do
                [[ "$FILE" == state-*.tar && "$FILE" != state-ap-*.tar ]] || continue
                RETRY gh release delete-asset "$TAG" "$FILE" --repo "$REPO" --yes
            done < "$WORK/leftover"
            echo "- Release $TAG already published; cleaned up any leftover state files"
            return 0
        fi
    fi
    LOAD_STATE "$DRAFT"
    if ! ls "$STATE"/*.assets > /dev/null 2>&1; then
        echo "No model has been released for $DRAFT yet (release --model)." >&2
        exit 1
    fi
    PREVIOUS_RELEASE

    # What's new, shown on the phone and under the install notes: the pull requests merged since
    # the previous release.
    gh api "repos/$REPO/releases/generate-notes" -f tag_name="$TAG" \
        -f target_commitish="$(git -C "$SRC_DIR" rev-parse HEAD)" ${PREVIOUS_TAG:+-f previous_tag_name="$PREVIOUS_TAG"} \
        --jq .body > "$WORK/notes.md"
    python3 "$SRC_DIR/scripts/ota_manifest.py" manifest "$WORK/update.json" "$TAG" "$ROM_VERSION" "$WORK/notes.md" \
        "$PREVIOUS_JSON" "$STATE"/*.updates.json
    echo "$ROM_VERSION $TAG" > "$WORK/version.txt"
    RETRY gh release upload "$DRAFT" --repo "$REPO" --clobber "$WORK/version.txt" "$WORK/update.json"

    # Phones follow update.json as soon as the release is public: every file must be there first.
    gh release view "$DRAFT" --repo "$REPO" --json assets --jq '.assets[] | select(.state == "uploaded") | .name' |
        grep -v '^state-.*\.tar$' | sort > "$WORK/uploaded"
    { cat "$STATE"/*.assets; echo version.txt; echo update.json; } | grep -v '^$' | sort -u > "$WORK/expected"
    if ! diff "$WORK/expected" "$WORK/uploaded" >&2; then
        echo "The $DRAFT draft doesn't hold exactly the files that were made (< missing, > unexpected)." >&2
        exit 1
    fi

    # Each model's notes in firmware.json order (a glob would put the SM-F7310 before the B). The
    # list is read first: a failure inside "for ... in $(...)" wouldn't stop the script.
    MODELS="$(MODELS)"
    for MODEL in $MODELS; do
        [ ! -f "$STATE/$MODEL.notes.md" ] || cat "$STATE/$MODEL.notes.md"
    done > "$WORK/body.md"
    cat "$WORK/notes.md" >> "$WORK/body.md"
    if [ "${ONIGIRI_DRY_RUN:-}" = true ]; then
        echo "- Dry run: $TAG would be published with $(wc -l < "$WORK/uploaded") files and these notes:"
        cat "$WORK/body.md" "$WORK/update.json"
        if [ "${ONIGIRI_KEEP_DRY_RUN:-}" != true ]; then
            gh release delete "$DRAFT" --repo "$REPO" --yes
        fi
    else
        # Verify releases/latest has not moved on since this run's OTA base was pinned (prevents a
        # retried publish or deferred finalize_ap from superseding a newer tag with --latest).
        if [ "${ONIGIRI_PREVIOUS_TAG+x}" = x ]; then
            if ! CURRENT_LATEST="$(gh api "repos/$REPO/releases/latest" --jq .tag_name 2> "$WORK/latest.err")"; then
                grep -q "HTTP 404" "$WORK/latest.err" || { cat "$WORK/latest.err" >&2; exit 1; }
                CURRENT_LATEST=""
            fi
            if [ "$CURRENT_LATEST" != "$PREVIOUS_TAG" ]; then
                echo "Refusing to publish stale release $TAG: releases/latest changed from ${PREVIOUS_TAG:-none} to ${CURRENT_LATEST:-none}." >&2
                exit 1
            fi
        fi
        # A candidate takes the tag's name, still a draft, so no run finds it as a candidate any
        # more. Then its ready mark has to go, and this stops if it is gone: another run removed
        # it to delete the candidate (REMOVE_DRAFT).
        if [ "$DRAFT" != "$TAG" ]; then
            RETRY gh release edit "$DRAFT" --repo "$REPO" --tag "$TAG"
            DRAFT="$TAG"
            gh release delete-asset "$DRAFT" state-ready.tar --repo "$REPO" --yes
            rm -f "$WORK/state-ready.tar"
        fi
        # Publish before removing state-*.tar so a failed publish preserves all draft state for
        # retries; if asset cleanup fails partway through, a retry hits the already-published path
        # above and finishes removing leftover state-*.tar files.
        RETRY gh release edit "$DRAFT" --repo "$REPO" --tag "$TAG" --title "Onigiri $TAG" --draft=false --latest \
            --notes-file "$WORK/body.md"
        for FILE in "$WORK"/state-*.tar; do
            [ -f "$FILE" ] || continue
            RETRY gh release delete-asset "$DRAFT" "$(basename "$FILE")" --repo "$REPO" --yes
        done
        echo "- Released $TAG ($ROM_VERSION: $(cd "$STATE" && ls -- *.assets | sed 's/\.assets$//' | xargs))"
        # Ready candidates were made to update the release before this one. The release is out:
        # one that won't go is only left behind, and never taken (its OTAs start too early). A
        # candidate still building is left to its run: a model it has not started updates from
        # this release, and it is only taken when all of them do.
        # The release is public: nothing here may fail the run any more.
        OLDER="$(CANDIDATES ready)" || OLDER=""
        for DRAFT in $OLDER; do
            REMOVE_DRAFT "$DRAFT" || true
        done
    fi
}

case "$STEP" in
    begin) BEGIN ;;
    previous) FETCH_PREVIOUS "$TAG" ;;
    model) MODEL "$1" ;;
    model-ota) MODEL_OTA "$1" ;;
    check-ota-ready) CHECK_OTA_READY ;;
    attach-ap) ATTACH_AP "$1" ;;
    finalize-ap) FINALIZE_AP ;;
    publish) PUBLISH "$@" ;;
    ready) READY ;;
    candidate) CANDIDATE ;;
    all)
        BEGIN
        for AP in "$@"; do
            ( MODEL "$AP" )
        done
        PUBLISH
        ;;
esac
