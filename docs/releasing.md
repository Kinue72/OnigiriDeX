# Releasing — operational runbook

## Judgment calls & safety rules

- **PR titles are user-facing**: `feat` becomes "New" and `fix`/`perf` becomes "Fixed" in the phone's Software update changelog. Write PR titles for phone users.
- **Never publish internal drafts**: `firmware` and `build-cache` are private draft releases; never publish them.
- **Signing keys**: Back up `security/onigiri_platform.{pk8,x509.pem}` and `security/onigiri_ota.{pk8,x509.pem}` — losing the platform key breaks dirty upgrades, and losing the OTA key requires flashing a new recovery via Odin. Upload to CI:
  ```sh
  tar -C security -cz onigiri_platform.pk8 onigiri_platform.x509.pem onigiri_ota.pk8 onigiri_ota.x509.pem |
      base64 -w0 | gh secret set ONIGIRI_SIGNING_KEYS --repo Kinue72/OnigiriDeX
  ```
- **Pinning a keybox**: CI fetches the mirror's latest keybox automatically. To pin a specific keybox (mirror outage or exact tested key):
  ```sh
  base64 -w0 onigiri/mods/essential/tee-keybox.xml | gh secret set TEE_KEYBOX --repo Kinue72/OnigiriDeX
  gh secret delete TEE_KEYBOX --repo Kinue72/OnigiriDeX
  ```
- **Failure recovery**:
  - If `publish`, `odin_ap`, or `finalize_ap` fails, click **Re-run failed jobs** (not Re-run all jobs) within the 14-day artifact retention window (provided `ONIGIRI_SIGNING_KEYS` was not rotated).
  - If the 14-day window expires while a published release still has `<!-- AP_NOTES:<model> -->`, remove that placeholder from the release notes so future releases treat that model as AP-only.
  - If the keybox mirror rotates mid-build, re-run all jobs so every model ships the same keybox.
- **Local phone testing**: Build locally (`source buildenv.sh <model> && onigiri build_odin`), flash only that model's AP, keep the previous AP for rollback, reuse the original `security/` keys, and never publish a release for a phone test.
- **Updating CI `firmware` draft**: Samsung no longer serves pinned builds. After changing `onigiri/configs/firmware.json`, re-upload `out/fw` in 1900M zstd splits to the `firmware` draft (or add a single model as `onigiri-fw-<model>.tar.zst.NN`).
- **Dry runs**: `gh workflow run release.yml --ref <branch>` (add `-f candidate=true` to keep as a candidate).
