#!/usr/bin/env bash
# Usage: release <tag> <AP .tar.md5 built from this commit>...
#        release --begin <draft> | --previous <model> | --model <draft> <AP .tar.md5>
#        release --publish <tag> [<draft>] | --ready <draft> | --candidate
#
# Publishes a GitHub release with one Odin AP per Flip5 model (named Onigiri_AP_<model>_..., split
# into parts under GitHub's 2 GiB asset limit), per model OTAs, update.json and version.txt, which
# Settings > Onigiri Software > Software update reads (version.txt for builds before update.json).
# A model's OTAs are one from the previous release, when that release has the model's AP, and
# that one chained after each of the previous release's OTAs (scripts/ota_chain.py), so builds
# several releases back update in one go too. The SM-F731B OTAs keep the name older builds look
# for (Onigiri_OTA_<from>.zip); other models get Onigiri_OTA_<model>_<from>.zip. Released APs are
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
    --begin|--previous|--ready) STEP="${1#--}"; [ "$#" -eq 2 ] || STEP="" ;;
    --publish) STEP=publish; [ "$#" -eq 2 ] || [ "$#" -eq 3 ] || STEP="" ;;
    --model) STEP=model; [ "$#" -eq 3 ] || STEP="" ;;
    --candidate) STEP=candidate; [ "$#" -eq 1 ] || STEP="" ;;
    -*) STEP="" ;;
    *) STEP=all; [ "$#" -ge 2 ] || STEP="" ;;
esac
if [ -z "$STEP" ]; then
    sed -n '2,4s/^# //p' "$0" >&2
    exit 1
fi
[ "$STEP" = all ] || shift
# The tag or draft, or for --previous the model.
TAG="${1:-}"
[ "$#" -eq 0 ] || shift

REPO="${ONIGIRI_REPO:-Kinue72/OnigiriDeX}"
RELEASES="$OUT_DIR/releases"
# Phones download OTAs to /cache (779 MB, which recovery also needs for patching), so a bigger
# update, like a new Samsung base, ships as the AP only.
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

