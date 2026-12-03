#!/usr/bin/env python3
"""
Apply and verify the Gihren PC Port runtime overlay and generated C++ weak hooks
on top of a clean upstream exoteric33/ps2-native-recomp tree (commit 998cbc1).

Subcommands:
  patch-runtime <recomp_dir>
  patch-generated <generated_ghiren_dir>
  check <recomp_dir> [--generated <generated_ghiren_dir>]
"""

from __future__ import annotations

import argparse
import glob
import os
import re
import shutil
import sys

OVERLAY_HOST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host")
VERSION_HINT = (
    " This usually means the selected ps2-native-recomp folder is a different version "
    "than the pinned commit (998cbc1). Reset Engine Folder to the default path and click "
    "Download Engine (or run `launcher.py --cli setup-recomp`) to fetch 998cbc1 automatically."
)


def read_text_preserve_eol(path: str) -> tuple[str, str]:
    with open(path, "rb") as f:
        raw = f.read()
    eol = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8")
    if eol == "\r\n":
        text = text.replace("\r\n", "\n")
    return text, eol


def write_text_preserve_eol(path: str, text: str, eol: str) -> None:
    out = text if eol == "\n" else text.replace("\n", "\r\n")
    with open(path, "wb") as f:
        f.write(out.encode("utf-8"))


def patch_cmake(cmake_path: str) -> bool:
    text, eol = read_text_preserve_eol(cmake_path)
    if "host/gihren_translation.cpp" in text:
        return False
    m = re.search(
        r"(add_executable\s*\(\s*ps2run\b[^\n)]*\bhost/switch_file\.cpp)(\s*\))",
        text,
    )
    if not m:
        raise RuntimeError(
            f"Could not find `add_executable(ps2run ... host/switch_file.cpp)` anchor in {cmake_path}.{VERSION_HINT}"
        )
    new_text = text[: m.start()] + m.group(1) + " host/gihren_translation.cpp" + m.group(2) + text[m.end() :]
    write_text_preserve_eol(cmake_path, new_text, eol)
    return True


def patch_main_cpp(main_path: str) -> bool:
    text, eol = read_text_preserve_eol(main_path)
    changed = False

    if '#include "gihren_translation.hpp"' not in text:
        inc_anchor = '#include "switch_file.hpp"'
        if inc_anchor not in text:
            raise RuntimeError(f"Could not find `{inc_anchor}` anchor in {main_path}.{VERSION_HINT}")
        text = text.replace(
            inc_anchor,
            inc_anchor + '\n#include "gihren_translation.hpp"',
            1,
        )
        changed = True

    if "gihren::init(" not in text or "gihren::apply_boot_patches()" not in text:
        m = re.search(r"(^[ \t]*ps2::boot\s*\(\s*entry\s*,\s*args\s*\)\s*;[ \t]*$)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Could not find `ps2::boot(entry, args);` anchor in {main_path}.{VERSION_HINT}")
        indent = re.match(r"^[ \t]*", m.group(1)).group(0)
        inject = (
            f"{m.group(1)}\n"
            f"{indent}gihren::init(ps2::g_options.game_dir);\n"
            f"{indent}gihren::apply_boot_patches();"
        )
        text = text[: m.start()] + inject + text[m.end() :]
        changed = True

    if changed:
        write_text_preserve_eol(main_path, text, eol)
    return changed


def cmd_patch_runtime(recomp_dir: str) -> int:
    recomp_dir = os.path.abspath(recomp_dir)
    host_dir = os.path.join(recomp_dir, "host")
    cmake_path = os.path.join(recomp_dir, "CMakeLists.txt")
    main_path = os.path.join(host_dir, "main.cpp")
    if not os.path.isfile(cmake_path) or not os.path.isfile(main_path):
        raise SystemExit(f"Not a ps2-native-recomp checkout: {recomp_dir}")

    for fname in ("gihren_translation.hpp", "gihren_translation.cpp"):
        src = os.path.join(OVERLAY_HOST_DIR, fname)
        dst = os.path.join(host_dir, fname)
        shutil.copy2(src, dst)
        print(f"[overlay] copied {fname} -> {dst}")

    if patch_cmake(cmake_path):
        print(f"[overlay] patched {cmake_path}")
    else:
        print(f"[overlay] {cmake_path} already patched")

    if patch_main_cpp(main_path):
        print(f"[overlay] patched {main_path}")
    else:
        print(f"[overlay] {main_path} already patched")

    return 0


