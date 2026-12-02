#include "gihren_translation.hpp"

#include "ps2/memory.hpp"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

struct BootRow {
    std::uint32_t vaddr = 0;
    std::uint32_t max_bytes = 0;
    std::vector<std::uint8_t> jp, en;
};

struct MrgRow {
    std::uint32_t sub = 0;
    std::uint32_t offset = 0;
    std::uint32_t max_bytes = 0;
    std::vector<std::uint8_t> jp, en;
};

std::vector<BootRow> g_boot;
std::vector<MrgRow> g_mrg;  // pilots (sub 3) + locations (sub 4) of the scenario archives MKD0 IDs 132..187
std::unordered_map<std::uint64_t, std::vector<std::uint8_t>> g_tx_patches;
std::unordered_set<std::uint32_t> g_tx_sizes;
bool g_enabled = false;
bool g_prop_font = false;
std::uint64_t g_scenario_hits = 0;

constexpr std::uint32_t kPset1102RawLen = 76492u;
constexpr std::uint32_t kPset1102BodyLen = 76480u;
constexpr std::uint64_t kPset1102HdrHash = 0x934442CFDD81380Eull;
constexpr std::uint64_t kPset1102PalHash = 0x90370E53A23DEFE0ull;
constexpr std::uint32_t kRankBadgeCount = 13u;
constexpr std::uint32_t kRankBadgeTxSize = 430u;  // 12 + ((44 + 3)/4)*2 * 19
constexpr std::uint16_t kRankVramSlots[kRankBadgeCount][2] = {
    {32u, 449u},  {416u, 450u}, {352u, 461u}, {0u, 468u},   {64u, 468u},
    {416u, 469u}, {288u, 474u}, {352u, 480u}, {0u, 487u},   {64u, 487u},
    {416u, 488u}, {160u, 489u}, {224u, 489u},
};
std::array<std::vector<std::uint8_t>, kRankBadgeCount> g_rank_badges;
bool g_rank_badges_ready = false;
bool g_pset_1102_expanded = false;
std::vector<std::uint8_t> g_pending_pset_body;

// Left-trim offset and proportional X advance (ink_width + 1px) measured from MKD3 ID 1101 glyphs (0x20..0x7E).
constexpr std::uint8_t kFontXOff[95] = {
    0, 3, 1, 1, 2, 1, 2, 1, 1, 2, 3, 2, 1, 2, 1, 0,
    3, 5, 4, 3, 3, 3, 3, 3, 3, 3, 1, 1, 4, 0, 4, 7,
    5, 2, 3, 3, 3, 3, 4, 2, 3, 6, 3, 3, 4, 2, 3, 2,
    3, 2, 3, 3, 3, 3, 2, 0, 3, 3, 3, 10, 1, 1, 1, 2,
    4, 2, 3, 2, 2, 2, 4, 2, 3, 6, 5, 3, 6, 0, 3, 2,
    2, 2, 5, 3, 4, 4, 3, 1, 4, 3, 3, 6, 2, 2, 2,
};
constexpr std::uint8_t kFontAdv[95] = {
    5, 11, 15, 15, 13, 15, 13, 14, 15, 13, 10, 13, 4, 13, 4, 16,
    11, 6, 10, 10, 11, 11, 11, 10, 11, 11, 15, 16, 9, 16, 9, 4,
    7, 13, 12, 12, 12, 12, 10, 13, 11, 5, 10, 12, 10, 13, 11, 13,
    11, 13, 12, 11, 11, 11, 13, 16, 11, 12, 11, 6, 16, 6, 15, 13,
    10, 11, 10, 11, 11, 11, 8, 11, 10, 4, 5, 11, 4, 15, 10, 11,
    11, 11, 7, 10, 7, 9, 11, 15, 11, 11, 10, 5, 13, 13, 11,
};
constexpr std::uint64_t kFont1101Hash = 0x5755DF61E9332475ull;
std::uint8_t g_font_xoff[95] = {};
std::uint8_t g_font_adv[95] = {};

