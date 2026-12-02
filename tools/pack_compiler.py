#!/usr/bin/env python3
"""
Compile a modular Gihren translation pack (`packs/<id>/pack.json`) + optional
PSP English Patch imported tables against extracted PS2 disc files (`SLPS_259.14`,
`ZZZPS2.MIF`, `ZZZPS2*.MKD`) into runtime patch artifacts:
  - boot_strings.tsv
  - pilots.tsv
  - locations.tsv
  - ui_sprites.bin
  - compile_manifest.json
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
from collections import Counter

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        f"Pillow (PIL) is required to compile TX sprite packs: {exc}\n"
        "Install it with: pip install pillow"
    )

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sd0 import MifArchive, decompress_cmp0, fnv1a_64  # noqa: E402

PORT_ASSETS_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets"))
PS_SYMBOLS = set("○×△□")
_DIALOGUE_NIB_LUT = bytes(
    0 if a < 20 else max(1, min(15, int(round((a / 255.0) * 15)))) for a in range(256)
)
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def discover_fonts(
    pack_dir: str,
    psp_import_dir: str | None,
    explicit_condensed: str | None,
    explicit_bold: str | None,
    use_bundled_font: bool = True,
) -> tuple[str, str]:
    condensed_candidates: list[str] = []
    bold_candidates: list[str] = []

    if explicit_condensed:
        condensed_candidates.append(explicit_condensed)
    if explicit_bold:
        bold_candidates.append(explicit_bold)

    if use_bundled_font:
        assets_dir = os.path.join(pack_dir, "assets")
        for fname in ("Roboto-Condensed.ttf", "condensed.ttf", "NimbusSansNarrow-Regular.otf"):
            condensed_candidates.append(os.path.join(assets_dir, fname))
        for fname in ("NotoSans-Bold.ttf", "bold.ttf", "Roboto-Bold.ttf"):
            bold_candidates.append(os.path.join(assets_dir, fname))

        for fname in ("Roboto-Condensed.ttf", "condensed.ttf"):
            condensed_candidates.append(os.path.join(PORT_ASSETS_DIR, fname))

        if psp_import_dir:
            condensed_candidates.append(os.path.join(psp_import_dir, "Roboto-Condensed.ttf"))

    windir = os.environ.get("WINDIR", r"C:\Windows")
    home = os.path.expanduser("~")
    condensed_candidates.extend(
        [
            "/usr/share/fonts/truetype/roboto/RobotoCondensed-Regular.ttf",
            "/usr/share/fonts/noto/NotoSans-Condensed.ttf",
            "/usr/share/fonts/TTF/DejaVuSansCondensed.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf",
            "/usr/share/fonts/liberation/LiberationSansNarrow-Regular.ttf",
            "/usr/share/fonts/gsfonts/NimbusSansNarrow-Regular.otf",
            os.path.join(home, ".fonts", "Roboto-Regular.ttf"),
            os.path.join(home, ".local", "share", "fonts", "Roboto-Regular.ttf"),
            os.path.join(windir, "Fonts", "arialn.ttf"),
            os.path.join(windir, "Fonts", "segoeui.ttf"),
            os.path.join(windir, "Fonts", "arial.ttf"),
            "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/noto/NotoSans-Regular.ttf",
        ]
    )
    bold_candidates.extend(
        [
            "/usr/share/fonts/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/gsfonts/NimbusSansNarrow-Bold.otf",
            os.path.join(windir, "Fonts", "segoeuib.ttf"),
            os.path.join(windir, "Fonts", "arialnb.ttf"),
            os.path.join(windir, "Fonts", "arialbd.ttf"),
        ]
    )

    def pick(cands: list[str], fc_query: str) -> str | None:
        for p in cands:
            if p and os.path.isfile(p):
                return os.path.abspath(p)
        if shutil.which("fc-match"):
            try:
                out = subprocess.check_output(
                    ["fc-match", "-f", "%{file}", fc_query],
                    stderr=subprocess.DEVNULL,
                    text=True,
                ).strip()
                if out and os.path.isfile(out):
                    return out
            except Exception:
                pass
        return None

    condensed = pick(condensed_candidates, "sans-serif:width=condensed") or pick(bold_candidates, "sans-serif")
    bold = pick(bold_candidates, "sans-serif:weight=bold") or condensed
    if not condensed or not bold:
        raise RuntimeError(
            "No suitable TrueType/OpenType font found. Pass --font-condensed / --font-bold explicitly."
        )
    return condensed, bold


def resolve_json_source(pack_dir: str, psp_import_dir: str | None, fname: str) -> str | None:
    p1 = os.path.join(pack_dir, "strings", fname)
    if os.path.isfile(p1):
        return p1
    if psp_import_dir:
        p2 = os.path.join(psp_import_dir, fname)
        if os.path.isfile(p2):
            return p2
    return None


def encode_and_validate_cp932(entry: dict) -> bytes:
    max_bytes = int(entry["max_bytes"])
    raw = entry["en"].encode("cp932")
    if len(raw) > max_bytes:
        raise ValueError(
            f"Overflow in entry id={entry.get('id')}: {entry['en']!r} "
            f"({len(raw)} bytes > max_bytes={max_bytes})"
        )
    return raw


def build_text_tsvs(
    manifest: dict,
    pack_dir: str,
    psp_import_dir: str | None,
    out_dir: str,
) -> tuple[int, dict[str, int], list[str]]:
    boot_files: list[str] = []
    used_sources: list[str] = []

    for fname in manifest.get("boot_tables", []):
        src = resolve_json_source(pack_dir, psp_import_dir, fname)
        if not src:
            raise FileNotFoundError(f"Required boot table missing: {fname}")
        boot_files.append(src)

    for fname in manifest.get("optional_psp_boot_tables", []):
        src = resolve_json_source(pack_dir, psp_import_dir, fname)
        if src:
            boot_files.append(src)

    boot_rows: list[str] = []
    for path in boot_files:
        used_sources.append(os.path.basename(path))
        with open(path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        for entry in doc["entries"]:
            raw = encode_and_validate_cp932(entry)
            jp = entry["jp"].encode("cp932")
            boot_rows.append(f"{entry['vaddr']}\t{entry['max_bytes']}\t{jp.hex()}\t{raw.hex()}\n")

    with open(os.path.join(out_dir, "boot_strings.tsv"), "w", encoding="utf-8") as f:
        f.writelines(boot_rows)

    mrg_counts: dict[str, int] = {}
    mrg_spec = manifest.get("optional_psp_mrg_tables", {})
    for tsv_name, json_name in mrg_spec.items():
        src = resolve_json_source(pack_dir, psp_import_dir, json_name)
        rows: list[str] = []
        if src:
            used_sources.append(os.path.basename(src))
            with open(src, "r", encoding="utf-8") as f:
                doc = json.load(f)
            sub_idx = int(doc["mrg_sub_index"])
            for entry in doc["entries"]:
                raw = encode_and_validate_cp932(entry)
                if entry["en"] == entry["jp"]:
                    continue
                jp = entry["jp"].encode("cp932")
                rows.append(f"{sub_idx}\t{int(entry['offset'])}\t{entry['max_bytes']}\t{jp.hex()}\t{raw.hex()}\n")
        with open(os.path.join(out_dir, tsv_name), "w", encoding="utf-8") as f:
            f.writelines(rows)
        mrg_counts[tsv_name] = len(rows)

    return len(boot_rows), mrg_counts, used_sources


def _extract_mrg_tx_layouts(buf: bytes) -> list[tuple[bytes, tuple[int, ...]]]:
    """Walk nested MRG\\0 containers to extract inner raw TX chunks and their in_sub[3] tile line layouts."""
    results: list[tuple[bytes, tuple[int, ...]]] = []

    def walk(chunk: bytes) -> None:
        if len(chunk) < 16 or chunk[:4] != b"MRG\x00":
            return
        tot, nsub = struct.unpack_from("<II", chunk, 4)
        if not (1 <= nsub <= 256) or 12 + nsub * 4 > len(chunk):
            return
        offs = struct.unpack_from(f"<{nsub}I", chunk, 12)
        end_bound = min(tot, len(chunk))
        subs = [chunk[o : (offs[i + 1] if i + 1 < nsub else end_bound)] for i, o in enumerate(offs)]
        if len(subs) >= 4 and subs[1][:4] == b"TX\x00\x00":
            tx = subs[1]
            if len(tx) >= 12:
                _m, sz, w, h = struct.unpack_from("<4sIHH", tx, 0)
                if 16 <= sz <= len(tx) and w >= 22 and h >= 22 and (w % 22 == 0) and (h % 22 == 0):
                    sub3 = subs[3]
                    nlines = sub3[0] if len(sub3) >= 2 else 0
                    lens = tuple(sub3[1 : 1 + nlines]) if nlines and 1 + nlines <= len(sub3) else ()
                    max_tiles = (w // 22) * (h // 22)
                    if lens and all(l > 0 for l in lens) and sum(lens) <= max_tiles:
                        results.append((tx[:sz], lens))
            return
        for sub in subs:
            if len(sub) >= 16 and sub[:4] == b"MRG\x00":
                walk(sub)

    walk(buf)
    return results


def _extract_mrg_tx_palettes(buf: bytes) -> list[tuple[bytes, bytes]]:
    """Walk MRG\\0 or PSET containers to extract paired (TX\\0\\0, PL\\0\\0) chunks."""
    if len(buf) >= 16 and buf[:4] == b"PSET":
        ti = buf.find(b"TX\x00\x00")
        pi = buf.find(b"PL\x00\x00")
        if ti >= 0 and pi >= 0:
            tx_sz = struct.unpack_from("<I", buf, ti + 4)[0]
            pl_sz = struct.unpack_from("<I", buf, pi + 4)[0]
            return [(buf[ti : ti + tx_sz], buf[pi : pi + pl_sz])]
        return []

    results: list[tuple[bytes, bytes]] = []

    def walk(chunk: bytes) -> None:
        if len(chunk) < 16 or chunk[:4] != b"MRG\x00":
            return
        tot, nsub = struct.unpack_from("<II", chunk, 4)
        if not (1 <= nsub <= 256) or 12 + nsub * 4 > len(chunk):
            return
        offs = struct.unpack_from(f"<{nsub}I", chunk, 12)
        end_bound = min(tot, len(chunk))
        subs = [chunk[o : (offs[i + 1] if i + 1 < nsub else end_bound)] for i, o in enumerate(offs)]
        for i in range(len(subs) - 1):
            if len(subs[i]) >= 12 and subs[i][:4] == b"TX\x00\x00" and len(subs[i + 1]) >= 12 and subs[i + 1][:4] == b"PL\x00\x00":
                tx_sz = struct.unpack_from("<I", subs[i], 4)[0]
                pl_sz = struct.unpack_from("<I", subs[i + 1], 4)[0]
                results.append((subs[i][:tx_sz], subs[i + 1][:pl_sz]))
        for sub in subs:
            if len(sub) >= 16 and sub[:4] == b"MRG\x00":
                walk(sub)

    walk(buf)
    return results


def _extract_mrg_mp_maps(buf: bytes) -> list[tuple[bytes, bytes]]:
    """Walk MRG\\0 containers to extract paired (TX\\0\\0, MP16/MP20) chunks."""
    results: list[tuple[bytes, bytes]] = []

    def walk(chunk: bytes) -> None:
        if len(chunk) < 16 or chunk[:4] != b"MRG\x00":
            return
        tot, nsub = struct.unpack_from("<II", chunk, 4)
        if not (1 <= nsub <= 256) or 12 + nsub * 4 > len(chunk):
            return
        offs = struct.unpack_from(f"<{nsub}I", chunk, 12)
        end_bound = min(tot, len(chunk))
        subs = [chunk[o : (offs[i + 1] if i + 1 < nsub else end_bound)] for i, o in enumerate(offs)]
        for i, sub in enumerate(subs):
            if len(sub) >= 12 and sub[:4] == b"TX\x00\x00":
                tx_sz = struct.unpack_from("<I", sub, 4)[0]
                mp = None
                if i > 0 and len(subs[i - 1]) >= 12 and subs[i - 1][:4] in (b"MP16", b"MP20"):
                    mp = subs[i - 1]
                elif i + 1 < len(subs) and len(subs[i + 1]) >= 12 and subs[i + 1][:4] in (b"MP16", b"MP20"):
                    mp = subs[i + 1]
                if mp is not None:
                    mp_sz = struct.unpack_from("<I", mp, 4)[0]
                    results.append((sub[:tx_sz], mp[:mp_sz]))
        for sub in subs:
            if len(sub) >= 16 and sub[:4] == b"MRG\x00":
                walk(sub)

    walk(buf)
    return results


def _canonical_tile_lens(layouts: set[tuple[int, ...]]) -> tuple[int, ...]:
    """Compute a shared tile-segment layout compatible with every in_sub[3] break pattern."""
    if len(layouts) == 1:
        return next(iter(layouts))
    max_t = min(sum(L) for L in layouts)
    breaks: set[int] = set()
    for L in layouts:
        acc = 0
        for v in L:
            acc += v
            if 0 < acc < max_t:
                breaks.add(acc)
    pts = [0] + sorted(breaks) + [max_t]
    return tuple(b - a for a, b in zip(pts, pts[1:]))


def _tokenize_dialogue(text: str) -> list[str]:
    """Split on spaces and after em-dashes so short leading tile rows wrap cleanly."""
    out: list[str] = []
    for raw_word in text.split(" "):
        if "—" in raw_word and not raw_word.endswith("—"):
            parts = raw_word.split("—")
            for idx, part in enumerate(parts):
                tok = f"{part}—" if idx < len(parts) - 1 else part
                if tok:
                    out.append(tok)
        else:
            out.append(raw_word)
    return out


def load_mkd_sprites(
    disc_dir: str,
    targets: set[tuple[int, str]],
    out_layouts: dict[tuple[int, int], tuple[int, ...]] | None = None,
    out_palettes: dict[tuple[int, int], bytes] | None = None,
    out_maps: dict[tuple[int, int], bytes] | None = None,
) -> dict[tuple[int, str, int], bytes]:
    need_kinds: dict[int, set[str]] = {}
    for fid, kind in targets:
        need_kinds.setdefault(fid, set()).add(kind)

    out: dict[tuple[int, str, int], bytes] = {}
    with MifArchive(disc_dir) as arc:
        for fid in sorted(need_kinds):
            d = arc.read_decompressed(fid)
            kinds = need_kinds[fid]
            if "cmp0" in kinds:
                p = 0
                idx = 0
                while True:
                    ci = d.find(b"CMP0", p)
                    if ci == -1:
                        break
                    comp, dec = struct.unpack_from("<II", d, ci + 4)
                    if 12 <= dec <= 1024 * 1024 and ci + 12 + comp <= len(d) + 16:
                        try:
                            tx = decompress_cmp0(d[ci:])
                            if tx[:4] == b"TX\x00\x00":
                                out[(fid, "cmp0", idx)] = tx
                                idx += 1
                        except Exception:
                            pass
                    p = ci + 4
            if "raw_tx" in kinds:
                mrg_layouts = _extract_mrg_tx_layouts(d) if out_layouts is not None else []
                mrg_palettes = _extract_mrg_tx_palettes(d) if out_palettes is not None else []
                mrg_maps = _extract_mrg_mp_maps(d) if out_maps is not None else []
                pl_by_tx = {tx: pl for tx, pl in mrg_palettes}
                mp_by_tx = {tx: mp for tx, mp in mrg_maps}
                p = 0
                found_raw: list[tuple[bytes, bool]] = []
                while True:
                    ti = d.find(b"TX\x00\x00", p)
                    if ti == -1:
                        break
                    if ti + 16 <= len(d):
                        sz, w, h = struct.unpack_from("<IHH", d, ti + 4)
                        rb4 = ((w + 3) // 4) * 2
                        rb8 = (w + 1) & ~1
                        is_leg = rb4 * h == sz - 12 or w * h == sz - 12
                        is_odd8 = (w & 1) == 1 and rb8 * h == sz - 12
                        valid = (
                            16 <= sz <= len(d) - ti
                            and 0 < w <= 1024
                            and 0 < h <= 1024
                            and (is_leg or is_odd8)
                        )
                        if valid:
                            found_raw.append((d[ti : ti + sz], is_leg))
                            p = ti + max(4, sz & ~3)
                            continue
                    p = ti + 4
                has_leg = any(is_leg for _r, is_leg in found_raw)
                selected_raw = [r for r, is_leg in found_raw if (is_leg or not has_leg)]
                for idx, raw_tx in enumerate(selected_raw):
                    out[(fid, "raw_tx", idx)] = raw_tx
                    if out_layouts is not None and idx < len(mrg_layouts) and mrg_layouts[idx][0] == raw_tx:
                        out_layouts[(fid, idx)] = mrg_layouts[idx][1]
                    if out_palettes is not None:
                        pl = pl_by_tx.get(raw_tx)
                        if pl is None and idx < len(mrg_palettes) and mrg_palettes[idx][0] == raw_tx:
                            pl = mrg_palettes[idx][1]
                        if pl is not None:
                            out_palettes[(fid, idx)] = pl
                    if out_maps is not None:
                        mp = mp_by_tx.get(raw_tx)
                        if mp is None and idx < len(mrg_maps) and mrg_maps[idx][0] == raw_tx:
                            mp = mrg_maps[idx][1]
                        if mp is not None:
                            out_maps[(fid, idx)] = mp
    return out


def unpack_4bpp(tx: bytes) -> list[list[int]]:
    _magic, sz, w, h = struct.unpack_from("<4sIHH", tx, 0)
    px = tx[12:]
    rb = ((w + 3) // 4) * 2
    assert len(px) == rb * h == sz - 12, (w, h, len(px), rb * h, sz)
    grid = [[0] * w for _ in range(h)]
    for y in range(h):
        row_off = y * rb
        for x in range(w):
            b = px[row_off + (x >> 1)]
            grid[y][x] = (b >> 4) if (x & 1) else (b & 0xF)
    return grid


def pack_4bpp(header: bytes, grid: list[list[int]]) -> bytes:
    _magic, sz, w, h = struct.unpack_from("<4sIHH", header, 0)
    rb = ((w + 3) // 4) * 2
    out_px = bytearray(rb * h)
    for y in range(h):
        row_off = y * rb
        row = grid[y]
        for x in range(w):
            nib = row[x] & 0xF
            if x & 1:
                out_px[row_off + (x >> 1)] |= nib << 4
            else:
                out_px[row_off + (x >> 1)] = nib
    res = header + bytes(out_px)
    assert len(res) == sz
    return res


class SpriteRenderer:
    def __init__(self, font_condensed: str, font_bold: str) -> None:
        self.font_condensed = font_condensed
        self.font_bold = font_bold
        self.overflows: list[tuple] = []

    def load_font(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        path = self.font_bold if bold else self.font_condensed
        key = (path, size)
        cached = _FONT_CACHE.get(key)
        if cached is None:
            cached = ImageFont.truetype(path, size)
            _FONT_CACHE[key] = cached
        return cached

    @staticmethod
    def measure_inline(
        draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, sym_sz: int
    ) -> int:
        x = 0.0
        buf = ""
        for ch in text:
            if ch in PS_SYMBOLS:
                if buf:
                    x += draw.textlength(buf, font=font)
                    buf = ""
                x += sym_sz + 2
            else:
                buf += ch
        if buf:
            x += draw.textlength(buf, font=font)
        return int(round(x))

    @staticmethod
    def draw_inline(
        draw: ImageDraw.ImageDraw,
        x0: float,
        y_center: float,
        text: str,
        font: ImageFont.FreeTypeFont,
        sym_sz: int,
    ) -> None:
        x = float(x0)
        buf = ""
        ascent, descent = font.getmetrics()
        y_top = y_center - (ascent + descent) / 2.0
        stroke = max(1, sym_sz // 6)

        def flush() -> None:
            nonlocal x, buf
            if buf:
                draw.text((x, y_top), buf, fill=255, font=font)
                x += draw.textlength(buf, font=font)
                buf = ""

        for ch in text:
            if ch in PS_SYMBOLS:
                flush()
                r = (sym_sz - 2) / 2.0
                cx = x + sym_sz / 2.0
                cy = y_center
                if ch == "○":
                    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=255, width=stroke)
                elif ch == "□":
                    draw.rectangle((cx - r, cy - r, cx + r, cy + r), outline=255, width=stroke)
                elif ch == "×":
                    d = r * 0.85
                    draw.line((cx - d, cy - d, cx + d, cy + d), fill=255, width=stroke)
                    draw.line((cx - d, cy + d, cx + d, cy - d), fill=255, width=stroke)
                elif ch == "△":
                    pts = [(cx, cy - r), (cx - r, cy + r * 0.85), (cx + r, cy + r * 0.85)]
                    draw.polygon(pts, outline=255, width=stroke)
                x += sym_sz + 2
            else:
                buf += ch
        flush()

    def fit_single_line(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        max_w: int,
        max_fs: int,
        min_fs: int = 8,
        bold: bool = False,
    ) -> ImageFont.FreeTypeFont:
        for fs in range(max_fs, min_fs - 1, -1):
            fnt = self.load_font(fs, bold=bold)
            sym_sz = max(8, fs - 2)
            if self.measure_inline(draw, text, fnt, sym_sz) <= max_w:
                return fnt
        return self.load_font(min_fs, bold=bold)

    def wrap_paragraphs(
        self, draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, sym_sz: int, max_w: int
    ) -> list[str]:
        lines: list[str] = []
        for para in text.split("\n"):
            if not para.strip():
                lines.append("")
                continue
            words = para.split(" ")
            cur = ""
            for word in words:
                cand = word if not cur else f"{cur} {word}"
                if self.measure_inline(draw, cand, font, sym_sz) <= max_w:
                    cur = cand
                else:
                    if cur:
                        lines.append(cur)
                    cur = word
            if cur:
                lines.append(cur)
        return lines

    def render_mask(self, entry: dict) -> Image.Image:
        w, h = int(entry["w"]), int(entry["h"])
        pad = int(entry.get("pad", 1 if entry["style"] != "mono" else 0))
        mask = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(mask)
        use_bold = bool(
            entry.get("bold", entry["file_id"] == 1098 or (entry["file_id"] == 1102 and h <= 20))
        )

        if "segments" in entry:
            segs = entry["segments"]
            bounds = []
            for idx, (sx, stext) in enumerate(segs):
                ex = segs[idx + 1][0] - 2 if idx + 1 < len(segs) else w - pad
                bounds.append((sx, max(8, ex - sx), stext))
            max_fs = max(10, min(18, h - 2 - 2 * pad))
            chosen_font = self.load_font(10, bold=False)
            for fs in range(max_fs, 8, -1):
                fnt = self.load_font(fs, bold=False)
                sym_sz = max(9, fs - 2)
                if all(self.measure_inline(draw, st, fnt, sym_sz) <= mw for _sx, mw, st in bounds):
                    chosen_font = fnt
                    break
            sym_sz = max(9, chosen_font.size - 2)
            for sx, _mw, stext in bounds:
                self.draw_inline(draw, sx, h / 2.0, stext, chosen_font, sym_sz)
            return mask

        if "rows" in entry:
            rows = entry["rows"]
            row_h = h / len(rows)
            fs = 12
            for cand in range(min(15, int(row_h) - 3), 8, -1):
                fnt = self.load_font(cand, bold=True)
                if all(self.measure_inline(draw, r, fnt, cand - 2) <= w - 2 for r in rows):
                    fs = cand
                    break
            fnt = self.load_font(fs, bold=True)
            for ri, rtext in enumerate(rows):
                tw = self.measure_inline(draw, rtext, fnt, fs - 2)
                rx = max(0, (w - tw) // 2) if entry.get("align") == "center" else 1
                self.draw_inline(draw, rx, (ri + 0.5) * row_h, rtext, fnt, fs - 2)
            return mask

        text_val = entry.get("en") if "en" in entry else entry["text"]
        lines = text_val.split("\n")
        nlines = len(lines)
        avail_w = max(8, w - 2 - 2 * pad)
        avail_h = max(8, h - 2 - 2 * pad)
        cap_fs = int(entry.get("max_fs", 28 if h >= 36 else 20))
        max_fs = max(10, min(cap_fs, avail_h // max(1, nlines)))
        chosen = self.load_font(9, bold=use_bold)
        for fs in range(max_fs, 7, -1):
            fnt = self.load_font(fs, bold=use_bold)
            sym_sz = max(9, fs - 2)
            max_lw = max(self.measure_inline(draw, ln, fnt, sym_sz) for ln in lines)
            line_h = fs + max(2, fs // 6)
            tot_h = line_h * nlines
            if max_lw <= avail_w and tot_h <= avail_h + 2:
                chosen = fnt
                break
        sym_sz = max(9, chosen.size - 2)
        line_h = chosen.size + max(2, chosen.size // 6)
        tot_h = line_h * nlines
        y_start = (h - tot_h) / 2.0 + line_h / 2.0
        align = entry.get("align", "left" if entry["file_id"] == 1081 else "center")
        for li, ln in enumerate(lines):
            lw = self.measure_inline(draw, ln, chosen, sym_sz)
            if align == "left":
                lx = max(pad + 1, int(entry.get("left_x", 2)))
            elif align == "right":
                lx = max(pad, w - pad - lw)
            else:
                lx = max(pad, (w - lw) // 2)
            self.draw_inline(draw, lx, y_start + li * line_h, ln, chosen, sym_sz)
        return mask

    def encode_inpaint_regions(self, orig_tx: bytes, entry: dict) -> bytes:
        header = orig_tx[:12]
        _magic, _sz, w, h = struct.unpack_from("<4sIHH", header, 0)
        grid = unpack_4bpp(orig_tx)
        bg_max = int(entry.get("bg_max", 4))
        fg_lo = int(entry.get("fg_lo", 8))
        fg_hi = int(entry.get("fg_hi", 15))
        bold = bool(entry.get("bold", True))

        for reg in entry["inpaint_regions"]:
            rx0, ry0, rx1, ry1 = [int(v) for v in reg["rect"]]
            rx0, ry0 = max(0, rx0), max(0, ry0)
            rx1, ry1 = min(w, rx1), min(h, ry1)
            dirty = set()
            for yy in range(ry0, ry1):
                for xx in range(rx0, rx1):
                    if grid[yy][xx] > bg_max:
                        dirty.add((xx, yy))
            orig_copy = [row[:] for row in grid]
            for xx, yy in dirty:
                samples = []
                for rad in (2, 4, 7):
                    for dy in range(-rad, rad + 1):
                        ny = yy + dy
                        if ny < 0 or ny >= h:
                            continue
                        for dx in range(-rad, rad + 1):
                            nx = xx + dx
                            if 0 <= nx < w and (nx, ny) not in dirty and orig_copy[ny][nx] <= bg_max:
                                samples.append(orig_copy[ny][nx])
                    if len(samples) >= 5:
                        break
                if samples:
                    grid[yy][xx] = Counter(samples).most_common(1)[0][0]
                else:
                    grid[yy][xx] = min(bg_max, 3)

            rw = rx1 - rx0
            rh = ry1 - ry0
            label = reg["en"]
            rmask = Image.new("L", (rw, rh), 0)
            rdraw = ImageDraw.Draw(rmask)
            max_fs = int(reg.get("max_fs", min(16, rh - 1)))
            fnt = self.fit_single_line(rdraw, label, rw - 2, max_fs, min_fs=8, bold=bold)
            sym_sz = max(8, fnt.size - 2)
            tw = self.measure_inline(rdraw, label, fnt, sym_sz)
            align = reg.get("align", "left")
            lx = 1 if align == "left" else (max(0, rw - tw - 1) if align == "right" else max(0, (rw - tw) // 2))
            self.draw_inline(rdraw, lx, rh / 2.0, label, fnt, sym_sz)
            rpx = rmask.load()
            for yy in range(rh):
                for xx in range(rw):
                    a = rpx[xx, yy]
                    if a >= 40:
                        t = (a - 40) / 215.0
                        nib = fg_lo + min(fg_hi - fg_lo, int(round(t * (fg_hi - fg_lo))))
                        if nib > grid[ry0 + yy][rx0 + xx]:
                            grid[ry0 + yy][rx0 + xx] = nib

        return pack_4bpp(header, grid)

    def encode_framed_box(self, orig_tx: bytes, entry: dict) -> bytes:
        header = orig_tx[:12]
        _magic, _sz, w, h = struct.unpack_from("<4sIHH", header, 0)
        grid = unpack_4bpp(orig_tx)
        hdr_bg = int(entry.get("hdr_bg", 5))
        body_bg = int(entry.get("body_bg", 1))

        title = entry.get("title")
        if title:
            for yy in range(10, min(35, h)):
                row = grid[yy]
                for xx in range(18, max(18, w - 18)):
                    row[xx] = hdr_bg
            tw_area = max(16, w - 40)
            th_area = 25
            hmask = Image.new("L", (tw_area, th_area), 0)
            hdraw = ImageDraw.Draw(hmask)
            fnt = self.fit_single_line(hdraw, title, tw_area - 4, 18, min_fs=11, bold=True)
            sym_sz = max(8, fnt.size - 2)
            tlw = self.measure_inline(hdraw, title, fnt, sym_sz)
            self.draw_inline(hdraw, max(0, (tw_area - tlw) // 2), th_area / 2.0, title, fnt, sym_sz)
            hpx = hmask.load()
            fg_lo_h = hdr_bg + 1
            for yy in range(th_area):
                if 10 + yy >= 35:
                    break
                for xx in range(tw_area):
                    a = hpx[xx, yy]
                    if a >= 40:
                        t = (a - 40) / 215.0
                        nib = fg_lo_h + min(15 - fg_lo_h, int(round(t * (15 - fg_lo_h))))
                        if nib > grid[10 + yy][20 + xx]:
                            grid[10 + yy][20 + xx] = nib

        orig_grid = unpack_4bpp(orig_tx)
        bx0, bx1 = 12, max(12, w - 12)
        by0, by1 = 45, max(45, h - 17)
        for yy in range(by0, by1):
            row = grid[yy]
            for xx in range(bx0, bx1):
                row[xx] = body_bg

        for px0, py0, px1, py1 in entry.get("preserve_rects", []):
            for yy in range(max(by0, py0), min(by1, py1)):
                for xx in range(max(bx0, px0), min(bx1, px1)):
                    grid[yy][xx] = orig_grid[yy][xx]

        body = entry["body"]
        bw = max(16, bx1 - bx0)
        bh = max(16, by1 - by0)
        pad_x = int(entry.get("pad_x", 10 if w < 300 else 12))
        pad_y = int(entry.get("pad_y", 5))
        avail_w = max(16, bw - 2 * pad_x)
        avail_h = max(12, bh - 2 * pad_y)
        body_bold = bool(entry.get("body_bold", h <= 150))
        max_fs = int(entry.get("max_fs", 17))
        bmask = Image.new("L", (bw, bh), 0)
        bdraw = ImageDraw.Draw(bmask)

        chosen_fnt = self.load_font(10, bold=body_bold)
        chosen_lines = self.wrap_paragraphs(bdraw, body, chosen_fnt, 8, avail_w)
        chosen_lh = 12
        for fs in range(max_fs, 9, -1):
            fnt = self.load_font(fs, bold=body_bold)
            sym_sz = max(8, fs - 2)
            lines = self.wrap_paragraphs(bdraw, body, fnt, sym_sz, avail_w)
            line_h = fs + max(2, fs // 6)
            tot_h = 0
            for ln in lines:
                tot_h += line_h if ln else max(4, line_h // 2)
            if tot_h <= avail_h and all(self.measure_inline(bdraw, ln, fnt, sym_sz) <= avail_w for ln in lines):
                chosen_fnt = fnt
                chosen_lines = lines
                chosen_lh = line_h
                break

        sym_sz = max(8, chosen_fnt.size - 2)
        tot_h = sum(chosen_lh if ln else max(4, chosen_lh // 2) for ln in chosen_lines)
        valign = entry.get("valign", "top")
        align = entry.get("align", "left")
        y_cur = max(pad_y, (bh - tot_h) / 2.0) if valign == "center" else float(pad_y)
        for ln in chosen_lines:
            if not ln:
                y_cur += max(4, chosen_lh // 2)
                continue
            lw = self.measure_inline(bdraw, ln, chosen_fnt, sym_sz)
            lx = max(pad_x, (bw - lw) // 2) if align == "center" else pad_x
            self.draw_inline(bdraw, lx, y_cur + chosen_lh / 2.0, ln, chosen_fnt, sym_sz)
            y_cur += chosen_lh

        bpx = bmask.load()
        fg_lo_b = body_bg + 1
        for yy in range(bh):
            for xx in range(bw):
                a = bpx[xx, yy]
                if a >= 36:
                    t = (a - 36) / 219.0
                    nib = fg_lo_b + min(15 - fg_lo_b, int(round(t * (15 - fg_lo_b))))
                    if nib > grid[by0 + yy][bx0 + xx]:
                        grid[by0 + yy][bx0 + xx] = nib

        for el in entry.get("extra_labels", []):
            ex0, ey0, ex1, ey1 = [int(v) for v in el["rect"]]
            ew, eh = ex1 - ex0, ey1 - ey0
            emask = Image.new("L", (ew, eh), 0)
            edraw = ImageDraw.Draw(emask)
            efnt = self.fit_single_line(edraw, el["text"], ew - 2, int(el.get("max_fs", 16)), min_fs=10, bold=False)
            self.draw_inline(edraw, 0, eh / 2.0, el["text"], efnt, max(8, efnt.size - 2))
            epx = emask.load()
            for yy in range(eh):
                for xx in range(ew):
                    a = epx[xx, yy]
                    if a >= 36:
                        t = (a - 36) / 219.0
                        nib = fg_lo_b + min(15 - fg_lo_b, int(round(t * (15 - fg_lo_b))))
                        if nib > grid[ey0 + yy][ex0 + xx]:
                            grid[ey0 + yy][ex0 + xx] = nib

        return pack_4bpp(header, grid)

    def _wrap_tokens_to_widths(
        self,
        draw: ImageDraw.ImageDraw,
        tokens: list[str],
        widths: list[int],
        font: ImageFont.FreeTypeFont,
        sym_sz: int,
        allow_skip_narrow: bool = False,
    ) -> list[str] | None:
        lines = [""] * len(widths)
        li = 0
        for tok in tokens:
            if not tok:
                continue
            while li < len(widths):
                cur = lines[li]
                if not cur:
                    cand = tok
                elif cur.endswith("—"):
                    cand = f"{cur}{tok}"
                else:
                    cand = f"{cur} {tok}"
                if self.measure_inline(draw, cand, font, sym_sz) <= widths[li]:
                    lines[li] = cand
                    break
                if cur:
                    li += 1
                elif allow_skip_narrow and widths[li] <= 4 * 22:
                    li += 1
                else:
                    return None
            else:
                return None
        return lines

    def encode_dialogue_strip(self, orig_tx: bytes, entry: dict) -> bytes:
        header = orig_tx[:12]
        _magic, sz, w, h = struct.unpack_from("<4sIHH", header, 0)
        text = entry.get("en", "")
        pad_x = int(entry.get("pad_x", 2))
        bold = bool(entry.get("bold", False))
        tile_lens: tuple[int, ...] = tuple(entry.get("_tile_lens") or ())

        mask = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(mask)

        if tile_lens and (w % 22 == 0) and (h % 22 == 0) and sum(tile_lens) <= (w // 22) * (h // 22):
            cols = w // 22
            tokens = _tokenize_dialogue(text) if text.strip() else []
            widths_1row = [max(8, l * 22 - 2 * pad_x) for l in tile_lens]
            chosen_mode = "1row"
            chosen_fnt = self.load_font(10, bold=bold)
            chosen_lines = [""] * len(tile_lens)
            fitted = not tokens

            if tokens:
                allow_skips = (False, True) if len(tile_lens) > 1 and any(l <= 4 for l in tile_lens) else (False,)
                for allow_skip in allow_skips:
                    for fs in range(min(16, int(entry.get("max_fs", 16))), 9, -1):
                        fnt = self.load_font(fs, bold=bold)
                        sym = max(8, fs - 2)
                        wrapped = self._wrap_tokens_to_widths(draw, tokens, widths_1row, fnt, sym, allow_skip_narrow=allow_skip)
                        if wrapped is not None:
                            chosen_fnt = fnt
                            chosen_lines = wrapped
                            fitted = True
                            break
                    if fitted:
                        break

            if not fitted:
                widths_2sub = [mw for mw in widths_1row for _ in range(2)]
                for fs in (10, 9):
                    fnt = self.load_font(fs, bold=bold)
                    sym = max(8, fs - 2)
                    wrapped = self._wrap_tokens_to_widths(draw, tokens, widths_2sub, fnt, sym, allow_skip_narrow=True)
                    if wrapped is not None:
                        chosen_mode = "2sub"
                        chosen_fnt = fnt
                        chosen_lines = wrapped
                        fitted = True
                        break

            if not fitted:
                self.overflows.append((entry.get("file_id"), w, h, f"TILE {tile_lens}: {text}"))
            else:
                sym = max(8, chosen_fnt.size - 2)
                tile_idx = 0
                for li, nt in enumerate(tile_lens):
                    lw_px = nt * 22
                    row_im = Image.new("L", (lw_px, 22), 0)
                    row_draw = ImageDraw.Draw(row_im)
                    if chosen_mode == "1row":
                        ln = chosen_lines[li]
                        if ln:
                            self.draw_inline(row_draw, pad_x, 11.0, ln, chosen_fnt, sym)
                    else:
                        top_ln = chosen_lines[2 * li]
                        bot_ln = chosen_lines[2 * li + 1]
                        if top_ln:
                            self.draw_inline(row_draw, pad_x, 6.0, top_ln, chosen_fnt, sym)
                        if bot_ln:
                            self.draw_inline(row_draw, pad_x, 16.5, bot_ln, chosen_fnt, sym)
                    for c in range(nt):
                        tile = row_im.crop((c * 22, 0, (c + 1) * 22, 22))
                        tx_x = (tile_idx % cols) * 22
                        tx_y = (tile_idx // cols) * 22
                        mask.paste(tile, (tx_x, tx_y))
                        tile_idx += 1
        else:
            avail_w = max(16, w - 2 * max(pad_x, 3))
            avail_h = max(12, h - 2)
            chosen_fnt = self.load_font(10, bold=bold)
            chosen_lines = self.wrap_paragraphs(draw, text, chosen_fnt, 8, avail_w)
            chosen_lh = 11
            fitted = False

            if h <= 24:
                single_fit = False
                for fs in range(int(entry.get("max_fs", 16)), 11, -1):
                    fnt = self.load_font(fs, bold=bold)
                    sym = max(8, fs - 2)
                    if self.measure_inline(draw, text, fnt, sym) <= avail_w:
                        chosen_fnt = fnt
                        chosen_lines = [text]
                        chosen_lh = h
                        single_fit = True
                        fitted = True
                        break
                if not single_fit:
                    fnt10 = self.load_font(10, bold=bold)
                    lines10 = self.wrap_paragraphs(draw, text, fnt10, 8, avail_w)
                    if len(lines10) <= 2 and all(self.measure_inline(draw, ln, fnt10, 8) <= avail_w for ln in lines10):
                        chosen_fnt = fnt10
                        chosen_lines = lines10
                        chosen_lh = h // len(lines10)
                        fitted = True
            else:
                for fs in range(int(entry.get("max_fs", 17)), 9, -1):
                    fnt = self.load_font(fs, bold=bold)
                    sym = max(8, fs - 2)
                    lines = self.wrap_paragraphs(draw, text, fnt, sym, avail_w)
                    lh = fs + max(2, fs // 7)
                    tot_h = sum(lh if ln else max(4, lh // 2) for ln in lines)
                    if tot_h <= avail_h and all(self.measure_inline(draw, ln, fnt, sym) <= avail_w for ln in lines):
                        chosen_fnt = fnt
                        chosen_lines = lines
                        chosen_lh = lh
                        fitted = True
                        break

            if not fitted:
                self.overflows.append((entry.get("file_id"), w, h, text))

            sym = max(8, chosen_fnt.size - 2)
            y_cur = 1.0 if h > 24 else 0.0
            for ln in chosen_lines:
                if not ln:
                    y_cur += max(4, chosen_lh // 2)
                    continue
                self.draw_inline(draw, max(pad_x, 3), y_cur + chosen_lh / 2.0, ln, chosen_fnt, sym)
                y_cur += chosen_lh

        raw = mask.tobytes().translate(_DIALOGUE_NIB_LUT)
        if text.strip() and max(raw) == 0:
            self.overflows.append((entry.get("file_id"), w, h, f"BLANK RENDER: {text}"))
        rb = ((w + 3) // 4) * 2
        out_px = bytearray(rb * h)
        half_w = w >> 1
        for yy in range(h):
            src_off = yy * w
            dst_off = yy * rb
            src_row = raw[src_off : src_off + w]
            out_px[dst_off : dst_off + half_w] = bytes(
                a | (b << 4) for a, b in zip(src_row[0::2], src_row[1::2])
            )
            if w & 1:
                out_px[dst_off + half_w] = src_row[-1]
        res = header + bytes(out_px)
        assert len(res) == sz
        return res

    def encode_tutorial_8bpp(self, orig_tx: bytes, orig_pl: bytes | None, entry: dict) -> bytes:
        """Erase JP title/body rects and render crisp EN text into a 640x448 8bpp tutorial page."""
        _magic, sz, w, h = struct.unpack_from("<4sIHH", orig_tx, 0)
        assert w * h == sz - 12, (w, h, sz)
        px = bytearray(orig_tx[12:])
        bg_idx = px[110 * w + 625]

        if orig_pl and len(orig_pl) >= 12 + 256 * 2:
            cols = []
            for idx in range(256):
                v = struct.unpack_from("<H", orig_pl, 12 + idx * 2)[0]
                cols.append((
                    (v & 31) * 255 // 31,
                    ((v >> 5) & 31) * 255 // 31,
                    ((v >> 10) & 31) * 255 // 31,
                    (v >> 15) & 1,
                ))
            grays = [
                (i, (r + g + b) / 3.0)
                for i, (r, g, b, a) in enumerate(cols)
                if max(r, g, b) - min(r, g, b) <= 8 and a == 0
            ]
            if len(grays) < 4:
                grays = [(i, (r + g + b) / 3.0) for i, (r, g, b, _a) in enumerate(cols) if max(r, g, b) - min(r, g, b) <= 12]
            bg_luma = (cols[bg_idx][0] + cols[bg_idx][1] + cols[bg_idx][2]) / 3.0
            fg_cands = [lum for _i, lum in grays if lum >= 100.0]
            fg_luma = min(fg_cands, key=lambda lum: abs(lum - 110.0)) if fg_cands else max(lum for _i, lum in grays)
        else:
            grays = [(bg_idx, 24.0), (255, 106.0)]
            bg_luma = 24.0
            fg_luma = 106.0

        alpha_lut = [bg_idx] * 256
        for a in range(24, 256):
            target = bg_luma + (fg_luma - bg_luma) * ((a - 24) / 231.0)
            alpha_lut[a] = min(grays, key=lambda kv: abs(kv[1] - target))[0]

        tx0, ty0, tx1, ty1 = 16, 16, 444, 100
        for yy in range(ty0, ty1):
            row_off = yy * w
            px[row_off + tx0 : row_off + tx1] = bytes([bg_idx]) * (tx1 - tx0)

        title = entry.get("title", "").strip()
        if title:
            tw, th = tx1 - tx0, ty1 - ty0
            tmask = Image.new("L", (tw, th), 0)
            tdraw = ImageDraw.Draw(tmask)
            fnt = self.fit_single_line(tdraw, title, tw - 12, 42, min_fs=16, bold=True)
            sym_sz = max(8, fnt.size - 2)
            if self.measure_inline(tdraw, title, fnt, sym_sz) > tw - 8:
                self.overflows.append((entry.get("file_id"), w, h, f"TUT TITLE: {title}"))
            self.draw_inline(tdraw, 8, th / 2.0, title, fnt, sym_sz)
            tpx = tmask.load()
            for yy in range(th):
                row_off = (ty0 + yy) * w + tx0
                for xx in range(tw):
                    a = tpx[xx, yy]
                    if a >= 24:
                        px[row_off + xx] = alpha_lut[a]

        bx0, by0, bx1, by1 = 344, 104, 628, 394
        for yy in range(by0, by1):
            row_off = yy * w
            px[row_off + bx0 : row_off + bx1] = bytes([bg_idx]) * (bx1 - bx0)

        body = entry.get("body", "").strip()
        if body:
            bw, bh = bx1 - bx0, by1 - by0
            pad_x, pad_y = 6, 6
            avail_w = bw - 2 * pad_x
            avail_h = bh - 2 * pad_y
            bmask = Image.new("L", (bw, bh), 0)
            bdraw = ImageDraw.Draw(bmask)
            chosen_fnt = self.load_font(12, bold=False)
            chosen_lines = self.wrap_paragraphs(bdraw, body, chosen_fnt, 10, avail_w)
            chosen_lh = 15
            fitted = False
            for fs in range(22, 11, -1):
                fnt = self.load_font(fs, bold=False)
                sym_sz = max(8, fs - 2)
                lines = self.wrap_paragraphs(bdraw, body, fnt, sym_sz, avail_w)
                line_h = fs + max(3, fs // 4)
                tot_h = sum(line_h if ln else max(6, line_h // 2) for ln in lines)
                if tot_h <= avail_h and all(self.measure_inline(bdraw, ln, fnt, sym_sz) <= avail_w for ln in lines):
                    chosen_fnt = fnt
                    chosen_lines = lines
                    chosen_lh = line_h
                    fitted = True
                    break
            if not fitted:
                self.overflows.append((entry.get("file_id"), w, h, f"TUT BODY: {body}"))
            sym_sz = max(8, chosen_fnt.size - 2)
            y_cur = float(pad_y)
            for ln in chosen_lines:
                if not ln:
                    y_cur += max(6, chosen_lh // 2)
                    continue
                self.draw_inline(bdraw, pad_x, y_cur + chosen_lh / 2.0, ln, chosen_fnt, sym_sz)
                y_cur += chosen_lh
            bpx = bmask.load()
            for yy in range(bh):
                row_off = (by0 + yy) * w + bx0
                for xx in range(bw):
                    a = bpx[xx, yy]
                    if a >= 24:
                        px[row_off + xx] = alpha_lut[a]

        res = orig_tx[:12] + bytes(px)
        assert len(res) == sz
        return res

    def encode_font_1101(self, orig_tx: bytes, entry: dict) -> bytes:
        """Replace 0-9/A-Z/a-z cells in MKD3 ID 1101 (512x80) with uniform condensed glyphs."""
        _magic, sz, w, h = struct.unpack_from("<4sIHH", orig_tx, 0)
        assert (w, h) == (512, 80), (w, h)
        grid = unpack_4bpp(orig_tx)
        fnt = self.load_font(int(entry.get("font_size", 14)), bold=False)

        probe = Image.new("L", (16, 16), 0)
        ImageDraw.Draw(probe).text((2, 0), "H", fill=255, font=fnt)
        h_ys = [y for y in range(16) for x in range(16) if probe.getpixel((x, y)) >= 64]
        h_bot = max(h_ys) if h_ys else 12
        y_top = int(entry.get("baseline_y", 12)) - h_bot

        cells: list[tuple[str, int]] = []
        if entry.get("replace_digits", True):
            cells.extend((chr(ord("0") + i), 6 + i) for i in range(10))
        cells.extend((chr(ord("A") + i), 16 + i) for i in range(26))
        cells.extend((chr(ord("a") + i), 108 + i) for i in range(26))

        for ch, gi in cells:
            im = Image.new("L", (16, 16), 0)
            d = ImageDraw.Draw(im)
            bb = d.textbbox((0, 0), ch, font=fnt)
            gw = bb[2] - bb[0]
            x0 = max(0, (16 - gw) // 2 - bb[0])
            d.text((x0, y_top), ch, fill=255, font=fnt)
            cx, cy = (gi % 32) * 16, (gi // 32) * 16
            for yy in range(16):
                row = grid[cy + yy]
                for xx in range(16):
                    a = im.getpixel((xx, yy))
                    row[cx + xx] = 0 if a == 0 else min(15, (a * 15 + 127) // 255)

        res = pack_4bpp(orig_tx[:12], grid)
        assert len(res) == sz
        return res

    def encode_char_card_8bpp(self, orig_tx: bytes, orig_pl: bytes | None, entry: dict) -> bytes:
        """Erase JP nameplate box(es) on a 450x249 8bpp character card and render EN name(s)."""
        _magic, sz, w, h = struct.unpack_from("<4sIHH", orig_tx, 0)
        assert w * h == sz - 12 and orig_pl is not None and len(orig_pl) >= 12 + 256 * 2, (w, h, sz)
        px = bytearray(orig_tx[12:])
        cols = []
        for idx in range(256):
            v = struct.unpack_from("<H", orig_pl, 12 + idx * 2)[0]
            cols.append(((v & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31, ((v >> 10) & 31) * 255 // 31))

        vbars = [
            x for x in range(w)
            if all(cols[px[y * w + x]][0] + cols[px[y * w + x]][1] + cols[px[y * w + x]][2] > 420 for y in range(203, 234))
        ]
        segs: list[list[int]] = []
        for x in vbars:
            if not segs or x > segs[-1][1] + 1:
                segs.append([x, x])
            else:
                segs[-1][1] = x

        boxes: list[tuple[int, int, int, int]] = []
        i = 0
        while i + 1 < len(segs):
            bx0, bx1 = segs[i][1] + 1, segs[i + 1][0] - 1
            if bx1 - bx0 >= 36:
                top_ys = [y for y in range(199, 210) if all(sum(cols[px[y * w + xx]]) > 420 for xx in range(bx0, bx1 + 1))]
                bot_ys = [y for y in range(225, 240) if all(sum(cols[px[y * w + xx]]) > 420 for xx in range(bx0, bx1 + 1))]
                if top_ys and bot_ys and min(bot_ys) - max(top_ys) >= 12:
                    boxes.append((bx0, max(top_ys), bx1, min(bot_ys)))
                    i += 2
                    continue
            i += 1

        names = list(entry.get("names", []))
        if len(boxes) != len(names):
            raise RuntimeError(f"char_card_8bpp {entry.get('file_id')}: {len(boxes)} boxes != {len(names)} names")

        grays = [(idx, (r + g + b) / 3.0) for idx, (r, g, b) in enumerate(cols) if max(r, g, b) - min(r, g, b) <= 12]
        fg_luma = max(lum for _idx, lum in grays) if grays else 220.0

        for (bx0, top_y, bx1, bot_y), name in zip(boxes, names):
            y_bevel_top = top_y + 1
            y_bevel_bot = bot_y - 1
            y0 = top_y + 2
            y1 = bot_y - 2
            bw, bh = bx1 - bx0 + 1, y1 - y0 + 1
            bg_idx = Counter(
                px[yy * w + xx] for yy in range(y0, y1 + 1) for xx in range(bx0, bx1 + 1)
            ).most_common(1)[0][0]
            bevel_top_idx = Counter(
                px[y_bevel_top * w + xx] for xx in range(bx0, bx1 + 1)
            ).most_common(1)[0][0]
            bevel_bot_idx = Counter(
                px[y_bevel_bot * w + xx] for xx in range(bx0, bx1 + 1)
            ).most_common(1)[0][0]
            px[y_bevel_top * w + bx0 : y_bevel_top * w + bx1 + 1] = bytes([bevel_top_idx]) * bw
            px[y_bevel_bot * w + bx0 : y_bevel_bot * w + bx1 + 1] = bytes([bevel_bot_idx]) * bw
            for yy in range(y0, y1 + 1):
                row_off = yy * w
                px[row_off + bx0 : row_off + bx1 + 1] = bytes([bg_idx]) * bw

            txt = name.strip()
            if not txt:
                continue
            bg_luma = sum(cols[bg_idx]) / 3.0
            alpha_lut = [bg_idx] * 256
            for a in range(24, 256):
                target = bg_luma + (fg_luma - bg_luma) * ((a - 24) / 231.0)
                alpha_lut[a] = min(grays, key=lambda kv: abs(kv[1] - target))[0]
            mask = Image.new("L", (bw, bh), 0)
            draw = ImageDraw.Draw(mask)
            fnt = self.fit_single_line(draw, txt, bw - 12, 18, min_fs=8, bold=True)
            sym_sz = max(8, fnt.size - 2)
            tw_px = self.measure_inline(draw, txt, fnt, sym_sz)
            if tw_px > bw - 8:
                self.overflows.append((entry.get("file_id"), bw, bh, f"CARD: {txt}"))
            self.draw_inline(draw, max(0.0, (bw - tw_px) / 2.0), bh / 2.0, txt, fnt, sym_sz)
            mpx = mask.load()
            for yy in range(bh):
                row_off = (y0 + yy) * w + bx0
                for xx in range(bw):
                    a = mpx[xx, yy]
                    if a >= 24:
                        px[row_off + xx] = alpha_lut[a]

        res = orig_tx[:12] + bytes(px)
        assert len(res) == sz
        return res

    def encode_campaign_banner_8bpp(self, orig_tx: bytes, orig_pl: bytes | None, entry: dict) -> bytes:
        """Place a clean rounded dark plate over JP text on a 639x186 8bpp campaign banner and render EN title/subtitle."""
        _magic, sz, w, h = struct.unpack_from("<4sIHH", orig_tx, 0)
        rb = (w + 1) & ~1
        assert rb * h == sz - 12 and orig_pl is not None and len(orig_pl) >= 12 + 256 * 2, (w, h, sz)
        px = bytearray(orig_tx[12:])

        cols: list[tuple[int, int, int]] = []
        for idx in range(256):
            v = struct.unpack_from("<H", orig_pl, 12 + idx * 2)[0]
            cols.append(((v & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31, ((v >> 10) & 31) * 255 // 31))

        grays = [(idx, (r + g + b) / 3.0) for idx, (r, g, b) in enumerate(cols) if max(r, g, b) - min(r, g, b) <= 18]
        if len(grays) < 4:
            grays = [(idx, (r + g + b) / 3.0) for idx, (r, g, b) in enumerate(cols)]
        bg_idx, bg_luma = min(grays, key=lambda kv: kv[1])
        border_idx = min(grays, key=lambda kv: abs(kv[1] - 58.0))[0]
        fg_luma = max(lum for _idx, lum in grays)

        x0, y0, x1, y1 = 28, 52, w - 29, 150
        pw, ph = x1 - x0 + 1, y1 - y0 + 1
        plate_mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(plate_mask).rounded_rectangle((x0, y0, x1, y1), radius=10, fill=255)
        edge_mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(edge_mask).rounded_rectangle((x0, y0, x1, y1), radius=10, outline=255, width=1)
        pmpx = plate_mask.load()
        empx = edge_mask.load()
        for yy in range(y0, y1 + 1):
            row_off = yy * rb
            for xx in range(x0, x1 + 1):
                if empx[xx, yy] >= 128:
                    px[row_off + xx] = border_idx
                elif pmpx[xx, yy] >= 128:
                    px[row_off + xx] = bg_idx

        def composite_line(txt: str, y_center: float, max_w: int, max_fs: int, min_fs: int, bold: bool, target_hi: float) -> None:
            if not txt:
                return
            lut = [bg_idx] * 256
            for a in range(24, 256):
                target = bg_luma + (target_hi - bg_luma) * ((a - 24) / 231.0)
                lut[a] = min(grays, key=lambda kv: abs(kv[1] - target))[0]
            lm = Image.new("L", (pw, ph), 0)
            ld = ImageDraw.Draw(lm)
            fnt = self.fit_single_line(ld, txt, max_w, max_fs, min_fs=min_fs, bold=bold)
            sym_sz = max(8, fnt.size - 2)
            tw_px = self.measure_inline(ld, txt, fnt, sym_sz)
            if tw_px > pw - 16:
                self.overflows.append((entry.get("file_id"), pw, ph, f"BANNER: {txt}"))
            self.draw_inline(ld, max(0.0, (pw - tw_px) / 2.0), y_center - y0, txt, fnt, sym_sz)
            lpx = lm.load()
            for yy in range(ph):
                row_off = (y0 + yy) * rb + x0
                for xx in range(pw):
                    a = lpx[xx, yy]
                    if a >= 24:
                        px[row_off + xx] = lut[a]

        title = entry.get("title", "").strip()
        subtitle = entry.get("subtitle", "").strip()
        composite_line(title, y0 + 36.0, pw - 36, 40, 20, True, fg_luma)
        composite_line(subtitle, y0 + 76.0, pw - 40, 17, 11, False, bg_luma + (fg_luma - bg_luma) * 0.78)

        res = orig_tx[:12] + bytes(px)
        assert len(res) == sz
        return res

    def encode_mp_tiled(self, orig_tx: bytes, orig_mp: bytes, entry: dict) -> tuple[bytes, bytes]:
        """Render an English campaign logo or ending page and pack tiles + MP16/MP20 tilemap."""
        _magic, tx_sz, ow, oh = struct.unpack_from("<4sIHH", orig_tx, 0)
        mp_magic = orig_mp[:4]
        if mp_magic == b"MP16":
            _m, msz, mw, mh = struct.unpack_from("<4sIHH", orig_mp, 0)
            hdr_len = 12
            tw, th = 16, 16
            cols, rows = ow // tw, oh // th
        elif mp_magic == b"MP20":
            _m, msz, mw, mh, cols, rows, tw, th = struct.unpack_from("<4sIHHHHHH", orig_mp, 0)
            hdr_len = 20
        else:
            raise ValueError(f"Unsupported MP header: {mp_magic!r}")
        assert len(orig_mp) == hdr_len + mw * mh * 2 == msz, (len(orig_mp), hdr_len + mw * mh * 2, msz)

        cw, ch = mw * tw, mh * th
        max_tiles = cols * rows - 1
        mode = entry.get("mode", "ending")

        def pack_canvas(grid_canvas: list[list[int]], forced_active: set[tuple[int, int]] | None = None) -> tuple[list[list[int]], list[int], int]:
            out_grid = [[0] * ow for _ in range(oh)]
            out_tiles = [0] * (mw * mh)
            tid = 0
            for ty_i in range(mh):
                by = ty_i * th
                for tx_i in range(mw):
                    bx = tx_i * tw
                    if forced_active is not None:
                        use_tile = (ty_i, tx_i) in forced_active
                    else:
                        use_tile = False
                        for yy in range(th):
                            row_slice = grid_canvas[by + yy]
                            for xx in range(tw):
                                if row_slice[bx + xx]:
                                    use_tile = True
                                    break
                            if use_tile:
                                break
                    if not use_tile:
                        continue
                    tid += 1
                    out_tiles[ty_i * mw + tx_i] = tid
                    if tid <= max_tiles:
                        dx = (tid % cols) * tw
                        dy = (tid // cols) * th
                        for yy in range(th):
                            out_grid[dy + yy][dx : dx + tw] = grid_canvas[by + yy][bx : bx + tw]
            return out_grid, out_tiles, tid

        best_pack: tuple[list[list[int]], list[int], int] | None = None
        forced_active = entry.get("_mp_active")
        forced_fs = entry.get("_mp_fs")

        if mode == "logo":
            lines = [ln.strip() for ln in entry.get("lines", []) if ln.strip()]
            avail_w = cw - 64
            avail_h = ch - 64
            fs_list = [int(forced_fs)] if forced_fs else list(range(int(entry.get("max_fs", 42)), 15, -2))
            for fs in fs_list:
                fnt = self.load_font(fs, bold=True)
                sym_sz = max(10, fs - 2)
                probe = ImageDraw.Draw(Image.new("L", (1, 1), 0))
                if not all(self.measure_inline(probe, ln, fnt, sym_sz) <= avail_w for ln in lines):
                    continue
                line_h = fs + max(8, fs // 4)
                tot_h = line_h * len(lines)
                if tot_h > avail_h:
                    continue
                mask = Image.new("L", (cw, ch), 0)
                md = ImageDraw.Draw(mask)
                y_cur = (ch - tot_h) / 2.0
                for ln in lines:
                    tw_px = self.measure_inline(md, ln, fnt, sym_sz)
                    self.draw_inline(md, max(0.0, (cw - tw_px) / 2.0), y_cur + line_h / 2.0, ln, fnt, sym_sz)
                    y_cur += line_h
                mpx = mask.load()
                cg = [[0] * cw for _ in range(ch)]
                for y in range(ch):
                    row = cg[y]
                    for x in range(cw):
                        a = mpx[x, y]
                        if a >= 48:
                            row[x] = 7 + min(8, int(round(((a - 48) / 207.0) * 8)))
                for y in range(ch):
                    for x in range(cw):
                        if cg[y][x] == 0 and any(
                            0 <= x + dx < cw and 0 <= y + dy < ch and cg[y + dy][x + dx] >= 7
                            for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                        ):
                            cg[y][x] = 1
                cand = pack_canvas(cg, forced_active=forced_active)
                if cand[2] <= max_tiles:
                    best_pack = cand
                    break
            if best_pack is None:
                self.overflows.append((entry.get("file_id"), ow, oh, f"LOGO OVERFLOW: {lines}"))
                best_pack = ([[0] * ow for _ in range(oh)], [0] * (mw * mh), 0)
        else:
            text = entry.get("en", "").strip()
            avail_w = cw - 48
            avail_h = ch - 34
            fs_list = [int(forced_fs)] if forced_fs else list(range(int(entry.get("max_fs", 22)), 11, -1))
            for fs in fs_list:
                fnt = self.load_font(fs, bold=False)
                sym_sz = max(8, fs - 2)
                probe = ImageDraw.Draw(Image.new("L", (1, 1), 0))
                line_h = fs + 4
                rendered_lines: list[tuple[str, bool]] = []
                for para in text.split("\n"):
                    ps = para.strip()
                    if not ps:
                        rendered_lines.append(("", False))
                        continue
                    is_heading = (ps.startswith("—") and ps.endswith("—")) or (ps.startswith("-") and ps.endswith("-"))
                    for ln in self.wrap_paragraphs(probe, ps, fnt, sym_sz, avail_w):
                        rendered_lines.append((ln, is_heading))
                tot_h = sum(line_h if ln else max(6, line_h // 2) for ln, _h in rendered_lines)
                if tot_h > avail_h or not all(self.measure_inline(probe, ln, fnt, sym_sz) <= avail_w for ln, _h in rendered_lines if ln):
                    continue
                mask = Image.new("L", (cw, ch), 0)
                md = ImageDraw.Draw(mask)
                y_cur = 10.0
                for ln, is_h in rendered_lines:
                    if not ln:
                        y_cur += max(6, line_h // 2)
                        continue
                    if is_h:
                        tw_px = self.measure_inline(md, ln, fnt, sym_sz)
                        self.draw_inline(md, max(0.0, (cw - tw_px) / 2.0), y_cur + line_h / 2.0, ln, fnt, sym_sz)
                    else:
                        self.draw_inline(md, 24.0, y_cur + line_h / 2.0, ln, fnt, sym_sz)
                    y_cur += line_h
                raw = mask.tobytes().translate(_DIALOGUE_NIB_LUT)
                cg = [list(raw[y * cw : (y + 1) * cw]) for y in range(ch)]
                cand = pack_canvas(cg, forced_active=forced_active)
                if cand[2] <= max_tiles:
                    best_pack = cand
                    break
            if best_pack is None:
                self.overflows.append((entry.get("file_id"), ow, oh, f"ENDING OVERFLOW: {text[:60]}"))
                best_pack = ([[0] * ow for _ in range(oh)], [0] * (mw * mh), 0)

        out_grid, out_tiles, _tid = best_pack
        new_tx = pack_4bpp(orig_tx[:12], out_grid)
        new_mp = orig_mp[:hdr_len] + struct.pack(f"<{mw * mh}H", *out_tiles)
        assert len(new_tx) == tx_sz and len(new_mp) == msz
        return new_tx, new_mp

    @staticmethod
    def encode_rank_badge_4bpp(text: str, font_condensed: str, font_bold: str, w: int = 44, h: int = 19) -> bytes:
        """Render a crisp 4bpp TX\\0\\0 rank badge quantized strictly to PSET 1102 pal[11] ramp (0..12)."""
        font_path = font_condensed if (font_condensed and os.path.isfile(font_condensed)) else font_bold
        mask = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(mask)
        chosen = ImageFont.truetype(font_path, 10)
        chosen_bbox = draw.textbbox((0, 0), text, font=chosen, anchor="lt")
        for fs in range(16, 9, -1):
            cand = ImageFont.truetype(font_path, fs)
            bbox = draw.textbbox((0, 0), text, font=cand, anchor="lt")
            bw = bbox[2] - bbox[0]
            bh = bbox[3] - bbox[1]
            if bw <= w - 4 and bh <= h - 3:
                chosen = cand
                chosen_bbox = bbox
                break
        bw = chosen_bbox[2] - chosen_bbox[0]
        bh = chosen_bbox[3] - chosen_bbox[1]
        dx = (w - bw) // 2 - chosen_bbox[0]
        dy = (h - bh) // 2 - chosen_bbox[1]
        draw.text((dx, dy), text, fill=255, font=chosen, anchor="lt")

        px = mask.load()
        grid = [[0] * w for _ in range(h)]
        for y in range(h):
            row = grid[y]
            for x in range(w):
                v = px[x, y]
                if v >= 20:
                    row[x] = min(12, max(1, (v * 12 + 127) // 255))
        rb = ((w + 3) // 4) * 2
        tx_sz = 12 + rb * h
        header = struct.pack("<4sIHH", b"TX\x00\x00", tx_sz, w, h)
        return pack_4bpp(header, grid)

    def encode_tx_4bpp(self, orig_tx: bytes, entry: dict, orig_pl: bytes | None = None) -> bytes:
        style = entry["style"]
        if style == "font_1101":
            return self.encode_font_1101(orig_tx, entry)
        if style == "char_card_8bpp":
            return self.encode_char_card_8bpp(orig_tx, orig_pl, entry)
        if style == "tutorial_8bpp":
            return self.encode_tutorial_8bpp(orig_tx, orig_pl, entry)
        if style == "campaign_banner_8bpp":
            return self.encode_campaign_banner_8bpp(orig_tx, orig_pl, entry)
        if style == "inpaint_regions":
            return self.encode_inpaint_regions(orig_tx, entry)
        if style == "framed_box":
            return self.encode_framed_box(orig_tx, entry)
        if style == "dialogue_strip":
            return self.encode_dialogue_strip(orig_tx, entry)

        mask = self.render_mask(entry)
        header = orig_tx[:12]
        _magic, _sz, w, h = struct.unpack_from("<4sIHH", header, 0)
        orig_px = orig_tx[12:]
        rb = ((w + 3) // 4) * 2
        assert len(orig_px) == rb * h, (w, h, len(orig_px), rb * h)

        max_nib = 0
        for b in orig_px:
            max_nib = max(max_nib, b & 0xF, b >> 4)
        if max_nib == 0:
            max_nib = 15

        bg_nib = 0
        if style == "preserve_bg" or entry.get("preserve_bg"):
            orig_grid = unpack_4bpp(orig_tx)
            corners = [
                orig_grid[0][0],
                orig_grid[0][w - 1],
                orig_grid[h - 1][0],
                orig_grid[h - 1][w - 1],
            ]
            bg_nib = int(entry.get("bg_nibble", Counter(corners).most_common(1)[0][0]))

        px_in = mask.load()
        grid = [[bg_nib] * w for _ in range(h)]

        if style == "outline9":
            fg_lo, fg_hi, out_nib, thresh = 10, 15, 9, 48
            for y in range(h):
                for x in range(w):
                    a = px_in[x, y]
                    if a >= thresh:
                        t = (a - thresh) / (255.0 - thresh)
                        grid[y][x] = fg_lo + min(fg_hi - fg_lo, int(round(t * (fg_hi - fg_lo))))
            for y in range(h):
                for x in range(w):
                    if grid[y][x] == bg_nib:
                        if any(
                            0 <= x + dx < w and 0 <= y + dy < h and grid[y + dy][x + dx] >= fg_lo
                            for dy in (-1, 0, 1)
                            for dx in (-1, 0, 1)
                        ):
                            grid[y][x] = out_nib
        elif style in ("outline1", "ramp_outline1"):
            fg_hi = int(entry.get("fg_hi", max_nib))
            if style == "ramp_outline1":
                fg_lo = int(entry.get("fg_lo", 3))
            else:
                fg_lo = int(entry.get("fg_lo", max(4, min(7, fg_hi // 2))))
                fg_hi = max(fg_lo + 1, fg_hi)
            thresh = int(entry.get("thresh", 48))
            out_nib = int(entry.get("outline_nibble", 1))
            for y in range(h):
                for x in range(w):
                    a = px_in[x, y]
                    if a >= thresh:
                        t = (a - thresh) / (255.0 - thresh)
                        grid[y][x] = fg_lo + min(fg_hi - fg_lo, int(round(t * (fg_hi - fg_lo))))
            for y in range(h):
                for x in range(w):
                    if grid[y][x] == bg_nib:
                        if any(
                            0 <= x + dx < w and 0 <= y + dy < h and grid[y + dy][x + dx] >= fg_lo
                            for dy in (-1, 0, 1)
                            for dx in (-1, 0, 1)
                        ):
                            grid[y][x] = out_nib
        elif style == "mono":
            fg_hi = int(entry.get("fg_hi", max_nib))
            for y in range(h):
                for x in range(w):
                    a = px_in[x, y]
                    if a >= 20:
                        grid[y][x] = max(1, min(fg_hi, int(round((a / 255.0) * fg_hi))))
        elif style == "preserve_bg":
            fg_lo = int(entry.get("fg_lo", bg_nib + 1))
            fg_hi = int(entry.get("fg_hi", max_nib))
            thresh = 24
            for y in range(h):
                for x in range(w):
                    a = px_in[x, y]
                    if a >= thresh:
                        t = (a - thresh) / (255.0 - thresh)
                        grid[y][x] = fg_lo + min(fg_hi - fg_lo, int(round(t * (fg_hi - fg_lo))))
        else:
            raise ValueError(f"Unknown sprite style: {style!r}")

        return pack_4bpp(header, grid)


def load_sprite_entries(
    manifest: dict,
    pack_dir: str,
    psp_import_dir: str | None,
    disc_dir: str,
) -> list[dict]:
    all_entries: list[dict] = []
    elf_path = os.path.join(disc_dir, "SLPS_259.14")
    elf_bytes: bytes | None = None

    for fname in manifest.get("sprite_tables", []):
        path = resolve_json_source(pack_dir, psp_import_dir, fname)
        if not path:
            raise FileNotFoundError(f"Required sprite table missing: {fname}")
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for e in data.get("entries", []):
            ee = dict(e)
            ee.setdefault("kind", "cmp0")
            ee.setdefault("_src", os.path.basename(path))
            all_entries.append(ee)

        dp_spec = data.get("dev_plan_banners")
        if dp_spec:
            dp_src = resolve_json_source(pack_dir, psp_import_dir, dp_spec["dev_plans_json"])
            if not dp_src:
                raise FileNotFoundError(f"dev_plans JSON missing for dev_plan_banners: {dp_spec['dev_plans_json']}")
            with open(dp_src, "r", encoding="utf-8") as df:
                dev_plans = json.load(df)["entries"]
            if elf_bytes is None:
                with open(elf_path, "rb") as ef:
                    elf_bytes = ef.read()
            base_fid = int(dp_spec.get("base_fid", 1103))
            unit_off = int(dp_spec.get("unit_id_offset", 32))
            seen_fid: set[int] = set()
            shared_banner_titles = {
                int(k, 16): str(v) for k, v in dp_spec.get("shared_banner_titles", {}).items()
            }
            for dp in dev_plans:
                v = int(dp["vaddr"], 16)
                o = v - 0x00100000 + 0x1000
                uid = struct.unpack_from("<H", elf_bytes, o + unit_off)[0]
                fid = base_fid + uid
                if fid in seen_fid:
                    continue
                seen_fid.add(fid)
                raw_en = dp["en"].strip()
                if "/" in raw_en:
                    unit_part, suffix = raw_en.split("/", 1)
                    title_en = f"{unit_part.strip()} — {suffix.strip()}"
                else:
                    title_en = raw_en
                all_entries.append(
                    {
                        "file_id": fid,
                        "kind": "raw_tx",
                        "index": int(dp_spec.get("raw_tx_index", 2)),
                        "w": 426,
                        "h": 43,
                        "style": dp_spec.get("style", "ramp_outline1"),
                        "fg_lo": int(dp_spec.get("fg_lo", 4)),
                        "fg_hi": int(dp_spec.get("fg_hi", 15)),
                        "outline_nibble": int(dp_spec.get("outline_nibble", 1)),
                        "max_fs": int(dp_spec.get("max_fs", 24)),
                        "pad": 2,
                        "align": "left",
                        "left_x": 8,
                        "bold": True,
                        "en": title_en,
                        "jp": dp["jp"],
                        "_shared_banner_titles": shared_banner_titles,
                        "_src": "dev_plan_banner",
                    }
                )
    return all_entries


def compile_pack(
    pack_dir: str,
    disc_dir: str,
    out_dir: str,
    psp_import_dir: str | None = None,
    font_condensed: str | None = None,
    font_bold: str | None = None,
    use_bundled_font: bool = True,
) -> dict:
    pack_dir = os.path.abspath(pack_dir)
    disc_dir = os.path.abspath(disc_dir)
    out_dir = os.path.abspath(out_dir)
    psp_import_dir = os.path.abspath(psp_import_dir) if psp_import_dir else None

    manifest_path = os.path.join(pack_dir, "pack.json")
    if not os.path.isfile(manifest_path):
        raise FileNotFoundError(f"Pack manifest not found: {manifest_path}")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    os.makedirs(out_dir, exist_ok=True)
    f_cond, f_bold = discover_fonts(
        pack_dir,
        psp_import_dir,
        font_condensed,
        font_bold,
        use_bundled_font=use_bundled_font,
    )
    print(f"[pack] compiling '{manifest.get('name', manifest.get('id'))}'")
    print(f"[pack] fonts: condensed={f_cond} | bold={f_bold}")

    boot_n, mrg_counts, text_sources = build_text_tsvs(manifest, pack_dir, psp_import_dir, out_dir)
    entries = load_sprite_entries(manifest, pack_dir, psp_import_dir, disc_dir)

    packed: dict[int, bytes] = {}
    renderer = SpriteRenderer(f_cond, f_bold)
    if entries:
        targets = {
            (int(e["file_id"]), e.get("kind", "cmp0"))
            for e in entries
            if e.get("style") != "rank_badge_4bpp"
        }
        tile_layouts: dict[tuple[int, int], tuple[int, ...]] = {}
        palettes: dict[tuple[int, int], bytes] = {}
        mp_maps: dict[tuple[int, int], bytes] = {}
        orig_map = load_mkd_sprites(disc_dir, targets, out_layouts=tile_layouts, out_palettes=palettes, out_maps=mp_maps)
        hash_layouts: dict[int, set[tuple[int, ...]]] = {}
        for e in entries:
            if e.get("style") != "dialogue_strip":
                continue
            fid = int(e["file_id"])
            idx = int(e["index"])
            lens = tile_layouts.get((fid, idx))
            if lens:
                h64 = fnv1a_64(orig_map[(fid, e.get("kind", "cmp0"), idx)])
                hash_layouts.setdefault(h64, set()).add(lens)
        canonical_layouts = {h: _canonical_tile_lens(ls) for h, ls in hash_layouts.items()}

        mp_groups: dict[int, list[dict]] = {}
        for e in entries:
            if e.get("style") != "mp_tiled":
                continue
            mp_h = fnv1a_64(mp_maps[(int(e["file_id"]), int(e["index"]))])
            mp_groups.setdefault(mp_h, []).append(e)
        for _mp_h, grp in mp_groups.items():
            if len(grp) <= 1:
                continue
            orig_mp = mp_maps[(int(grp[0]["file_id"]), int(grp[0]["index"]))]
            orig_tx0 = orig_map[(int(grp[0]["file_id"]), grp[0].get("kind", "cmp0"), int(grp[0]["index"]))]
            _, _, ow0, oh0 = struct.unpack_from("<4sIHH", orig_tx0, 0)
            if orig_mp[:4] == b"MP20":
                _m, _msz, mw0, mh0, cols0, rows0, tw0, th0 = struct.unpack_from("<4sIHHHHHH", orig_mp, 0)
            else:
                _m, _msz, mw0, mh0 = struct.unpack_from("<4sIHH", orig_mp, 0)
                tw0 = th0 = 16
                cols0, rows0 = ow0 // 16, oh0 // 16
            cw0, ch0, max_t0 = mw0 * tw0, mh0 * th0, cols0 * rows0 - 1
            for fs_try in range(int(grp[0].get("max_fs", 22)), 11, -1):
                fnt = renderer.load_font(fs_try, bold=False)
                sym_sz = max(8, fs_try - 2)
                probe = ImageDraw.Draw(Image.new("L", (1, 1), 0))
                line_h = fs_try + 4
                avail_w, avail_h = cw0 - 48, ch0 - 34
                union_active: set[tuple[int, int]] = set()
                all_fit = True
                for ge in grp:
                    rendered_lines: list[tuple[str, bool]] = []
                    for para in ge.get("en", "").strip().split("\n"):
                        ps = para.strip()
                        if not ps:
                            rendered_lines.append(("", False))
                            continue
                        is_h = (ps.startswith("—") and ps.endswith("—")) or (ps.startswith("-") and ps.endswith("-"))
                        for ln in renderer.wrap_paragraphs(probe, ps, fnt, sym_sz, avail_w):
                            rendered_lines.append((ln, is_h))
                    tot_h = sum(line_h if ln else max(6, line_h // 2) for ln, _h in rendered_lines)
                    if tot_h > avail_h or not all(renderer.measure_inline(probe, ln, fnt, sym_sz) <= avail_w for ln, _h in rendered_lines if ln):
                        all_fit = False
                        break
                    mask = Image.new("L", (cw0, ch0), 0)
                    md = ImageDraw.Draw(mask)
                    y_cur = 10.0
                    for ln, is_h in rendered_lines:
                        if not ln:
                            y_cur += max(6, line_h // 2)
                            continue
                        if is_h:
                            tw_px = renderer.measure_inline(md, ln, fnt, sym_sz)
                            renderer.draw_inline(md, max(0.0, (cw0 - tw_px) / 2.0), y_cur + line_h / 2.0, ln, fnt, sym_sz)
                        else:
                            renderer.draw_inline(md, 24.0, y_cur + line_h / 2.0, ln, fnt, sym_sz)
                        y_cur += line_h
                    raw = mask.tobytes().translate(_DIALOGUE_NIB_LUT)
                    for ty_i in range(mh0):
                        for tx_i in range(mw0):
                            if any(raw[(ty_i * th0 + yy) * cw0 + (tx_i * tw0 + xx)] for yy in range(th0) for xx in range(tw0)):
                                union_active.add((ty_i, tx_i))
                if all_fit and len(union_active) <= max_t0:
                    for ge in grp:
                        ge["_mp_fs"] = fs_try
                        ge["_mp_active"] = union_active
                    break

        for e in entries:
            if e.get("style") == "rank_badge_4bpp":
                rank_id = int(e["rank_id"])
                key = f"GIHREN_RANK_BADGE_{rank_id:02d}".encode("ascii")
                h64 = fnv1a_64(key)
                packed[h64] = renderer.encode_rank_badge_4bpp(
                    e["en"],
                    f_cond,
                    f_bold,
                    int(e.get("w", 44)),
                    int(e.get("h", 19)),
                )
                continue
            fid = int(e["file_id"])
            kind = e.get("kind", "cmp0")
            idx = int(e["index"])
            orig_tx = orig_map[(fid, kind, idx)]
            _, _orig_sz, ow, oh = struct.unpack_from("<4sIHH", orig_tx, 0)
            if (ow, oh) != (int(e["w"]), int(e["h"])):
                raise RuntimeError(f"Dim mismatch on {fid} {kind}#{idx}: {(ow, oh)} != {(e['w'], e['h'])}")
            h64 = fnv1a_64(orig_tx)
            shared_map = e.get("_shared_banner_titles")
            if shared_map and h64 in shared_map:
                e["en"] = shared_map[h64]
            if "orig_fnv1a" in e:
                exp_h64 = int(e["orig_fnv1a"], 16)
                if h64 != exp_h64:
                    raise RuntimeError(f"Hash mismatch on {fid} {kind}#{idx}: {h64:#018x} != {exp_h64:#018x}")
            if e.get("style") == "dialogue_strip" and h64 in canonical_layouts:
                e["_tile_lens"] = canonical_layouts[h64]
            if e.get("style") == "mp_tiled":
                orig_mp = mp_maps[(fid, idx)]
                mp_h64 = fnv1a_64(orig_mp)
                if "mp_orig_fnv1a" in e:
                    exp_mp = int(e["mp_orig_fnv1a"], 16)
                    if mp_h64 != exp_mp:
                        raise RuntimeError(f"MP hash mismatch on {fid} {kind}#{idx}: {mp_h64:#018x} != {exp_mp:#018x}")
                new_tx, new_mp = renderer.encode_mp_tiled(orig_tx, orig_mp, e)
                if mp_h64 in packed:
                    if packed[mp_h64] != new_mp:
                        raise RuntimeError(f"MP hash collision at {fid} {kind}#{idx} ({mp_h64:#018x})")
                else:
                    packed[mp_h64] = new_mp
            else:
                new_tx = renderer.encode_tx_4bpp(orig_tx, e, orig_pl=palettes.get((fid, idx)))
            if h64 in packed:
                if packed[h64] != new_tx:
                    hint = (
                        " (for shared dev_plan_banners hashes, add an override to dev_plan_banners.shared_banner_titles in plans_sprites.json)"
                        if e.get("_src") == "dev_plan_banner"
                        else ""
                    )
                    raise RuntimeError(f"Hash collision with differing payload at {fid} {kind}#{idx} ({h64:#018x}){hint}")
            else:
                packed[h64] = new_tx

    if renderer.overflows:
        print(f"[pack] WARNING: {len(renderer.overflows)} sprite overflow/blank issue(s):")
        for fid, ow, oh, txt in renderer.overflows[:25]:
            print(f"  OVERFLOW ID {fid} ({ow}x{oh}): {txt!r}")

    out_bin = os.path.join(out_dir, "ui_sprites.bin")
    with open(out_bin, "wb") as f:
        f.write(struct.pack("<4sII", b"GHTX", 1, len(packed)))
        for h64, tx in sorted(packed.items()):
            f.write(struct.pack("<QI", h64, len(tx)))
            f.write(tx)

    summary = {
        "pack_id": manifest.get("id"),
        "pack_name": manifest.get("name"),
        "version": manifest.get("version"),
        "boot_strings": boot_n,
        "mrg_strings": mrg_counts,
        "scenario_strings": sum(mrg_counts.values()),
        "sprite_entries": len(entries),
        "unique_tx_patches": len(packed),
        "overflows": len(renderer.overflows),
        "text_sources": text_sources,
        "used_psp_import": bool(psp_import_dir),
        "used_bundled_font": bool(use_bundled_font),
        "font_condensed": f_cond,
        "font_bold": f_bold,
        "out_dir": out_dir,
    }
    with open(os.path.join(out_dir, "compile_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(
        f"[pack] built {out_dir}: "
        f"boot={boot_n}, scenario={sum(mrg_counts.values())}, "
        f"sprites={len(packed)} unique ({len(entries)} entries), overflows={len(renderer.overflows)}"
    )
    return summary


def compile_psp_only(psp_import_dir: str, out_dir: str) -> dict:
    """Compile only PSP-imported text tables (units, weapons, pilots, locations) with no UI sprites."""
    psp_import_dir = os.path.abspath(psp_import_dir)
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    manifest = {
        "boot_tables": ["units.json", "weapons.json"],
        "optional_psp_mrg_tables": {
            "pilots.tsv": "pilots.json",
            "locations.tsv": "locations.json",
        },
    }
    boot_n, mrg_counts, text_sources = build_text_tsvs(manifest, psp_import_dir, psp_import_dir, out_dir)
    out_bin = os.path.join(out_dir, "ui_sprites.bin")
    with open(out_bin, "wb") as f:
        f.write(struct.pack("<4sII", b"GHTX", 1, 0))

    summary = {
        "pack_id": "__psp_only__",
        "pack_name": "PSP Patch Only (Text Tables)",
        "version": "standalone",
        "boot_strings": boot_n,
        "mrg_strings": mrg_counts,
        "scenario_strings": sum(mrg_counts.values()),
        "sprite_entries": 0,
        "unique_tx_patches": 0,
        "overflows": 0,
        "text_sources": text_sources,
        "used_psp_import": True,
        "used_bundled_font": False,
        "font_condensed": None,
        "font_bold": None,
        "out_dir": out_dir,
    }
    with open(os.path.join(out_dir, "compile_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(
        f"[pack] built {out_dir} (PSP Patch Only): "
        f"boot={boot_n}, scenario={sum(mrg_counts.values())}, sprites=0, overflows=0"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile modular Gihren translation pack.")
    parser.add_argument("--pack-dir", default=None)
    parser.add_argument("--disc-dir", default=None)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--psp-import-dir", default=None)
    parser.add_argument("--psp-only", action="store_true", help="Compile standalone from --psp-import-dir without a pack")
    parser.add_argument("--font-condensed", default=None)
    parser.add_argument("--font-bold", default=None)
    parser.add_argument(
        "--use-system-font",
        action="store_true",
        help="Skip bundled/pack Roboto-Condensed.ttf and use a system font instead",
    )
    args = parser.parse_args()
    if args.psp_only:
        if not args.psp_import_dir:
            parser.error("--psp-only requires --psp-import-dir")
        res = compile_psp_only(args.psp_import_dir, args.out_dir)
        return 0 if res["overflows"] == 0 else 2
    if not args.pack_dir or not args.disc_dir:
        parser.error("--pack-dir and --disc-dir are required unless --psp-only is set")
    res = compile_pack(
        args.pack_dir,
        args.disc_dir,
        args.out_dir,
        psp_import_dir=args.psp_import_dir,
        font_condensed=args.font_condensed,
        font_bold=args.font_bold,
        use_bundled_font=not args.use_system_font,
    )
    return 0 if res["overflows"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