def find_unit_with_labels(gen_dir: str, preferred: str, labels: tuple[str, ...]) -> str:
    pref_path = os.path.join(gen_dir, preferred)
    candidates = []
    if os.path.isfile(pref_path):
        candidates.append(pref_path)
    for p in sorted(glob.glob(os.path.join(gen_dir, "unit_*.cpp"))):
        if p != pref_path:
            candidates.append(p)
    for path in candidates:
        with open(path, "rb") as f:
            raw = f.read()
        if all(lbl.encode("ascii") in raw for lbl in labels):
            return path
    raise RuntimeError(f"Could not find unit_*.cpp containing labels {labels} in {gen_dir}")


def patch_asset_unit(unit_path: str) -> bool:
    text, eol = read_text_preserve_eol(unit_path)
    changed = False
    decl = 'extern "C" void gihren_on_asset_loaded(std::uint32_t dst, std::uint32_t size) __attribute__((weak));'
    if "gihren_on_asset_loaded(" not in text:
        m = re.search(r"(^namespace\s+gen\s*\{)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing `namespace gen {{` anchor in {unit_path}")
        text = text[: m.start()] + decl + "\n\n" + text[m.start() :]
        changed = True

    anchors = [
        (
            "L_0010320C:",
            "    if (gihren_on_asset_loaded) gihren_on_asset_loaded(c.r[20].w[0], c.r[21].w[0]);",
        ),
        (
            "L_00103220:",
            "    if (gihren_on_asset_loaded) gihren_on_asset_loaded(c.r[20].w[0], ld32(c.r[16].w[0] + 8u));",
        ),
    ]
    for label, call_line in anchors:
        m = re.search(rf"^(?P<lbl>{re.escape(label)}[ \t]*\n)(?P<next>[^\n]*)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing label `{label}` in {unit_path}")
        if "gihren_on_asset_loaded(" in m.group("next"):
            continue
        text = text[: m.start()] + m.group("lbl") + call_line + "\n" + m.group("next") + text[m.end() :]
        changed = True

    if changed:
        write_text_preserve_eol(unit_path, text, eol)
    return changed


def patch_tx_unit(unit_path: str) -> bool:
    text, eol = read_text_preserve_eol(unit_path)
    changed = False
    decl = 'extern "C" void gihren_on_tx_decoded(std::uint32_t dst, std::uint32_t size) __attribute__((weak));'
    if "gihren_on_tx_decoded(" not in text:
        m = re.search(r"(^namespace\s+gen\s*\{)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing `namespace gen {{` anchor in {unit_path}")
        text = text[: m.start()] + decl + "\n\n" + text[m.start() :]
        changed = True

    hook = "if (gihren_on_tx_decoded) gihren_on_tx_decoded(c.r[4].w[0], c.r[2].w[0]); "
    for label in ("L_00114058:", "L_00114138:"):
        m = re.search(
            rf"(?P<prev>set32\(c\.r\[2\],\s*c\.r\[3\]\.w\[0\]\s*-\s*c\.r\[4\]\.w\[0\]\);[ \t]*)"
            rf"(?P<ret>c\.pc\s*=\s*t;\s*return;\s*\}}\s*\n{re.escape(label)})",
            text,
        )
        if m:
            # Check only the line immediately before this specific label
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_slice = text[line_start : m.end()]
            if "gihren_on_tx_decoded(" in line_slice:
                continue
            text = text[: m.start()] + m.group("prev") + hook + m.group("ret") + text[m.end() :]
            changed = True
            continue

        # Already patched check for this label
        already = re.search(
            rf"gihren_on_tx_decoded\(c\.r\[4\]\.w\[0\],\s*c\.r\[2\]\.w\[0\]\);[^\n]*\n{re.escape(label)}",
            text,
        )
        if not already:
            raise RuntimeError(f"Could not match CMP0 return before `{label}` in {unit_path}")

    if changed:
        write_text_preserve_eol(unit_path, text, eol)
    return changed


