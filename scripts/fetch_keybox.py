#!/usr/bin/env python3
"""Write the keybox a release ships: the newest one the mirror has, or the TEE_KEYBOX override.

A shared attestation key stops working within days, and the newest one is always at the mirror
the device already refreshes from (essential-components.md), so the build fetches from there
instead of waiting for a secret to be updated by hand. Set TEE_KEYBOX to pin a specific key, for
example when the mirror is down or a release has to ship exactly what was tested. The key is
base64, and the structure is checked here only; build_essential.py verifies every chain, the
pinned root and the private keys against the same rules a device applies. KEYBOX_URL points the
fetch at another mirror, which is what the tests use.
"""
import base64
import binascii
import http.client
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

MIRROR = 'https://evoker.qzz.io/key'
MAX_BYTES = 1024 * 1024
# The mirror's front end answers 403 to Python's default agent.
USER_AGENT = 'onigiri-keybox-fetch/1'
# Anything less is not a keybox; the build refuses it either way, this only names what is missing.
REQUIRED = (b'<AndroidAttestation', b'</AndroidAttestation>', b'<Keybox',
            b'-----BEGIN CERTIFICATE-----', b'PRIVATE KEY')
RETRIES = (2, 5)


def decode(raw):
    try:
        return base64.b64decode(re.sub(rb'\s+', b'', raw), validate=True)
    except binascii.Error as error:
        raise SystemExit(f'keybox is not base64 ({error})') from None


def fetch(url):
    """The body at url, or SystemExit: three attempts, then give up."""
    named = urllib.parse.urlsplit(url)
    for wait in (*RETRIES, None):
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers={'User-Agent': USER_AGENT}),
                    timeout=30) as response:
                # The device trusts this host only, so a redirect somewhere else, or a downgrade
                # to plain http, is not the mirror answering.
                answered = urllib.parse.urlsplit(response.geturl())
                if (answered.scheme, answered.hostname) != (named.scheme, named.hostname):
                    raise SystemExit(f'{url} answered from {response.geturl()}, which is not '
                                     'where it was asked')
                body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise SystemExit(f'{url} returned more than {MAX_BYTES} bytes')
            return body
        except (OSError, http.client.HTTPException) as error:
            if wait is None:
                raise SystemExit(f'fetching the keybox from {url} failed: {error}') from None
            print(f'warning: fetching the keybox failed ({error}); trying again in {wait} s',
                  file=sys.stderr)
            time.sleep(wait)
        except ValueError as error:
            raise SystemExit(f'{url} is not a fetchable URL ({error})') from None


def main(argv):
    target = Path(argv[1] if len(argv) > 1 else 'onigiri/mods/essential/tee-keybox.xml')
    pinned = os.environ.get('TEE_KEYBOX', '').strip()
    if pinned:
        source, xml = 'the TEE_KEYBOX override', decode(pinned.encode())
    else:
        url = os.environ.get('KEYBOX_URL', MIRROR)
        source, xml = url, decode(fetch(url))
    missing = [mark.decode() for mark in REQUIRED if mark not in xml]
    if missing:
        raise SystemExit(f'{source} did not yield a keybox ({", ".join(missing)} missing)')
    target.parent.mkdir(parents=True, exist_ok=True)
    # 0600 under a name git ignores: the staging file holds a private key if this is interrupted.
    handle, staged = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp')
    try:
        with os.fdopen(handle, 'wb') as file:
            file.write(xml)
        os.replace(staged, target)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)
    print(f'keybox from {source} ({len(xml)} bytes)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
