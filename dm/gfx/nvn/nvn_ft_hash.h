// The hash nvn_ft_poll keeps of a registered texture's bytes in the pages it shares with other data (hle_nvn.c, ft_edges_take / ft_hot_changed). An edge left writable (g_ft_hot) is
// hashed again at every submission, up to about 64 KB a poll (FT_HOT_POLL_BYTES), so the hash is what the poll costs: Ocarina of Time's Hyrule Field reaches that limit about 20 times a frame.
// One multiply chain takes 8 bytes every 5 cycles (xor, multiply, rotate); eight independent chains over 64 bytes take the same 5 cycles, and are folded at the end. Scalar lanes keep
// the loop unrolled in registers at -Os (iOS Release) as well as -O2, avoiding stack spills and a stack canary. A range shorter than 64 bytes has the one chain. Every step is a
// bijection of the state for given data and of the data for a given state, so two ranges that differ in one word never hash alike.
// The values are compared only with values this function made in this process (flush_tex.edge_h): nothing stores them. Unit test tests/t_ft_hash.c.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

static inline uint64_t nvn_ft_rotl31(uint64_t x) { return (x << 31) | (x >> 33); }
static inline uint64_t nvn_ft_lane(uint64_t s, const uint8_t *p, uint64_t k1) {
    uint64_t w; memcpy(&w, p, 8);
    return nvn_ft_rotl31((s ^ w) * k1);
}
static inline uint64_t nvn_ft_fold(uint64_t h, uint64_t s, uint64_t k2) {
    return (nvn_ft_rotl31(h) * k2) ^ s;
}

static inline uint64_t nvn_ft_hash(const uint8_t *p, size_t n) {
    const uint64_t k1 = 0x87c37b91114253d5ull, k2 = 0x4cf5ad432745937full;
    size_t i = 0; uint64_t h = 0x9e3779b97f4a7c15ull ^ n, w;
    if (n >= 64) {
        uint64_t s0 = h, s1 = 0xbf58476d1ce4e5b9ull, s2 = 0x94d049bb133111ebull, s3 = 0xd6e8feb86659fd93ull;
        uint64_t s4 = 0xff51afd7ed558ccdull, s5 = 0xc4ceb9fe1a85ec53ull, s6 = 0x2545f4914f6cdd1dull, s7 = 0x9fb21c651e98df25ull;
        for (; i + 64 <= n; i += 64) {
            s0 = nvn_ft_lane(s0, p + i +  0, k1); s1 = nvn_ft_lane(s1, p + i +  8, k1);
            s2 = nvn_ft_lane(s2, p + i + 16, k1); s3 = nvn_ft_lane(s3, p + i + 24, k1);
            s4 = nvn_ft_lane(s4, p + i + 32, k1); s5 = nvn_ft_lane(s5, p + i + 40, k1);
            s6 = nvn_ft_lane(s6, p + i + 48, k1); s7 = nvn_ft_lane(s7, p + i + 56, k1);
        }
        h = nvn_ft_fold(nvn_ft_fold(nvn_ft_fold(nvn_ft_fold(nvn_ft_fold(nvn_ft_fold(nvn_ft_fold(s0, s1, k2), s2, k2), s3, k2), s4, k2), s5, k2), s6, k2), s7, k2) * k2;
    }
    for (; i + 8 <= n; i += 8) { memcpy(&w, p + i, 8); h ^= w * k1; h = nvn_ft_rotl31(h) * k2; }
    for (; i < n; i++) h = (h ^ p[i]) * 0x100000001b3ull;
    return h ^ (h >> 29);
}
