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
