# Releases and OTA updates

Phones on a released build update from **Settings > Onigiri Software > Software update**. Its
page reads `update.json` from the latest GitHub release (twice a day in the background too, with
one notification per release), shows what's new, and when that release carries the update from
its build, asks, downloads it to `/cache`, checks its sha256 and reboots to recovery, which
installs it. Settings (`moe.foss.onigiri.update`, Java in `onigiri/mods/settings/java/SecSettings`
that the SecSettings patch 0029 wires in) does the checks and the page; `onigiri-update.sh`
downloads and installs as root. **Install from storage** takes a
package file instead: Settings copies it into its own files and hands the path over; recovery
installs it only if it fits the installed build (a wrong one aborts before writing and the phone
starts again unchanged, in about 80 s). Builds from before 0029 read
`version.txt` instead and still update the same way. The update
is `Onigiri_OTA_<installed ro.onigiri.version>.zip` on the SM-F731B (the name older builds look
for) and `Onigiri_OTA_<model>_<installed ro.onigiri.version>.zip` on other models; the model is
`ro.product.vendor.model`, the installed build's. An update that only changes the ROM was 3 MB in testing, one with a
new kernel 40 MB, instead of the 8 GB AP.

A release also carries, per model, the previous release's OTAs with its own chained after them
(`scripts/ota_chain.py`), under the names of the builds they start from, so a phone several
releases behind updates with one download and one restart too. Each hop in a chained package
still checks the blocks it reads before it writes; after each hop the package records it in
misc's stage field, so an install cut short starts again after the hops already done. A chain
ends at a release without an OTA (an AP-only release) or when it would pass 400 MB. Phones on any
other build need the full AP.

`update.json` lists, per model, each build a release updates and its package (size, sha256), and
what's new in the last 20 releases: the titles of the pull requests GitHub's generated notes list,
`feat` ones as new and `fix`/`perf` ones as fixed (`scripts/ota_manifest.py`). Write pull request
titles for the people using the phone.

The AP ships Samsung's stock recovery with one change: `otacerts.zip` holds only the Onigiri OTA
certificate, so recovery installs packages signed with `security/onigiri_ota.pk8` and nothing
else. A phone only downloads the package named for its own `ro.onigiri.version`, and before it
writes anything the package checks every block it reads against the build it was made from.
Blocks it doesn't read go unchecked, so that check catches another build only where the two
differ in those blocks.

Each Flip5 model in `onigiri/configs/firmware.json` gets its own AP: vendor, odm, dtbo, init_boot,
recovery and vbmeta come from that model's stock firmware, because they differ (the SM-F731N has
an MST chip and a grip sensor in its dtbo, its own RIL, Wi-Fi board data and camera blobs; the
SM-F7310 has a smaller super partition and a camera HAL built at other offsets). The system and the
kernel are the same for all of them; the kernel builds every model's modules (except the SM-F7310's
second grip sensor, sx9360_sub, whose driver Samsung didn't publish) and is repacked from the
SM-F731B's stock boot images, whose base device trees match the other models'.

## Making a release

Push a tag, for example `git tag 2026.10.21 && git push origin 2026.10.21`. Any name works except
`candidate-*`, `dry-run-*`, `firmware` and `build-cache`: the workflow's own drafts have those, and
it does not run for them.

`.github/workflows/release.yml` builds releases on GitHub's runners, and it starts before the
tag: every push to main is built into a **release candidate**, a draft release named
`candidate-<commit>` that already holds everything a release of that commit would (phones can't
see a draft). A tag on that commit only has to publish it: the candidate takes the tag's name,
gets `update.json`, `version.txt` and its notes and goes public, in under a minute. A candidate
is ready once the checks and every model have passed; the last one to get ready replaces the
others, and one is only used while the release its OTAs start from is still the latest and the
signing keys and the keybox are the ones it was built with. A tag pushed while the push to main
is still building its candidate waits for it; a tag without a candidate (another branch, a commit
that only changed docs, a release published or a newer keybox at the mirror since) builds first,
the same way:

