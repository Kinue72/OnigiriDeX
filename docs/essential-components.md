# Essential components: operational & contract notes

HMA-OSS, TEESimulator, and BRENE are integrated as built-in adapters (`onigiri/mods/essential`, `scripts/build_essential.py`) instead of first-boot KernelSU modules.

## Irreducible constraints & judgment calls

- **Adapter compatibility contract**: `adapter` in `prebuilts/rootmods/updates.properties` is an integration contract, not an upstream version. Review upstream entry points, config schema, native deps, and SELinux needs before bumping the live feed; increment `adapter` and ship a ROM update whenever the contract changes (e.g. TEESimulator v4).
- **Migration safety**: Never uninstall BRENE's legacy module while testing; BRENE's upstream uninstaller deletes `/data/adb/brene`. Disable legacy modules in KernelSU instead.
- **HMA config is one-way**: HMA oss-177 (adapter 4) rewrites `configVersion` 93 to 95 in `/data/misc/hide_my_applist_*/config.json`. After flashing back to a ROM with adapter 3, HMA shows Unavailable and hides nothing, and the next boot turns it off. To recover, set that value back to 93 as root, turn HMA on again in Settings and reboot; the rules themselves stay valid.
- **HMA whitelist rules name the browsers**: oss-177 no longer exempts the default browser, so an app on a whitelist cannot open links in a browser it cannot see. `hma-oss.json` lists Samsung Internet and Chrome for those apps, and `HmaLoader` adds them once to existing rules (schema 93). Any other browser must be added to the app's rule in HMA.
- **Manual recovery**: Create `/data/system/onigiri-essential/disable` as root or from recovery and reboot to suppress all three runtimes without deleting user config. Do not rely on KernelSU module safe mode alone to suppress framework integrations.
- **Keybox refresh & opt-out**: When TEESimulator is active, `onigiri-essential.sh` launches `KeyboxUpdate` (`onigiri/mods/essential/java/moe/foss/onigiri/KeyboxUpdate.java`, mirroring `scripts/fetch_keybox.py`) to fetch updated keyboxes over HTTPS from the configured third-party mirror; set `persist.sys.onigiri.keybox_update=false` to opt out.
- **Keybox overwrite boundary**: POSIX has no compare-and-swap rename, and external modules do not share this lock. A custom writer publishing between the final checksum recheck and `rename` can lose that write.
- **Hardware validation boundary**: Host tests (`scripts/tests/test_essential.py`) cannot verify Android ART verifier, native keystore injection, SELinux transitions, HMA Binder hooks, or Settings UI. Cold boot, module migration, offline failure, staged update, rollback, and EN/VI UI checks on a Flip5 remain required before release.
