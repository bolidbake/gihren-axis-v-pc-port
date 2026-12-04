# Third-Party Notices & Attribution

This repository provides a build overlay, launcher, and modular pack pipeline for running
**Kidou Senshi Gundam: Gihren no Yabou — Axis no Kyoui V** (`SLPS_259.14`, PS2 NTSC, `VER = 1.02`) natively on PC.

It contains **no copyrighted Sony, Bandai Namco, or Sunrise binaries, disc data, or game assets**,
and ships **no translation patch files or translation strings** by default. Users supply their own
legally owned PS2 disc image and optionally download modular translation packs manually.

---

## Upstream Recompiler Base

- **ps2-native-recomp** — https://github.com/exoteric33/ps2-native-recomp (pinned commit `998cbc1`)
  - Built on **ps2-web-recomp** by Samir Nuri
  - License: MIT License (`Copyright (c) 2026 Samir Nuri`, `Copyright (c) 2026 exoteric33`)

---

## Play! MPEG VLC Tables (`runtime/src/ipu/NOTICE` in `ps2-native-recomp`)

The VLC tables in tables.hpp were adapted from Play!, a PlayStation 2
emulator, which carries the following notice.

```
Copyright (c) 2006-2026, Jean-Philip Desjardins
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
 * Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR AND CONTRIBUTORS ``AS IS'' AND ANY
EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE AUTHOR OR CONTRIBUTORS BE LIABLE FOR ANY
DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

---

## Additional Runtime & Tooling Dependencies (Downloaded / Installed Separately)

- **SDL2**: zlib License (`https://libsdl.org/`)
- **wgpu-native**: MIT OR Apache-2.0 License (`https://github.com/gfx-rs/wgpu-native`)
- **Pillow (PIL)**: Historical Permission Notice and Disclaimer (`https://python-pillow.org/`)
- **Roboto Condensed** *(bundled at `assets/Roboto-Condensed.ttf`)*: Copyright 2011 Google Inc., Apache License 2.0

---

## Community Translation Credits

- **Gihren's Greed: Menace of Axis V PSP English Patch** — **GihrensTranslator** (`https://pastebin.com/u/GihrensTranslator`)
  - Contributors: Copy X, Negi Springfield, Jason De Athenrye, D.Y, Hiya, Z.M, C.R, Jo.Hi, S.R, D.E, Ja.Ha (and Zodberg)
- **Menace of Axis V Community Dialogue Translation** (Google Doc & *Translating Gihren's Greed lines* Google Sheet contributors)
- **v8.1 PSP English Patch (`Gihren_English_v81_Final`)** — **Pearly** (RetroGameTalk): MTL-assisted `v8.1` PSP patch used for Haman Karn / Axis campaign events and additional `v8.1`-only text in the optional external English pack
