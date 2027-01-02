// Exercise the software keyboard's argument layout, text conversion and inline state transitions.
#include "../hle.h"
#include <mach-o/getsect.h>
#include <stdio.h>

Result swkbd_show(void *out, const void *arg, int (*input)(const char *, const char *, const char *, const char *, int, int, char *, int));
static const char *front_reply; static char front_init[256]; static int front_calls, front_min, held, held_wrong;
void dm_input_hold(int on) { held += on ? 1 : -1; }   // hle_hid.c: the input box keeps the game from the controllers (t_hid tests what the game reads)
void *front_metal_layer(void) { return &held; }
int front_text_input(const char *t, const char *s, const char *g, const char *i, int min, int m, char *o, int c) {
    (void)t; (void)s; (void)g; (void)m;
    ++front_calls; held_wrong += held != 1; front_min = min; snprintf(front_init, sizeof front_init, "%s", i ? i : "");
    if (!front_reply) return -1;
    snprintf(o, (size_t)c, "%s", front_reply);
    return 1;
}

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("  ✗ "); printf(__VA_ARGS__); printf("\n"); } } while (0)

extern const struct mach_header_64 _mh_execute_header;
static void *inline_hook(const char *name) {
    unsigned long bytes = 0;
    const hle_force_ent *entries = (const hle_force_ent *)getsectiondata(&_mh_execute_header, "__DATA", "swforce", &bytes);
    for (size_t i = 0; entries && i < bytes / sizeof *entries; ++i) {
        if (!strcmp(entries[i].name, name)) return entries[i].fn;
    }
    return NULL;
}

typedef struct { uint16_t str[502]; int32_t length; } inline_enter_arg;
static int inline_enters;
static void inline_enter(const inline_enter_arg *arg) {
    ++inline_enters;
    CHECK(arg->length == 3 && arg->str[0] == 'K' && arg->str[1] == 'b' && arg->str[2] == 'd', "inline keyboard text differs");
}
// Changed-string calls as GRID Autosport reads them: the text inline, the length at +0x3ec and the cursor at +0x3f8
typedef struct { uint16_t str[502]; int32_t length, dic_start, dic_end, cursor; } inline_changed_arg;
static int inline_changes, inline_finished;
static inline_changed_arg inline_changed_seen[4];
static void inline_changed(const inline_changed_arg *arg) { if (inline_changes < 4) inline_changed_seen[inline_changes] = *arg; ++inline_changes; }
static void inline_on_finished(void) { ++inline_finished; }

typedef struct { void *user_data; } mkb_cb_arg_t;
static int mkb_init_calls, mkb_confirm_calls, mkb_cancel_calls;
static void *mkb_init_ud, *mkb_confirm_ud, *mkb_cancel_ud;
static void mkb_on_init(const mkb_cb_arg_t *a) { ++mkb_init_calls; mkb_init_ud = a ? a->user_data : NULL; }
static void mkb_on_confirm(const mkb_cb_arg_t *a) { ++mkb_confirm_calls; mkb_confirm_ud = a ? a->user_data : NULL; }
static void mkb_on_cancel(const mkb_cb_arg_t *a) { ++mkb_cancel_calls; mkb_cancel_ud = a ? a->user_data : NULL; }

static int sdk_major = 16;
static size_t sdk_workbuf_offset = 0;
int dm_sdk_major(void) { return sdk_major; }
size_t dm_sdk_swkbd_workbuf_offset(void) { return sdk_workbuf_offset; }

// Input stub: record the arguments received and return as configured
static const char *g_reply; static int g_ret, g_called; static char g_title[256], g_sub[256], g_guide[256], g_init[256]; static int g_min, g_max;
static int stub(const char *t, const char *s, const char *g, const char *i, int min, int m, char *o, int c) {
    g_called++; snprintf(g_title, sizeof g_title, "%s", t); snprintf(g_sub, sizeof g_sub, "%s", s); snprintf(g_guide, sizeof g_guide, "%s", g); snprintf(g_init, sizeof g_init, "%s", i); g_min = min; g_max = m;
    if (g_ret > 0) snprintf(o, c, "%s", g_reply);
    return g_ret;
}

