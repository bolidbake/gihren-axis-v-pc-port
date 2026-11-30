# Modular Translation Packs

This directory holds **user-installed translation packs** downloaded separately.
No translation files or third-party patches are shipped inside the core repository.

## Installing a Pack

- **GUI:** Open `launcher.py` -> click **Install Pack (.zip / folder)...** and select the downloaded pack `.zip` or folder.
- **CLI:**
  ```bash
  python3 launcher.py --cli install-pack /path/to/gihren-en-pack-v1.zip
  ```
- **Manual:** Extract a pack folder containing `pack.json` so that `packs/<pack-id>/pack.json` exists.

To play in original **Japanese**, leave **Translation Pack** set to `None (Vanilla Japanese)` (or pass `--pack none`).

## Pack Directory Layout

```text
packs/<pack-id>/
├── pack.json              # Required manifest
├── assets/                # Optional fonts (e.g. condensed.ttf / bold.ttf)
└── strings/               # Editable UTF-8 JSON tables & TX sprite definitions
    ├── abilities.json
    ├── terrain.json
    ├── ...
```

### `pack.json` Schema

```json
{
  "id": "gihren-en-v1",
  "name": "English Translation Pack",
  "version": "1.0.0",
  "game_serial": "SLPS_259.14",
  "game_ver": "1.02",
  "boot_tables": ["abilities.json", "terrain.json", "factions.json", "ranks_status.json", "dev_plans.json"],
  "optional_psp_boot_tables": ["units.json", "weapons.json"],
  "optional_psp_mrg_tables": {
    "pilots.tsv": "pilots.json",
    "locations.tsv": "locations.json"
  },
  "sprite_tables": [
    "ui_sprites.json",
    "..."
  ]
}
```

### Optional PSP English Patch Import (`--psp-patch`)

Some database tables (`units`, `weapons`, `pilots`, `locations`) and `Roboto-Condensed.ttf`
can be imported locally from a user-supplied copy of the **Gihren's Greed: Menace of Axis V
PSP English Patch** against your PS2 `SLPS_259.14` and `ZZZPS20.MKD` disc files:

```bash
python3 launcher.py --cli compile-pack --pack gihren-en-v1 --psp-patch "/path/to/PSP_English_Patch"
```

When `--psp-patch` is not supplied, the pack compiler still succeeds cleanly using the pack's own
JSON tables and your system's TrueType fonts.