void recompute_font_metrics_from_1101(const std::vector<std::uint8_t> &tx) {
    if (tx.size() != 20492u) return;
    g_font_xoff[0] = 0u;
    g_font_adv[0] = 5u;
    for (std::uint32_t ch = 0x21u; ch <= 0x7Eu; ++ch) {
        const std::uint8_t gi = ps2::ld8(0x0024C5E8u + (ch - 0x21u));
        if (gi >= 160u) {
            g_font_xoff[ch - 0x20u] = 0u;
            g_font_adv[ch - 0x20u] = 16u;
            continue;
        }
        const std::uint32_t cx = (gi % 32u) * 16u;
        const std::uint32_t cy = (gi / 32u) * 16u;
        int min_x = 16;
        int max_x = -1;
        for (std::uint32_t y = 0u; y < 16u; ++y) {
            const std::uint32_t row_off = 12u + (cy + y) * 256u;
            for (std::uint32_t x = 0u; x < 16u; ++x) {
                const std::uint32_t px_x = cx + x;
                const std::uint8_t b = tx[row_off + (px_x >> 1u)];
                const std::uint8_t v = (px_x & 1u) ? (b >> 4u) : (b & 0xFu);
                if (v >= 2u) {
                    const int xi = static_cast<int>(x);
                    if (xi < min_x) min_x = xi;
                    if (xi > max_x) max_x = xi;
                }
            }
        }
        if (max_x >= min_x) {
            const int w = max_x - min_x + 1;
            g_font_xoff[ch - 0x20u] = static_cast<std::uint8_t>(min_x);
            g_font_adv[ch - 0x20u] = static_cast<std::uint8_t>(std::min(16, std::max(4, w + 1)));
        } else {
            g_font_xoff[ch - 0x20u] = 0u;
            g_font_adv[ch - 0x20u] = 5u;
        }
    }
    std::fprintf(stderr, "[gihren-tr] updated proportional font metrics from patched MKD3 1101\n");
}
std::uint64_t g_tx_hits = 0;
std::uint64_t g_raw_tx_hits = 0;
std::uint64_t g_mp_hits = 0;

std::uint64_t fnv1a_bytes(const std::uint8_t *data, std::size_t size) {
    std::uint64_t h = 0xCBF29CE484222325ull;
    for (std::size_t i = 0; i < size; ++i) {
        h ^= data[i];
        h *= 0x100000001B3ull;
    }
    return h;
}

std::uint64_t fnv1a_guest(std::uint32_t addr, std::uint32_t size) {
    std::uint64_t h = 0xCBF29CE484222325ull;
    for (std::uint32_t i = 0; i < size; ++i) {
        h ^= ps2::ld8(addr + i);
        h *= 0x100000001B3ull;
    }
    return h;
}

std::uint16_t read_u16_le(const std::vector<std::uint8_t> &buf, std::size_t off) {
    return static_cast<std::uint16_t>(buf[off] | (static_cast<std::uint16_t>(buf[off + 1]) << 8));
}

std::uint32_t read_u32_le(const std::vector<std::uint8_t> &buf, std::size_t off) {
    return static_cast<std::uint32_t>(buf[off]) |
           (static_cast<std::uint32_t>(buf[off + 1]) << 8) |
           (static_cast<std::uint32_t>(buf[off + 2]) << 16) |
           (static_cast<std::uint32_t>(buf[off + 3]) << 24);
}

void write_u16_le(std::vector<std::uint8_t> &buf, std::size_t off, std::uint16_t v) {
    buf[off] = static_cast<std::uint8_t>(v & 0xFFu);
    buf[off + 1] = static_cast<std::uint8_t>((v >> 8) & 0xFFu);
}

void write_u32_le(std::vector<std::uint8_t> &buf, std::size_t off, std::uint32_t v) {
    buf[off] = static_cast<std::uint8_t>(v & 0xFFu);
    buf[off + 1] = static_cast<std::uint8_t>((v >> 8) & 0xFFu);
    buf[off + 2] = static_cast<std::uint8_t>((v >> 16) & 0xFFu);
    buf[off + 3] = static_cast<std::uint8_t>((v >> 24) & 0xFFu);
}

