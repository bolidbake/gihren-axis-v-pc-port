# Modular Translation Packs

This directory holds **user-installed translation packs** downloaded separately.
No copyrighted translation files or third-party patches are shipped inside the core repository.

## Installing a Pack

- **GUI:** Open `launcher.py` -> click **Install Pack (.zip / folder)...** and select the downloaded pack `.zip` or folder.
- **CLI:**
  ```bash
  python3 launcher.py --cli install-pack /path/to/gihren-en-pack-v2.1.zip
  python3 launcher.py --cli compile-pack --pack gihren-en-v2.1
  ```
- **Manual:** Extract a pack folder containing `pack.json` so that `packs/<pack-id>/pack.json` exists.

To play in original **Japanese**, leave **Translation Pack** set to `None (Vanilla Japanese)` (or pass `--pack none`).

---

## Pack Directory Layout

```text
packs/<pack-id>/
├── pack.json              # Required manifest
├── assets/                # Optional TrueType/OpenType fonts
│   ├── Roboto-Condensed.ttf  (or condensed.ttf / bold.ttf)
└── strings/               # Editable UTF-8 JSON tables & TX sprite definitions
    ├── abilities.json
    ├── units.json
    ├── ui_sprites.json
    ├── rank_badges.json
    └── ...
```

### `pack.json` Manifest Schema

```json
{
  "id": "gihren-en-v2.1",
  "name": "English Translation Pack v2.1",
  "version": "2.1.0",
  "game_serial": "SLPS_259.14",
  "game_ver": "1.02",
  "boot_tables": [
    "abilities.json",
    "terrain.json",
    "factions.json",
    "ranks_status.json",
    "dev_plans.json",
    "units.json",
    "weapons.json"
  ],
  "optional_psp_boot_tables": [],
  "optional_psp_mrg_tables": {
    "pilots.tsv": "pilots.json",
    "locations.tsv": "locations.json"
  },
  "sprite_tables": [
    "ui_sprites.json",
    "plans_sprites.json",
    "battle_quotes.json",
    "rank_badges.json"
  ]
}
```

---

## Creating or Customizing a Translation Pack (No AI Needed)

### Option A: Fork & Edit an Existing Pack (Easiest)
1. Unzip an existing pack into `packs/<your-pack-id>/` and update `"id"`, `"name"`, and `"version"` in `pack.json`.
2. Edit `"en"` (or `"title"`, `"subtitle"`, `"body"`, `"names"`, `"lines"`, `"inpaint_regions"`) in any JSON inside `strings/`.
3. Validate fast (checks CP932 encoding, byte limits, hashes, and duplicate conflicts without rendering):
   ```bash
   python3 tools/pack_tools.py validate packs/<your-pack-id> work/disc_files
   ```
4. Visually inspect your edits side-by-side (Original JP vs. Patched) in an offline HTML viewer:
   ```bash
   python3 tools/pack_tools.py preview packs/<your-pack-id> work/disc_files --out-dir work/preview --table plans_sprites.json --limit 30
   ```
5. Compile and play:
   ```bash
   python3 launcher.py --cli compile-pack --pack <your-pack-id>
   python3 launcher.py --cli play --pack <your-pack-id>
   ```

### Option B: Add Previously Untranslated PS2 `file_id`s from Your Disc
If you want to translate a sprite/event archive by PS2 MKD `file_id` (for instance a remaining battle quote or campaign ending):
```bash
python3 tools/pack_tools.py inspect work/disc_files 10567 5279 3483 --dump-dir work/dumped --json-out work/skeleton.json
```
- Open the dumped PNGs in `work/dumped/` (`fid_<id>_<kind>_<index>.png`) to read the original Japanese graphic.
- Copy the generated skeleton entries from `work/skeleton.json` into a JSON listed in `pack.json`'s `sprite_tables`, fill in `"en"`, and verify with `validate` + `preview`.

---

## JSON Entry Schemas

### 1. Boot & Scenario Text Tables (`boot_tables`, `optional_psp_mrg_tables`)
Patched directly into `SLPS_259.14` (EE RAM) or `MKD0` scenario archives. Encoded as **CP932 (Shift-JIS)** and capped at `max_bytes`:
- Boot entry: `{"vaddr": "0x002c6010", "max_bytes": 15, "jp": "...", "en": "..."}`
- Scenario MRG entry (top-level `"mrg_sub_index": 3` for pilots, `4` for locations):
  `{"offset": 2, "max_bytes": 15, "jp": "...", "en": "..."}`
