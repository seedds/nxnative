// swkbd unit test (takes seconds): lay out a ShowKeyboardArg by hand following the SDK layout, have swkbd_show write back the String, and all expected bytes are computed by hand.
// Build and run: cd dm/host/tests && clang -O1 -I.. -o /tmp/t_swkbd t_swkbd.c ../hle_swkbd.c && /tmp/t_swkbd
#include "../hle.h"
#include <stdio.h>

Result swkbd_show(void *out, const void *arg, int (*input)(const char *, const char *, const char *, const char *, int, char *, int));
int front_text_input(const char *t, const char *s, const char *g, const char *i, int m, char *o, int c) { (void)t; (void)s; (void)g; (void)i; (void)m; (void)o; (void)c; return -1; }

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("  ✗ "); printf(__VA_ARGS__); printf("\n"); } } while (0)

static int sdk_major = 16;
int dm_sdk_major(void) { return sdk_major; }

// Input stub: record the arguments received and return as configured
static const char *g_reply; static int g_ret, g_called; static char g_title[256], g_init[256]; static int g_max;
static int stub(const char *t, const char *s, const char *g, const char *i, int m, char *o, int c) {
    (void)s; (void)g; g_called++; snprintf(g_title, sizeof g_title, "%s", t); snprintf(g_init, sizeof g_init, "%s", i); g_max = m;
    if (g_ret > 0) snprintf(o, c, "%s", g_reply);
    return g_ret;
}

static uint8_t arg[0x520], work[0x1000], sbuf[0x7d4];   // ShowKeyboardArg up to SDK 18's work buffer pointer at +0x518
static struct { uint8_t *p; uint64_t n; } str = {sbuf, sizeof sbuf};
static void mkarg(int utf8, int maxlen, const uint16_t *init, int ilen) {
    memset(arg, 0, sizeof arg); memset(work, 0, sizeof work); memset(sbuf, 0xAA, sizeof sbuf);
    str.n = sizeof sbuf;   // a fresh String per call, its capacity at +8 (the SDK only reads it)
    static const uint16_t title[] = {0x8D77, 0x540D, 0};                 // U+8D77 U+540D, the game's "Name your character" title
    memcpy(arg + 0x24, title, sizeof title);
    memcpy(arg + 0x3ac, &maxlen, 4); arg[0x3bd] = (uint8_t)utf8;
    int off = 0x14; memcpy(arg + 0x3c0, &off, 4); memcpy(arg + 0x3c4, &ilen, 4);   // the way SetInitialTextUtf8 writes it
    memcpy(work + off, init, (size_t)ilen * 2);
    uint8_t *w = work; memcpy(arg + 0x4d0, &w, 8);
    g_called = 0;
}
static int bytes_eq(const uint8_t *want, size_t n) {   // the first n bytes equal the expectation, and everything after to the end of the buffer is 0
    if (memcmp(sbuf, want, n)) return 0;
    for (size_t i = n; i < sizeof sbuf; i++) if (sbuf[i]) return 0;
    return 1;
}

