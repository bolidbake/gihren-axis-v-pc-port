# Gihren PC Port — Native PC Build & Modular Translation Launcher

Native Windows & Linux PC port wrapper and modular pack launcher for
**Kidou Senshi Gundam: Gihren no Yabou — Axis no Kyoui V** (PS2 NTSC `SLPS_259.14`, `VER = 1.02`),
powered by [`ps2-native-recomp`](https://github.com/exoteric33/ps2-native-recomp) (commit `998cbc1`).

## Features

- **Clean & Legal Distribution:** Ships **zero** copyrighted Sony/Bandai disc files, binaries, generated C++, or third-party translation patches. The launcher performs **zero** automatic or background networking on startup — downloads only happen when you explicitly click **Download Engine** / **Download EN Pack** (or run their `--cli` commands), strictly over HTTPS to allowlisted GitHub hosts with redirect host allowlisting, SHA-256 digest verification (when provided by GitHub Releases), download/decompression size limits, and strict archive validation (path traversal, symlink, and executable-file rejection).
- **Play Vanilla Japanese or Modular Packs:** Plays the original Japanese PS2 release out of the box, or compiles and loads user-installed modular translation packs dynamically at runtime via `GIHREN_PACK_DIR` (with zero binary recompilation when switching packs).
- **Author & Customize Packs (No AI Needed):** See [packs/README.md](packs/README.md) and `tools/pack_tools.py` (`inspect`, `validate`, `preview`) to edit an existing pack, dump Japanese sprites to PNGs with JSON skeletons, check CP932/hash constraints, and preview edits offline.
- **Optional PSP English Patch Text Importer:** If you separately own/download a PSP *Menace of Axis V* English translation patch, the launcher can import Unit, Weapon, Pilot, and Location names (`EBOOT.BIN` + `ULJS00178.ini`) locally against your own PS2 disc image with strict PS2 per-slot bounds checking.
- **Bundled Font & Font Toggle:** Includes Google's Apache-2.0 `Roboto-Condensed.ttf` (`assets/Roboto-Condensed.ttf`) for sharp narrow sprite rendering, with a **Use Bundled Font (Roboto Condensed)** toggle in the launcher (or `--use-system-font` in CLI) to use your system condensed font instead.
- **Cross-Platform GUI & CLI:** Tkinter dark-theme launcher (`launcher.py`) plus full headless CLI support for automation (`--cli`), resolution scaling (`1x`/`2x`/`3x`), fullscreen, widescreen (`16:9`), custom window title, Linux native file-picker toggle, and desktop shortcut creation.

---

## Prerequisites

- A legally owned PS2 disc image of `SLPS_259.14` (`VER = 1.02`: `.iso`, `.bin/.cue`, `.chd`, or `.zip`)
- **Python 3.10+** with **Tkinter** (for the GUI) and **Pillow** (needed to compile sprite translation packs):
  - `launch.sh` / `launch.bat` automatically install Pillow into a local `.venv/` on first launch if needed (or install manually via `pip install -r requirements.txt`, `python-pillow` / `tk` on Arch/CachyOS, `python3-pil` / `python3-tk` on Debian/Ubuntu)
- Standard `ps2-native-recomp` build prerequisites:
  - **Linux:** `bash`, `git`, `cmake`, `ninja`, `clang`, `lld`, `curl`, and **SDL2** (`sdl2` on Arch/CachyOS, `libsdl2-dev` on Debian/Ubuntu); `wgpu-native` is downloaded automatically during setup
  - **Windows:** Only **Python 3.10+** is needed upfront (`launch.bat` automatically offers to install Python 3.12 via `winget` or open `python.org` if missing) — **Build Port** automatically downloads `ps2-native-recomp`'s portable toolchain (`llvm-mingw`, CMake, Ninja, MinGit/`bash`, BusyBox via `scripts\portable.ps1`, no administrator rights required), `wgpu-native`, and `SDL2` (or uses existing `llvm-mingw` / CMake / Ninja / Git Bash on `PATH` if already installed)

---

## Quick Start (GUI)

1. Launch the GUI:
   - Linux: `./launch.sh` (or `python3 launcher.py`)
   - Windows: double-click `launch.bat` (or `py -3 launcher.py`)
2. Select your PS2 disc image (`.iso` / `.chd` / `.bin`). The verifier checks for `SLPS_259.14` (`VER = 1.02`).
3. Click **Download Engine** if `ps2-native-recomp` isn't already downloaded (automatically fetches pinned commit `998cbc1` over HTTPS — no manual download or `git` needed).
4. Set up English translation *(leave Translation Pack as `None (Vanilla Japanese)` to play in original Japanese)*:
   - Click **Download EN Pack** to fetch the latest official English pack directly from GitHub Releases, or download a modular translation pack zip separately and click **Install Pack (.zip)...**.
   - Leave **Use Bundled Font (Roboto Condensed)** checked to use `assets/Roboto-Condensed.ttf`, or uncheck it to use your system font.
5. Click **Build Port**, then click **Play**!

---

## Quick Start (CLI)

```bash
# 1. Download/clone upstream ps2-native-recomp (pinned 998cbc1) and install runtime overlay
python3 launcher.py --cli setup-recomp

# 2. Download the latest official English pack (or install a local .zip with install-pack; skip steps 2-3 for Japanese)
python3 launcher.py --cli download-en-pack
# python3 launcher.py --cli install-pack "/path/to/gihren-en-pack-v2.1.zip"

# 3. Build the native executable & compile the active pack
#    (add --psp-patch "/path/to/PSP_English_Patch" beforehand via compile-pack if desired)
python3 launcher.py --cli compile-pack --iso "/path/to/AxisNoKyouiV.iso" --psp-patch "/path/to/PSP_English_Patch"
python3 launcher.py --cli build --iso "/path/to/AxisNoKyouiV.iso"
#    Pass --use-system-font to compile-pack if you prefer OS fonts over bundled Roboto-Condensed.ttf

# 4. Launch the game (uses active pack, or pass --pack none for Japanese)
python3 launcher.py --cli play
```

Check current setup & pack state at any time:

```bash
python3 launcher.py --cli status
```

---

## In-Game Overlay Hotkeys & Controls

`ps2-native-recomp` includes a built-in Quick Menu overlay and reserved hotkeys during gameplay:

| Key / Input | Action |
|---|---|
| **`F1`** *(or controller `Guide` / `Select + Start`)* | Open / close the **Quick Menu** (Resume, Save, Load, Look, Scale, Sharp 2D, Fullscreen, Keys card, Change keys, Quit) |
| **`F2`** | Cycle visual **Look** filter (`Crisp`, `Soft`, `Sharp`, and `+ smooth edges` variants) |
| **`F5`** | Quick save state |
| **`F8`** | Quick load newest save state |
| **`F9`** | Write a diagnostic problem report |
| **`F11`** | Toggle fullscreen |

- **Quick Menu navigation:** Arrow keys / `WASD` / D-pad / mouse to highlight, `Left`/`Right` (`A`/`D`) to adjust settings, `Enter` / `Space` / Left Click / **Cross (A)** to select, and `Esc` / `Backspace` / Right Click / `F1` / **Circle (B)** to go back or close.
- **Controller & keyboard remapping:** Standard USB/Bluetooth gamepads work automatically. You can view or rebind all keyboard/mouse controls in-game via **`F1` → Change keys** (saved to `keys.ini`). Default keyboard bindings use Arrow keys (D-pad), `WASD` (Left Stick), `Space`/`Enter` (Cross), `E`/Middle Mouse (Circle), Left/Right Mouse (Square/Triangle), `Esc` (Start), and `Tab`/`Backspace` (Select).

---

## Runtime Environment Variables (`ps2run`)

| Variable | Effect |
|---|---|
| `GIHREN_PACK_DIR` | Directory containing compiled `boot_strings.tsv`, `pilots.tsv`, `locations.tsv`, and `ui_sprites.bin` |
| `GIHREN_NO_TRANSLATION` | Set to `1` to disable all runtime translation hooks cleanly (vanilla Japanese) |
| `PS2_WINDOW_TITLE` | Window title string (default: `Gihren's Greed: Menace of Axis V`) |
| `PS2_SCALE` | Render scale factor (`1`, `2`, `3`) |
| `GIHREN_TR_TRACE` | Set to `1` to enable translator/developer debug logging (does not affect gameplay): logs the first 64 archive loads (EE address, byte size, magic), every raw and `CMP0`-decoded `TX` sprite replacement (with FNV-1a hash and dimensions instead of stopping after 16), and untranslated `TX` sprite misses (with FNV-1a hash and size, while replacement hits < 64) to `stderr` for identifying or debugging sprites |

---

## Credits & Acknowledgments

- **Gihren's Greed: Menace of Axis V PSP English Patch:** Created by **GihrensTranslator** (`https://pastebin.com/u/GihrensTranslator`) and contributors (**Copy X, Negi Springfield, Jason De Athenrye, D.Y, Hiya, Z.M, C.R, Jo.Hi, S.R, D.E, Ja.Ha**, plus **Zodberg**). The Unit, Weapon, Pilot, and Location name importer (`tools/psp_patch_import.py`) and optional external translation packs build directly on their years of translation work, alongside the community *Menace of Axis V* dialogue translation Google Doc/Sheet contributors.
- **v8.1 PSP Native / Haman Karn Campaign Patch (`Gihren_English_v81_Final`):** **Pearly** (RetroGameTalk) — portions of the optional external English pack (`gihren-en-pack-v2.1.zip`) sourced exclusively from Pearly's `v8.1` release (notably Haman Karn's Axis campaign and additional `v8.1`-only text not in V8) are **MTL-assisted**, while core menus/names, Gihren/Revil/Blex/Jamitov routes, and community dialogue come from human translations.
- **Recompiler & Runtime Engine:** [`ps2-native-recomp`](https://github.com/exoteric33/ps2-native-recomp) by **exoteric33**, built upon **ps2-web-recomp** by **Samir Nuri**.

---

## License & Attribution

Licensed under the **MIT License** ([LICENSE](LICENSE)). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for upstream `ps2-native-recomp`, *Play!* MPEG VLC (BSD 2-Clause), SDL2, `wgpu-native`, and translation patch attribution notices.