std::size_t load_tx_bin(const std::string &path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return 0;
    char magic[4] = {};
    std::uint32_t ver = 0, cnt = 0;
    in.read(magic, 4);
    in.read(reinterpret_cast<char *>(&ver), 4);
    in.read(reinterpret_cast<char *>(&cnt), 4);
    if (!in || std::memcmp(magic, "GHTX", 4) != 0 || ver != 1u || cnt > 100000u) return 0;
    for (std::uint32_t i = 0; i < cnt; ++i) {
        std::uint64_t h64 = 0;
        std::uint32_t sz = 0;
        in.read(reinterpret_cast<char *>(&h64), 8);
        in.read(reinterpret_cast<char *>(&sz), 4);
        if (!in || sz < 12 || sz > (1u << 20)) return g_tx_patches.size();
        std::vector<std::uint8_t> buf(sz);
        in.read(reinterpret_cast<char *>(buf.data()), sz);
        if (!in) return g_tx_patches.size();
        g_tx_sizes.insert(sz);
        g_tx_patches.emplace(h64, std::move(buf));
    }
    return g_tx_patches.size();
}

// Signature of the scenario MRG (verified for all 56 files 132..187): sub[3] = 17668 bytes, sub[4] = 8900 bytes.
constexpr std::uint32_t kPilotSubSize = 17668;
constexpr std::uint32_t kLocationSubSize = 8900;

bool parse_hex(const std::string &s, std::vector<std::uint8_t> &out) {
    out.clear();
    if (s.size() % 2) return false;
    for (std::size_t i = 0; i < s.size(); i += 2) {
        char *end = nullptr;
        const std::string byte = s.substr(i, 2);
        const unsigned long v = std::strtoul(byte.c_str(), &end, 16);
        if (!end || *end) return false;
        out.push_back(static_cast<std::uint8_t>(v));
    }
    return true;
}

std::vector<std::vector<std::string>> read_tsv(const std::string &path) {
    std::vector<std::vector<std::string>> rows;
    std::ifstream in(path);
    if (!in) return rows;
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;
        std::vector<std::string> cols;
        std::stringstream ss(line);
        std::string col;
        while (std::getline(ss, col, '\t')) cols.push_back(col);
        rows.push_back(std::move(cols));
    }
    return rows;
}

// True when guest bytes at a are exactly jp followed by zeros through a + max_bytes (the slot the table owns).
bool slot_matches(std::uint32_t a, std::uint32_t max_bytes, const std::vector<std::uint8_t> &jp) {
    if (jp.size() > max_bytes) return false;
    for (std::uint32_t i = 0; i <= max_bytes; ++i) {
        const std::uint8_t want = i < jp.size() ? jp[i] : 0;
        if (ps2::ld8(a + i) != want) return false;
    }
    return true;
}

void write_slot(std::uint32_t a, std::uint32_t max_bytes, const std::vector<std::uint8_t> &en) {
    for (std::uint32_t i = 0; i <= max_bytes; ++i) ps2::st8(a + i, i < en.size() ? en[i] : 0);
}

}  // namespace