def patch_font_unit(unit_path: str) -> bool:
    text, eol = read_text_preserve_eol(unit_path)
    changed = False
    decls = (
        'extern "C" void gihren_font_begin_str(std::uint32_t str_addr) __attribute__((weak));\n'
        'extern "C" std::uint32_t gihren_font_xoff(std::uint32_t ch) __attribute__((weak));\n'
        'extern "C" std::uint32_t gihren_font_advance(std::uint32_t ch) __attribute__((weak));'
    )
    if "gihren_font_begin_str(" not in text:
        m = re.search(r"(^namespace\s+gen\s*\{)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing `namespace gen {{` anchor in {unit_path}")
        text = text[: m.start()] + decls + "\n\n" + text[m.start() :]
        changed = True

    for label in ("L_0011B018:", "L_0011B198:"):
        begin_call = "    if (gihren_font_begin_str) gihren_font_begin_str(c.r[4].w[0]);"
        m = re.search(rf"^(?P<lbl>{re.escape(label)}[ \t]*\n)(?P<next>[^\n]*)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing font entry label `{label}` in {unit_path}")
        if "gihren_font_begin_str(" not in m.group("next"):
            text = text[: m.start()] + m.group("lbl") + begin_call + "\n" + m.group("next") + text[m.end() :]
            changed = True

    xoff_pairs = [
        ("L_0011B0C0:", "L_0011B108:"),
        ("L_0011B244:", "L_0011B290:"),
    ]
    old_st16 = "    st16((c.r[6].w[0] + 16u), static_cast<std::uint16_t>(c.r[17].w[0]));"
    new_st16 = (
        "    { const std::uint32_t xo = gihren_font_xoff ? gihren_font_xoff(ld8(c.r[18].w[0])) : 0u; "
        "st16((c.r[6].w[0] + 16u), static_cast<std::uint16_t>(c.r[17].w[0] >= xo ? c.r[17].w[0] - xo : 0u)); }"
    )
    for l_start, l_end in xoff_pairs:
        ms = re.search(rf"^{re.escape(l_start)}", text, re.MULTILINE)
        me = re.search(rf"^{re.escape(l_end)}", text, re.MULTILINE)
        if not ms or not me or me.start() <= ms.start():
            raise RuntimeError(f"Missing block `{l_start}..{l_end}` in {unit_path}")
        block = text[ms.start() : me.start()]
        if "gihren_font_xoff" not in block:
            if old_st16 not in block:
                raise RuntimeError(f"Missing x-store anchor in `{l_start}..{l_end}` of {unit_path}")
            block = block.replace(old_st16, new_st16, 1)
            text = text[: ms.start()] + block + text[me.start() :]
            changed = True

    adv_pairs = [
        ("L_0011B10C:", "L_0011B118:"),
        ("L_0011B294:", "L_0011B2A0:"),
    ]
    old_adv = "set32(c.r[17], c.r[17].w[0] + 16u);"
    new_adv = "set32(c.r[17], c.r[17].w[0] + (gihren_font_advance ? gihren_font_advance(ld8(c.r[18].w[0] - 1u)) : 16u));"
    for l_start, l_end in adv_pairs:
        ms = re.search(rf"^{re.escape(l_start)}", text, re.MULTILINE)
        me = re.search(rf"^{re.escape(l_end)}", text, re.MULTILINE)
        if not ms or not me or me.start() <= ms.start():
            raise RuntimeError(f"Missing block `{l_start}..{l_end}` in {unit_path}")
        block = text[ms.start() : me.start()]
        if "gihren_font_advance" not in block:
            if old_adv not in block:
                raise RuntimeError(f"Missing advance anchor in `{l_start}..{l_end}` of {unit_path}")
            block = block.replace(old_adv, new_adv, 1)
            text = text[: ms.start()] + block + text[me.start() :]
            changed = True

    if changed:
        write_text_preserve_eol(unit_path, text, eol)
    return changed


