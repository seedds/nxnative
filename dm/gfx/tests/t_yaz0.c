// Standalone CPU and ASan/UBSan test for dm/gfx/tools/yaz0.c (dm_yaz0).
// Allocates exact-size heap buffers for every stream and output so ASan catches any 1-byte over-read or over-write,
// and brings dm/gfx/tools/yaz0.c into lint_c.py's compile database via dm/gfx/tests/Makefile.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int dm_yaz0(const unsigned char *s, size_t len, unsigned char *out, size_t n);

static int g_fail = 0;

static void check(int cond, const char *msg)
{
    if (!cond) {
        fprintf(stderr, "FAIL: %s\n", msg);
        g_fail++;
    }
}

typedef struct {
    unsigned char *data;
    size_t len;
    size_t cap;
} buf_t;

static void buf_push(buf_t *b, unsigned char v)
{
    if (b->len == b->cap) {
        b->cap = b->cap ? b->cap * 2 : 64;
        unsigned char *next = realloc(b->data, b->cap);
        if (!next) abort();
        b->data = next;
    }
    b->data[b->len++] = v;
}

// Allocate an exact-size heap copy so ASan redzones sit right at len bytes.
static unsigned char *exact_copy(const unsigned char *src, size_t len)
{
    unsigned char *p = malloc(len ? len : 1);
    if (!p) abort();
    if (len) memcpy(p, src, len);
    return p;
}

static uint32_t rng_next(uint32_t *st)
{
    uint32_t x = *st;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *st = x;
    return x;
}

static void write_header(buf_t *b, uint32_t n)
{
    const unsigned char hdr[16] = {
        'Y', 'a', 'z', '0',
        (unsigned char)(n >> 24), (unsigned char)(n >> 16), (unsigned char)(n >> 8), (unsigned char)n,
        0, 0, 0, 0, 0, 0, 0, 0
    };
    for (size_t i = 0; i < 16; i++) buf_push(b, hdr[i]);
}

// Encode a synthetic stream of literals and back-references and return both stream and expected output.
static void build_random_stream(uint32_t *rng, size_t target, int p_lit_pct, buf_t *stream, buf_t *want)
{
    write_header(stream, 0);   // size patched once encoded
    while (want->len < target) {
        size_t head_pos = stream->len;
        buf_push(stream, 0);
        unsigned char flags = 0;
        for (int bit = 0; bit < 8 && want->len < target; bit++) {
            int do_lit = want->len < 3 || (int)(rng_next(rng) % 100) < p_lit_pct;
            if (do_lit) {
                unsigned char v = (unsigned char)(rng_next(rng) & 0xff);
                flags |= (unsigned char)(0x80u >> bit);
                buf_push(stream, v);
                buf_push(want, v);
            } else {
                size_t max_dist = want->len < 0x1000 ? want->len : 0x1000;
                size_t dist = (rng_next(rng) % 2)
                    ? (1 + (rng_next(rng) % (max_dist < 16 ? max_dist : 16)))
                    : (1 + (rng_next(rng) % max_dist));
                size_t ln;
                unsigned r = rng_next(rng) % 4;
                if (r < 2) ln = 3 + (rng_next(rng) % 15);           // 3..0x11 (2-byte form)
                else if (r == 2) ln = 0x12 + (rng_next(rng) % 256); // 0x12..0x111 (3-byte form)
                else ln = 0x111;
                size_t d = dist - 1;
                if (ln <= 0x11) {
                    buf_push(stream, (unsigned char)(((ln - 2) << 4) | (d >> 8)));
                    buf_push(stream, (unsigned char)(d & 0xff));
                } else {
                    buf_push(stream, (unsigned char)(d >> 8));
                    buf_push(stream, (unsigned char)(d & 0xff));
                    buf_push(stream, (unsigned char)(ln - 0x12));
                }
                for (size_t k = 0; k < ln; k++) {
                    unsigned char v = want->data[want->len - dist];
                    buf_push(want, v);
                }
            }
        }
        stream->data[head_pos] = flags;
    }
    uint32_t n = (uint32_t)want->len;
    stream->data[4] = (unsigned char)(n >> 24);
    stream->data[5] = (unsigned char)(n >> 16);
    stream->data[6] = (unsigned char)(n >> 8);
    stream->data[7] = (unsigned char)n;
}

static void run_exact_ok(const unsigned char *s, size_t len, const unsigned char *want, size_t n, const char *label)
{
    unsigned char *in = exact_copy(s, len);
    unsigned char *out = malloc(n ? n : 1);
    if (!out) abort();
    memset(out, 0xa5, n ? n : 1);
    int rc = dm_yaz0(in, len, out, n);
    check(rc == 0, label);
    if (rc == 0 && n) check(memcmp(out, want, n) == 0, label);
    free(out);
    free(in);
}

static void run_exact_err(const unsigned char *s, size_t len, size_t n, int want_rc, const char *label)
{
    unsigned char *in = exact_copy(s, len);
    unsigned char *out = malloc(n ? n : 1);
    if (!out) abort();
    int rc = dm_yaz0(in, len, out, n);
    check(rc == want_rc, label);
    free(out);
    free(in);
}

