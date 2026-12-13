// The trace and local play slots (hle_nettrace.c): an import bound to a slot reaches its implementation with x0-x8 and d0-d7 intact, on the host stack when called on a guest
// stack, and returns x0 / x1 / d0 and the x8 result unchanged; an import with a table entry returns the entry's result and outputs without running the implementation; the
// caller's callee-saved registers survive both; a failed network call without an entry logs one "unanswered" line. No code is written at run time, so this holds on iOS too
#include "../localplay.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

void *nettrace_wrap(const char *name, void *fn);
void nettrace_loaded(void);

static uintptr_t g_lo, g_hi;   // the fake guest stack: 16 KB above a guard page
int dm_guest_as_contains(uintptr_t a) { return a >= g_lo && a < g_hi; }

// call_guest(x, d, top, fn, out): x0-x8 from x[0..8], d0-d7 from d[0..7], sp = top (0: this stack), calls fn; out = x0, x1, d0 after it, then 0 if x19-x28 and d8-d15
// (set to known values before the call) came back unchanged
void call_guest(const uint64_t *x, const double *d, uintptr_t top, const void *fn, uint64_t *out);
__asm__(".text\n.p2align 2\n.globl _call_guest\n_call_guest:\n"
        "    stp x29, x30, [sp, #-176]!\n    mov x29, sp\n"
        "    stp x19, x20, [sp, #16]\n    stp x21, x22, [sp, #32]\n    stp x23, x24, [sp, #48]\n    stp x25, x26, [sp, #64]\n    stp x27, x28, [sp, #80]\n"
        "    stp d8, d9, [sp, #96]\n    stp d10, d11, [sp, #112]\n    stp d12, d13, [sp, #128]\n    stp d14, d15, [sp, #144]\n    str x4, [sp, #160]\n"
        "    mov x19, #19\n    mov x20, #20\n    mov x21, #21\n    mov x22, #22\n    mov x23, #23\n    mov x24, #24\n    mov x25, #25\n    mov x26, #26\n    mov x27, #27\n    mov x28, #28\n"
        "    fmov d8, #8.0\n    fmov d9, #9.0\n    fmov d10, #10.0\n    fmov d11, #11.0\n    fmov d12, #12.0\n    fmov d13, #13.0\n    fmov d14, #14.0\n    fmov d15, #15.0\n"
        "    mov x9, x0\n    mov x12, x3\n"
        "    cbz x2, 1f\n    mov sp, x2\n"
        "1:  ldp d0, d1, [x1]\n    ldp d2, d3, [x1, #16]\n    ldp d4, d5, [x1, #32]\n    ldp d6, d7, [x1, #48]\n"
        "    ldp x0, x1, [x9]\n    ldp x2, x3, [x9, #16]\n    ldp x4, x5, [x9, #32]\n    ldp x6, x7, [x9, #48]\n    ldr x8, [x9, #64]\n"
        "    blr x12\n"
        "    mov sp, x29\n"
        "    ldr x9, [sp, #160]\n    stp x0, x1, [x9]\n    str d0, [x9, #16]\n"
        "    mov x10, #0\n"
        "    cmp x19, #19\n    cset x11, ne\n    orr x10, x10, x11\n    cmp x20, #20\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    cmp x21, #21\n    cset x11, ne\n    orr x10, x10, x11\n    cmp x22, #22\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    cmp x23, #23\n    cset x11, ne\n    orr x10, x10, x11\n    cmp x24, #24\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    cmp x25, #25\n    cset x11, ne\n    orr x10, x10, x11\n    cmp x26, #26\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    cmp x27, #27\n    cset x11, ne\n    orr x10, x10, x11\n    cmp x28, #28\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    fmov d16, #8.0\n    fcmp d8, d16\n    cset x11, ne\n    orr x10, x10, x11\n    fmov d16, #9.0\n    fcmp d9, d16\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    fmov d16, #10.0\n    fcmp d10, d16\n    cset x11, ne\n    orr x10, x10, x11\n    fmov d16, #11.0\n    fcmp d11, d16\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    fmov d16, #12.0\n    fcmp d12, d16\n    cset x11, ne\n    orr x10, x10, x11\n    fmov d16, #13.0\n    fcmp d13, d16\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    fmov d16, #14.0\n    fcmp d14, d16\n    cset x11, ne\n    orr x10, x10, x11\n    fmov d16, #15.0\n    fcmp d15, d16\n    cset x11, ne\n    orr x10, x10, x11\n"
        "    str x10, [x9, #24]\n"
        "    ldp x19, x20, [sp, #16]\n    ldp x21, x22, [sp, #32]\n    ldp x23, x24, [sp, #48]\n    ldp x25, x26, [sp, #64]\n    ldp x27, x28, [sp, #80]\n"
        "    ldp d8, d9, [sp, #96]\n    ldp d10, d11, [sp, #112]\n    ldp d12, d13, [sp, #128]\n    ldp d14, d15, [sp, #144]\n"
        "    ldp x29, x30, [sp], #176\n    ret\n");