# LOAD_STATE <draft>: the draft's files in $WORK/draft and every model's state in STATE.
LOAD_STATE()
{
    local FILE
    gh release view "$1" --repo "$REPO" --json assets --jq '.assets[].name' > "$WORK/draft"
    grep -q '^state-.*\.tar$' "$WORK/draft" || return 0
    RETRY gh release download "$1" --repo "$REPO" --pattern 'state-*.tar' --clobber --dir "$WORK"
    for FILE in "$WORK"/state-*.tar; do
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

# The latest published release: PREVIOUS_TAG, its build (PREVIOUS), its asset names ($WORK/assets)
# and its update.json (PREVIOUS_JSON). Only "no release yet" or a hand-made release without
# version.txt may leave them empty; any other lookup error stops here instead of publishing
# without an OTA.
PREVIOUS_RELEASE()
{
    if ! PREVIOUS_TAG="$(gh api "repos/$REPO/releases/latest" --jq .tag_name 2> "$WORK/error")"; then
        grep -q "HTTP 404" "$WORK/error" || { cat "$WORK/error" >&2; exit 1; }
        PREVIOUS_TAG=""
    fi
    PREVIOUS=""
    PREVIOUS_JSON=""
    : > "$WORK/assets"
    if [ -n "$PREVIOUS_TAG" ]; then
        gh release view "$PREVIOUS_TAG" --repo "$REPO" --json assets --jq '.assets[].name' > "$WORK/assets"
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

# PREVIOUS_AP <model>: the previous release's AP of a model as KEPT, with its images ready for
# make_ota.sh. An AP that isn't kept in out/releases is unpacked straight from the download and
# never lands on disk (KEPT then only names its images). Fails when that release has none for the
# model (or is this very build).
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
    NAME="$(sed -n "s/^\(Onigiri_AP_${1}_.*\.tar\.md5\)\.0$/\1/p" "$WORK/assets")"
    [ -n "$NAME" ] || return 1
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
        # A model's state is the last thing its step uploads.
        [ -f "$STATE/$MODEL.previous" ] && [ "$(cat "$STATE/$MODEL.previous")" = "$PREVIOUS_TAG" ] || return 0
    done
    echo "$DRAFT"
}

# MODEL <AP>
MODEL()
{
    CLEAN_TREE
    local AP NAME MODEL KEPT OTA CHAIN CHAINED FROM FROM_TAGS PREFIX JOIN PART PID
    local ASSETS=() OTAS=() PARTS UPLOADS=() UPLOAD_LOGS=() DL_PIDS=() CHAIN_FROMS=() NOTES=""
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
    # Its parts share the AP's blocks where the filesystem can (XFS, Btrfs) instead of copying 8 GB.
    python3 - "$AP" "$WORK/$NAME." << 'PY'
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
                    raise SystemExit("The AP changed while it was being split")
                offset += copied
PY
    PARTS=("$WORK/$NAME".[0-9])
    # Upload every AP part and its checksum in parallel so a single slow stream can't stall the build.
    for PART in "$AP.sha256" "${PARTS[@]}"; do
        UPLOAD_LOGS+=("$WORK/upload-$(basename "$PART").log")
        RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$PART" \
            > "$WORK/upload-$(basename "$PART").log" 2>&1 &
        UPLOADS+=("$!")
    done

    OTA="$WORK/$(OTA_NAME "$MODEL" "$PREVIOUS")"

    if PREVIOUS_AP "$MODEL"; then
        "$SRC_DIR/scripts/make_ota.sh" "$KEPT" "$AP" "$OTA"
        if [ "$(stat -c %s "$OTA")" -le "$OTA_LIMIT" ]; then
            ASSETS+=("$OTA")
            OTAS+=("$PREVIOUS:$OTA")
            # Each OTA of the previous release, with this one after it, takes its build here in one go.
            CHAINED=0
            PREFIX="$(OTA_NAME "$MODEL" "")"
            mkdir -p "$WORK/chain"
            for FROM in $(sed -n "s/^${PREFIX%.zip}\([0-9a-f]\{7,40\}\)\.zip$/\1/p" "$WORK/assets"); do
                [ "$FROM" != "$ROM_VERSION" ] || continue
                CHAIN_FROMS+=("$FROM")
                CHAIN="$(OTA_NAME "$MODEL" "$FROM")"
                RETRY gh release download "$PREVIOUS_TAG" --repo "$REPO" --pattern "$CHAIN" --clobber --dir "$WORK/chain" &
                DL_PIDS+=("$!")
            done
            for PID in "${DL_PIDS[@]}"; do
                wait "$PID"
            done
            for FROM in "${CHAIN_FROMS[@]}"; do
                CHAIN="$(OTA_NAME "$MODEL" "$FROM")"
                python3 "$SRC_DIR/scripts/ota_chain.py" "$WORK/chain/unsigned.zip" "$WORK/chain/$CHAIN" "$OTA"
                signapk -w "$SRC_DIR/security/onigiri_ota.x509.pem" "$SRC_DIR/security/onigiri_ota.pk8" \
                    "$WORK/chain/unsigned.zip" "$WORK/$CHAIN"
                rm "$WORK/chain/unsigned.zip" "$WORK/chain/$CHAIN"
                if [ "$(stat -c %s "$WORK/$CHAIN")" -le "$OTA_LIMIT" ]; then
                    ASSETS+=("$WORK/$CHAIN")
                    OTAS+=("$FROM:$WORK/$CHAIN")
                    CHAINED=$((CHAINED + 1))
                else
                    rm "$WORK/$CHAIN"
                fi
            done
            echo "- $MODEL: OTA from $PREVIOUS_TAG, chained for $CHAINED older builds"
            FROM_TAGS="$PREVIOUS_TAG"
            [ "$CHAINED" = 0 ] || FROM_TAGS+=" or earlier"
            NOTES+="**$MODEL, updating from $FROM_TAGS:** Settings > Onigiri Software > Software update. It downloads only what changed and installs it in recovery; your data stays."$'\n\n'
        else
            echo "- The $MODEL update from $PREVIOUS_TAG is $(du -h "$OTA" | cut -f 1), too big for /cache: AP only"
            NOTES+="**$MODEL, updating from $PREVIOUS_TAG** needs the full AP this time: the changes are too big for an over-the-air update. Flash it with Odin as below; your data stays."$'\n\n'
            rm "$OTA"
        fi
    fi

    JOIN="$(printf '%s+' "${PARTS[@]##*/}")"
    NOTES+="$(cat << EOF
**$MODEL, new install or any other build:** download every \`$NAME.N\` part, join them and flash the result as AP with Odin (see [flashing](https://github.com/$REPO/blob/main/docs/flashing.md)):
- macOS / Linux: \`cat $NAME.? > $NAME\`
- Windows: \`copy /b ${JOIN%+} $NAME\`

Check it against \`$NAME.sha256\`.
EOF
)"$'\n\n'

    local UPLOAD_FAILED=false idx
    for idx in "${!UPLOADS[@]}"; do
        if ! wait "${UPLOADS[$idx]}"; then
            cat "${UPLOAD_LOGS[$idx]}" >&2
            UPLOAD_FAILED=true
        fi
    done
    UPLOADS=()
    ! $UPLOAD_FAILED || exit 1
    [ "${#ASSETS[@]}" = 0 ] || RETRY gh release upload "$TAG" --repo "$REPO" --clobber "${ASSETS[@]}"

    python3 "$SRC_DIR/scripts/ota_manifest.py" updates "$STATE/$MODEL.updates.json" "$MODEL" "${OTAS[@]}"
    printf '%s' "$NOTES" > "$STATE/$MODEL.notes.md"
    printf '%s\n' "$NAME.sha256" "${PARTS[@]##*/}" "${ASSETS[@]##*/}" > "$STATE/$MODEL.assets"
    echo "$PREVIOUS_TAG" > "$STATE/$MODEL.previous"
    # Last: with it in the draft, this model is complete.
    tar -cf "$WORK/state-$MODEL.tar" -C "$STATE" "$MODEL.updates.json" "$MODEL.notes.md" "$MODEL.assets" "$MODEL.previous"
    RETRY gh release upload "$TAG" --repo "$REPO" --clobber "$WORK/state-$MODEL.tar"

    KEPT="$RELEASES/$ROM_VERSION.tar.md5"
    [ "$MODEL" = SM-F731B ] || KEPT="$RELEASES/${MODEL}_$ROM_VERSION.tar.md5"
    ln -f "$AP" "$KEPT"
    echo "- $MODEL: uploaded to the $TAG draft"
}

# PUBLISH [<draft>]: the draft (the one named after the tag unless given) becomes release TAG.
PUBLISH()
{
    local DRAFT="${1:-$TAG}"
    local MODEL MODELS FILE OLDER
    WORK_DIR_FOR_STEP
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
    gh release view "$DRAFT" --repo "$REPO" --json assets --jq '.assets[].name' |
        grep -v '^state-.*\.tar$' | sort > "$WORK/uploaded"
    { cat "$STATE"/*.assets; echo version.txt; echo update.json; } | sort > "$WORK/expected"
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
        gh release delete "$DRAFT" --repo "$REPO" --yes
    else
        # A candidate takes the tag's name, still a draft, so no run finds it as a candidate any
        # more. Then its ready mark has to go, and this stops if it is gone: another run removed
        # it to delete the candidate (REMOVE_DRAFT).
        if [ "$DRAFT" != "$TAG" ]; then
            RETRY gh release edit "$DRAFT" --repo "$REPO" --tag "$TAG"
            DRAFT="$TAG"
            gh release delete-asset "$DRAFT" state-ready.tar --repo "$REPO" --yes
            rm -f "$WORK/state-ready.tar"
        fi
        # The state has done its job; nothing but the release's own files goes public.
        for FILE in "$WORK"/state-*.tar; do
            gh release delete-asset "$DRAFT" "$(basename "$FILE")" --repo "$REPO" --yes
        done
        RETRY gh release edit "$DRAFT" --repo "$REPO" --tag "$TAG" --title "Onigiri $TAG" --draft=false --latest \
            --notes-file "$WORK/body.md"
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
