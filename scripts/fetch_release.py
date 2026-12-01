#!/usr/bin/env python3
"""Usage: fetch_release.py <release tag> <name>

Writes a GitHub release file to stdout: the asset called <name>, or the split one <name>.0,
<name>.1, ... (<name>.00, ...) joined in order. Draft releases work too (firmware, build-cache).

It asks for the file in 32 MB ranges, several at a time, and writes them in order. One connection
to GitHub's asset servers gives 60 to 80 MB/s and is reset now and then, which a plain stream can't
resume; a range that fails is simply asked for again. Needs gh logged in (or GH_TOKEN) and the
repository in ONIGIRI_REPO when it isn't the checkout's own.
"""
import collections
import concurrent.futures
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

CHUNK = 32 << 20
WORKERS = 12
TRIES = 6


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


class Asset:
    """One release asset; its download link is signed for a few minutes, so it is renewed."""

    def __init__(self, name, size, api_url, token):
        self.name, self.size, self.api_url, self.token = name, size, api_url, token
        self.link, self.signed, self.lock = None, 0.0, threading.Lock()

    def url(self, renew=False):
        with self.lock:
            if self.link is None or time.monotonic() - self.signed > (10 if renew else 120):
                request = urllib.request.Request(self.api_url, headers={
                    "Accept": "application/octet-stream", "Authorization": "Bearer " + self.token})
                try:
                    OPENER.open(request, timeout=60)
                    raise OSError(f"{self.name}: no download link")
                except urllib.error.HTTPError as error:
                    if error.code not in (301, 302, 303, 307, 308):
                        raise
                    # The token must not follow to the storage host, which rejects it.
                    self.link, self.signed = error.headers["Location"], time.monotonic()
            return self.link

    def read(self, start, length):
        for attempt in range(TRIES):
            try:
                request = urllib.request.Request(
                    self.url(renew=attempt > 0), headers={"Range": f"bytes={start}-{start + length - 1}"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    data = response.read()
                if len(data) == length:
                    return data
                problem = f"{len(data)} of {length} bytes"
            except (OSError, http.client.HTTPException) as error:
                problem = str(error) or type(error).__name__
            if attempt + 1 < TRIES:
                print(f"- {self.name} at {start}: {problem}, trying again", file=sys.stderr)
                time.sleep(2 ** attempt)
        raise SystemExit(f"{self.name} at {start}: {problem}")


def main(release, name):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or gh("auth", "token").strip()
    repo = os.environ.get("ONIGIRI_REPO")
    listed = json.loads(gh("release", "view", release, "--json", "assets", *(["--repo", repo] if repo else [])))["assets"]
    found = [a for a in listed if a["name"] == name] or sorted(
        (a for a in listed if a["name"].startswith(name + ".") and a["name"][len(name) + 1:].isdigit()),
        key=lambda a: a["name"])
    if not found:
        raise SystemExit(f"No {name} on the {release} release.")
    assets = [Asset(a["name"], a["size"], a["apiUrl"], token) for a in found]
    ranges = ((asset, start, min(CHUNK, asset.size - start))
              for asset in assets for start in range(0, asset.size, CHUNK))
    output = sys.stdout.buffer
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        # At most twice the workers' ranges are held in memory while an early one is slow.
        pending = collections.deque()
        for asset, start, length in ranges:
            pending.append(pool.submit(asset.read, start, length))
            if len(pending) >= 2 * WORKERS:
                output.write(pending.popleft().result())
        while pending:
            output.write(pending.popleft().result())
    output.flush()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__.split("\n\n")[0])
    try:
        main(*sys.argv[1:])
    except BrokenPipeError:
        sys.exit(1)