namespace gihren {

void init(const std::string &game_dir) {
    g_boot.clear();
    g_mrg.clear();
    g_tx_patches.clear();
    g_tx_sizes.clear();
    for (auto &b : g_rank_badges) b.clear();
    g_rank_badges_ready = false;
    g_pset_1102_expanded = false;
    g_pending_pset_body.clear();
    std::memcpy(g_font_xoff, kFontXOff, sizeof(g_font_xoff));
    std::memcpy(g_font_adv, kFontAdv, sizeof(g_font_adv));
    g_enabled = false;
    if (std::getenv("GIHREN_NO_TRANSLATION")) {
        std::fprintf(stderr, "[gihren-tr] disabled by GIHREN_NO_TRANSLATION\n");
        return;
    }
    const char *pack_env = std::getenv("GIHREN_PACK_DIR");
    std::string base;
    if (pack_env && pack_env[0] != '\0') {
        base = pack_env;
        if (base.back() != '/' && base.back() != '\\') base.push_back('/');
    } else if (!game_dir.empty()) {
        base = game_dir + "/translation/build/";
    } else {
        std::fprintf(stderr, "[gihren-tr] no game dir or GIHREN_PACK_DIR; translation off\n");
        return;
    }
    std::size_t bad = 0;
    for (const auto &c : read_tsv(base + "boot_strings.tsv")) {
        BootRow r;
        if (c.size() != 4 || !parse_hex(c[2], r.jp) || !parse_hex(c[3], r.en)) { ++bad; continue; }
        r.vaddr = static_cast<std::uint32_t>(std::strtoul(c[0].c_str(), nullptr, 16));
        r.max_bytes = static_cast<std::uint32_t>(std::strtoul(c[1].c_str(), nullptr, 10));
        if (r.en.size() > r.max_bytes || r.jp.size() > r.max_bytes) { ++bad; continue; }
        g_boot.push_back(std::move(r));
    }
    for (const char *name : {"pilots.tsv", "locations.tsv"}) {
        for (const auto &c : read_tsv(base + name)) {
            MrgRow r;
            if (c.size() != 5 || !parse_hex(c[3], r.jp) || !parse_hex(c[4], r.en)) { ++bad; continue; }
            r.sub = static_cast<std::uint32_t>(std::strtoul(c[0].c_str(), nullptr, 10));
            r.offset = static_cast<std::uint32_t>(std::strtoul(c[1].c_str(), nullptr, 10));
            r.max_bytes = static_cast<std::uint32_t>(std::strtoul(c[2].c_str(), nullptr, 10));
            if ((r.sub != 3 && r.sub != 4) || r.en.size() > r.max_bytes || r.jp.size() > r.max_bytes) { ++bad; continue; }
            g_mrg.push_back(std::move(r));
        }
    }
    const std::size_t tx_n = load_tx_bin(base + "ui_sprites.bin");
    std::size_t badges_loaded = 0;
    for (std::uint32_t r = 0; r < kRankBadgeCount; ++r) {
        char key[32] = {};
        std::snprintf(key, sizeof(key), "GIHREN_RANK_BADGE_%02u", r);
        const std::uint64_t h64 = fnv1a_bytes(reinterpret_cast<const std::uint8_t *>(key), std::strlen(key));
        const auto it = g_tx_patches.find(h64);
        if (it != g_tx_patches.end() && it->second.size() == kRankBadgeTxSize &&
            read_u32_le(it->second, 0u) == 0x00005854u &&
            read_u16_le(it->second, 8u) == 44u &&
            read_u16_le(it->second, 10u) == 19u) {
            g_rank_badges[r] = it->second;
            ++badges_loaded;
        }
    }
    g_rank_badges_ready = (badges_loaded == kRankBadgeCount);
    g_enabled = !g_boot.empty() || !g_mrg.empty() || !g_tx_patches.empty();
    std::fprintf(stderr, "[gihren-tr] loaded %zu boot strings, %zu scenario strings, %zu UI sprites (%zu rank badges) from %s (%zu bad rows)\n",
                 g_boot.size(), g_mrg.size(), tx_n, badges_loaded, base.c_str(), bad);
}

void apply_boot_patches() {
    if (!g_enabled) return;
    std::size_t applied = 0, skipped = 0;
    for (const auto &r : g_boot) {
        if (!slot_matches(r.vaddr, r.max_bytes, r.jp)) { ++skipped; continue; }
        write_slot(r.vaddr, r.max_bytes, r.en);
        ++applied;
    }
    std::fprintf(stderr, "[gihren-tr] boot patches: %zu applied, %zu skipped (original bytes did not match)\n", applied, skipped);
}

}  // namespace gihren

