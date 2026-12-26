// nvn_ft_hash (nvn_ft_hash.h), the hash of a registered texture's bytes in its shared edge pages: a write to any byte of the range must change it, or nvn_ft_poll misses the write
// and the texture keeps its old picture. Checked for every length around the 8-byte and 64-byte steps and for an edge page's lengths, at every byte offset: one bit changed,
// two words exchanged (in one chain and across chains), a word moved from one position to another, and the length itself.
#include "../nvn/nvn_ft_hash.h"
#include <stdio.h>
#include <stdlib.h>

static uint64_t rng = 88172645463325252ull;
static uint64_t rnd(void) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return rng; }
static int fail, checks;
static void check(int ok, const char *what, size_t n, size_t at) {
    checks++;
    if (!ok && fail++ < 10) printf("✗ %s: length %zu, byte %zu\n", what, n, at);
}
int main(void) {
    enum { MAX = 16384 + 64 };
    uint8_t *b = malloc(MAX + 8), *c = malloc(MAX + 8);
    if (!b || !c) { free(b); free(c); return 2; }
    for (size_t i = 0; i < MAX + 8; i++) b[i] = (uint8_t)rnd();
    static const size_t big[] = {511, 512, 513, 3700, 4095, 4096, 16383, 16384, 16385, MAX};
    size_t lens[300], nl = 0;
    for (size_t n = 0; n <= 200; n++) lens[nl++] = n;
    for (size_t i = 0; i < sizeof big / sizeof big[0]; i++) lens[nl++] = big[i];
    for (size_t li = 0; li < nl; li++) {
        size_t n = lens[li];
        for (int align = 0; align < 8; align += 7) {   // the range need not start on a word
            const uint8_t *p = b + align;
            uint64_t h0 = nvn_ft_hash(p, n);
            check(nvn_ft_hash(p, n) == h0, "the same bytes hash alike", n, 0);
            memcpy(c, p, n + 1);
            check(n == 0 || nvn_ft_hash(c, n) == h0, "a copy at another address hashes alike", n, 0);
            check(nvn_ft_hash(c, n + 1) != h0, "one byte longer", n, n);
            if (n) check(nvn_ft_hash(c, n - 1) != h0, "one byte shorter", n, n - 1);
            size_t step = n <= 200 ? 1 : 7;   // every byte of the short ranges; every seventh of the long ones, which walks every offset in a word and in a 64-byte block
            for (size_t at = 0; at < n; at += step) {
                uint8_t was = c[at];
                c[at] = (uint8_t)(was ^ (1u << (at & 7)));
                check(nvn_ft_hash(c, n) != h0, "one bit changed", n, at);
                c[at] = (uint8_t)(was + 1);
                check(nvn_ft_hash(c, n) != h0, "one byte incremented", n, at);
                c[at] = was;
            }
            for (size_t at = 0; at + 136 <= n; at += n <= 200 ? 8 : 1016) {   // exchanged words: 8 bytes apart (two chains), 64 apart (one chain, successive blocks), 128 apart
                static const size_t d[] = {8, 64, 128};
                for (int k = 0; k < 3; k++) {
                    uint64_t x, y; memcpy(&x, c + at, 8); memcpy(&y, c + at + d[k], 8);
                    if (x == y) continue;
                    memcpy(c + at, &y, 8); memcpy(c + at + d[k], &x, 8);
                    check(nvn_ft_hash(c, n) != h0, "two words exchanged", n, at);
                    memcpy(c + at, &x, 8); memcpy(c + at + d[k], &y, 8);
                }
            }
            check(nvn_ft_hash(c, n) == h0, "restored bytes hash as before", n, 0);
        }
    }
    // The top bit of two words of one chain: a hash that only multiplies keeps such a change in the top bit, where the second cancels the first
    for (size_t n = 128; n <= 4096; n *= 2) {
        memcpy(c, b, n); uint64_t h0 = nvn_ft_hash(c, n);
        for (size_t at = 0; at + 72 <= n; at += 8) {
            c[at + 7] ^= 0x80; c[at + 71] ^= 0x80;
            check(nvn_ft_hash(c, n) != h0, "the top bits of two words of one chain", n, at);
            c[at + 7] ^= 0x80; c[at + 71] ^= 0x80;
        }
    }
    // Zero-filled ranges of different lengths, and one set byte anywhere in them (a texture not written yet beside one that is)
    memset(c, 0, MAX);
    { uint64_t prev = nvn_ft_hash(c, 0);
      for (size_t n = 1; n <= 300; n++) { uint64_t h = nvn_ft_hash(c, n); check(h != prev, "zero bytes of different lengths", n, 0); prev = h; } }
    { uint64_t h0 = nvn_ft_hash(c, 4096);
      for (size_t at = 0; at < 4096; at++) { c[at] = 1; check(nvn_ft_hash(c, 4096) != h0, "one set byte in zeros", 4096, at); c[at] = 0; } }
    printf("== %d checks, %d failed ==\n", checks, fail);
    free(b); free(c);
    return fail != 0;
}
