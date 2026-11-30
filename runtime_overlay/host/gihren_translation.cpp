#include "gihren_translation.hpp"

#include "ps2/memory.hpp"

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
std::uint64_t g_scenario_hits = 0;
std::uint64_t g_tx_hits = 0;
std::uint64_t g_raw_tx_hits = 0;

std::uint64_t fnv1a_guest(std::uint32_t addr, std::uint32_t size) {
    std::uint64_t h = 0xCBF29CE484222325ull;
    for (std::uint32_t i = 0; i < size; ++i) {
        h ^= ps2::ld8(addr + i);
        h *= 0x100000001B3ull;
    }
    return h;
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
    g_enabled = !g_boot.empty() || !g_mrg.empty() || !g_tx_patches.empty();
    std::fprintf(stderr, "[gihren-tr] loaded %zu boot strings, %zu scenario strings, %zu UI sprites from %s (%zu bad rows)\n", g_boot.size(),
                 g_mrg.size(), tx_n, base.c_str(), bad);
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
            if (ps2::ld32(dst + off) == 0x00005854u) {  // "TX\0\0"
                const std::uint32_t tx_sz = ps2::ld32(dst + off + 4u);
                const std::uint32_t w = ps2::ld16(dst + off + 8u);
                const std::uint32_t h = ps2::ld16(dst + off + 10u);
                const bool valid = tx_sz >= 16u && tx_sz <= size - off && w > 0u && h > 0u && w <= 1024u && h <= 1024u &&
                                   ((((w + 3u) / 4u) * 2u * h == tx_sz - 12u) || (w * h == tx_sz - 12u));
                if (valid) {
                    if (g_tx_sizes.count(tx_sz)) {
                        const std::uint64_t h64 = fnv1a_guest(dst + off, tx_sz);
                        const auto it = g_tx_patches.find(h64);
                        if (it != g_tx_patches.end() && it->second.size() == tx_sz) {
                            for (std::uint32_t i = 0; i < tx_sz; ++i) ps2::st8(dst + off + i, it->second[i]);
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