extern "C" void gihren_on_asset_loaded(std::uint32_t dst, std::uint32_t size) {
    static const bool trace = std::getenv("GIHREN_TR_TRACE") != nullptr;
    static std::uint64_t calls = 0;
    if (trace && calls++ < 64)
        std::fprintf(stderr, "[gihren-tr] asset loaded at 0x%08X (%u bytes), magic %08X\n", dst, size, size >= 4 ? ps2::ld32(dst) : 0u);
    if (!g_enabled || size < 16) return;
    const std::uint32_t magic = ps2::ld32(dst);
    if (!g_mrg.empty() && size >= 0x20 && magic == 0x0047524Du) {  // "MRG\0"
        const std::uint32_t total = ps2::ld32(dst + 4), n = ps2::ld32(dst + 8);
        if (n >= 5 && n <= 64 && total <= size) {
            auto sub_off = [&](std::uint32_t i) { return i < n ? ps2::ld32(dst + 12 + 4 * i) : total; };
            const std::uint32_t s3 = sub_off(3), s4 = sub_off(4), s5 = sub_off(5);
            if (s4 - s3 == kPilotSubSize && s5 - s4 == kLocationSubSize && s5 <= total) {
                std::size_t applied = 0, skipped = 0;
                for (const auto &r : g_mrg) {
                    const std::uint32_t base = r.sub == 3 ? s3 : s4;
                    const std::uint32_t limit = r.sub == 3 ? kPilotSubSize : kLocationSubSize;
                    if (r.offset + r.max_bytes >= limit) { ++skipped; continue; }
                    const std::uint32_t a = dst + base + r.offset;
                    if (!slot_matches(a, r.max_bytes, r.jp)) { ++skipped; continue; }
                    write_slot(a, r.max_bytes, r.en);
                    ++applied;
                }
                if (g_scenario_hits++ < 8)
                    std::fprintf(stderr, "[gihren-tr] scenario archive at 0x%08X (%u bytes): %zu strings applied, %zu skipped\n", dst, size, applied, skipped);
            }
        }
    }
    if (!g_tx_patches.empty() && (magic == 0x0047524Du || magic == 0x54455350u)) {  // "MRG\0" or "PSET"
        std::uint32_t off = 0;
        while (off + 16u <= size) {
            const std::uint32_t tag = ps2::ld32(dst + off);
            if (tag == 0x00005854u) {  // "TX\0\0"
                const std::uint32_t tx_sz = ps2::ld32(dst + off + 4u);
                const std::uint32_t w = ps2::ld16(dst + off + 8u);
                const std::uint32_t h = ps2::ld16(dst + off + 10u);
                const bool valid = tx_sz >= 16u && tx_sz <= size - off && w > 0u && h > 0u && w <= 1024u && h <= 1024u &&
                                   ((((w + 3u) / 4u) * 2u * h == tx_sz - 12u) || (((w + 1u) & ~1u) * h == tx_sz - 12u));
                if (valid) {
                    if (g_tx_sizes.count(tx_sz)) {
                        const std::uint64_t h64 = fnv1a_guest(dst + off, tx_sz);
                        const auto it = g_tx_patches.find(h64);
                        if (it != g_tx_patches.end() && it->second.size() == tx_sz) {
                            for (std::uint32_t i = 0; i < tx_sz; ++i) ps2::st8(dst + off + i, it->second[i]);
                            if (h64 == kFont1101Hash) recompute_font_metrics_from_1101(it->second);
                            ++g_raw_tx_hits;
                            if (trace || g_raw_tx_hits <= 16u)
                                std::fprintf(stderr, "[gihren-tr] raw tx replaced at 0x%08X (%u bytes, %ux%u, fnv1a=%016llX)\n",
                                             dst + off, tx_sz, w, h, static_cast<unsigned long long>(h64));
                        }
                    }
                    const std::uint32_t step = tx_sz & ~3u;
                    off += step >= 4u ? step : 4u;
                    continue;
                }
            } else if (tag == 0x3631504Du || tag == 0x3032504Du) {  // "MP16" or "MP20"
                const std::uint32_t blk_sz = ps2::ld32(dst + off + 4u);
                if (blk_sz >= 16u && blk_sz <= size - off && blk_sz <= 65536u) {
                    if (g_tx_sizes.count(blk_sz)) {
                        const std::uint64_t h64 = fnv1a_guest(dst + off, blk_sz);
                        const auto it = g_tx_patches.find(h64);
                        if (it != g_tx_patches.end() && it->second.size() == blk_sz) {
                            for (std::uint32_t i = 0; i < blk_sz; ++i) ps2::st8(dst + off + i, it->second[i]);
                            ++g_mp_hits;
                            if (trace || g_mp_hits <= 16u)
                                std::fprintf(stderr, "[gihren-tr] mp tilemap replaced at 0x%08X (%u bytes, fnv1a=%016llX)\n",
                                             dst + off, blk_sz, static_cast<unsigned long long>(h64));
                        }
                    }
                    const std::uint32_t step = blk_sz & ~3u;
                    off += step >= 4u ? step : 4u;
                    continue;
                }
            }
            off += 4u;
        }
    }
}

