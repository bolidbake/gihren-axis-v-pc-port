#!/usr/bin/env python3
"""
Optionally import Unit, Weapon, Pilot, and Location strings (plus Roboto-Condensed.ttf)
from a user-supplied PSP "Gihren's Greed: Menace of Axis V" English Patch folder or .zip
against the user's PS2 SLPS_259.14 + ZZZPS2.MIF + ZZZPS20.MKD disc files.

Enforces strict PS2 per-slot zero-terminated byte limits before accepting any string.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sd0 import MifArchive, decompress_sd0, parse_mrg  # noqa: E402


WEAPON_SAFE_FIXES = {
    b"Double B cannon": "Double B Cann.",
    b"Long beam rifle": "Long BeamRifle",
    b"SUBROC launcher": "SUBROC Launch.",
    b"40mm vulcan gun": "40mm VulcanGn",
    b"3 Barrel vulcan": "3-Brl Vulcan",
    b"Mega beam canno": "Mega BeamCann.",
    b"Finger launcher": "FingerLaunchr",
    b"Reflector INCOM": "Reflctr INCOM",
}

LOCATION_FIXES = {
    "New Yark": "New York",
    "Kazahkstan": "Kazakhstan",
    "Side": "Side7",  # ULJS00178.ini off-by-6 address typo split Side / 7
    "LaVenRose": "LaVieEnRose",
}


def v2off(vaddr: int) -> int:
    return vaddr - 0x100000 + 0x1000


def decode_cstr(buf: bytes) -> str:
    return buf.split(b"\x00", 1)[0].decode("cp932")


def encode_cstr(text: str) -> bytes:
    raw = text.encode("cp932")
    if b"\t" in raw or b"\n" in raw or b"\r" in raw:
        raise ValueError(f"Forbidden control char in string: {text!r}")
    return raw


def check_max_zero_tail(rec: bytes, max_bytes: int) -> None:
    nul = rec.find(b"\x00")
    if nul == -1:
        raise ValueError("Missing NUL terminator in PS2 record")
    for idx in range(nul, max_bytes + 1):
        if rec[idx] != 0:
            raise ValueError(
                f"PS2 slot unsafe at offset {idx} (expected <= {max_bytes}): {rec[:max_bytes+2].hex()}"
            )


def load_psp_patch_assets(psp_path: str) -> tuple[bytes, str, bytes | None]:
    """Read EBOOT.BIN, ULJS00178.ini, and optional Roboto-Condensed.ttf from a folder or zip."""
    abs_path = os.path.abspath(psp_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"PSP English patch path does not exist: {abs_path}")

    if os.path.isdir(abs_path):
        eboot_bytes = None
        ini_text = None
        font_bytes = None
        for root, _dirs, files in os.walk(abs_path):
            for fname in files:
                low = fname.lower()
                full = os.path.join(root, fname)
                if low == "eboot.bin" and eboot_bytes is None:
                    with open(full, "rb") as f:
                        eboot_bytes = f.read()
                elif low == "uljs00178.ini" and ini_text is None:
                    with open(full, "r", encoding="utf-8", errors="replace") as f:
                        ini_text = f.read()
                elif low == "roboto-condensed.ttf" and font_bytes is None:
                    with open(full, "rb") as f:
                        font_bytes = f.read()
        if eboot_bytes is None or ini_text is None:
            raise RuntimeError(
                f"Could not find both EBOOT.BIN and ULJS00178.ini inside folder: {abs_path}"
            )
        return eboot_bytes, ini_text, font_bytes

    if zipfile.is_zipfile(abs_path):
        eboot_bytes = None
        ini_text = None
        font_bytes = None
        with zipfile.ZipFile(abs_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                base = os.path.basename(info.filename).lower()
                if base == "eboot.bin" and eboot_bytes is None:
                    eboot_bytes = zf.read(info)
                elif base == "uljs00178.ini" and ini_text is None:
                    ini_text = zf.read(info).decode("utf-8", errors="replace")
                elif base == "roboto-condensed.ttf" and font_bytes is None:
                    font_bytes = zf.read(info)
        if eboot_bytes is None or ini_text is None:
            raise RuntimeError(
                f"Could not find both EBOOT.BIN and ULJS00178.ini inside zip: {abs_path}"
            )
        return eboot_bytes, ini_text, font_bytes

    raise RuntimeError(f"Unsupported PSP patch source (must be directory or .zip): {abs_path}")


def build_units(elf: bytes, psp: bytes) -> list[dict]:
    ps2_base = 0x24CFA4
    psp_base = 0x16160C
    stride = 0x50
    max_bytes = 13
    count = 579
    out = []
    for i in range(count):
        va = ps2_base + i * stride
        rec_ps2 = elf[v2off(va) : v2off(va) + stride]
        check_max_zero_tail(rec_ps2, max_bytes)
        rec_psp = psp[psp_base + i * stride : psp_base + (i + 1) * stride]
        jp = decode_cstr(rec_ps2)
        en_raw = rec_psp[: max_bytes + 1].split(b"\x00", 1)[0]
        en = "GM!" if (i in (8, 9) and en_raw == b"GM! ") else en_raw.decode("cp932")
        en_bytes = encode_cstr(en)
        assert len(en_bytes) <= max_bytes, (i, en, len(en_bytes))
        out.append({"id": i, "vaddr": f"0x{va:08x}", "max_bytes": max_bytes, "jp": jp, "en": en})
    return out


def build_weapons(elf: bytes, psp: bytes) -> list[dict]:
    ps2_base = 0x2B7569
    psp_base = 0x132A6D
    stride = 0x18
    max_bytes = 14
    count = 1331
    out = []
    for i in range(count):
        va = ps2_base + i * stride
        rec_ps2 = elf[v2off(va) : v2off(va) + stride]
        check_max_zero_tail(rec_ps2, max_bytes)
        rec_psp = psp[psp_base + i * stride : psp_base + (i + 1) * stride]
        jp = decode_cstr(rec_ps2)
        en_raw = rec_psp[:15].split(b"\x00", 1)[0]
        en = WEAPON_SAFE_FIXES[en_raw] if en_raw in WEAPON_SAFE_FIXES else en_raw.decode("cp932")
        en_bytes = encode_cstr(en)
        assert len(en_bytes) <= max_bytes, (i, en, len(en_bytes))
        out.append({"id": i, "vaddr": f"0x{va:08x}", "max_bytes": max_bytes, "jp": jp, "en": en})
    return out


def parse_ini_section(ini_text: str, section_substr: str) -> dict[int, int]:
    bmap: dict[int, int] = {}
    active = False
    for line in ini_text.splitlines():
        st = line.strip()
        if st.startswith("_C"):
            active = section_substr in st
            continue
        if active and st.startswith("_L "):
            m = re.match(r"_L\s+0x([0-9A-Fa-f]+)\s+0x([0-9A-Fa-f]+)", st)
            if m:
                addr = int(m.group(1), 16)
                val = int(m.group(2), 16)
                kind = addr >> 28
                raw = addr & 0x0FFFFFFF
                nbytes = 4 if kind == 2 else (2 if kind == 1 else 1)
                for j in range(nbytes):
                    bmap[raw + j] = (val >> (8 * j)) & 0xFF
    return bmap


def extract_cstr_from_bmap(bmap: dict[int, int], base: int, max_len: int) -> str:
    bs = bytearray()
    for j in range(max_len + 1):
        b = bmap.get(base + j)
        if b is None or b == 0:
            break
        bs.append(b)
    return bytes(bs).decode("cp932")


def build_pilots(sub3: bytes, ini_text: str) -> list[dict]:
    pmap = parse_ini_section(ini_text, "Pilot Names")
    psp_base = 0x00FAAA20
    stride = 0x40
    max_bytes = 12
    count = (len(sub3) - 2) // stride
    assert count == 276
    out = []
    for i in range(count):
        off = 2 + i * stride
        rec = sub3[off : off + stride]
        check_max_zero_tail(rec, max_bytes)
        jp = decode_cstr(rec)
        en = extract_cstr_from_bmap(pmap, psp_base + i * stride, max_bytes) or jp
        en_bytes = encode_cstr(en)
        assert len(en_bytes) <= max_bytes, (i, en, len(en_bytes))
        out.append({"id": i, "offset": off, "max_bytes": max_bytes, "jp": jp, "en": en})
    return out


def build_locations(sub4: bytes, ini_text: str) -> list[dict]:
    lmap = parse_ini_section(ini_text, "Location Names")
    psp_base = 0x00FB0FC6
    stride = 0x72
    max_bytes = 11
    count = len(sub4) // stride
    assert count == 78
    out = []
    for i in range(count):
        off = i * stride
        rec = sub4[off : off + stride]
        check_max_zero_tail(rec, max_bytes)
        jp = decode_cstr(rec)
        cand_base = psp_base + i * stride + (2 if 54 <= i <= 60 else 0)
        en = extract_cstr_from_bmap(lmap, cand_base, max_bytes).rstrip()
        en = LOCATION_FIXES.get(en, en)
        if i == 54:
            assert jp == "P-ﾍﾟｷﾝ" and en == "Beijing", (jp, en)
        en_bytes = encode_cstr(en)
        assert en_bytes and len(en_bytes) <= max_bytes, (i, en, len(en_bytes))
        out.append({"id": i, "offset": off, "max_bytes": max_bytes, "jp": jp, "en": en})
    return out


def verify_all_scenarios_match(arc: MifArchive, pilots_ref: list[dict], locs_ref: list[dict]) -> None:
    p_ref = [x["jp"] for x in pilots_ref]
    l_ref = [x["jp"] for x in locs_ref]
    for fid in range(132, 188):
        subs = parse_mrg(arc.read_decompressed(fid))
        s3, s4 = subs[3], subs[4]
        assert len(s3) == 17668 and len(s4) == 8900, (fid, len(s3), len(s4))
        for i, exp_jp in enumerate(p_ref):
            rec = s3[2 + i * 0x40 : 2 + (i + 1) * 0x40]
            check_max_zero_tail(rec, 12)
            assert decode_cstr(rec) == exp_jp, (fid, i)
        for i, exp_jp in enumerate(l_ref):
            rec = s4[i * 0x72 : (i + 1) * 0x72]
            check_max_zero_tail(rec, 11)
            assert decode_cstr(rec) == exp_jp, (fid, i)


def import_psp_patch(disc_dir: str, psp_patch_path: str, out_dir: str) -> dict:
    disc_dir = os.path.abspath(disc_dir)
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    elf_path = os.path.join(disc_dir, "SLPS_259.14")
    if not os.path.isfile(elf_path):
        raise FileNotFoundError(f"Missing PS2 ELF in disc_dir: {elf_path}")
    with open(elf_path, "rb") as f:
        elf = f.read()

    psp, ini_text, font_bytes = load_psp_patch_assets(psp_patch_path)
    units = build_units(elf, psp)
    weapons = build_weapons(elf, psp)

    with MifArchive(disc_dir) as arc:
        scen0 = parse_mrg(arc.read_decompressed(132))
        pilots = build_pilots(scen0[3], ini_text)
        locations = build_locations(scen0[4], ini_text)
        verify_all_scenarios_match(arc, pilots, locations)

    def write_json(name: str, obj: dict) -> None:
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")

    write_json(
        "units.json",
        {
            "table": "units",
            "source": "SLPS_259.14",
            "base_vaddr": "0x0024cfa4",
            "stride": 80,
            "encoding": "cp932",
            "entries": units,
        },
    )
    write_json(
        "weapons.json",
        {
            "table": "weapons",
            "source": "SLPS_259.14",
            "base_vaddr": "0x002b7569",
            "stride": 24,
            "encoding": "cp932",
            "entries": weapons,
        },
    )
    write_json(
        "pilots.json",
        {
            "table": "pilots",
            "source": "ZZZPS20.MKD ID 132..187 sub[3]",
            "mrg_sub_index": 3,
            "file_id_min": 132,
            "file_id_max": 187,
            "base_offset": 2,
            "stride": 64,
            "encoding": "cp932",
            "entries": pilots,
        },
    )
    write_json(
        "locations.json",
        {
            "table": "locations",
            "source": "ZZZPS20.MKD ID 132..187 sub[4]",
            "mrg_sub_index": 4,
            "file_id_min": 132,
            "file_id_max": 187,
            "base_offset": 0,
            "stride": 114,
            "encoding": "cp932",
            "entries": locations,
        },
    )

    font_out = None
    if font_bytes is not None:
        font_out = os.path.join(out_dir, "Roboto-Condensed.ttf")
        with open(font_out, "wb") as f:
            f.write(font_bytes)

    pilots_changed = sum(1 for p in pilots if p["en"] != p["jp"])
    locs_changed = sum(1 for l in locations if l["en"] != l["jp"])
    meta = {
        "psp_source": os.path.abspath(psp_patch_path),
        "units": len(units),
        "weapons": len(weapons),
        "pilots_total": len(pilots),
        "pilots_changed": pilots_changed,
        "locations_total": len(locations),
        "locations_changed": locs_changed,
        "has_roboto_condensed": font_out is not None,
    }
    write_json("psp_import_meta.json", meta)
    print(
        f"[psp-patch] imported units={len(units)}, weapons={len(weapons)}, "
        f"pilots={pilots_changed}/{len(pilots)}, locations={locs_changed}/{len(locations)}, "
        f"roboto_condensed={'yes' if font_out else 'no'}"
    )
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Import optional PSP English Patch text tables & font locally.")
    parser.add_argument("--disc-dir", required=True, help="Directory holding SLPS_259.14, ZZZPS2.MIF, ZZZPS20.MKD")
    parser.add_argument("--psp-patch", required=True, help="Path to PSP English Patch folder or .zip")
    parser.add_argument("--out-dir", required=True, help="Output directory for imported JSONs & font")
    args = parser.parse_args()
    import_psp_patch(args.disc_dir, args.psp_patch, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