1. a setup job checks that the signing key secret and the firmware draft are in place, fetches
   the keybox, builds the tools and the kernel if their sources changed, and starts the draft. The
   checks from `check.yml` (shell, Python, patch and config checks, which also run on every pull
   request and push to main) run next to the build; publishing waits for them;
2. one job per model, side by side (OTA-first). Each builds the model's raw partition images
   (`build_odin --images-only`), then runs `scripts/release.sh --model-ota`, which
   - makes the model's OTA from the previous release's AP with `scripts/make_ota.sh` (Samsung's
     `ota_from_target_files`, from that model's firmware), when the previous release has one: a
     model's first release is AP only;
   - chains it after each of the previous release's OTAs of that model in parallel, signs those
     and uploads the OTAs (~5–33 MB, without blocking on the 8.5 GB Odin AP);
   - uploads `state-<model>.tar`, what publishing needs to know about the model (its packages,
     its notes, its files), which also marks the model complete in the draft;
3. for a tag, `publish` runs immediately after the checks and every model's OTA (`scripts/release.sh
   --publish`): when every model has at least one OTA package, it writes `version.txt` and
   `update.json`, checks that every OTA arrived, makes the release public so phones get the OTA
   right away (leaving a placeholder in the notes for each model's Odin AP), and then removes the
   state files. If any model is AP-only (a first release, or an OTA over the 400 MB `/cache` limit),
   publishing is deferred until step 4 finishes attaching the Odin APs;
4. non-blocking background `odin_ap` + `finalize_ap` jobs then rebuild with the same pinned
   timestamp, previous-release base, and keybox (passed encrypted with `ONIGIRI_SIGNING_KEYS` as a
   14-day artifact so mirror keybox rotation cannot break retries), verify all 13 partition/boot
   images byte-for-byte against the `image-hashes-<model>` SHA-256 manifest from step 2 (retained
   14 days), pack and upload each model's full 8.5 GB Odin AP (split into parts under GitHub's
   2 GiB asset limit, with `.sha256` uploaded last as the completion marker) via
   `scripts/release.sh --attach-ap` and `--finalize-ap`, and update the published release's notes
   (or, for a candidate or deferred AP-only draft, fold them into `state-final-<model>.tar` and
   mark the draft `--ready` or publish it if `releases/latest` has not moved on). If a job fails
   before step 3, the draft is deleted and nothing is published; if `publish`, `odin_ap`, or
   `finalize_ap` fails, the draft (or published placeholder) is preserved so you can click
   **Re-run failed jobs** (not **Re-run all jobs**) within the 14-day artifact retention window
   (provided `ONIGIRI_SIGNING_KEYS` has not been rotated; delete an unretryable draft by hand if
   abandoning it). While a published release still carries an AP
   placeholder, later builds refuse to proceed without its OTA base; if recovery happens after the
   14-day artifact window expires, remove the `<!-- AP_NOTES:<model> -->` placeholder from the
   release notes so subsequent releases treat that model as AP-only.

Only tags publish. A push to main without the signing key secret builds no candidate and says so
in a warning; the tag is where a missing secret stops the release. (A push to main while the
keybox mirror is down fails in setup, like any other run.)

What keeps a build short:

- The kernel (30 to 50 minutes on GitHub's runners), the build tools, the few files the ROM
  build reads from the kernel tree, a slimmed runtime container (`.github/runtime.Dockerfile`),
  slimmed parallel-sharded firmware (`scripts/slim_fw.py`, dropping unused Fold5/Flip5 partitions),
  and unchanged per-model `vendor.img` images are kept in the private `build-cache` draft release
  under a hash of their sources and rebuilt only when those change.
- Shared recipe-keyed APK/JAR caches (`apktool-built-shared.tar.zst`, `scripts/apk_recipe.py`),
  Java compilation caches (`BUILD_JAVA`) and cached `recovery.img` let unchanged APKs/JARs skip
  decoding, patching, tree hashing and rebuilding completely; decoded smali
  (`apktool-decoded-shared.tar.zst`) is only fetched on demand when an APK's inputs actually change.
  Local builds keep the same cache in `out/cache/apktool`.
- `mkfs.erofs --reuse-from` (`external/patches/erofs-utils/`) verifies unchanged files against the
  previous release's partition images and reuses their exact `lz4hc,9` compressed blocks via
  zero-copy `copy_file_range`, rebuilding `system.img` bit-for-bit identically in seconds instead
  of minutes.
- Release files are fetched in parallel ranges over persistent keep-alive connections
  (`scripts/fetch_release.py`), the previous release's AP unpacks straight from the download while
  firmware and `make_rom` run, and all AP upload parts upload in parallel (`scripts/release.sh`).
- `out/` sits on XFS, where a copy shares its blocks: the work dir, reused EROFS extents, sparse
  OTA wrappers and the AP's upload parts cost no copying.
- The AP is written once with multithreaded `lz4 -T0` (`scripts/odin_package.py`) and read back
  once with parallel md5/sha256 verification. Block hashes are computed asynchronously during pack
  and unpack, and `scripts/ota_releasetools.py` accelerates `RangeSha1` and skips re-hashing
  byte-identical partitions.
- Only the OTA from the previous release is diffed; older builds get chained packages, which
  take seconds to make.

**Dry run.** To try a change to the build or the workflow without releasing, run the workflow by
hand: Actions > Release > Run workflow, on any branch (or `gh workflow run release.yml --ref
<branch>`). It does everything above, uploads included, into a draft named `dry-run-<run id>`,
prints the notes and `update.json` it would publish and deletes the draft. It uses the apktool
cache without saving to it. With **candidate** ticked (`-f candidate=true`) it keeps the result
as that commit's candidate instead, for a tag to publish; that replaces main's candidate.

Without GitHub, the same works on the build machine from a clean git checkout:
`onigiri build_odin` after `source buildenv.sh <model>` for each model, then
`onigiri release <tag> out/Onigiri_AP_*.tar.md5` with every model's AP (needs `gh` logged in with
push access). It runs the same three steps in a row.

## Testing a branch on a phone

Build locally: a dry run on GitHub tests the pipeline but deletes what it built. Use the
existing firmware and build-tool caches and keep the installed build's AP available for rollback:

```sh
source buildenv.sh SM-F731B   # the connected phone's model
onigiri build_odin
```

Flash only the resulting AP for the connected phone's model. Preserve the phone's data and
module configuration. Reuse the original signing keys in `security` when updating an
existing installation. Verify the AP checksum and keep the original AP until the test
build is accepted. Do not publish a release for a phone test.

## Setup (once)

**Signing keys.** The workflow reads the keys from the `ONIGIRI_SIGNING_KEYS` secret. Set it
on the machine that holds them:

```sh
tar -C security -cz onigiri_platform.pk8 onigiri_platform.x509.pem onigiri_ota.pk8 onigiri_ota.x509.pem |
    base64 -w0 | gh secret set ONIGIRI_SIGNING_KEYS --repo Kinue72/OnigiriDeX
```

Back the keys up as well. Without the platform key, updates can't be installed over an existing
install; without the OTA key, every phone needs a recovery with the new certificate flashed with
Odin before it can update again. Without the secret a release stops before building.

**Keybox.** TEESimulator needs a key-attestation keybox, and this repository deliberately does
not track one: a key committed to git is a key anyone can copy, which gets it revoked and breaks
the feature for every install. A shared key also dies within days, so a release does not wait for
a secret to be refreshed by hand. Each build fetches the newest key the mirror publishes
(`scripts/fetch_keybox.py`) and ships that; there is nothing to set up before a release. A
candidate holds the key that was newest when it was built, so a tag takes it only while the
mirror still publishes that key, and builds with the newer one otherwise. A run stops when the
mirror replaces the key while it is building, so every model of a release ships the same one:
re-run all its jobs (the failed ones alone would compare with the old key again).

The fetched file has to pass the verification a device would apply: every key's chain, a pinned
Google root and a private key that signs for its certificate. `scripts/build_essential.py`
refuses the build otherwise, so a bad mirror response stops the release instead of reaching an
image. Only the dates are advisory: the same script reads the leaf through `openssl` and warns
inside 14 days or once it has expired.

Set the `TEE_KEYBOX` secret to pin a release to one key, for example while the mirror is down or
to ship exactly what was tested. It is the base64 of the file and takes precedence over the
mirror; delete it to go back to fetching. While the mirror is down a run stops in setup, a tag
with a ready candidate included; a pin lets that tag take the candidate only when it is the key
the candidate was built with, and the tag builds otherwise:

```sh
base64 -w0 onigiri/mods/essential/tee-keybox.xml | gh secret set TEE_KEYBOX --repo Kinue72/OnigiriDeX
gh secret delete TEE_KEYBOX --repo Kinue72/OnigiriDeX
```

Either way the key stays out of this repository's history and PRs (the file at
`onigiri/mods/essential/tee-keybox.xml` is git-ignored), but not out of the image: a released ROM
contains it, so anyone who unpacks one has it, the same as any module that ships a keybox.
Passing Play Integrity on a fresh install requires that. Rotate the key if it stops working.

A local build uses the file when it is present; `python3 scripts/fetch_keybox.py` writes it from
the mirror. Without it, the build warns and keeps the expired keybox from the TEESimulator
archive, so a fresh install fails Play Integrity.

The shipped file only seeds a fresh install. Once TEE is active, the ROM replaces it from
`https://evoker.qzz.io/key` (see
[essential-components.md](essential-components.md#keybox-refresh)), so a revoked key costs no
release. Check `getprop sys.onigiri.keybox.state` and `sys.onigiri.keybox.expires` to see what a
device is actually using. A keybox installed by hand or by another module is left alone, except
for one window: a writer that publishes between the final checksum and the rename can lose that
write. A device seeded before the marker existed is still recognised, because the archive keybox
it carries has a fixed digest.

**Firmware.** Samsung's servers no longer serve the pinned firmware, so the workflow downloads
`out/fw` (what `onigiri extract_fw` produces) from a draft release named `firmware`. Drafts are
only visible to people with push access; never publish it (or `build-cache`). After changing the firmware pins in
`onigiri/configs/firmware.json`, extract the new firmware and replace it:

```sh
mkdir -p out/tmp/fw && tar -C out -cf - fw | zstd -T0 -10 | split -b 1900M -d -a 2 - out/tmp/fw/onigiri-fw.tar.zst.
gh release delete firmware --repo Kinue72/OnigiriDeX --yes
gh release create firmware --repo Kinue72/OnigiriDeX --draft --title "Firmware for CI (never publish)" \
    --notes "Pre-extracted pinned Samsung firmware for .github/workflows/release.yml." out/tmp/fw/onigiri-fw.tar.zst.*
```

A model's job extracts every split archive in the draft (`<name>.tar.zst.NN`) except the other
models' own, `onigiri-fw-<model>.tar.zst.NN`, so a new model's firmware goes in under that name
instead of replacing the rest:

```sh
mkdir -p out/tmp/fw && tar -C out -cf - fw/SM-F731N_KOO | zstd -T0 -10 | split -b 1900M -d -a 2 - out/tmp/fw/onigiri-fw-SM-F731N.tar.zst.
gh release upload firmware --repo Kinue72/OnigiriDeX out/tmp/fw/onigiri-fw-SM-F731N.tar.zst.*
```
