#!/usr/bin/env python3
"""
Authoring and QA utilities for modular Gihren translation packs (zero AI required):
  - inspect:  dump JP TX/MP textures to PNGs and emit JSON entry skeletons with hashes
  - validate: fast CP932, byte-limit, FNV-1a hash, and duplicate-conflict check
  - preview:  render JP vs. Patched comparison PNGs + HTML sheet for selected tables/IDs
"""

from __future__ import annotations

import argparse
import html
import json
import os
import struct
import sys

try:
    from PIL import Image, ImageDraw
except ImportError as exc:  # pragma: no cover
    raise SystemExit(f"Pillow (PIL) is required: {exc}\nInstall it with: pip install pillow")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pack_compiler as pc  # noqa: E402
from sd0 import fnv1a_64  # noqa: E402


def _decode_pl_rgba(orig_pl: bytes | None, n_cols: int, pad_bright: bool = False) -> list[tuple[int, int, int]] | None:
    if orig_pl is None or len(orig_pl) < 12 + n_cols * 2:
        return None
    raw_cols = struct.unpack_from(f"<{n_cols}H", orig_pl, 12)
    cols = [
        ((c & 31) * 255 // 31, ((c >> 5) & 31) * 255 // 31, ((c >> 10) & 31) * 255 // 31)
        for c in raw_cols
    ]
    if pad_bright and n_cols == 16:
        max_ch = max((max(c) for c in cols[1:]), default=0)
        if 0 < max_ch <= 135:
            cols = [cols[0]] + [(min(255, r * 2), min(255, g * 2), min(255, b * 2)) for r, g, b in cols[1:]]
    return cols


def _grid_to_rgb(grid: list[list[int]], cols: list[tuple[int, int, int]] | None, bg=(22, 26, 34)) -> Image.Image:
    h = len(grid)
    w = len(grid[0]) if h else 0
    im = Image.new("RGB", (w, h), bg)
    px = im.load()
    if cols is not None:
        for y, row in enumerate(grid):
            for x, v in enumerate(row):
                if v != 0:
                    px[x, y] = cols[v] if v < len(cols) else (255, 255, 255)
    else:
        for y, row in enumerate(grid):
            for x, v in enumerate(row):
                if v != 0:
                    c = min(255, v * 17)
                    px[x, y] = (c, c, c)
    return im


def tx_to_image(
    tx: bytes,
    orig_pl: bytes | None = None,
    orig_mp: bytes | None = None,
    tile_lens: tuple[int, ...] | None = None,
) -> Image.Image:
    """Decode a PS2 TX\\0\\0 (4bpp/8bpp, MP16/MP20, or 22x22 dialogue strip) into a viewable RGB Image."""
    _magic, sz, w, h = struct.unpack_from("<4sIHH", tx, 0)
    rb4 = ((w + 3) // 4) * 2
    rb8 = (w + 1) & ~1
    is_4bpp = (rb4 * h == sz - 12)
    is_8bpp = (not is_4bpp) and (rb8 * h == sz - 12)

    if orig_mp is not None and is_4bpp:
        grid = pc.unpack_4bpp(tx)
        if orig_mp[:4] == b"MP20":
            _m, _msz, mw, mh, cols, _rows, tw, th = struct.unpack_from("<4sIHHHHHH", orig_mp, 0)
            hdr_len = 20
        else:
            _m, _msz, mw, mh = struct.unpack_from("<4sIHH", orig_mp, 0)
            hdr_len = 12
            tw, th = 16, 16
            cols = max(1, w // tw)
        tiles = struct.unpack_from(f"<{mw * mh}H", orig_mp, hdr_len)
        canvas = [[0] * (mw * tw) for _ in range(mh * th)]
        for ty_i in range(mh):
            for tx_i in range(mw):
                tid = tiles[ty_i * mw + tx_i]
                if tid == 0:
                    continue
                sx = (tid % cols) * tw
                sy = (tid // cols) * th
                if sy + th <= h and sx + tw <= w:
                    for yy in range(th):
                        canvas[ty_i * th + yy][tx_i * tw : tx_i * tw + tw] = grid[sy + yy][sx : sx + tw]
        pal = _decode_pl_rgba(orig_pl, 16, pad_bright=True)
        return _grid_to_rgb(canvas, pal)

    if is_8bpp:
        px_raw = tx[12:]
        pal = _decode_pl_rgba(orig_pl, 256)
        im = Image.new("RGB", (w, h), (22, 26, 34))
        px = im.load()
        for y in range(h):
            off = y * rb8
            for x in range(w):
                idx = px_raw[off + x]
                px[x, y] = pal[idx] if pal is not None else (idx, idx, idx)
        return im

    if is_4bpp:
        grid = pc.unpack_4bpp(tx)
        if tile_lens and (w % 22 == 0) and (h % 22 == 0):
            cols_t = max(1, w // 22)
            strip_w = max(tile_lens) * 22
            strip_h = len(tile_lens) * 24
            im = Image.new("RGB", (strip_w, strip_h), (18, 22, 28))
            px = im.load()
            tid = 0
            for li, ntiles in enumerate(tile_lens):
                for tx_i in range(ntiles):
                    sx = (tid % cols_t) * 22
                    sy = (tid // cols_t) * 22
                    tid += 1
                    if sy + 22 <= h:
                        for yy in range(22):
                            for xx in range(22):
                                v = grid[sy + yy][sx + xx]
                                if v:
                                    c = min(255, v * 17)
                                    px[tx_i * 22 + xx, li * 24 + 1 + yy] = (c, c, c)
            return im
        pal = _decode_pl_rgba(orig_pl, 16, pad_bright=True)
        return _grid_to_rgb(grid, pal)

    return Image.new("RGB", (max(1, w), max(1, h)), (22, 26, 34))


def _infer_style(w: int, h: int, is_8bpp: bool, has_mp: bool, has_layout: bool) -> str:
    if has_mp:
        return "mp_tiled"
    if has_layout:
        return "dialogue_strip"
    if is_8bpp:
        if (w, h) == (640, 448):
            return "tutorial_8bpp"
        if (w, h) == (450, 249):
            return "char_card_8bpp"
        if (w, h) == (639, 186):
            return "campaign_banner_8bpp"
    return "mono"


def cmd_inspect(args: argparse.Namespace) -> int:
    disc_dir = os.path.abspath(args.disc_dir)
    targets: set[tuple[int, str]] = set()
    for fid in args.file_ids:
        targets.add((fid, "cmp0"))
        targets.add((fid, "raw_tx"))

    layouts: dict[tuple[int, int], tuple[int, ...]] = {}
    palettes: dict[tuple[int, int], bytes] = {}
    maps: dict[tuple[int, int], bytes] = {}
    orig_map = pc.load_mkd_sprites(disc_dir, targets, out_layouts=layouts, out_palettes=palettes, out_maps=maps)

    if args.dump_dir:
        os.makedirs(args.dump_dir, exist_ok=True)

    skeleton_entries: list[dict] = []
    for fid in args.file_ids:
        found_any = False
        for kind in ("raw_tx", "cmp0"):
            idx = 0
            while (fid, kind, idx) in orig_map:
                found_any = True
                tx = orig_map[(fid, kind, idx)]
                _m, sz, w, h = struct.unpack_from("<4sIHH", tx, 0)
                rb4 = ((w + 3) // 4) * 2
                is_8bpp = rb4 * h != sz - 12
                bpp = 8 if is_8bpp else 4
                h64 = fnv1a_64(tx)
                mp = maps.get((fid, idx)) if kind == "raw_tx" else None
                pl = palettes.get((fid, idx)) if kind == "raw_tx" else None
                tl = layouts.get((fid, idx)) if kind == "raw_tx" else None
                style = _infer_style(w, h, is_8bpp, mp is not None, tl is not None)

                extra = []
                if pl is not None:
                    extra.append(f"PL({len(pl)}B)")
                if mp is not None:
                    extra.append(f"{mp[:4].decode('ascii')}({fnv1a_64(mp):#018x})")
                if tl is not None:
                    extra.append(f"tiles={list(tl)}")
                print(
                    f"fid={fid:5d} {kind:6s}#{idx:<2d}  {w:3d}x{h:<3d} {bpp}bpp  "
                    f"orig_fnv1a={h64:#018x}  style={style:<19s}  {' '.join(extra)}"
                )

                if args.dump_dir:
                    im = tx_to_image(tx, orig_pl=pl, orig_mp=mp, tile_lens=tl)
                    out_png = os.path.join(args.dump_dir, f"fid_{fid}_{kind}_{idx}.png")
                    im.save(out_png)

                entry: dict = {
                    "file_id": fid,
                    "kind": kind,
                    "index": idx,
                    "w": w,
                    "h": h,
                    "orig_fnv1a": f"{h64:#018x}",
                    "style": style,
                }
                if mp is not None:
                    entry["mp_orig_fnv1a"] = f"{fnv1a_64(mp):#018x}"
                    entry["mode"] = "logo" if mp[:4] == b"MP16" else "ending"
                if style == "dialogue_strip":
                    entry["box"] = [0, 0, w, h]
                if style == "char_card_8bpp":
                    entry["names"] = [""]
                elif style == "campaign_banner_8bpp":
                    entry["title"] = ""
                    entry["subtitle"] = ""
                else:
                    entry["en"] = ""
                skeleton_entries.append(entry)
                idx += 1
        if not found_any:
            print(f"fid={fid:5d}  (no TX\\0\\0 or CMP0 sprites found)")

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"entries": skeleton_entries}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"[inspect] wrote {len(skeleton_entries)} skeleton entries -> {args.json_out}")
    if args.dump_dir:
        print(f"[inspect] dumped PNGs -> {args.dump_dir}")
    return 0


def _entry_payload_sig(e: dict, h64: int) -> str:
    shared_map = e.get("_shared_banner_titles")
    if shared_map and h64 in shared_map:
        return json.dumps(("shared_banner", shared_map[h64], e.get("style")), sort_keys=True)
    keys = (
        "style", "en", "text", "title", "subtitle", "body", "names", "lines",
        "inpaint_regions", "segments", "rows", "align", "pad", "fg_lo", "fg_hi",
        "max_fs", "bold", "preserve_bg", "bg_nibble", "box", "erase_rects", "mode",
    )
    return json.dumps({k: e[k] for k in keys if k in e}, ensure_ascii=False, sort_keys=True)


def cmd_validate(args: argparse.Namespace) -> int:
    pack_dir = os.path.abspath(args.pack_dir)
    disc_dir = os.path.abspath(args.disc_dir)
    psp_dir = os.path.abspath(args.psp_import_dir) if args.psp_import_dir else None

    errors: list[str] = []
    manifest_path = os.path.join(pack_dir, "pack.json")
    if not os.path.isfile(manifest_path):
        print(f"[validate] FAIL: missing {manifest_path}", file=sys.stderr)
        return 1
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    for req in ("id", "name", "version"):
        if not manifest.get(req):
            errors.append(f"pack.json missing `{req}`")

    boot_cnt = 0
    for fname in manifest.get("boot_tables", []) + manifest.get("optional_psp_boot_tables", []):
        src = pc.resolve_json_source(pack_dir, psp_dir, fname)
        if not src:
            if fname in manifest.get("boot_tables", []):
                errors.append(f"Missing required boot table: {fname}")
            continue
        with open(src, "r", encoding="utf-8") as f:
            doc = json.load(f)
        for e in doc.get("entries", []):
            boot_cnt += 1
            try:
                pc.encode_and_validate_cp932(e)
            except Exception as exc:
                errors.append(f"{fname}: {exc}")

    mrg_cnt = 0
    for tsv_name, fname in manifest.get("optional_psp_mrg_tables", {}).items():
        src = pc.resolve_json_source(pack_dir, psp_dir, fname)
        if not src:
            continue
        with open(src, "r", encoding="utf-8") as f:
            doc = json.load(f)
        if "mrg_sub_index" not in doc:
            errors.append(f"{fname} ({tsv_name}): missing mrg_sub_index")
        for e in doc.get("entries", []):
            mrg_cnt += 1
            try:
                pc.encode_and_validate_cp932(e)
            except Exception as exc:
                errors.append(f"{fname}: {exc}")

    entries = pc.load_sprite_entries(manifest, pack_dir, psp_dir, disc_dir)
    disc_entries = [e for e in entries if e.get("style") != "rank_badge_4bpp"]
    rank_entries = [e for e in entries if e.get("style") == "rank_badge_4bpp"]

    for e in rank_entries:
        rid = e.get("rank_id")
        if not isinstance(rid, int) or not (0 <= rid <= 12) or not str(e.get("en", "")).strip():
            errors.append(f"{e.get('_src')}: invalid rank_badge_4bpp entry {e!r}")

    targets = {(int(e["file_id"]), e.get("kind", "cmp0")) for e in disc_entries}
    mp_maps: dict[tuple[int, int], bytes] = {}
    orig_map = pc.load_mkd_sprites(disc_dir, targets, out_maps=mp_maps)

    seen_hashes: dict[int, tuple[str, str]] = {}
    for e in disc_entries:
        fid = int(e["file_id"])
        kind = e.get("kind", "cmp0")
        idx = int(e["index"])
        src = e.get("_src", "?")
        orig_tx = orig_map.get((fid, kind, idx))
        if orig_tx is None:
            errors.append(f"{src}: missing disc sprite {fid} {kind}#{idx}")
            continue
        _, _sz, ow, oh = struct.unpack_from("<4sIHH", orig_tx, 0)
        if (ow, oh) != (int(e["w"]), int(e["h"])):
            errors.append(f"{src}: dim mismatch on {fid} {kind}#{idx}: {(ow, oh)} != {(e['w'], e['h'])}")
        h64 = fnv1a_64(orig_tx)
        if "orig_fnv1a" in e:
            exp_h64 = int(e["orig_fnv1a"], 16)
            if h64 != exp_h64:
                errors.append(f"{src}: hash mismatch on {fid} {kind}#{idx}: {h64:#018x} != {exp_h64:#018x}")
        if e.get("style") == "mp_tiled":
            orig_mp = mp_maps.get((fid, idx))
            if orig_mp is None:
                errors.append(f"{src}: missing MP16/MP20 tilemap for {fid} {kind}#{idx}")
            elif "mp_orig_fnv1a" in e:
                exp_mp = int(e["mp_orig_fnv1a"], 16)
                if fnv1a_64(orig_mp) != exp_mp:
                    errors.append(f"{src}: MP hash mismatch on {fid} {kind}#{idx}")

        sig = _entry_payload_sig(e, h64)
        prev = seen_hashes.get(h64)
        if prev is not None and prev[0] != sig:
            hint = " (add override to dev_plan_banners.shared_banner_titles in plans_sprites.json)" if src == "dev_plan_banner" else ""
            errors.append(f"{src}: hash collision at {fid} {kind}#{idx} ({h64:#018x}) vs {prev[1]}{hint}")
        elif prev is None:
            seen_hashes[h64] = (sig, f"{src} {fid} {kind}#{idx}")

    print(f"[validate] {manifest.get('id')}: boot={boot_cnt}, mrg={mrg_cnt}, sprites={len(entries)} ({len(seen_hashes)} unique disc hashes + {len(rank_entries)} rank badges), errors={len(errors)}")
    for err in errors[:50]:
        print(f"  ERROR: {err}", file=sys.stderr)
    if len(errors) > 50:
        print(f"  ... ({len(errors) - 50} more errors omitted)", file=sys.stderr)
    return 0 if not errors else 1


def _compute_mp_unions(entries: list[dict], orig_map: dict, mp_maps: dict, renderer: pc.SpriteRenderer) -> None:
    mp_groups: dict[int, list[dict]] = {}
    for e in entries:
        if e.get("style") == "mp_tiled":
            mp_groups.setdefault(fnv1a_64(mp_maps[(int(e["file_id"]), int(e["index"]))]), []).append(e)
    for grp in mp_groups.values():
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
                raw = mask.tobytes().translate(pc._DIALOGUE_NIB_LUT)
                for ty_i in range(mh0):
                    for tx_i in range(mw0):
                        if any(raw[(ty_i * th0 + yy) * cw0 + (tx_i * tw0 + xx)] for yy in range(th0) for xx in range(tw0)):
                            union_active.add((ty_i, tx_i))
            if all_fit and len(union_active) <= max_t0:
                for ge in grp:
                    ge["_mp_fs"] = fs_try
                    ge["_mp_active"] = union_active
                break


def cmd_preview(args: argparse.Namespace) -> int:
    pack_dir = os.path.abspath(args.pack_dir)
    disc_dir = os.path.abspath(args.disc_dir)
    out_dir = os.path.abspath(args.out_dir)
    img_dir = os.path.join(out_dir, "images")
    os.makedirs(img_dir, exist_ok=True)

    with open(os.path.join(pack_dir, "pack.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)
    f_cond, f_bold = pc.discover_fonts(pack_dir, None, None, None, use_bundled_font=not args.use_system_font)
    renderer = pc.SpriteRenderer(f_cond, f_bold)
    all_entries = pc.load_sprite_entries(manifest, pack_dir, None, disc_dir)

    table_set = set(args.tables or [])
    fid_set = set(args.file_ids or [])

    def _matches(e: dict) -> bool:
        if table_set:
            src = e.get("_src", "")
            ok_t = (src in table_set) or (src == "dev_plan_banner" and "plans_sprites.json" in table_set)
            if not ok_t:
                return False
        if fid_set and e.get("file_id") not in fid_set:
            return False
        return True

    filtered = [e for e in all_entries if _matches(e)][: args.limit]
    if not filtered:
        print("[preview] no matching sprite entries")
        return 0

    disc_needed = [e for e in filtered if e.get("style") != "rank_badge_4bpp"]
    if any(e.get("style") == "mp_tiled" for e in disc_needed):
        mp_srcs = {e.get("_src") for e in disc_needed if e.get("style") == "mp_tiled"}
        group_scope = [e for e in all_entries if e.get("_src") in mp_srcs]
    else:
        group_scope = disc_needed

    targets = {(int(e["file_id"]), e.get("kind", "cmp0")) for e in group_scope}
    layouts: dict[tuple[int, int], tuple[int, ...]] = {}
    palettes: dict[tuple[int, int], bytes] = {}
    mp_maps: dict[tuple[int, int], bytes] = {}
    orig_map = pc.load_mkd_sprites(disc_dir, targets, out_layouts=layouts, out_palettes=palettes, out_maps=mp_maps) if targets else {}

    _compute_mp_unions(group_scope, orig_map, mp_maps, renderer)

    cards: list[str] = []
    for i, e in enumerate(filtered):
        style = e["style"]
        if style == "rank_badge_4bpp":
            tx = renderer.encode_rank_badge_4bpp(e["en"], f_cond, f_bold, int(e.get("w", 44)), int(e.get("h", 19)))
            im = tx_to_image(tx).resize((44 * 3, 19 * 3), Image.NEAREST)
            fname = f"item_{i:03d}_rank_{e['rank_id']}.png"
            im.save(os.path.join(img_dir, fname))
            label = f"rank #{e['rank_id']} ({e.get('jp', '')} -> {e['en']}) 44x19"
        else:
            fid = int(e["file_id"])
            kind = e.get("kind", "cmp0")
            idx = int(e["index"])
            orig_tx = orig_map[(fid, kind, idx)]
            pl = palettes.get((fid, idx)) if kind == "raw_tx" else None
            tl = layouts.get((fid, idx)) if kind == "raw_tx" else None
            shared_map = e.get("_shared_banner_titles")
            if shared_map:
                h64 = fnv1a_64(orig_tx)
                if h64 in shared_map:
                    e["en"] = shared_map[h64]
            if style == "dialogue_strip" and tl:
                e["_tile_lens"] = tl
            if style == "mp_tiled":
                orig_mp = mp_maps[(fid, idx)]
                new_tx, new_mp = renderer.encode_mp_tiled(orig_tx, orig_mp, e)
            else:
                orig_mp, new_mp = None, None
                new_tx = renderer.encode_tx_4bpp(orig_tx, e, orig_pl=pl)
            im_orig = tx_to_image(orig_tx, orig_pl=pl, orig_mp=orig_mp, tile_lens=tl)
            im_new = tx_to_image(new_tx, orig_pl=pl, orig_mp=new_mp, tile_lens=tl)
            if im_new.width < 120:
                scale = 2
                im_orig = im_orig.resize((im_orig.width * scale, im_orig.height * scale), Image.NEAREST)
                im_new = im_new.resize((im_new.width * scale, im_new.height * scale), Image.NEAREST)
            pw = max(im_orig.width, im_new.width)
            ph = max(im_orig.height, im_new.height)
            pair = Image.new("RGB", (pw * 2 + 8, ph), (12, 14, 18))
            pair.paste(im_orig, (0, 0))
            pair.paste(im_new, (pw + 8, 0))
            fname = f"item_{i:03d}_fid_{fid}_{kind}_{idx}.png"
            pair.save(os.path.join(img_dir, fname))
            label = f"{e.get('_src')} | fid {fid} {kind}#{idx} | {style} | {e['w']}x{e['h']}"

        cards.append(
            f"<div class='card'><div class='meta'>{html.escape(label)}</div>"
            f"<img src='images/{html.escape(fname)}'></div>"
        )

    html_doc = (
        "<!doctype html><html><head><meta charset='utf-8'><title>Pack Preview</title>"
        "<style>body{background:#111419;color:#e4e8ef;font-family:sans-serif;margin:20px}"
        ".card{background:#1b2028;border:1px solid #2e3642;border-radius:6px;padding:10px;margin-bottom:14px}"
        ".meta{font-size:13px;color:#9eb0c7;margin-bottom:8px}img{max-width:100%;image-rendering:pixelated}</style>"
        f"</head><body><h2>{html.escape(manifest.get('name', manifest.get('id')))} ({len(cards)} items)</h2>"
        + "\n".join(cards)
        + "</body></html>\n"
    )
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"[preview] generated {len(cards)} comparisons -> {os.path.join(out_dir, 'index.html')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Translator utilities for modular Gihren packs.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Dump PS2 MKD sprites to PNG and emit skeleton JSON entries")
    p_ins.add_argument("disc_dir")
    p_ins.add_argument("file_ids", nargs="+", type=int)
    p_ins.add_argument("--dump-dir", default=None)
    p_ins.add_argument("--json-out", default=None)

    p_val = sub.add_parser("validate", help="Fast CP932, byte-limit, hash, and conflict validation")
    p_val.add_argument("pack_dir")
    p_val.add_argument("disc_dir")
    p_val.add_argument("--psp-import-dir", default=None)

    p_pre = sub.add_parser("preview", help="Render JP vs. Patched comparison PNGs + HTML viewer")
    p_pre.add_argument("pack_dir")
    p_pre.add_argument("disc_dir")
    p_pre.add_argument("--out-dir", required=True)
    p_pre.add_argument("--table", dest="tables", action="append", default=[])
    p_pre.add_argument("--file-id", dest="file_ids", action="append", type=int, default=[])
    p_pre.add_argument("--limit", type=int, default=50)
    p_pre.add_argument("--use-system-font", action="store_true")

    args = parser.parse_args()
    if args.cmd == "inspect":
        return cmd_inspect(args)
    if args.cmd == "validate":
        return cmd_validate(args)
    return cmd_preview(args)


if __name__ == "__main__":
    sys.exit(main())
