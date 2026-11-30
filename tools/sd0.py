#!/usr/bin/env python3
"""
Standalone PS2 Gihren no Yabou - Axis no Kyoui V archive helpers:
  - SD0 decompression
  - CMP0 decompression
  - MRG parser
  - FNV-1a 64-bit hashing
  - ZZZPS2.MIF / ZZZPS2*.MKD reader
"""

from __future__ import annotations

import os
import struct


def fnv1a_64(data: bytes) -> int:
    h = 0xCBF29CE484222325
    for b in data:
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def decompress_sd0(buf: bytes) -> bytes:
    if buf[:4] != b"SD0\x00":
        return buf
    _comp_sz, decomp_sz = struct.unpack_from("<II", buf, 4)
    src = buf[12:]
    s = 0
    out = bytearray()
    rem = decomp_sz
    while rem > 0:
        t0 = src[s]
        s += 1
        t1 = 8
        if t0 != 0:
            while True:
                bit = t0 & 1
                t3 = t0 >> 1
                t1 -= 1
                if bit == 0:
                    out.append(src[s])
                    s += 1
                    rem -= 1
                else:
                    b0 = src[s]
                    b1 = src[s + 1]
                    s += 2
                    tag = b0 & 0xF
                    if tag == 2:
                        n = ((b1 << 4) | (b0 >> 4)) + 18
                        cnt = min(n, rem)
                        out.extend(src[s : s + cnt])
                        s += cnt
                        rem -= cnt
                    elif tag == 1:
                        n = (b0 >> 4) + 3
                        cnt = min(n, rem)
                        out.extend([b1] * cnt)
                        rem -= cnt
                    elif tag == 0:
                        n = src[s] + 16
                        s += 1
                        dist = (b1 << 4) | (b0 >> 4)
                        cnt = min(n, rem)
                        p = len(out) - dist
                        for _ in range(cnt):
                            out.append(out[p])
                            p += 1
                        rem -= cnt
                    else:
                        n = tag
                        dist = (b1 << 4) | (b0 >> 4)
                        cnt = min(n, rem)
                        p = len(out) - dist
                        for _ in range(cnt):
                            out.append(out[p])
                            p += 1
                        rem -= cnt
                t0 = t3
                if t1 <= 0 or rem <= 0:
                    break
                if t3 == 0:
                    cnt = min(t1, rem)
                    out.extend(src[s : s + cnt])
                    s += cnt
                    rem -= cnt
                    break
        else:
            cnt = min(t1, rem)
            out.extend(src[s : s + cnt])
            s += cnt
            rem -= cnt
    if len(out) != decomp_sz:
        raise RuntimeError(f"SD0 size mismatch: {len(out)} != {decomp_sz}")
    return bytes(out)


def decompress_cmp0(buf: bytes) -> bytes:
    _comp, decomp = struct.unpack_from("<II", buf, 4)
    src = buf[12:]
    s = 0
    out = bytearray()
    rem = decomp
    while rem > 0:
        nz = src[s]
        s += 1
        if nz:
            cnt = min(nz, rem)
            out.extend(b"\x00" * cnt)
            rem -= cnt
            if rem <= 0:
                break
        nl = src[s]
        s += 1
        if nl:
            cnt = min(nl, rem)
            out.extend(src[s : s + cnt])
            s += cnt
            rem -= cnt
    return bytes(out)


def parse_mrg(data: bytes) -> list[bytes]:
    if data[:4] != b"MRG\x00":
        return [data]
    tot, n = struct.unpack_from("<II", data, 4)
    offs = list(struct.unpack_from(f"<{n}I", data, 12)) + [tot]
    return [data[offs[i] : offs[i + 1]] for i in range(n)]


class MifArchive:
    """Random-access reader over ZZZPS2.MIF and ZZZPS20..12.MKD."""

    def __init__(self, disc_dir: str) -> None:
        self.disc_dir = os.path.abspath(disc_dir)
        mif_path = os.path.join(self.disc_dir, "ZZZPS2.MIF")
        with open(mif_path, "rb") as f:
            self.mif = f.read()
        self.mkds: list[tuple[int, int, int, int]] = []
        for m_idx in range(13):
            min_id, max_id, _base_sec, tbl_off = struct.unpack_from("<HHII", self.mif, m_idx * 12)
            self.mkds.append((m_idx, min_id, max_id, tbl_off))
        self._fps: dict[int, object] = {}

    def close(self) -> None:
        for fp in self._fps.values():
            fp.close()
        self._fps.clear()

    def __enter__(self) -> "MifArchive":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def locate(self, fid: int) -> tuple[int, int, int, int]:
        for m_idx, min_id, max_id, tbl_off in self.mkds:
            if min_id <= fid <= max_id:
                e_off = tbl_off + (fid - min_id) * 4
                s0, _ = struct.unpack_from("<HH", self.mif, e_off)
                s1, _ = struct.unpack_from("<HH", self.mif, e_off + 4)
                return m_idx, s0, s1, (s1 - s0) * 2048
        raise ValueError(f"file_id {fid} out of ZZZPS2.MIF range")

    def read_raw(self, fid: int) -> bytes:
        m_idx, s0, _s1, byte_len = self.locate(fid)
        if m_idx not in self._fps:
            mkd_path = os.path.join(self.disc_dir, f"ZZZPS2{m_idx}.MKD")
            self._fps[m_idx] = open(mkd_path, "rb")
        fp = self._fps[m_idx]
        fp.seek(s0 * 2048)
        return fp.read(byte_len)

    def read_decompressed(self, fid: int) -> bytes:
        return decompress_sd0(self.read_raw(fid))
