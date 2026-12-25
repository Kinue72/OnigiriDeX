#!/usr/bin/env python3
"""Usage: keep_source_times.py <record.json> <git tree>...

The kernel build patches its sources, compiles, and takes the patches out again. To make, every
patched file is then new each time, fs.h and sock.h among them, so it compiles nearly the whole
kernel again. This runs between patching and compiling: a changed file with the same content as in
the last build gets the time it had then, and only what depends on a really changed one is built.
A file whose content did change, or that is no longer patched, keeps its new time.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def changed_files(tree):
    status = subprocess.run(["git", "-C", tree, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"],
                            check=True, capture_output=True, text=True).stdout
    for entry in filter(None, status.split("\0")):
        path = Path(tree, entry[3:])
        if path.is_symlink():
            continue
        if path.is_file():
            yield path
        elif entry.startswith("??"):
            # A repository cloned into the tree (KernelSU, NoMount) is listed as one folder.
            for folder, folders, files in os.walk(path):
                folders[:] = [name for name in folders if name != ".git"]
                yield from (Path(folder, name) for name in files if not Path(folder, name).is_symlink())


def main():
    record, trees = Path(sys.argv[1]), sys.argv[2:]
    before = json.loads(record.read_text()) if record.is_file() else {}
    now, kept = {}, 0
    for tree in trees:
        for path in changed_files(tree):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            old_digest, old_time = before.get(str(path), (None, None))
            if digest == old_digest:
                os.utime(path, ns=(old_time, old_time))
                kept += 1
            now[str(path)] = digest, path.stat().st_mtime_ns
    # Written before compiling: a build that stops halfway leaves the times its objects go by.
    temporary = record.with_suffix(".new")
    temporary.write_text(json.dumps(now))
    temporary.replace(record)
    print(f"[kernel] {kept} of {len(now)} patched files are the same as in the last build")


if __name__ == "__main__":
    main()
