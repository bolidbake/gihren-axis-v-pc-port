#pragma once

// Gihren no Yabou - Axis no Kyoui V (SLPS_259.14) English translation layer.
// Tables are built by translation/tools/build_patch_pack.py into <game_dir>/translation/build/*.tsv.

#include <cstdint>
#include <string>

namespace gihren {

// Loads TSV tables + ui_sprites.bin from GIHREN_PACK_DIR (if set and non-empty),
// falling back to <game_dir>/translation/build/. Missing files are not an error (translation stays off).
void init(const std::string &game_dir);

// Rewrites SLPS_259.14 string tables (units, weapons, abilities, terrain) in EE RAM. Call after the ELF is loaded.
void apply_boot_patches();

}  // namespace gihren

// Called by the generated archive loader (sub_00102EE0, after SD0 decompression / memcpy at 0x103220 / 0x10320C)
// with the guest destination buffer and its size. Declared weak in the generated unit so other hosts link without it.
extern "C" void gihren_on_asset_loaded(std::uint32_t dst, std::uint32_t size);

// Called by sub_00113FA0 (CMP0 decompressor) at its returns with the uncompressed buffer and byte size.
extern "C" void gihren_on_tx_decoded(std::uint32_t dst, std::uint32_t size);

// Called by sub_0011B018 / sub_0011B198 (MKD3 ID 1101 UI string renderer) for proportional ASCII spacing.
extern "C" void gihren_font_begin_str(std::uint32_t str_addr);
extern "C" std::uint32_t gihren_font_xoff(std::uint32_t ch);
extern "C" std::uint32_t gihren_font_advance(std::uint32_t ch);

// Called by sub_0010B608 (PSET loader) to optionally expand MKD3 ID 1102 with English rank badges.
extern "C" std::uint32_t gihren_pset_prepare(std::uint32_t pset_addr, std::uint32_t body_len);
extern "C" void gihren_pset_commit(std::uint32_t handle_addr);

// Called by Pilot Detail screen 1342 (0x0015D534 loop) when assigning the two kanji rank widgets (w10/w11).
extern "C" void gihren_on_pilot_rank_widget(std::uint32_t widget_addr, std::uint32_t slot_idx, std::uint32_t rank_id);