- Plain ASCII renders cleanly using the `MKD3 1101` runtime proportional font. (Accented Latin letters or non-JP Unicode scripts are supported in all *sprite* JSONs below, while boot/MRG slots must encode cleanly as CP932.)

### 2. Sprite Styles (`sprite_tables`)
Every disc sprite entry specifies `file_id`, `kind` (`"cmp0"` or `"raw_tx"`), `index`, `w`, `h`, `style`, and optionally `orig_fnv1a`:
- **`mono`**: Single 4bpp ramp (`0`=transparent, `1..fg_hi`=alpha). Good for crisp UI labels and unit/pilot name banners (`align`, `max_fs`, `bold`, `pad`, `fg_hi`).
- **`outline1` / `ramp_outline1` / `outline9`**: 4bpp anti-aliased text with a 1px outline nibble (`outline_nibble` / `fg_lo`..`fg_hi`).
- **`preserve_bg`**: Samples background nibble from the original corners (`bg_nibble`, `fg_lo`, `fg_hi`).
- **`inpaint_regions`**: Keeps original frame/art and inpaints specific rectangles before drawing labels (`inpaint_regions: [{"rect": [x0,y0,x1,y1], "en": "...", "align": "left"}]`).
- **`framed_box`**: Preserves dialog/tutorial bevels while replacing optional `title` + wrapped `body` (`preserve_rects`, `pad_x`, `pad_y`, `align`, `valign`, `max_fs`).
- **`dialogue_strip`**: Tiled `22x22` dialogue/event text wrapped across the archive's `in_sub[3]` line tiles (`box: [x0,y0,x1,y1]`, optional `erase_rects`, `max_fs`). Automatically uses a canonical break pattern when multiple scripts share `orig_fnv1a`.
- **`tutorial_8bpp`**: Full-screen `640x448` `8bpp` tutorial page (`box`, `title_box`, `title`, `en`), matching `PL\0\0` graystops while keeping screenshots/footer buttons intact.
- **`char_card_8bpp`**: `450x249` `8bpp` Character Gallery portrait card with `1..3` centered nameplate ribbons (`names: ["Name 1", ...]`).
- **`campaign_banner_8bpp`**: `639x186` odd-width `8bpp` campaign banner (`title`, `subtitle`) painted on a dark translucent badge over the JP label.
- **`mp_tiled`**: Tile-deduplicated `MP16` (`mode: "logo"`, `lines: [...]`) or `MP20` (`mode: "ending"`, `en: "..."`) sprite + tilemap (`orig_fnv1a` + `mp_orig_fnv1a`).
- **`font_1101`**: `MKD3 1101` `512x80` 4bpp ASCII cell generator (`file_id: 1101`, `kind: "raw_tx"`, `index: 0`, `baseline_y`).
- **`rank_badge_4bpp`**: Synthetic `44x19` 4bpp military rank badge (`rank_id: 0..12`, `"jp"`, `"en"`), injected via `PSET 1102` expansion (`207..219`) with no disc `file_id` lookup.

### 3. `dev_plan_banners` (`plans_sprites.json`)
Generates `426x43` development-plan banners automatically from `dev_plans.json` and `SLPS_259.14`. When distinct plans share the same original texture hash, map them inside `"dev_plan_banners"` via:
```json
"shared_banner_titles": {
  "0x063ae400e2f1e486": "Titans MS Development"
}
```

### 4. Custom Fonts (Unicode / Non-English Packs)
Drop your own `.ttf`/`.otf` font files in `packs/<id>/assets/` (`Roboto-Condensed.ttf` / `condensed.ttf` for body & narrow labels; `NotoSans-Bold.ttf` / `bold.ttf` for headings), or pass `--font-condensed` / `--font-bold` to `pack_compiler.py`. Notice `compile-pack` in the launcher uses the pack's bundled font by default unless **Use Bundled Font** is unchecked (or `--use-system-font` is passed).

---

### Optional PSP English Patch Import (`--psp-patch`)

```bash
python3 launcher.py --cli compile-pack --pack gihren-en-v1 --psp-patch "/path/to/PSP_English_Patch"
```

When `--psp-patch` is not supplied, the pack compiler compiles cleanly using the pack's own JSON tables and fonts.