def patch_pset_unit(unit_path: str) -> bool:
    text, eol = read_text_preserve_eol(unit_path)
    changed = False
    decls = (
        'extern "C" std::uint32_t gihren_pset_prepare(std::uint32_t pset_addr, std::uint32_t body_len) __attribute__((weak));\n'
        'extern "C" void gihren_pset_commit(std::uint32_t handle_addr) __attribute__((weak));'
    )
    if "gihren_pset_prepare(" not in text:
        m = re.search(r"(^namespace\s+gen\s*\{)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing `namespace gen {{` anchor in {unit_path}")
        text = text[: m.start()] + decls + "\n\n" + text[m.start() :]
        changed = True

    ms = re.search(r"^L_0010B6C0:", text, re.MULTILINE)
    me = re.search(r"^L_0010B6D8:", text, re.MULTILINE)
    if not ms or not me or me.start() <= ms.start():
        raise RuntimeError(f"Missing block `L_0010B6C0..L_0010B6D8` in {unit_path}")
    block = text[ms.start() : me.start()]
    prep_anchor = "    c.r[4].d[0] = c.r[2].d[0] + 0ull;"
    prep_inject = (
        prep_anchor
        + "\n    if (gihren_pset_prepare) { const std::uint32_t n = gihren_pset_prepare(c.r[17].w[0], c.r[2].w[0]); if (n > c.r[2].w[0]) c.r[4].d[0] = n; }"
    )
    if "gihren_pset_prepare(" not in block:
        if prep_anchor not in block:
            raise RuntimeError(f"Missing alloc size anchor in `L_0010B6C0..L_0010B6D8` of {unit_path}")
        block = block.replace(prep_anchor, prep_inject, 1)
        text = text[: ms.start()] + block + text[me.start() :]
        changed = True

    mc = re.search(r"^(?P<lbl>L_0010B708:[ \t]*\n)(?P<next>[^\n]*)", text, re.MULTILINE)
    if not mc:
        raise RuntimeError(f"Missing label `L_0010B708:` in {unit_path}")
    if "gihren_pset_commit(" not in mc.group("next"):
        commit_call = "    if (gihren_pset_commit) gihren_pset_commit(c.r[16].w[0]);"
        text = text[: mc.start()] + mc.group("lbl") + commit_call + "\n" + mc.group("next") + text[mc.end() :]
        changed = True

    if changed:
        write_text_preserve_eol(unit_path, text, eol)
    return changed


def patch_rank_unit(unit_path: str) -> bool:
    text, eol = read_text_preserve_eol(unit_path)
    changed = False
    decl = 'extern "C" void gihren_on_pilot_rank_widget(std::uint32_t widget_addr, std::uint32_t slot_idx, std::uint32_t rank_id) __attribute__((weak));'
    if "gihren_on_pilot_rank_widget(" not in text:
        m = re.search(r"(^namespace\s+gen\s*\{)", text, re.MULTILINE)
        if not m:
            raise RuntimeError(f"Missing `namespace gen {{` anchor in {unit_path}")
        text = text[: m.start()] + decl + "\n\n" + text[m.start() :]
        changed = True

    ms = re.search(r"^L_0015D534:", text, re.MULTILINE)
    me = re.search(r"^L_0015D580:", text, re.MULTILINE)
    if not ms or not me or me.start() <= ms.start():
        raise RuntimeError(f"Missing block `L_0015D534..L_0015D580` in {unit_path}")
    block = text[ms.start() : me.start()]
    anchor = "st8((c.r[6].w[0] + 29u), static_cast<std::uint8_t>(c.r[2].w[0]));"
    inject = (
        anchor
        + " if (gihren_on_pilot_rank_widget) gihren_on_pilot_rank_widget(c.r[6].w[0], c.r[18].w[0] - 1u, ld8(c.r[19].w[0] + 19u));"
    )
    if "gihren_on_pilot_rank_widget(" not in block:
        if anchor not in block:
            raise RuntimeError(f"Missing rank store anchor in `L_0015D534..L_0015D580` of {unit_path}")
        block = block.replace(anchor, inject, 1)
        text = text[: ms.start()] + block + text[me.start() :]
        changed = True

    if changed:
        write_text_preserve_eol(unit_path, text, eol)
    return changed


