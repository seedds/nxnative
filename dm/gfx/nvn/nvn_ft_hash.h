// The hash nvn_ft_poll keeps of a registered texture's bytes in the pages it shares with other data (hle_nvn.c, ft_edges_take / ft_hot_changed). An edge left writable (g_ft_hot) is
// hashed again at every submission, up to about 64 KB a poll (FT_HOT_POLL_BYTES), so the hash is what the poll costs: Ocarina of Time's Hyrule Field reaches that limit about 20 times a frame.
// One multiply chain takes 8 bytes every 5 cycles (xor, multiply, rotate); eight independent chains over 64 bytes take the same 5 cycles, and are folded at the end. A range shorter
// than 64 bytes has the one chain. Every step is a bijection of the state for given data and of the data for a given state, so two ranges that differ in one word never hash alike.
// The values are compared only with values this function made in this process (flush_tex.edge_h): nothing stores them. Unit test tests/t_ft_hash.c.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

static inline uint64_t nvn_ft_hash(const uint8_t *p, size_t n) {
    const uint64_t k1 = 0x87c37b91114253d5ull, k2 = 0x4cf5ad432745937full;
    size_t i = 0; uint64_t h = 0x9e3779b97f4a7c15ull ^ n, w;
    if (n >= 64) {
        uint64_t s[8] = {h, 0xbf58476d1ce4e5b9ull, 0x94d049bb133111ebull, 0xd6e8feb86659fd93ull, 0xff51afd7ed558ccdull, 0xc4ceb9fe1a85ec53ull, 0x2545f4914f6cdd1dull, 0x9fb21c651e98df25ull}, v[8];
        for (; i + 64 <= n; i += 64) {
            memcpy(v, p + i, 64);
            for (int k = 0; k < 8; k++) { uint64_t x = (s[k] ^ v[k]) * k1; s[k] = (x << 31) | (x >> 33); }
        }
        h = s[0];
        for (int k = 1; k < 8; k++) h = (((h << 31) | (h >> 33)) * k2) ^ s[k];
        h *= k2;
    }
    for (; i + 8 <= n; i += 8) { memcpy(&w, p + i, 8); h ^= w * k1; h = ((h << 31) | (h >> 33)) * k2; }
    for (; i < n; i++) h = (h ^ p[i]) * 0x100000001b3ull;
    return h ^ (h >> 29);
}
