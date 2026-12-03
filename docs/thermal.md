# High performance — hardware notes & measurements

Experimental opt-in thermal profile (**Settings → Onigiri Software → High performance** / **Hiệu năng cao**). See `scripts/prepare_cooler_policy.py` for exact clocks and thresholds.

- **External cooler required**: No automatic cooler detection exists; keep the switch off when detached. Hot 5G behaviour and 46/47°C transitions are not yet measured.
- **Requires SDHMS**: Samsung Device Health must remain installed and enabled; debloating it prevents the profile from loading.
- **Reboot required**: Toggle changes apply after restarting.

## Measured (2026-10-25, Flip5 `6e39c55`, 2560×1600 144 Hz DeX, external cooler, AC room)

| Workload | Stock | Fold5 table only | High performance |
| --- | --- | --- | --- |
| TestUFO (light, 35°C SKIN) | 127–131 fps (9–18% missed) | 128 fps (12% missed) | 143 fps (0.5% missed) |
| WebGL Aquarium 5k fish (8 min) | 60 fps steady, 348 MHz GPU, 38.9°C | 60.5 fps, 348 MHz, 39.0°C | 69 fps, 401 MHz, 40.6°C |