int main(void)
{
    // 1. n == 0 and NULL/short-header edges.
    check(dm_yaz0(NULL, 0, NULL, 0) == 0, "n=0 with NULL buffers");
    check(dm_yaz0(NULL, 16, NULL, 1) == 1, "n=1 with NULL buffers");
    unsigned char dummy[16] = {'Y', 'a', 'z', '0'};
    check(dm_yaz0(dummy, 16, NULL, 1) == 1, "n=1 with NULL out");
    run_exact_ok(dummy, 16, NULL, 0, "n=0 header only");
    run_exact_err(dummy, 0, 1, 1, "len=0 n=1");
    run_exact_err(dummy, 4, 1, 1, "len=4 n=1");
    run_exact_err(dummy, 16, 1, 1, "len=16 n=1");

    // 2. Overlapping RLE (dist=1, 2-byte and 3-byte forms) and period-3 copy, plus truncation at n.
    {
        buf_t s = {0};
        write_header(&s, 280);
        // Group: 1 literal 'A', 2-byte ref (dist=1, ln=5), 3-byte ref (dist=1, ln=0x111=273), 1 literal 'B' -> total 280
        buf_push(&s, 0x90);   // bits: 1, 0, 0, 1, 0, 0, 0, 0
        buf_push(&s, 'A');
        buf_push(&s, 0x30); buf_push(&s, 0x00);         // ln=3+2=5, dist=1
        buf_push(&s, 0x00); buf_push(&s, 0x00); buf_push(&s, 0xff); // ln=0xff+0x12=273, dist=1
        buf_push(&s, 'B');
        unsigned char want[280];
        memset(want, 'A', 279);
        want[279] = 'B';
        run_exact_ok(s.data, s.len, want, 280, "overlapping RLE full");
        // Cut n inside the 2-byte copy and inside the 3-byte copy (exact-size out buffer).
        run_exact_ok(s.data, s.len, want, 4, "cut inside 2-byte overlapping copy");
        run_exact_ok(s.data, s.len, want, 100, "cut inside 3-byte overlapping copy");
        run_exact_ok(s.data, s.len, want, 279, "cut right before trailing literal");
        // Every input truncation point returns 1 without OOB read.
        for (size_t cut = 0; cut < s.len; cut++)
            run_exact_err(s.data, cut, 280, 1, "truncated RLE stream");
        // Requesting one byte past stream end returns 1.
        run_exact_err(s.data, s.len, 281, 1, "n past decoded end");
        free(s.data);
    }

    // 3. Back-reference before start (code 2), and 3-byte form missing length byte (code 1 takes precedence).
    {
        buf_t s = {0};
        write_header(&s, 3);
        buf_push(&s, 0x00);
        buf_push(&s, 0x10); buf_push(&s, 0x00);   // ln=3, dist=1 at o=0
        run_exact_err(s.data, s.len, 3, 2, "backref before start at o=0 (2-byte)");
        free(s.data);
    }
    {
        buf_t s = {0};
        write_header(&s, 0x111);
        buf_push(&s, 0x00);
        buf_push(&s, 0x00); buf_push(&s, 0x00); buf_push(&s, 0xff);   // ln=0x111, dist=1 at o=0
        run_exact_err(s.data, s.len, 0x111, 2, "backref before start at o=0 (3-byte)");
        run_exact_err(s.data, s.len - 1, 0x111, 1, "truncated 3-byte backref returns 1 before dist check");
        free(s.data);
    }
    {
        buf_t s = {0};
        write_header(&s, 6);
        buf_push(&s, 0xc0);   // 2 literals, then backref dist=3 (reaches 1 byte before start)
        buf_push(&s, 1); buf_push(&s, 2);
        buf_push(&s, 0x20); buf_push(&s, 0x02);   // ln=4, dist=3 at o=2
        run_exact_err(s.data, s.len, 6, 2, "backref dist=o+1 mid-stream");
        free(s.data);
    }

    // 4. Deterministic random streams across literal ratios, distances up to 0x1000, and lengths up to 0x111.
    uint32_t rng = 0x59617a30u;
    const int pcts[4] = {5, 35, 75, 100};
    for (int i = 0; i < 160; i++) {
        buf_t stream = {0}, want = {0};
        size_t target = 16 + (rng_next(&rng) % 8192);
        build_random_stream(&rng, target, pcts[i % 4], &stream, &want);
        run_exact_ok(stream.data, stream.len, want.data, want.len, "random full");
        if (want.len > 1) {
            size_t cut_n = 1 + (rng_next(&rng) % (want.len - 1));
            run_exact_ok(stream.data, stream.len, want.data, cut_n, "random cut n");
        }
        if (stream.len > 16) {
            size_t cut_s = 16 + (rng_next(&rng) % (stream.len - 16));
            run_exact_err(stream.data, cut_s, want.len, 1, "random truncated stream");
        }
        free(stream.data);
        free(want.data);
    }

    if (g_fail) {
        fprintf(stderr, "t_yaz0: %d failure(s)\n", g_fail);
        return 1;
    }
    printf("t_yaz0: ok\n");
    return 0;
}
