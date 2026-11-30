#!/usr/bin/env python3
"""
Inspect and extract core PS2 disc files (`SYSTEM.CNF`, `SLPS_259.14`, `ZZZPS2.MIF`,
`ZZZPS20.MKD`..`ZZZPS212.MKD`) from a user-owned Gihren no Yabou - Axis no Kyoui V
disc image (.iso directly, or unpacked via ps2-native-recomp's disc/chd scripts).

Usage:
  verify_disc.py inspect <disc_image> [--recomp-dir DIR] [--json]
  verify_disc.py extract <disc_image> <out_dir> [--recomp-dir DIR]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import struct
import subprocess
import sys

SECTOR = 2048
MAX_DIRECTORY = 16 << 20
WANTED_FILES = (
    "SYSTEM.CNF",
    "SLPS_259.14",
    "ZZZPS2.MIF",
    *[f"ZZZPS2{i}.MKD" for i in range(13)],
)


class IsoReader:
    def __init__(self, path: str) -> None:
        self.path = path
        self.fp = open(path, "rb")
        self.size = os.path.getsize(path)
        pvd = self.read_sector(16, 1)
        if pvd[:6] != b"\x01CD001":
            self.fp.close()
            raise RuntimeError(f"Not a valid ISO 9660 image: {path}")
        self.root_lba = struct.unpack_from("<I", pvd, 158)[0]
        self.root_size = struct.unpack_from("<I", pvd, 166)[0]

    def close(self) -> None:
        self.fp.close()

    def __enter__(self) -> "IsoReader":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def read_sector(self, lba: int, count: int) -> bytes:
        self.fp.seek(lba * SECTOR)
        return self.fp.read(count * SECTOR)

    def read_bytes(self, lba: int, byte_len: int) -> bytes:
        self.fp.seek(lba * SECTOR)
        return self.fp.read(byte_len)

    def iter_files(self):
        yield from self._walk(self.root_lba, self.root_size, "", 0, set())

    def _walk(self, lba: int, size: int, prefix: str, depth: int, seen: set[int]):
        if depth > 16 or lba in seen or size > MAX_DIRECTORY:
            return
        seen.add(lba)
        data = self.read_sector(lba, (size + SECTOR - 1) // SECTOR)
        offset = 0
        while offset < min(size, len(data)):
            length = data[offset]
            if length == 0:
                offset = (offset // SECTOR + 1) * SECTOR
                continue
            if length < 34 or offset + length > len(data):
                return
            rec = data[offset : offset + length]
            offset += length
            name_len = rec[32]
            if 33 + name_len > length:
                return
            name_raw = rec[33 : 33 + name_len]
            if name_raw in (b"\x00", b"\x01"):
                continue
            name = name_raw.decode("ascii", "replace").split(";")[0]
            if name in ("", ".", "..") or any(c in "/\\:" or ord(c) < 32 for c in name):
                continue
            extent = struct.unpack_from("<I", rec, 2)[0]
            ext_size = struct.unpack_from("<I", rec, 10)[0]
            full = prefix + name
            if rec[25] & 2:
                yield from self._walk(extent, ext_size, full + "/", depth + 1, seen)
            else:
                yield full, extent, ext_size


def parse_system_cnf(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip().upper()] = v.strip()
    return info


def resolve_iso_path(image_path: str, recomp_dir: str | None) -> str:
    abs_img = os.path.abspath(image_path)
    if not os.path.isfile(abs_img):
        raise SystemExit(f"Disc image not found: {abs_img}")
    if abs_img.lower().endswith(".iso"):
        return abs_img
    if recomp_dir:
        cached_iso = os.path.join(os.path.abspath(recomp_dir), "games", "ghiren", "disc.iso")
        if os.path.isfile(cached_iso):
            return cached_iso
    raise SystemExit(
        f"Direct inspection/extraction expects a plain .iso (got {abs_img}); "
        f"run Build first or pass games/ghiren/disc.iso."
    )


def inspect_iso(iso_path: str) -> dict:
    with IsoReader(iso_path) as iso:
        files = {name.upper(): (name, lba, size) for name, lba, size in iso.iter_files()}
        if "SYSTEM.CNF" not in files:
            raise RuntimeError("Disc image does not contain SYSTEM.CNF")
        _, cnf_lba, cnf_sz = files["SYSTEM.CNF"]
        cnf_raw = iso.read_bytes(cnf_lba, cnf_sz).decode("ascii", "replace")
        cnf = parse_system_cnf(cnf_raw)
        boot2 = cnf.get("BOOT2", "")
        ver = cnf.get("VER", "")
        vmode = cnf.get("VMODE", "")

        m = re.search(r"SLPS_259\.14", boot2, re.IGNORECASE)
        is_ghiren = m is not None
        has_mif = "ZZZPS2.MIF" in files
        mkd_count = sum(1 for i in range(13) if f"ZZZPS2{i}.MKD" in files)
        return {
            "iso_path": iso_path,
            "boot2": boot2,
            "serial": "SLPS-25914" if is_ghiren else "UNKNOWN",
            "ver": ver,
            "vmode": vmode,
            "is_valid_game": bool(is_ghiren and "SLPS_259.14" in files and has_mif and mkd_count == 13),
            "ver_warning": (ver != "1.02") if is_ghiren else False,
            "has_mif": has_mif,
            "mkd_count": mkd_count,
            "size_bytes": iso.size,
        }


def extract_disc_files(iso_path: str, out_dir: str) -> dict:
    info = inspect_iso(iso_path)
    if not info["is_valid_game"]:
        raise RuntimeError(
            f"Disc does not match Gihren no Yabou Axis no Kyoui V (SLPS_259.14 + ZZZPS2.MIF + 13 MKDs): "
            f"BOOT2={info['boot2']!r}"
        )
    os.makedirs(out_dir, exist_ok=True)
    extracted = []
    skipped = []
    with IsoReader(iso_path) as iso:
        files = {name.upper(): (name, lba, size) for name, lba, size in iso.iter_files()}
        for target in WANTED_FILES:
            if target not in files:
                raise RuntimeError(f"Missing expected disc file: {target}")
            orig_name, lba, size = files[target]
            dst = os.path.join(out_dir, target)
            if os.path.isfile(dst) and os.path.getsize(dst) == size:
                skipped.append(target)
                continue
            tmp = dst + ".part"
            iso.fp.seek(lba * SECTOR)
            left = size
            try:
                with open(tmp, "wb") as out:
                    while left > 0:
                        chunk = iso.fp.read(min(left, 1 << 22))
                        if not chunk:
                            raise RuntimeError(f"Truncated read while extracting {orig_name}")
                        out.write(chunk)
                        left -= len(chunk)
                os.replace(tmp, dst)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            extracted.append(target)

    info["out_dir"] = os.path.abspath(out_dir)
    info["extracted"] = extracted
    info["skipped_existing"] = skipped
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and extract Gihren PS2 disc files.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect SYSTEM.CNF and required disc files")
    p_ins.add_argument("image")
    p_ins.add_argument("--recomp-dir", default=None)
    p_ins.add_argument("--json", action="store_true")

    p_ext = sub.add_parser("extract", help="Extract SLPS_259.14 + ZZZPS2.MIF + ZZZPS2*.MKD")
    p_ext.add_argument("image")
    p_ext.add_argument("out_dir")
    p_ext.add_argument("--recomp-dir", default=None)
    p_ext.add_argument("--json", action="store_true")

    args = parser.parse_args()
    iso_path = resolve_iso_path(args.image, args.recomp_dir)

    if args.cmd == "inspect":
        info = inspect_iso(iso_path)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            status = "VALID" if info["is_valid_game"] else "INVALID"
            print(
                f"[{status}] serial={info['serial']} BOOT2={info['boot2']} "
                f"VER={info['ver']} VMODE={info['vmode']} "
                f"MIF={'yes' if info['has_mif'] else 'no'} MKDs={info['mkd_count']}/13"
            )
            if info["ver_warning"]:
                print(f"WARNING: expected VER = 1.02, found VER = {info['ver']!r}", file=sys.stderr)
        return 0 if info["is_valid_game"] else 1

    res = extract_disc_files(iso_path, args.out_dir)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"Disc files ready in {res['out_dir']} "
            f"(extracted={len(res['extracted'])}, cached={len(res['skipped_existing'])}, "
            f"VER={res['ver']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