void dm_applet_enter(const char *name) { (void)name; }   // hle_oe.c: ShowKeyboard holds the game out of focus; swkbd_show, tested here, does not
void dm_applet_leave(void) {}
void guest_clock_freeze_for(int reason, int on) { (void)reason; (void)on; }   // the real implementation is in hle_os.c; the unit test does not care about the clock
int main(void) {
    unsetenv("DM_KBD");
    static const uint16_t hero[] = {'H', 'e', 'r', 'o'};

    printf("1 OK, UTF-8 output (what the game actually uses)\n");
    mkarg(1, 16, hero, 4); g_ret = 1; g_reply = "Ünï\xE5\x90\x8D";   // reply with a CJK character (U+540D, UTF-8 escaped)
    Result r = swkbd_show(&str, arg, stub);
    static const uint8_t w1[] = {0xC3, 0x9C, 0x6E, 0xC3, 0xAF, 0xE5, 0x90, 0x8D, 0x00};   // U+00DC n U+00EF U+540D + terminating 0
    CHECK(r == 0, "Result %#x expected 0", r);
    CHECK(bytes_eq(w1, sizeof w1), "UTF-8 write-back bytes differ");
    CHECK(str.n == sizeof sbuf, "String byte count %llu changed, the SDK leaves the capacity", (unsigned long long)str.n);
    CHECK(!strcmp(g_title, "\xE8\xB5\xB7\xE5\x90\x8D"), "title decoded as '%s', expected U+8D77 U+540D", g_title);
    CHECK(!strcmp(g_init, "Hero"), "initial text decoded as '%s', expected Hero", g_init);
    CHECK(g_max == 16, "limit %d expected 16", g_max);

    printf("2 cancel → 0x29F, buffer untouched\n");
    mkarg(1, 16, hero, 4); g_ret = 0;
    r = swkbd_show(&str, arg, stub);
    CHECK(r == 0x29F, "Result %#x expected 0x29F", r);
    CHECK(sbuf[0] == 0xAA && sbuf[sizeof sbuf - 1] == 0xAA, "cancel changed the buffer");
    CHECK(str.n == sizeof sbuf, "cancel changed the String byte count");

    printf("3 no window (input returns -1) → treated as cancel 0x29F\n");
    mkarg(1, 16, hero, 4); g_ret = -1;
    CHECK(swkbd_show(&str, arg, stub) == 0x29F, "no window did not return cancel");

    printf("4 UTF-16 output (isUseUtf8 = 0)\n");
    mkarg(0, 16, hero, 0); g_ret = 1; g_reply = "A\xE5\x90\x8D";   // 'A' + U+540D (UTF-8 escaped)
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w4[] = {0x41, 0x00, 0x0D, 0x54, 0x00, 0x00};   // 'A' U+540D terminating 0 (little endian)
    CHECK(r == 0 && bytes_eq(w4, sizeof w4), "UTF-16 write-back bytes differ");
    CHECK(str.n == sizeof sbuf, "String byte count %llu changed, the SDK leaves the capacity", (unsigned long long)str.n);
    CHECK(g_init[0] == 0, "initial length 0 should give no initial text");

    printf("5 maximum length truncation (3 characters)\n");
    mkarg(1, 3, hero, 4); g_ret = 1; g_reply = "ABCDE";
    swkbd_show(&str, arg, stub);
    static const uint8_t w5[] = {'A', 'B', 'C', 0};
    CHECK(bytes_eq(w5, sizeof w5), "truncation result differs");
    CHECK(str.n == sizeof sbuf, "String byte count %llu changed, the SDK leaves the capacity", (unsigned long long)str.n);

    printf("6 truncation does not split a surrogate pair (limit 2 units, a + U+1F600 needs 3 units)\n");
    mkarg(1, 2, hero, 4); g_ret = 1; g_reply = "a\xF0\x9F\x98\x80";
    swkbd_show(&str, arg, stub);
    static const uint8_t w6[] = {'a', 0};
    CHECK(bytes_eq(w6, sizeof w6), "surrogate pair split or not truncated");

    printf("7 DM_KBD gives the text directly: input box not called\n");
    setenv("DM_KBD", "Kbd", 1);
    mkarg(1, 16, hero, 4); g_ret = 0;
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w7[] = {'K', 'b', 'd', 0};
    CHECK(r == 0 && bytes_eq(w7, sizeof w7) && g_called == 0, "DM_KBD path differs (input box called %d times)", g_called);
    unsetenv("DM_KBD");

    printf("8 SDK 4 keyboard uses the work buffer at +0x400\n");
    sdk_major = 4;
    mkarg(0, 16, hero, 4);
    memcpy(arg + 0x400, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x4d0, 0, sizeof(uint8_t *));
    g_ret = 1; g_reply = "World";
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w8[] = {'W', 0, 'o', 0, 'r', 0, 'l', 0, 'd', 0, 0, 0};
    CHECK(!strcmp(g_init, "Hero"), "SDK 4 initial text decoded as '%s', expected Hero", g_init);
    CHECK(r == 0 && bytes_eq(w8, sizeof w8), "SDK 4 UTF-16 write-back bytes differ");

    printf("9 SDK 18 and later keyboard uses the work buffer at +0x518 (issue #3546)\n");
    sdk_major = 19;   // Pokémon Friends' SDK 19.3.11: MakePreset clears 0x518 bytes, so +0x4d0 stays 0
    mkarg(1, 10, hero, 4);
    memcpy(arg + 0x518, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x4d0, 0, sizeof(uint8_t *));
    g_ret = 1; g_reply = "Carl";
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w9[] = {'C', 'a', 'r', 'l', 0};
    CHECK(!strcmp(g_init, "Hero"), "SDK 19 initial text decoded as '%s', expected Hero", g_init);
    CHECK(r == 0 && bytes_eq(w9, sizeof w9), "SDK 19 UTF-8 write-back bytes differ");
    sdk_major = 17;   // the last SDK this host keeps at +0x4d0 (which SDK from 12 to 18 moved it is not known)
    mkarg(1, 10, hero, 4);
    r = swkbd_show(&str, arg, stub);
    CHECK(!strcmp(g_init, "Hero"), "SDK 17 initial text decoded as '%s', expected Hero from +0x4d0", g_init);
    sdk_major = 0;    // no SDK version string: the newer SDKs' side, as dm_sdk_major's red line says
    mkarg(1, 10, hero, 4);
    memcpy(arg + 0x518, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x4d0, 0, sizeof(uint8_t *));
    r = swkbd_show(&str, arg, stub);
    CHECK(!strcmp(g_init, "Hero"), "unknown SDK initial text decoded as '%s', expected Hero from +0x518", g_init);

    printf("%s: %d/%d\n", fails ? "FAILED" : "all passed", checks - fails, checks);
    return fails != 0;
}
