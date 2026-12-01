#!/usr/bin/env bash
# Usage: fetch-release-archive.sh <release> <archive> <directory> [tar option or member]...
#
# Extracts a .tar.zst kept on a GitHub release, whole (<archive>) or split (<archive>.NN), into a
# directory, straight from the download (scripts/fetch_release.py: several ranges at a time, and
# a range GitHub's asset servers drop is asked for again).
set -eo pipefail

RELEASE="$1"
ARCHIVE="$2"
DIRECTORY="$3"
shift 3

mkdir -p "$DIRECTORY"
python3 "$(dirname "$0")/../scripts/fetch_release.py" "$RELEASE" "$ARCHIVE" | zstd -dc | tar -x -C "$DIRECTORY" "$@"
echo "- $ARCHIVE: $SECONDS s"