extern "C" void gihren_on_tx_decoded(std::uint32_t dst, std::uint32_t size) {
    static const bool trace = std::getenv("GIHREN_TR_TRACE") != nullptr;
    if (!g_enabled || g_tx_patches.empty() || size < 16) return;
    if (ps2::ld32(dst) != 0x00005854u) return;  // "TX\0\0"
    const std::uint64_t h64 = fnv1a_guest(dst, size);
    const auto it = g_tx_patches.find(h64);
    if (it == g_tx_patches.end()) {
        if (trace && g_tx_hits < 64)
            std::fprintf(stderr, "[gihren-tr] tx miss at 0x%08X (%u bytes, fnv1a=%016llX)\n", dst, size, static_cast<unsigned long long>(h64));
        return;
    }
    const auto &repl = it->second;
    if (repl.size() != size) return;
    for (std::uint32_t i = 0; i < size; ++i) ps2::st8(dst + i, repl[i]);
    if (trace || g_tx_hits < 16)
        std::fprintf(stderr, "[gihren-tr] tx sprite replaced at 0x%08X (%u bytes, fnv1a=%016llX)\n", dst, size, static_cast<unsigned long long>(h64));
    ++g_tx_hits;
}

extern "C" void gihren_font_begin_str(std::uint32_t str_addr) {
    static const bool no_prop = std::getenv("GIHREN_NO_PROP_FONT") != nullptr;
    if (!g_enabled || no_prop || str_addr == 0u) {
        g_prop_font = false;
        return;
    }
    int len = 0;
    int alpha = 0;
    for (int i = 0; i < 64; ++i) {
        const std::uint8_t b = ps2::ld8(str_addr + static_cast<std::uint32_t>(i));
        if (b == 0u) break;
        ++len;
        if ((b >= 'A' && b <= 'Z') || (b >= 'a' && b <= 'z')) ++alpha;
    }
    g_prop_font = (len >= 4 && alpha >= 2);
}

extern "C" std::uint32_t gihren_font_xoff(std::uint32_t ch) {
    if (!g_prop_font || ch < 0x20u || ch > 0x7Eu) return 0u;
    return g_font_xoff[ch - 0x20u];
}

extern "C" std::uint32_t gihren_font_advance(std::uint32_t ch) {
    if (!g_prop_font) return 16u;
    if (ch >= 0x20u && ch <= 0x7Eu) return g_font_adv[ch - 0x20u];
    if (ch == 0xA5u) return 8u;
    return 16u;
}

