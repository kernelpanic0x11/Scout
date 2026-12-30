#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace orbic {
inline uint16_t be16(const uint8_t* p) { return (uint16_t(p[0]) << 8) | p[1]; }
class Bits {
    const uint8_t* p; size_t n, at = 0;
public:
    bool ok = true;
    Bits(const uint8_t* data, size_t size) : p(data), n(size * 8) {}
    uint32_t get(unsigned count) {
        if (count > 32 || at + count > n) { ok = false; return 0; }
        uint32_t value = 0;
        while (count--) { value = (value << 1) | ((p[at / 8] >> (7 - at % 8)) & 1); ++at; }
        return value;
    }
};
// 3GPP TS 36.331 UPER prefix through cellAccessRelatedInfo.cellIdentity.
// This is only the non-extensible BCCH-DL-SCH SIB1 prefix, not a general RRC decoder.
inline bool sib1(const uint8_t* p, size_t n, uint32_t& cell) {
    Bits bits(p, n);
    if (bits.get(1) != 0 || bits.get(1) != 1) return false;
    bits.get(3); // p-Max, tdd-Config, nonCriticalExtension presence
    bits.get(1); // csg-Identity presence (its value follows cellIdentity)
    unsigned plmns = bits.get(3) + 1;
    if (plmns > 6) return false;
    for (unsigned i = 0; i < plmns; ++i) {
        bool mcc = bits.get(1);
        if (i == 0 && !mcc) return false;
        if (mcc) for (int j = 0; j < 3; ++j) if (bits.get(4) > 9) return false;
        unsigned digits = 2 + bits.get(1);
        for (unsigned j = 0; j < digits; ++j) if (bits.get(4) > 9) return false;
        bits.get(1); // reserved for operator
    }
    bits.get(16); // tracking area
    cell = bits.get(28);
    return bits.ok;
}

struct Cell { uint16_t channel; uint32_t identity; };
class Capture {
    uint8_t prefix[2048] = {};
    uint8_t tail[4] = {};
    uint32_t position = 0, length = 0;
    bool little = false, section = false;
    uint16_t links[4] = {}; unsigned interfaces = 0;
    Cell cells_[256] = {}; unsigned count_ = 0;
    uint32_t blocks_ = 0;
    uint32_t word(const uint8_t* p) const {
        return little ? uint32_t(p[0]) | uint32_t(p[1]) << 8 | uint32_t(p[2]) << 16 | uint32_t(p[3]) << 24
                      : uint32_t(p[3]) | uint32_t(p[2]) << 8 | uint32_t(p[1]) << 16 | uint32_t(p[0]) << 24;
    }
    uint16_t half(const uint8_t* p) const { return little ? uint16_t(p[0]) | uint16_t(p[1]) << 8 : be16(p); }
    void packet(const uint8_t* p, size_t n, uint16_t link) {
        if (link == 1) {
            if (n < 14 || be16(p + 12) != 0x0800) return;
            p += 14; n -= 14;
        } else if (link != 228 && link != 101) { valid = false; return; }
        if (n < 20 || p[0] >> 4 != 4) return;
        size_t ihl = (p[0] & 15) * 4;
        if (ihl < 20 || n < ihl + 8 || p[9] != 17 || (be16(p + 6) & 0x3fff)) return;
        uint16_t total = be16(p + 2), udp = be16(p + ihl + 4);
        if (total < ihl + 8 || udp < 8 || udp > total - ihl || be16(p + ihl + 2) != 4729) return;
        size_t available = n - ihl - 8;
        if (available > udp - 8u) available = udp - 8u;
        p += ihl + 8;
        if (available < 16 || p[0] != 2 || p[2] != 0x0d || p[12] != 5) return;
        size_t header = size_t(p[1]) * 4;
        if (header < 16 || available <= header) return;
        uint16_t channel = be16(p + 4);
        if (channel & 0xc000) return; // downlink, no PCS flag
        uint32_t identity;
        if (!sib1(p + header, available - header, identity)) return;
        for (unsigned i = 0; i < count_; ++i)
            if (cells_[i].channel == channel && cells_[i].identity == identity) return;
        if (count_ == 256) { valid = false; return; } // never silently undercount
        cells_[count_++] = {channel, identity};
    }
    void block() {
        if (word(tail) != length) { valid = false; return; }
        uint32_t type = word(prefix);
        if (type == 0x0a0d0d0a) {
            if (length < 28 || half(prefix + 12) != 1) { valid = false; return; }
            section = true; interfaces = 0;
        } else if (!section) { valid = false; }
        else if (type == 1) {
            if (length < 20 || interfaces == 4) { valid = false; return; }
            links[interfaces++] = half(prefix + 8);
        } else if (type == 6) {
            if (length < 32) { valid = false; return; }
            uint32_t id = word(prefix + 8), cap = word(prefix + 20);
            if (id >= interfaces || cap > length - 32 || cap > word(prefix + 24)) { valid = false; return; }
            size_t available = cap < sizeof(prefix) - 28 ? cap : sizeof(prefix) - 28;
            packet(prefix + 28, available, links[id]);
        }
        ++blocks_;
    }
public:
    bool valid = true;
    void put(uint8_t byte) {
        if (!valid) return;
        if (position < sizeof prefix) prefix[position] = byte;
        memmove(tail, tail + 1, 3); tail[3] = byte;
        ++position;
        if (position == 12) {
            if (!memcmp(prefix, "\x0a\x0d\x0d\x0a", 4)) {
                if (!memcmp(prefix + 8, "\x1a\x2b\x3c\x4d", 4)) little = false;
                else if (!memcmp(prefix + 8, "\x4d\x3c\x2b\x1a", 4)) little = true;
                else { valid = false; return; }
            } else if (!section) { valid = false; return; }
            length = word(prefix + 4);
            if (length < 12 || length % 4 || length > 16 * 1024 * 1024) { valid = false; return; }
        }
        if (length && position == length) { block(); position = length = 0; }
    }
    bool complete() const { return valid && section && interfaces && blocks_ >= 2 && position == 0; }
    unsigned count() const { return count_; }
    const Cell& cell(unsigned i) const { return cells_[i]; }
};
}