static const char *esc(const char *s) {   // bytes past ASCII as \xNN, for a failed check's message
    static char o[1100]; char *p = o; *p = 0;
    for (; *s; s++) p += (uint8_t)*s < 0x80 ? snprintf(p, 5, "%c", *s) : snprintf(p, 5, "\\x%02X", (uint8_t)*s);
    return o;
}

static uint8_t arg[0x580], work[0x1000], sbuf[0x7d4];   // ShowKeyboardArg through SDK 18 (+0x518) and a hypothetical future offset (+0x560)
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
    CHECK(g_min == 0 && g_max == 16, "limits min=%d max=%d expected 0, 16", g_min, g_max);

    printf("1b ShowKeyboardArg minimum length is forwarded to the front end (negative clamps to 0)\n");
    mkarg(1, 16, hero, 4); int32_t minlen = 3; memcpy(arg + 0x3b0, &minlen, 4); g_ret = 1; g_reply = "Hero";
    r = swkbd_show(&str, arg, stub);
    CHECK(r == 0 && g_min == 3, "minlen 3 forwarded as %d", g_min);
    mkarg(1, 16, hero, 4); minlen = -2; memcpy(arg + 0x3b0, &minlen, 4); g_ret = 1; g_reply = "Hero";
    r = swkbd_show(&str, arg, stub);
    CHECK(r == 0 && g_min == 0, "negative minlen forwarded as %d, expected 0", g_min);

    printf("1c a text cut inside a surrogate pair reaches the front end as valid UTF-8 (U+FFFD for the half)\n");
    static const uint16_t cut_init[] = {'A', 'b', 0xD83D}, cut_sub[] = {0xDE00, 'x', 0}, cut_guide[] = {'a', 0xD83D, 'b', 0xD83D, 0xDE00, 0xD83D, 0xD83D, 0xDE00, 0};
    mkarg(1, 16, cut_init, 3); g_ret = 1; g_reply = "Hero";
    for (int i = 0; i < 65; i++) { uint16_t u = i < 64 ? 'n' : 0xD83D; memcpy(arg + 0x24 + i * 2, &u, 2); }   // the title fills its field, whose last unit starts a pair
    memcpy(arg + 0xa6, cut_sub, sizeof cut_sub); memcpy(arg + 0x1a8, cut_guide, sizeof cut_guide);
    r = swkbd_show(&str, arg, stub);
    CHECK(r == 0 && strspn(g_title, "n") == 64 && !strcmp(g_title + 64, "\xEF\xBF\xBD"), "a title cut at its field's end decoded as '%s'", esc(g_title));
    CHECK(!strcmp(g_sub, "\xEF\xBF\xBDx"), "a subtitle that starts with a second half decoded as '%s'", esc(g_sub));
    CHECK(!strcmp(g_guide, "a\xEF\xBF\xBD" "b\xF0\x9F\x98\x80\xEF\xBF\xBD\xF0\x9F\x98\x80"), "a guide text with lone halves between whole pairs decoded as '%s'", esc(g_guide));
    CHECK(!strcmp(g_init, "Ab\xEF\xBF\xBD"), "an initial text cut after a first half decoded as '%s'", esc(g_init));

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

    printf("9 SDK 1 keyboard uses the work buffer at +0x3e0\n");
    sdk_major = 1;
    mkarg(1, 10, hero, 4);
    memcpy(arg + 0x3e0, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x400, 0x55, sizeof(uint8_t *));   // poison newer slots to ensure they are not read
    memset(arg + 0x4d0, 0x55, sizeof(uint8_t *));
    g_ret = 1; g_reply = "Ray";
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w9[] = {'R', 'a', 'y', 0};
    CHECK(!strcmp(g_init, "Hero"), "SDK 1 initial text decoded as '%s', expected Hero", g_init);
    CHECK(r == 0 && bytes_eq(w9, sizeof w9), "SDK 1 UTF-8 write-back bytes differ");

    printf("10 SDK 18+ fallback uses +0x518 (issue #3546)\n");
    sdk_major = 19;   // Pokémon Friends' SDK 19.3.11: MakePreset clears 0x518 bytes, so +0x4d0 stays 0
    mkarg(1, 10, hero, 4);
    memcpy(arg + 0x518, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x4d0, 0, sizeof(uint8_t *));
    g_ret = 1; g_reply = "Carl";
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w10[] = {'C', 'a', 'r', 'l', 0};
    CHECK(!strcmp(g_init, "Hero"), "SDK 19 initial text decoded as '%s', expected Hero", g_init);
    CHECK(r == 0 && bytes_eq(w10, sizeof w10), "SDK 19 UTF-8 write-back bytes differ");

    printf("11 unknown SDK (-1) and unverified boundaries (0, 2, 17) fail closed without reading past an older struct\n");
    uint8_t *small_arg = calloc(1, 0x3e0);   // exact minimal size up to SDK 1's workBuf: ASan catches any read at +0x3e0/+0x400/+0x4d0/+0x518
    if (!small_arg) return 1;
    int unk_sdks[] = {-1, 0, 2, 17};
    for (size_t i = 0; i < sizeof unk_sdks / sizeof *unk_sdks; i++) {
        sdk_major = unk_sdks[i];
        mkarg(1, 10, hero, 4);
        memcpy(small_arg, arg, 0x3e0);
        g_ret = 1; g_reply = "Safe";
        r = swkbd_show(&str, small_arg, stub);
        static const uint8_t w11[] = {'S', 'a', 'f', 'e', 0};
        CHECK(g_init[0] == 0, "SDK %d should skip initial text when layout is unknown, got '%s'", sdk_major, g_init);
        CHECK(r == 0 && bytes_eq(w11, sizeof w11), "SDK %d write-back bytes differ", sdk_major);
    }
    free(small_arg);

    printf("12 SDK-decoded offset takes precedence even when SDK version is unknown or layout grows\n");
    sdk_major = -1;
    sdk_workbuf_offset = 0x560;
    mkarg(1, 10, hero, 4);
    memcpy(arg + 0x560, arg + 0x4d0, sizeof(uint8_t *));
    memset(arg + 0x4d0, 0, sizeof(uint8_t *));
    g_ret = 1; g_reply = "Decoded";
    r = swkbd_show(&str, arg, stub);
    static const uint8_t w12[] = {'D', 'e', 'c', 'o', 'd', 'e', 'd', 0};
    CHECK(!strcmp(g_init, "Hero"), "decoded +0x560 initial text decoded as '%s', expected Hero", g_init);
    CHECK(r == 0 && bytes_eq(w12, sizeof w12), "decoded +0x560 write-back bytes differ");
    sdk_workbuf_offset = 0;

    printf("13 inline keyboard shows before delivering text and returning to ready\n");
    unsigned (*init)(void *, void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard10InitializeEPv");
    void (*set_enter)(void *, void (*)(const inline_enter_arg *)) = inline_hook("_ZN2nn5swkbd14InlineKeyboard23SetDecidedEnterCallbackEPFvPKNS0_15DecidedEnterArgEE");
    void (*appear)(void *, const void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard6AppearERKNS0_9AppearArgE");
    int (*calc)(void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard4CalcEv");
    void (*finalize)(void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard8FinalizeEv");
    CHECK(init && set_enter && appear && calc && finalize, "inline keyboard hooks are missing");
    if (!init || !set_enter || !appear || !calc || !finalize) return 1;
    char keyboard;
    init(&keyboard, NULL);
    set_enter(&keyboard, inline_enter);
    CHECK(calc(&keyboard) == 1, "inline keyboard did not initialize to ready");
    setenv("DM_KBD", "Kbd", 1);
    appear(&keyboard, NULL);
    CHECK(calc(&keyboard) == 3 && inline_enters == 0, "first Calc must report shown before accepting text");
    CHECK(calc(&keyboard) == 1 && inline_enters == 1, "second Calc must accept text and return to ready");
    CHECK(calc(&keyboard) == 1 && inline_enters == 1, "inline keyboard must deliver the text once");
    finalize(&keyboard);

    printf("14 Appear is answered with the starting text, cleared on close/Disappear/Initialize/Finalize, and passed to front_text_input\n");
    void (*set_changed)(void *, void (*)(const inline_changed_arg *)) = inline_hook("_ZN2nn5swkbd14InlineKeyboard24SetChangedStringCallbackEPFvPKNS0_16ChangedStringArgEE");
    void (*set_finished)(void *, void (*)(void)) = inline_hook("_ZN2nn5swkbd14InlineKeyboard27SetFinishedKeyboardCallbackEPFvvE");
    void (*set_text)(void *, const void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard12SetInputTextERKNS0_9InputTextE");
    void (*disappear)(void *) = inline_hook("_ZN2nn5swkbd14InlineKeyboard9DisappearEv");
    CHECK(set_changed && set_finished && set_text && disappear, "inline keyboard changed-string / finished / SetInputText / Disappear hooks are missing");
    if (!set_changed || !set_finished || !set_text || !disappear) return 1;
    inline_enters = 0; inline_changes = 0; inline_finished = 0;
    init(&keyboard, NULL);
    set_enter(&keyboard, inline_enter);
    set_changed(&keyboard, inline_changed);
    set_finished(&keyboard, inline_on_finished);
    calc(&keyboard);
    appear(&keyboard, NULL);   // no SetInputText: GRID Autosport v0 opens an empty name this way
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 0 && inline_changed_seen[0].cursor == 0, "Appear's answer must be an empty changed-string call on the shown Calc");
    CHECK(calc(&keyboard) == 1 && inline_changes == 2 && inline_changed_seen[1].length == 3 && inline_changed_seen[1].cursor == 3 && inline_enters == 1, "the typed text must follow in a second changed-string call");
    CHECK(calc(&keyboard) == 1 && inline_changes == 2, "Appear must be answered once");
    static const uint16_t hi[502] = {'H', 'i', 0};   // an InputText: the text inline
    inline_changes = 0;
    set_text(&keyboard, hi);
    appear(&keyboard, NULL);
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 2 && inline_changed_seen[0].cursor == 2 && inline_changed_seen[0].str[0] == 'H' && inline_changed_seen[0].str[1] == 'i', "Appear's answer must hold the text SetInputText set");
    CHECK(calc(&keyboard) == 1 && inline_changes == 2, "second Calc must finish the prompt");
    inline_changes = 0;
    appear(&keyboard, NULL);   // same resident keyboard, next prompt without SetInputText
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 0, "closing a prompt must clear the previous SetInputText");
    calc(&keyboard);
    inline_changes = 0; inline_finished = 0;
    set_text(&keyboard, hi);
    appear(&keyboard, NULL);
    disappear(&keyboard);
    CHECK(calc(&keyboard) == 1 && inline_finished == 1 && inline_changes == 0, "Disappear before Calc must suppress Appear's echo");
    appear(&keyboard, NULL);
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 0, "Disappear must clear the text SetInputText set");
    calc(&keyboard);
    set_text(&keyboard, hi);
    init(&keyboard, NULL); inline_changes = 0;
    appear(&keyboard, NULL);
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 0, "Initialize must clear the text SetInputText set");
    calc(&keyboard);
    set_text(&keyboard, hi);
    finalize(&keyboard);
    char keyboard2;
    set_enter(&keyboard2, inline_enter); set_changed(&keyboard2, inline_changed); inline_changes = 0;
    appear(&keyboard2, NULL);   // reuses freed slot without calling Initialize first
    CHECK(calc(&keyboard2) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 0, "Finalize must clear the slot's SetInputText");
    calc(&keyboard2);
    finalize(&keyboard2);
    unsetenv("DM_KBD");
    init(&keyboard, NULL); set_enter(&keyboard, inline_enter); set_changed(&keyboard, inline_changed);
    calc(&keyboard);
    front_reply = "Kbd"; front_calls = 0; front_init[0] = 0; inline_changes = 0;
    set_text(&keyboard, hi);
    appear(&keyboard, NULL);
    CHECK(calc(&keyboard) == 3 && inline_changes == 1 && inline_changed_seen[0].length == 2, "shown Calc must echo SetInputText before front_text_input");
    CHECK(calc(&keyboard) == 1 && front_calls == 1 && front_min == 0 && !strcmp(front_init, "Hi"), "front_text_input must receive SetInputText as its initial text with min 0");
    front_calls = 0; front_init[0] = 0; inline_changes = 0;
    appear(&keyboard, NULL);
    calc(&keyboard);
    CHECK(calc(&keyboard) == 1 && front_calls == 1 && front_init[0] == 0, "front_text_input must start empty on the next Appear without SetInputText");
    CHECK(!held_wrong && !held, "the input box must hold the game's input while it is up, and only then");
    front_reply = NULL;
    finalize(&keyboard);

    // ModelessKeyboard + nn::imf (Switch 2 / SDK 21+, Monster Hunter Wilds)
    typedef void (*mkb_cb_t)(const mkb_cb_arg_t *);
    typedef struct { uint8_t type, _pad[7]; int32_t sel_start, sel_end, text_start, text_end, comp_start, comp_end; } imf_msg;
    unsigned (*mkb_init)(void *, void *, size_t) = (unsigned (*)(void *, void *, size_t))inline_hook("_ZN2nn5swkbd16ModelessKeyboard10InitializeEPvm");
    void (*mkb_fin)(void *) = (void (*)(void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard8FinalizeEv");
    void (*mkb_set_init)(void *, mkb_cb_t, void *) = (void (*)(void *, mkb_cb_t, void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard22SetInitializedCallbackEPFvPKNS0_14InitializedArgEEPv");
    void (*mkb_set_confirm)(void *, mkb_cb_t, void *) = (void (*)(void *, mkb_cb_t, void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard25SetEntryConfirmedCallbackEPFvPKNS0_17EntryConfirmedArgEEPv");
    void (*mkb_set_cancel)(void *, mkb_cb_t, void *) = (void (*)(void *, mkb_cb_t, void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard24SetEntryCanceledCallbackEPFvPKNS0_16EntryCanceledArgEEPv");
    unsigned (*mkb_appear)(void *, const void *) = (unsigned (*)(void *, const void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard6AppearERKNS0_19ModelessKeyboardArgE");
    int (*mkb_calc)(void *) = (int (*)(void *))inline_hook("_ZN2nn5swkbd16ModelessKeyboard4CalcEv");
    void (*imf_create)(uint64_t *, const void *, void *, size_t) = (void (*)(uint64_t *, const void *, void *, size_t))inline_hook("_ZN2nn3imf13CreateSessionEPNS0_13SessionHandleERKNS0_9ServiceIdEPvm");
    void (*imf_delete)(const uint64_t *) = (void (*)(const uint64_t *))inline_hook("_ZN2nn3imf13DeleteSessionERKNS0_13SessionHandleE");
    unsigned (*imf_read_msg)(void *, const uint64_t *) = (unsigned (*)(void *, const uint64_t *))inline_hook("_ZN2nn3imf11ReadMessageEPNS0_7MessageERKNS0_13SessionHandleE");
    int (*imf_read_text)(char *, int, const uint64_t *) = (int (*)(char *, int, const uint64_t *))inline_hook("_ZN2nn3imf8ReadTextEPciRKNS0_13SessionHandleE");
    int (*imf_write_text)(const uint64_t *, const char *, int) = (int (*)(const uint64_t *, const char *, int))inline_hook("_ZN2nn3imf9WriteTextERKNS0_13SessionHandleEPKci");
    CHECK(mkb_init && mkb_fin && mkb_set_init && mkb_set_confirm && mkb_set_cancel && mkb_appear && mkb_calc && imf_create && imf_delete && imf_read_msg && imf_read_text && imf_write_text,
          "ModelessKeyboard and nn::imf hooks must be registered");
    void *mkb_obj = NULL; char mkb_work[0x1f0] = {0}; uint64_t imf_h = 0; char imf_work[64] = {0};
    int ud_tag = 42;
    setenv("DM_KBD", "Hunter", 1);
    CHECK(mkb_init(&mkb_obj, mkb_work, sizeof mkb_work) == 1 && mkb_obj == mkb_work, "ModelessKeyboard::Initialize must succeed and store work pointer");
    mkb_set_init(&mkb_obj, mkb_on_init, &ud_tag);
    mkb_set_confirm(&mkb_obj, mkb_on_confirm, &ud_tag);
    mkb_set_cancel(&mkb_obj, mkb_on_cancel, &ud_tag);
    CHECK(mkb_calc(&mkb_obj) == 4 && mkb_init_calls == 1 && mkb_init_ud == &ud_tag, "first Calc after Initialize must invoke Initialized callback with userData and reach state 4");
    imf_create(&imf_h, NULL, imf_work, sizeof imf_work);
    CHECK(imf_h != 0, "imf::CreateSession must allocate a non-zero handle");
    CHECK(mkb_appear(&mkb_obj, NULL) == 1, "ModelessKeyboard::Appear must succeed from state 4");
    CHECK(mkb_calc(&mkb_obj) == 2, "Calc after Appear must enter shown state 2 and enqueue RequestText");
    imf_msg msg = {0};
    CHECK(imf_read_msg(&msg, &imf_h) == 1 && msg.type == 3, "ReadMessage must yield RequestText (3)");
    CHECK(imf_write_text(&imf_h, "Old", 3) == 3, "WriteText must record initial text");
    CHECK(mkb_calc(&mkb_obj) == 2, "Calc after WriteText must ask for input and enqueue ReplaceText");
    CHECK(imf_read_msg(&msg, &imf_h) == 1 && msg.type == 2 && msg.sel_start == 0 && msg.sel_end == 3, "UpdateSelection (2) must select old text before replace");
    CHECK(imf_read_msg(&msg, &imf_h) == 1 && msg.type == 4 && msg.text_start == 0 && msg.text_end == 6, "ReplaceText (4) must carry new UTF-8 length");
    char imf_out[32] = {0};
    CHECK(imf_read_text(imf_out, sizeof imf_out, &imf_h) == 6 && !strcmp(imf_out, "Hunter"), "ReadText must deliver the entered UTF-8 string");
    CHECK(mkb_calc(&mkb_obj) == 4 && mkb_confirm_calls == 1 && mkb_confirm_ud == &ud_tag, "Calc after ReadText must invoke EntryConfirmed with userData and return state 4");
    unsetenv("DM_KBD");
    front_reply = NULL;
    CHECK(mkb_appear(&mkb_obj, NULL) == 1, "second Appear must succeed from state 4");
    CHECK(mkb_calc(&mkb_obj) == 2, "second Appear must enter state 2");
    CHECK(imf_read_msg(&msg, &imf_h) == 1 && msg.type == 3, "second Appear must enqueue RequestText");
    CHECK(imf_write_text(&imf_h, "", 0) == 0, "empty WriteText must mark initial text received");
    CHECK(mkb_calc(&mkb_obj) == 4 && mkb_cancel_calls == 1 && mkb_cancel_ud == &ud_tag, "cancelled prompt must invoke EntryCanceled with userData and return state 4");
    imf_delete(&imf_h);
    mkb_fin(&mkb_obj);

    printf("%s: %d/%d\n", fails ? "FAILED" : "all passed", checks - fails, checks);
    return fails != 0;
}