extern "C" std::uint32_t gihren_pset_prepare(std::uint32_t pset_addr, std::uint32_t body_len) {
    g_pending_pset_body.clear();
    if (!g_enabled || !g_rank_badges_ready || pset_addr == 0u || body_len != kPset1102BodyLen) return 0u;
    if (ps2::ld32(pset_addr) != 0x54455350u || ps2::ld32(pset_addr + 8u) != kPset1102RawLen) return 0u;
    if (ps2::ld8(pset_addr + 12u) != 207u || ps2::ld8(pset_addr + 13u) != 207u) return 0u;
    if (fnv1a_guest(pset_addr + 12u, 3532u) != kPset1102HdrHash) return 0u;
    if (fnv1a_guest(pset_addr + 12u + 73504u, kPset1102BodyLen - 73504u) != kPset1102PalHash) return 0u;

    std::vector<std::uint8_t> old_buf(kPset1102BodyLen);
    for (std::uint32_t i = 0; i < kPset1102BodyLen; ++i) old_buf[i] = ps2::ld8(pset_addr + 12u + i);

    constexpr std::uint32_t kOldCnt = 207u;
    constexpr std::uint32_t kNewCnt = kOldCnt + kRankBadgeCount;  // 220
    constexpr std::uint32_t kOldAligned = 212u;
    constexpr std::uint32_t kNewAligned = 224u;
    constexpr std::uint32_t kOldTblBase = kOldAligned + 8u;  // 220
    constexpr std::uint32_t kNewTblBase = kNewAligned + 8u;  // 232
    constexpr std::uint32_t kOldPalOff = 73504u;
    constexpr std::uint32_t kOldTxOff = 3532u;
    if (read_u32_le(old_buf, kOldAligned) != kOldPalOff || read_u32_le(old_buf, kOldAligned + 4u) != kOldTxOff) {
        return 0u;
    }

    constexpr std::uint32_t kOldRecsStart = kOldTblBase + kOldCnt * 2u;  // 634
    constexpr std::uint32_t kOldRecsLen = kOldTxOff - kOldRecsStart;     // 2898
    constexpr std::uint32_t kOldTxDataStart = kOldTxOff + kOldCnt * 4u;  // 4360
    constexpr std::uint32_t kOldTxDataLen = kOldPalOff - kOldTxDataStart;

    std::vector<std::uint8_t> out;
    out.reserve(84000u);
    out.push_back(static_cast<std::uint8_t>(kNewCnt));
    out.push_back(static_cast<std::uint8_t>(kNewCnt));
    for (std::uint32_t i = 0; i < kNewCnt; ++i) out.push_back(static_cast<std::uint8_t>(i));
    while (out.size() < kNewAligned) out.push_back(0u);
    out.resize(kNewTblBase, 0u);  // pal_off & tx_off placeholders at 224, 228

    // Sprite descriptor offset table (220 * u16) + old records + 13 new 14-byte descriptors
    out.resize(kNewTblBase + kNewCnt * 2u, 0u);
    for (std::uint32_t i = 0; i < kOldCnt; ++i) {
        const std::uint16_t old_ro = read_u16_le(old_buf, kOldTblBase + i * 2u);
        write_u16_le(out, kNewTblBase + i * 2u, static_cast<std::uint16_t>(old_ro + (kNewCnt - kOldCnt) * 2u));
    }
    out.insert(out.end(), old_buf.begin() + kOldRecsStart, old_buf.begin() + kOldTxOff);
    for (std::uint32_t r = 0; r < kRankBadgeCount; ++r) {
        const std::uint16_t new_ro = static_cast<std::uint16_t>(kNewCnt * 2u + kOldRecsLen + r * 14u);
        write_u16_le(out, kNewTblBase + (kOldCnt + r) * 2u, new_ro);
        const std::uint16_t fields[7] = {1u, 44u, 19u, kRankVramSlots[r][0], kRankVramSlots[r][1], 0u, 0u};
        for (std::uint16_t f : fields) {
            out.push_back(static_cast<std::uint8_t>(f & 0xFFu));
            out.push_back(static_cast<std::uint8_t>((f >> 8) & 0xFFu));
        }
    }
    while (out.size() & 3u) out.push_back(0u);

    // Texture offset table (220 * u32) + old textures + 13 new badge chunks
    const std::uint32_t new_tx_off = static_cast<std::uint32_t>(out.size());
    out.resize(new_tx_off + kNewCnt * 4u, 0u);
    for (std::uint32_t i = 0; i < kOldCnt; ++i) {
        const std::uint32_t old_so = read_u32_le(old_buf, kOldTxOff + i * 4u);
        write_u32_le(out, new_tx_off + i * 4u, old_so + (kNewCnt - kOldCnt) * 4u);
    }
    out.insert(out.end(), old_buf.begin() + kOldTxDataStart, old_buf.begin() + kOldPalOff);
    while (out.size() & 3u) out.push_back(0u);

    for (std::uint32_t r = 0; r < kRankBadgeCount; ++r) {
        const std::uint32_t cur_rel = static_cast<std::uint32_t>(out.size()) - new_tx_off;
        write_u32_le(out, new_tx_off + (kOldCnt + r) * 4u, cur_rel);
        const std::size_t hdr_pos = out.size();
        out.resize(hdr_pos + 4u, 0u);
        write_u32_le(out, hdr_pos, 4u);  // single-part texture subheader (p0 = 4)
        out.insert(out.end(), g_rank_badges[r].begin(), g_rank_badges[r].end());
        while (out.size() & 3u) out.push_back(0u);
    }

    // Palette section copied verbatim
    const std::uint32_t new_pal_off = static_cast<std::uint32_t>(out.size());
    out.insert(out.end(), old_buf.begin() + kOldPalOff, old_buf.end());
    write_u32_le(out, kNewAligned, new_pal_off);
    write_u32_le(out, kNewAligned + 4u, new_tx_off);

    g_pending_pset_body = std::move(out);
    return static_cast<std::uint32_t>(g_pending_pset_body.size());
}