def cmd_patch_generated(gen_dir: str) -> int:
    gen_dir = os.path.abspath(gen_dir)
    if not os.path.isdir(gen_dir):
        raise SystemExit(f"Generated directory not found: {gen_dir}")

    asset_unit = find_unit_with_labels(gen_dir, "unit_0000.cpp", ("L_0010320C:", "L_00103220:"))
    if patch_asset_unit(asset_unit):
        print(f"[overlay] patched asset hooks in {asset_unit}")
    else:
        print(f"[overlay] asset hooks already present in {asset_unit}")

    tx_unit = find_unit_with_labels(gen_dir, "unit_0005.cpp", ("L_00114058:", "L_00114138:"))
    if patch_tx_unit(tx_unit):
        print(f"[overlay] patched TX hooks in {tx_unit}")
    else:
        print(f"[overlay] TX hooks already present in {tx_unit}")

    font_unit = find_unit_with_labels(gen_dir, "unit_0006.cpp", ("L_0011B018:", "L_0011B10C:", "L_0011B198:", "L_0011B294:"))
    if patch_font_unit(font_unit):
        print(f"[overlay] patched font hooks in {font_unit}")
    else:
        print(f"[overlay] font hooks already present in {font_unit}")

    pset_unit = find_unit_with_labels(gen_dir, "unit_0002.cpp", ("L_0010B6C0:", "L_0010B6D8:", "L_0010B708:"))
    if patch_pset_unit(pset_unit):
        print(f"[overlay] patched PSET hooks in {pset_unit}")
    else:
        print(f"[overlay] PSET hooks already present in {pset_unit}")

    rank_unit = find_unit_with_labels(gen_dir, "unit_0017.cpp", ("L_0015D510:", "L_0015D534:", "L_0015D580:"))
    if patch_rank_unit(rank_unit):
        print(f"[overlay] patched pilot rank hook in {rank_unit}")
    else:
        print(f"[overlay] pilot rank hook already present in {rank_unit}")
    return 0