static uintptr_t g_fp;
static int g_ran;
typedef struct { uint64_t lo, hi; } pair_t;
static pair_t impl_regs(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3, uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7,
                        double f0, double f1, double f2, double f3, double f4, double f5, double f6, double f7) {
    g_fp = (uintptr_t)__builtin_frame_address(0); g_ran++;
    pair_t p = {a0 + 2 * a1 + 3 * a2 + 4 * a3 + 5 * a4 + 6 * a5 + 7 * a6 + 8 * a7,
                (uint64_t)(f0 + 2 * f1 + 3 * f2 + 4 * f3 + 5 * f4 + 6 * f5 + 7 * f6 + 8 * f7)};
    return p;
}
static double impl_half(double v) { g_ran++; return v / 2; }
typedef struct { uint64_t v[4]; } big_t;
static big_t impl_big(uint64_t a) { g_ran++; big_t b = {{a, a + 1, a + 2, a + 3}}; return b; }
static uint32_t impl_answer(uint8_t *flag, int32_t *count) { g_ran++; *flag = 7; *count = 7; return 0x2A2; }
static uint32_t impl_fail(void) { g_ran++; return 0x2A2; }

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)

int main(void) {
    size_t guard = 16384, size = 16384;
    uint8_t *m = mmap(NULL, guard + size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED) { perror("mmap"); return 1; }
    mprotect(m, guard, PROT_NONE);
    g_lo = (uintptr_t)m; g_hi = (uintptr_t)m + guard + size;

    char path[] = "/tmp/t_nettrace_XXXXXX";
    int fd = mkstemp(path);
    const char *table =
        "{\"version\": \"nt1\", \"trace\": [\"_ZN4test\", \"_ZN2nn3ldn\", \"-_ZN4test4skip\"], \"entries\": ["
        "{\"symbol\": \"_ZN4test6answerEPbPi\", \"modes\": [\"vlan\"], \"result\": 4660, \"out\": [{\"arg\": 0, \"type\": \"bool\", \"value\": 1}, {\"arg\": 1, \"type\": \"i32\", \"value\": -5}]},"
        "{\"symbol\": \"_ZN4test3bigEm\", \"modes\": [\"vlan\"], \"result\": 0, \"out\": [{\"arg\": 8, \"type\": \"zero\", \"bytes\": 32}]},"
        "{\"symbol\": \"_ZN4test4halfEd\", \"modes\": [\"lan\"], \"result\": 1}"
        "]}";
    if (fd < 0 || write(fd, table, strlen(table)) != (ssize_t)strlen(table)) { perror("table"); return 1; }
    close(fd);
    setenv("DM_LOCALPLAY_TABLE", path, 1);
    setenv("DM_NETWORK", "vlan", 1);
    setenv("DM_NET_TRACE", "1", 1);
    unsetenv("DM_LOCALPLAY_OVERRIDE"); unsetenv("DM_NET_TRACE_PREFIXES");

    int saved = dup(2), fds[2];
    if (saved < 0 || pipe(fds) || dup2(fds[1], 2) < 0) { perror("pipe"); return 1; }

    void *regs = nettrace_wrap("_ZN4test4regsEmmmmmmmmdddddddd", (void *)impl_regs);
    void *half = nettrace_wrap("_ZN4test4halfEd", (void *)impl_half);
    void *big = nettrace_wrap("_ZN4test3bigEm", (void *)impl_big);
    void *big2 = nettrace_wrap("_ZN4test4big2Em", (void *)impl_big);
    void *answer = nettrace_wrap("_ZN4test6answerEPbPi", (void *)impl_answer);
    void *fail = nettrace_wrap("_ZN2nn3ldn4testEv", (void *)impl_fail);
    void *skip = nettrace_wrap("_ZN4test4skipEv", (void *)impl_fail);
    void *other = nettrace_wrap("_ZN2nn2os5SleepEv", (void *)impl_fail);
    void *again = nettrace_wrap("_ZN4test4regsEmmmmmmmmdddddddd", (void *)impl_regs);
    nettrace_loaded();
    CHECK(regs != (void *)impl_regs && half != (void *)impl_half && big != (void *)impl_big && big2 != (void *)impl_big && answer != (void *)impl_answer && fail != (void *)impl_fail,
          "traced and answered imports are bound to slots");
    CHECK(skip == (void *)impl_fail && other == (void *)impl_fail, "an import the list leaves out stays bound to its implementation");
    CHECK(again == regs, "the same import and implementation share one slot");

    uint64_t x[9] = {1, 2, 3, 4, 5, 6, 7, 8, 0}, out[4];
    double d[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    uint64_t want_lo = 1 + 4 + 9 + 16 + 25 + 36 + 49 + 64, want_hi = 1 + 4 + 9 + 16 + 25 + 36 + 49 + 64;

    g_fp = 0; memset(out, 0xff, sizeof out);
    call_guest(x, d, g_hi, regs, out);
    CHECK(out[0] == want_lo && out[1] == want_hi, "x0-x7 and d0-d7 reach the implementation through the switch, x0 / x1 come back");
    CHECK(g_fp && !dm_guest_as_contains(g_fp), "the implementation ran on the host stack");
    CHECK(out[3] == 0, "x19-x28 and d8-d15 survive a switched call");

    g_fp = 0; memset(out, 0xff, sizeof out);
    call_guest(x, d, 0, regs, out);
    CHECK(out[0] == want_lo && out[1] == want_hi && out[3] == 0, "the same off the guest stack");

    double hd[8] = {5};
    memset(out, 0xff, sizeof out);
    call_guest(x, hd, g_hi, half, out);
    double h; memcpy(&h, &out[2], 8);
    CHECK(h == 2.5, "d0 comes back (an entry for another mode leaves the implementation in place)");

    big_t res; memset(&res, 0xee, sizeof res);
    uint64_t xb[9] = {40, 0, 0, 0, 0, 0, 0, 0, (uintptr_t)&res};
    int ran = g_ran;
    call_guest(xb, d, g_hi, big, out);
    CHECK(g_ran == ran && !res.v[0] && !res.v[1] && !res.v[2] && !res.v[3] && out[3] == 0, "an entry writes the x8 result (arg 8) without the implementation");

    memset(&res, 0xee, sizeof res);
    call_guest(xb, d, g_hi, big2, out);
    CHECK(g_ran == ran + 1 && res.v[0] == 40 && res.v[3] == 43 && out[3] == 0, "x8 reaches an implementation that returns a large struct");

    uint8_t flag = 0; int32_t count = 0;
    uint64_t xa[9] = {(uintptr_t)&flag, (uintptr_t)&count};
    ran = g_ran; memset(out, 0xff, sizeof out);
    call_guest(xa, d, g_hi, answer, out);
    CHECK(g_ran == ran && (uint32_t)out[0] == 4660 && out[1] == 0 && out[2] == 0 && flag == 1 && count == -5 && out[3] == 0,
          "an answered call returns the entry's result and outputs, and never runs the implementation");
    call_guest(xa, d, 0, answer, out);
    CHECK(g_ran == ran && (uint32_t)out[0] == 4660, "answered off the guest stack too");

    call_guest(x, d, g_hi, fail, out);
    call_guest(x, d, g_hi, fail, out);
    CHECK((uint32_t)out[0] == 0x2A2, "a call without an entry returns the implementation's result");

    fflush(stderr); dup2(saved, 2); close(saved); close(fds[1]);
    static char log[65536]; ssize_t n, got = 0;
    while ((n = read(fds[0], log + got, sizeof log - 1 - (size_t)got)) > 0) got += n;
    close(fds[0]); log[got] = 0;
    char *u = strstr(log, "unanswered: _ZN2nn3ldn4testEv -> 0x2a2");
    CHECK(u && !strstr(u + 1, "unanswered:"), "a failed network call without an entry logs one unanswered line");
    CHECK(!strstr(log, "unanswered: _ZN4test"), "only the network services are reported unanswered");
    CHECK(strstr(log, "trace: _ZN4test6answerEPbPi answered by the local play table nt1") != NULL, "the trace says which calls the table answered");
    CHECK(strstr(log, "trace: 6 imports traced or answered") != NULL, "the binding count is logged once loading ends");
    unlink(path);
    if (fails) fputs(log, stderr);

    printf("trace and local play slots: %d/%d checks %s\n", checks - fails, checks, fails ? "✗" : "✓");
    return fails != 0;
}
