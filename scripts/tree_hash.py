#!/usr/bin/env python3
"""Usage: tree_hash.py <folder> [<top-level name to leave out>...]

Prints one sha256 for everything in a folder: each file's path and content, each link's target
and each folder's name. Two folders with the same hash hold the same files, whenever and wherever
they were made, which is what the build caches go by (scripts/apktool.sh).
"""
import concurrent.futures
import hashlib
import os
import sys


def entry(root, path):
    full = os.path.join(root, path)
    if os.path.islink(full):
        return f"L {path} {os.readlink(full)}"
    if os.path.isdir(full):
        return f"D {path}"
    with open(full, "rb") as stream:
        return f"F {path} {hashlib.file_digest(stream, 'sha256').hexdigest()}"


def tree_hash(root, skip=()):
    paths = []
    for folder, folders, files in os.walk(root):
        if folder == root:
            folders[:] = [name for name in folders if name not in skip]
            files = [name for name in files if name not in skip]
        paths += [os.path.relpath(os.path.join(folder, name), root) for name in folders + files]
    with concurrent.futures.ThreadPoolExecutor() as pool:
        entries = pool.map(lambda path: entry(root, path), sorted(paths), chunksize=64)
        return hashlib.sha256("\n".join(entries).encode("utf-8", "surrogateescape")).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__.split("\n\n")[0])
    print(tree_hash(sys.argv[1], sys.argv[2:]))