extern "C" void gihren_pset_commit(std::uint32_t handle_addr) {
    if (g_pending_pset_body.empty() || handle_addr == 0u) return;
    const std::uint32_t dst = ps2::ld32(handle_addr);
    if (dst != 0u) {
        for (std::size_t i = 0; i < g_pending_pset_body.size(); ++i) {
            ps2::st8(dst + static_cast<std::uint32_t>(i), g_pending_pset_body[i]);
        }
        ps2::st32(handle_addr + 4u, static_cast<std::uint32_t>(g_pending_pset_body.size()));
        g_pset_1102_expanded = true;
        std::fprintf(stderr, "[gihren-tr] expanded PSET 1102 with %u English rank badges (207 -> 220 sprites, %zu bytes)\n",
                     kRankBadgeCount, g_pending_pset_body.size());
    }
    g_pending_pset_body.clear();
}

static bool is_pset_1102_expanded_in_ram() {
    constexpr std::uint32_t kPsetTableBase = 0x00DF0000u - 26144u;
    constexpr std::uint32_t kPsetStride = 272u;
    for (std::uint32_t i = 0; i < 20u; ++i) {
        const std::uint32_t slot = kPsetTableBase + i * kPsetStride;
        const std::uint32_t buf = ps2::ld32(slot);
        if (buf == 0u || buf >= 0x02000000u) continue;
        if (ps2::ld8(slot + 12u) == 57u && ps2::ld32(slot + 4u) >= 82420u &&
            ps2::ld8(buf) == 220u && ps2::ld8(buf + 1u) == 220u) {
            return true;
        }
    }
    return false;
}

extern "C" void gihren_on_pilot_rank_widget(std::uint32_t widget_addr, std::uint32_t slot_idx, std::uint32_t rank_id) {
    if (!g_enabled || widget_addr == 0u || rank_id >= kRankBadgeCount) return;
    if (!(g_pset_1102_expanded || is_pset_1102_expanded_in_ram())) return;
    if (slot_idx == 0u) {
        ps2::st32(widget_addr + 20u, ps2::ld32(widget_addr + 20u) | 1u);
        ps2::st8(widget_addr + 29u, static_cast<std::uint8_t>(207u + rank_id));
    } else if (slot_idx == 1u) {
        ps2::st32(widget_addr + 20u, ps2::ld32(widget_addr + 20u) & ~1u);
    }
}