def cmd_check(recomp_dir: str, gen_dir: str | None) -> int:
    recomp_dir = os.path.abspath(recomp_dir)
    errors = []

    for fname in ("gihren_translation.hpp", "gihren_translation.cpp"):
        p = os.path.join(recomp_dir, "host", fname)
        if not os.path.isfile(p):
            errors.append(f"Missing runtime file: {p}")

    cmake_path = os.path.join(recomp_dir, "CMakeLists.txt")
    if os.path.isfile(cmake_path):
        cmake_txt, _ = read_text_preserve_eol(cmake_path)
        if "host/gihren_translation.cpp" not in cmake_txt:
            errors.append(f"CMakeLists.txt missing host/gihren_translation.cpp")
    else:
        errors.append(f"Missing {cmake_path}")

    main_path = os.path.join(recomp_dir, "host", "main.cpp")
    if os.path.isfile(main_path):
        main_txt, _ = read_text_preserve_eol(main_path)
        if "gihren::init(" not in main_txt or "gihren::apply_boot_patches()" not in main_txt:
            errors.append("host/main.cpp missing gihren::init / apply_boot_patches calls")
    else:
        errors.append(f"Missing {main_path}")

    if gen_dir is None:
        cand = os.path.join(recomp_dir, "generated", "ghiren")
        if os.path.isdir(cand):
            gen_dir = cand

    if gen_dir is not None and os.path.isdir(gen_dir):
        try:
            asset_unit = find_unit_with_labels(gen_dir, "unit_0000.cpp", ("L_0010320C:", "L_00103220:"))
            asset_txt, _ = read_text_preserve_eol(asset_unit)
            if asset_txt.count("gihren_on_asset_loaded(") < 3:
                errors.append(f"{asset_unit}: expected weak decl + 2 gihren_on_asset_loaded calls")
        except Exception as exc:
            errors.append(str(exc))

        try:
            tx_unit = find_unit_with_labels(gen_dir, "unit_0005.cpp", ("L_00114058:", "L_00114138:"))
            tx_txt, _ = read_text_preserve_eol(tx_unit)
            if tx_txt.count("gihren_on_tx_decoded(") < 3:
                errors.append(f"{tx_unit}: expected weak decl + 2 gihren_on_tx_decoded calls")
        except Exception as exc:
            errors.append(str(exc))

        try:
            font_unit = find_unit_with_labels(gen_dir, "unit_0006.cpp", ("L_0011B018:", "L_0011B10C:", "L_0011B198:", "L_0011B294:"))
            font_txt, _ = read_text_preserve_eol(font_unit)
            if font_txt.count("gihren_font_begin_str(") < 3 or font_txt.count("gihren_font_xoff(") < 3 or font_txt.count("gihren_font_advance(") < 3:
                errors.append(f"{font_unit}: expected proportional font hooks")
        except Exception as exc:
            errors.append(str(exc))

        try:
            pset_unit = find_unit_with_labels(gen_dir, "unit_0002.cpp", ("L_0010B6C0:", "L_0010B6D8:", "L_0010B708:"))
            pset_txt, _ = read_text_preserve_eol(pset_unit)
            if pset_txt.count("gihren_pset_prepare(") < 2 or pset_txt.count("gihren_pset_commit(") < 2:
                errors.append(f"{pset_unit}: expected PSET 1102 expansion hooks")
        except Exception as exc:
            errors.append(str(exc))

        try:
            rank_unit = find_unit_with_labels(gen_dir, "unit_0017.cpp", ("L_0015D510:", "L_0015D534:", "L_0015D580:"))
            rank_txt, _ = read_text_preserve_eol(rank_unit)
            if rank_txt.count("gihren_on_pilot_rank_widget(") < 2:
                errors.append(f"{rank_unit}: expected pilot rank widget hook")
        except Exception as exc:
            errors.append(str(exc))

    if errors:
        for e in errors:
            print(f"[overlay-check] FAIL: {e}", file=sys.stderr)
        return 1

    print("[overlay-check] OK: runtime overlay and hooks verified")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply/verify Gihren PC Port overlay on ps2-native-recomp.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rt = sub.add_parser("patch-runtime", help="Install runtime files and patch CMakeLists.txt + host/main.cpp")
    p_rt.add_argument("recomp_dir")

    p_gen = sub.add_parser("patch-generated", help="Inject weak asset + TX decode hooks into generated/ghiren")
    p_gen.add_argument("generated_dir")

    p_chk = sub.add_parser("check", help="Verify runtime overlay and optional generated hooks")
    p_chk.add_argument("recomp_dir")
    p_chk.add_argument("--generated", default=None)

    args = parser.parse_args()
    if args.cmd == "patch-runtime":
        return cmd_patch_runtime(args.recomp_dir)
    if args.cmd == "patch-generated":
        return cmd_patch_generated(args.generated_dir)
    return cmd_check(args.recomp_dir, args.generated)


if __name__ == "__main__":
    sys.exit(main())
