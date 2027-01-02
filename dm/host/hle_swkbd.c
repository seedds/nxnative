// swkbd software keyboard (system applet) → host native input box. MakePreset / SetInitialTextUtf8 / GetRequired*Size are left to run as is in the SDK,
// here we only read the ShowKeyboardArg they write and write back String per the output convention of the real swkbd applet.
// Layout sources (offsets in the sdk image the host was first written against, Diablo II: Resurrected's, SDK 11.4.3):
//   ShowKeyboard 0x3a6770 moves KeyboardConfig field by field into the applet arguments: +0x24 title u16[65], +0xa6 subtitle u16[129], +0x1a8 hint u16[257],
//     +0x3ac maximum length, +0x3b0 minimum length, +0x3bd isUseUtf8, +0x3c0 offset of the initial text within the work buffer, +0x3c4 UTF-16 length of the initial text;
//     work buffer pointer / size at +0x4d0 / +0x4d8 (handed to the applet together with CreateLargeStorage)
//   Across Nintendo SDKs, KeyboardConfig grew while the fields up to +0x3c4 stayed put; ShowKeyboardArg.workBuf moved:
//     +0x3e0 on SDK 1 (Rayman Legends 1.3.1),
//     +0x400 on SDK 3–5 (Manual Samuel 3.5.3, Mario Kart 8 Deluxe 4.4.0, Minecraft 4.4.1, OKAMI HD 4.5.0, Cuphead 5.5.0),
//     +0x4d0 on SDK 6–16 (Fire Emblem: Three Houses 6.5.0 through Super Mario Bros. Wonder 16.2.12),
//     +0x518 on SDK 18–22 (issue #3546: LEGO Voyagers 18.3.2, Kirby and the Forgotten Land Switch 2 19.3.7, Pokémon Friends 19.3.11, LOLLIPOP CHAINSAW RePOP 20.5.17, Ocarina of Time Switch 2 22.2.8).
//   At run time dm_sdk_swkbd_workbuf_offset() decodes the offset straight from the mapped SDK's SetInitialText(Utf8); the verified SDK-version table is the fallback, and an
//   unrecognized SDK (0, or an unverified boundary such as 2 or 17) fails closed and skips initial text rather than reading past an older ShowKeyboardArg.
//   SetInitialTextUtf8 0x3a74c0: UTF-8 → UTF-16 written to work buffer+offset (offset 0x14, at most 500 characters + terminating 0)
//   ReadCloseResultAndString 0x3a63f0: output storage = u32 CloseResult + text area; the text area is copied as is into String{+0 pointer, +8 capacity}, at most the capacity, which it only reads (Pikmin 4: sdk+0x39b7d0)
//   ShowKeyboard wrap-up 0x3a6acc: CloseResult == 0 (OK) → Result 0, otherwise (cancel) → 0x29F; GetRequiredStringBufferSize = 0x7D4
// A game that sets isUseUtf8 = 1 after MakePreset reads the result back as a C string; UTF-16 output is supported as well per the original convention.
// No window and DM_KBD unset: return as cancel (no popup, no hang). DM_KBD="text": no popup, return that text directly as OK (windowless testing / lockstep comparison).
#include "hle.h"
#include <stddef.h>
#include <unistd.h>
#include "front.h"
#include "dm_input.h"

enum { ARG_HEADER = 0x24, ARG_SUB = 0xa6, ARG_GUIDE = 0x1a8, ARG_MAXLEN = 0x3ac, ARG_MINLEN = 0x3b0, ARG_UTF8 = 0x3bd,
       ARG_INIT_OFF = 0x3c0, ARG_INIT_LEN = 0x3c4,
       ARG_WORKBUF_SDK1 = 0x3e0, ARG_WORKBUF_SDK3_5 = 0x400, ARG_WORKBUF = 0x4d0, ARG_WORKBUF_SDK18 = 0x518,
       HEADER_N = 65, SUB_N = 129, GUIDE_N = 257 };
#define SWKBD_RESULT_CANCELED 0x29Fu   // swkbd module 159 / description 1: the constant the SDK returns when CloseResult != 0

// UTF-16 (at most n units, stops at 0) → UTF-8, written to out (cap includes the terminating 0), returns the number of bytes written. Half a surrogate pair (a game cut its text
// inside an emoji) becomes U+FFFD: encoded as it is, it is not valid UTF-8, a front end's NSString of the text is nil, and AppKit raises on a nil title or field text, which ended the game
size_t swkbd_u16_to_u8(const uint16_t *s, size_t n, char *out, size_t cap) {
    size_t o = 0;
    for (size_t i = 0; i < n && s[i]; i++) {
        uint32_t c = s[i];
        if (c >= 0xD800 && c < 0xDC00 && i + 1 < n && s[i + 1] >= 0xDC00 && s[i + 1] < 0xE000) c = 0x10000 + ((c - 0xD800) << 10) + (s[++i] - 0xDC00);
        else if (c >= 0xD800 && c < 0xE000) c = 0xFFFD;
        char b[4]; int k = c < 0x80 ? (b[0] = (char)c, 1) : c < 0x800 ? (b[0] = (char)(0xC0 | c >> 6), b[1] = (char)(0x80 | (c & 63)), 2)
                 : c < 0x10000 ? (b[0] = (char)(0xE0 | c >> 12), b[1] = (char)(0x80 | (c >> 6 & 63)), b[2] = (char)(0x80 | (c & 63)), 3)
                 : (b[0] = (char)(0xF0 | c >> 18), b[1] = (char)(0x80 | (c >> 12 & 63)), b[2] = (char)(0x80 | (c >> 6 & 63)), b[3] = (char)(0x80 | (c & 63)), 4);
        if (o + k + 1 > cap) break;
        memcpy(out + o, b, k); o += k;
    }
    if (cap) out[o] = 0;
    return o;
}
// UTF-8 → UTF-16, at most max_units units (surrogate pairs are not split), written to out (cap units including the terminating 0), returns the unit count
size_t swkbd_u8_to_u16(const char *s, size_t max_units, uint16_t *out, size_t cap) {
    size_t o = 0; const uint8_t *p = (const uint8_t *)s;
    while (*p) {
        uint32_t c; int k = *p < 0x80 ? 1 : *p < 0xE0 ? 2 : *p < 0xF0 ? 3 : 4;
        c = k == 1 ? *p : k == 2 ? *p & 31 : k == 3 ? *p & 15 : *p & 7;
        for (int j = 1; j < k; j++) { if ((p[j] & 0xC0) != 0x80) { k = j; break; } c = c << 6 | (p[j] & 63); }
        size_t need = c >= 0x10000 ? 2 : 1;
        if (o + need > max_units || o + need + 1 > cap) break;
        if (need == 2) { c -= 0x10000; out[o++] = (uint16_t)(0xD800 | c >> 10); out[o++] = (uint16_t)(0xDC00 | (c & 0x3FF)); }
        else out[o++] = (uint16_t)c;
        p += k;
    }
    if (cap) out[o] = 0;
    return o;
}

// Core (called directly by unit tests): decode the display parameters from arg, get the user text through input (returns 1 OK / 0 cancel / -1 no window), write back out per the arg convention
// The game's offline character name rule (original image, judged byte by byte): 2–15 bytes, first and last must be a "letter", '-' and '_' at most one in total, the rest must be letters. The original game only accepts ASCII letters;
// hle_charname.c also lets bytes ≥0x80 through (Chinese names), so the rule becomes: English letters or Chinese characters, at most 15 UTF-8 bytes in total (3 bytes per Chinese character, at most 5).
// While the naming panel is open the front end blocks on the spot by this rule and writes the rule in the dialog. diag.c maintains this flag from UI messages.
int g_swkbd_name_panel;
int g_swkbd_numeric_max = -1;   // ≥0 = this input is a quantity box, value = upper limit (set by dm_textinput.c, read by the front end input box, set back to -1 after use)
int (*g_swkbd_unfilter)(void);   // registered by the host (dm_charname_unfilter in hle_charname.c; NULL in unit tests): keyboard requests from the naming panel bypass the game's ASCII typing filter
typedef int (*swkbd_input_fn)(const char *title, const char *sub, const char *guide, const char *initial, int min_chars, int max_chars, char *out, int out_cap);
static size_t swkbd_workbuf_offset(void) {
    size_t off = dm_sdk_swkbd_workbuf_offset();
    if (off) return off;
    int sdk = dm_sdk_major();
    if (sdk == 1) return ARG_WORKBUF_SDK1;
    if (sdk >= 3 && sdk <= 5) return ARG_WORKBUF_SDK3_5;
    if (sdk >= 6 && sdk <= 16) return ARG_WORKBUF;
    if (sdk >= 18) return ARG_WORKBUF_SDK18;
    return 0;   // fail closed: unknown SDK (-1) or unverified boundary (0, 2, 17) must not read past an older layout
}

Result swkbd_show(void *out, const void *arg_, swkbd_input_fn input) {
    const uint8_t *arg = arg_;
    char title[HEADER_N * 3 + 1], sub[SUB_N * 3 + 1], guide[GUIDE_N * 3 + 1], init[501 * 3 + 1] = "", text[1002 * 3 + 1];
    swkbd_u16_to_u8((const uint16_t *)(arg + ARG_HEADER), HEADER_N, title, sizeof title);
    swkbd_u16_to_u8((const uint16_t *)(arg + ARG_SUB), SUB_N, sub, sizeof sub);
    swkbd_u16_to_u8((const uint16_t *)(arg + ARG_GUIDE), GUIDE_N, guide, sizeof guide);
    int32_t maxlen, minlen, ilen, ioff; memcpy(&maxlen, arg + ARG_MAXLEN, 4); memcpy(&minlen, arg + ARG_MINLEN, 4); memcpy(&ilen, arg + ARG_INIT_LEN, 4); memcpy(&ioff, arg + ARG_INIT_OFF, 4);
    if (ilen > 0) {
        size_t work_offset = swkbd_workbuf_offset();
        if (work_offset) {
            const uint8_t *work; memcpy(&work, arg + work_offset, sizeof work);
            if (work) swkbd_u16_to_u8((const uint16_t *)(work + ioff), (size_t)ilen, init, sizeof init);
        } else {
            LOG("[RED] swkbd: cannot determine ShowKeyboardArg work-buffer offset (SDK %d); skipping initial text", dm_sdk_major());
        }
    }

    const char *script = getenv("DM_KBD");
    // The guest clock keeps running while the keyboard is up, as on the Switch: the applet blocks the calling thread and the game's other threads go on in real time. d2r-mobile froze it here
    // (monsters should not attack while the player typed), which left the threads that wait on the clock spinning: Octopath Traveler 0's sound stuttered and the input box lagged on an iPhone
    // (5,035 wakeups a second while the box was up, about 1,800 otherwise; 7,936 on the Mac with the box held 8 s). The iOS input box froze it a second time around its own wait (front_ios.m),
    // which kept the stutter until that went too. The inline keyboard below still freezes it: there the host's input box blocks a game that on hardware keeps running and steps by real time (Monster Hunter Rise)
    int r = script ? (snprintf(text, sizeof text, "%s", script), 1) : input(title, sub, guide, init, minlen > 0 ? minlen : 0, maxlen > 0 ? maxlen : 0, text, sizeof text);
    g_swkbd_numeric_max = -1;   // the numeric box mark applies to this one time only (set by dm_textinput.c before bringing up the keyboard)
    LOG("swkbd: title '%s' initial '%s' limit %d min %d → %s%s%s", title, init, maxlen, minlen,
        r > 0 ? "OK '" : r == 0 ? "cancel" : "no window, treated as cancel", r > 0 ? text : "", r > 0 ? "'" : "");
    if (r <= 0) return SWKBD_RESULT_CANCELED;
    if (g_swkbd_name_panel && g_swkbd_unfilter && g_swkbd_unfilter()) LOG("swkbd: naming panel -- turned off the game's ASCII input filter on the returned string (Chinese names allowed, see hle_charname.c)");

    uint8_t *buf; uint64_t cap; memcpy(&buf, (uint8_t *)out, 8); memcpy(&cap, (uint8_t *)out + 8, 8);
    if (!buf || !cap) return RES_OK;                         // same as the SDK: if String has no buffer, the text is not read
    memset(buf, 0, cap);
    uint16_t u16[1003]; size_t n = swkbd_u8_to_u16(text, maxlen > 0 ? (size_t)maxlen : 1002, u16, 1003);   // truncate to the character limit (counted in UTF-16 units)
    if (arg[ARG_UTF8]) swkbd_u16_to_u8(u16, n, (char *)buf, cap);   // String's +8 stays the game's capacity: ReadCloseResultAndString only reads it (Pikmin 4's sdk+0x39b81c)
    else memcpy(buf, u16, (n + 1) * 2 <= cap ? n * 2 : (cap / 2 - 1) * 2);
    return RES_OK;
}

// The front end's input box, for both keyboards. It is in front of the game: what a controller does while it is up is not the game's, neither now (its other threads read on) nor as
// presses once the box has closed. Without a window there is no box, and nothing is held
static int box_input(const char *title, const char *sub, const char *guide, const char *initial, int min_chars, int max_chars, char *out, int out_cap) {
    int box = front_metal_layer() != NULL;
    if (box) dm_input_hold(1);
    int r = front_text_input(title, sub, guide, initial, min_chars, max_chars, out, out_cap);
    if (box) dm_input_hold(0);
    return r;
}
HLE_FORCE("_ZN2nn5swkbd12ShowKeyboardEPNS0_6StringERKNS0_15ShowKeyboardArgE", "software keyboard applet → host native input box (DM_KBD gives the text directly)",
          Result, h_swkbd_Show, void *out, const void *arg) {
    DM_APPLET("software keyboard");
    return swkbd_show(out, arg, box_input);
}

// ---------- InlineKeyboard (Super Mario 3D World + Bowser's Fury) ----------
// On hardware Initialize starts a resident keyboard applet (swkbd::detail::InlineKeyboardImpl::Launch -> applet::CreateLibraryApplet); after that Calc collects its results every frame and calls the callbacks the game registered,
// Appear / Disappear / SetInputText / SetCursorPos send requests through applet storage, and GetImage takes the keyboard picture from shared memory. The host has no applet proxy: entering the save select after the character select, Initialize crashed on a null pointer in CreateLibraryApplet.
// Every entry that touches the applet is taken over here. Appear arms one request; Calc reports the shown state before asking for the text the way ShowKeyboard does
// (DM_KBD, else the front end's input box) and hands it to the game's changed-string and enter callbacks, or calls its cancel callback (no callbacks, no input box, or the player cancelled).
// No picture (GetImage reports none). Monster Hunter Rise names the hunter, the Palico and the Palamute through it; with every Appear counted as a cancel the name box stayed empty for good
// The constructor, GetRequiredWorkBufferSize / GetImageMemoryRequirement / GetRequiredStringBufferSize and InputText::Set are pure computations and keep running in the SDK
typedef void (*ikb_cb0)(void);
// fin_init / released: callbacks the applet makes from Calc once Initialize / UnsetUserWordInfo have finished (Monster Hunter Rise, SDK 11); the host makes them on the next Calc
// The arguments of the changed-string and enter callbacks, as the game reads them (Monster Hunter Rise's callbacks main+0x6fb3910 / main+0x6fb3afc): the text inline, then its length;
// the changed-string one adds three cursor positions. AppearArg: textMaxLength at +0x20 (as libnx's SwkbdAppearArg)
typedef struct { uint16_t str[502]; int32_t length, dic_start, dic_end, cursor; } ikb_str_arg;
_Static_assert(offsetof(ikb_str_arg, length) == 0x3ec && offsetof(ikb_str_arg, cursor) == 0x3f8, "swkbd ChangedStringArg / DecidedEnterArg");
typedef void (*ikb_cb1)(const ikb_str_arg *);
// state: what Calc returns (nn::swkbd::State as Monster Hunter Rise reads it at main+0x6fb3e6c: it finishes an entered name only when Calc returns 1 after a non-zero value):
// 0 until initialization has finished, 1 ready / hidden, 3 shown. The hook used to return nothing, leaving w0 as whatever the host last held
enum ikb_request { IKB_IDLE, IKB_SHOW, IKB_ASK };
static struct { const void *kb; ikb_cb0 cancel, fin_init, released, finished; ikb_cb1 enter, changed; enum ikb_request pending; int fin_init_due, released_due, finished_due, max_len, state; ikb_str_arg input_text; } g_ikb[4];   // finished: called on the Calc after Disappear (the keyboard has closed); input_text: what SetInputText set (cleared on Initialize, Disappear, Finalize and prompt close)
static pthread_mutex_t g_ikb_mu = PTHREAD_MUTEX_INITIALIZER;
static int ikb_slot(const void *kb) {   // the caller holds the lock
    for (int i = 0; i < 4; i++) if (g_ikb[i].kb == kb) return i;
    for (int i = 0; i < 4; i++) if (!g_ikb[i].kb) { g_ikb[i].kb = kb; return i; }
    return -1;
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard10InitializeEPv", "inline keyboard: no applet started (the host has no applet proxy), reports success", unsigned, h_ikb_Init, void *kb, void *work) {
    (void)work; pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) { g_ikb[i].fin_init_due = 1; memset(&g_ikb[i].input_text, 0, sizeof g_ikb[i].input_text); } pthread_mutex_unlock(&g_ikb_mu);
    LOG("swkbd: inline keyboard Initialize %p (the host starts no applet; Appear asks for the text the way ShowKeyboard does)%s", kb, i < 0 ? "[RED] registration table full" : "");
    return 1;
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard8FinalizeEv", "inline keyboard: no applet started, nothing to close", void, h_ikb_Fin, void *kb) {
    pthread_mutex_lock(&g_ikb_mu); for (int i = 0; i < 4; i++) if (g_ikb[i].kb == kb) memset(&g_ikb[i], 0, sizeof g_ikb[i]); pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboardD1Ev", "inline keyboard destructor: no applet started, only clears the registration", void, h_ikb_Dtor, void *kb) { h_ikb_Fin(kb); }
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard24SetDecidedCancelCallbackEPFvvE", "inline keyboard: records the cancel callback", void, h_ikb_SetCancel, void *kb, ikb_cb0 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].cancel = fn; pthread_mutex_unlock(&g_ikb_mu);
}
#define IKB_IGNORE_CB(mangled, cname) \
    HLE_FORCE(mangled, "inline keyboard: callbacks are recorded, never called (the keyboard never confirms / edits text / moves the cursor)", void, cname, void *kb, void *fn) { (void)kb; (void)fn; }
IKB_IGNORE_CB("_ZN2nn5swkbd14InlineKeyboard22SetMovedCursorCallbackEPFvPKNS0_14MovedCursorArgEE", h_ikb_SetMoved)
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard23SetDecidedEnterCallbackEPFvPKNS0_15DecidedEnterArgEE", "inline keyboard: records the enter callback", void, h_ikb_SetEnter, void *kb, ikb_cb1 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].enter = fn; pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard24SetChangedStringCallbackEPFvPKNS0_16ChangedStringArgEE", "inline keyboard: records the changed-string callback", void, h_ikb_SetChanged, void *kb, ikb_cb1 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].changed = fn; pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard27SetFinishedKeyboardCallbackEPFvvE", "inline keyboard: records the finished callback, called on the next Calc after Disappear", void, h_ikb_SetFinished, void *kb, ikb_cb0 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].finished = fn; pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard6AppearERKNS0_9AppearArgE", "inline keyboard appears: Calc reports it shown before asking for the text", void, h_ikb_Appear, void *kb, const void *arg) {
    int32_t max = 0; if (arg) memcpy(&max, (const uint8_t *)arg + 0x20, 4);
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) { g_ikb[i].pending = IKB_SHOW; g_ikb[i].state = 3; g_ikb[i].max_len = max > 0 && max <= 500 ? max : 0; } pthread_mutex_unlock(&g_ikb_mu);
    LOG("swkbd: inline keyboard Appear %p (at most %d characters)", kb, max);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard9DisappearEv", "inline keyboard hidden: the finished callback follows on the next Calc", void, h_ikb_Disappear, void *kb) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) { g_ikb[i].pending = IKB_IDLE; g_ikb[i].finished_due = 1; if (g_ikb[i].state) g_ikb[i].state = 1; memset(&g_ikb[i].input_text, 0, sizeof g_ikb[i].input_text); } pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard4CalcEv", "inline keyboard per-frame update: a pending Appear gets the text and the game's callbacks; returns the keyboard state", int, h_ikb_Calc, void *kb) {
    ikb_cb0 fn = NULL, init = NULL, rel = NULL, fin = NULL; ikb_cb1 enter = NULL, changed = NULL, echo = NULL; int ask = 0, max = 0;
    static ikb_str_arg a;   // one keyboard request at a time; static keeps 1 KB off the guest stack
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb);
    if (i >= 0 && g_ikb[i].fin_init_due) { if (!g_ikb[i].state) g_ikb[i].state = 1; if (g_ikb[i].fin_init) { g_ikb[i].fin_init_due = 0; init = g_ikb[i].fin_init; } }
    if (i >= 0 && g_ikb[i].released_due && g_ikb[i].released) { g_ikb[i].released_due = 0; rel = g_ikb[i].released; }
    if (i >= 0 && g_ikb[i].finished_due) { g_ikb[i].finished_due = 0; fin = g_ikb[i].finished; }
    if (i >= 0 && g_ikb[i].pending == IKB_ASK) {
        g_ikb[i].pending = IKB_IDLE;
        ask = 1; fn = g_ikb[i].cancel; enter = g_ikb[i].enter; changed = g_ikb[i].changed; max = g_ikb[i].max_len;
        a = g_ikb[i].input_text;
        memset(&g_ikb[i].input_text, 0, sizeof g_ikb[i].input_text);
    } else if (i >= 0 && g_ikb[i].pending == IKB_SHOW) {
        // GRID Autosport's keyboard loop posts its close event only after observing a visible Calc state.
        // Appear's answer: on hardware the keyboard answers Appear with a changed-string callback holding the text it starts from (what SetInputText set, else empty) before
        // anything is typed. GRID Autosport v0 (SDK 8.2.0, Feral's CFeralVirtualKeyboard) sets a flag when it opens the keyboard (main+0x23c554, [kb+0x6b] = 1), calls
        // SetInputText only when the name it edits is not empty (main+0x23c5fc, main+0x23c638), then Appear (main+0x23c860); its changed-string callback (main+0x23c930) drops
        // the first call while the flag is set and types the later ones into its name box one key event per character. Without the answer the typed name was the call dropped:
        // the box stayed empty and the game went on with an empty name
        g_ikb[i].pending = IKB_ASK;
        if (g_ikb[i].changed) { echo = g_ikb[i].changed; a = g_ikb[i].input_text; }
    }
    pthread_mutex_unlock(&g_ikb_mu);
    if (init) init();   // guest code, called on the guest thread that called Calc (as on hardware)
    if (rel) rel();
    if (fin) fin();
    if (echo) { LOG("swkbd: inline keyboard %p answers Appear (changed-string, %d characters)", kb, a.length); echo(&a); }
    if (!ask) {
        int st = 0;
        pthread_mutex_lock(&g_ikb_mu); if (i >= 0 && g_ikb[i].kb == kb) st = g_ikb[i].state; pthread_mutex_unlock(&g_ikb_mu);
        return st;
    }
    char text[502 * 3 + 1]; int r = 0;
    if (enter) {   // as swkbd_show: DM_KBD answers without a box; the guest clock stands still while the box is up
        const char *script = getenv("DM_KBD");
        if (script) { snprintf(text, sizeof text, "%s", script); r = 1; }
        else {
            char init_utf8[501 * 3 + 1] = "";
            if (a.length > 0) swkbd_u16_to_u8(a.str, (size_t)a.length, init_utf8, sizeof init_utf8);
            guest_clock_freeze_for(2, 1); r = box_input("", "", "", init_utf8, 0, max, text, sizeof text); guest_clock_freeze_for(2, 0);
        }
    }
    LOG("swkbd: inline keyboard %p → %s%s%s", kb, r > 0 ? "OK '" : enter ? "cancel" : "no enter callback, cancel", r > 0 ? text : "", r > 0 ? "'" : "");
    pthread_mutex_lock(&g_ikb_mu); if (g_ikb[i].kb == kb) g_ikb[i].state = 1; pthread_mutex_unlock(&g_ikb_mu);   // the keyboard closes once the text is decided or cancelled
    if (r <= 0) { if (fn) fn(); return 1; }
    memset(&a, 0, sizeof a);
    size_t n = swkbd_u8_to_u16(text, max > 0 ? (size_t)max : 500, a.str, 502);
    a.length = (int32_t)n; a.cursor = (int32_t)n;
    if (changed) changed(&a);
    enter(&a);
    return 1;
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard29SetFinishedInitializeCallbackEPFvvE", "inline keyboard: records the finished-initialize callback, called on the next Calc after Initialize", void, h_ikb_SetFinInit, void *kb, ikb_cb0 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].fin_init = fn; pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard31SetReleasedUserWordInfoCallbackEPFvvE", "inline keyboard: records the released-user-words callback, called on the next Calc after UnsetUserWordInfo", void, h_ikb_SetReleased, void *kb, ikb_cb0 fn) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].released = fn; pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard15SetUserWordInfoERKNS0_12UserWordInfoE", "inline keyboard user words (sent through applet storage): the host keeps none", Result, h_ikb_SetWords, void *kb, const void *info) { (void)kb; (void)info; return RES_OK; }
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard17UnsetUserWordInfoEv", "inline keyboard user words released: the released callback follows on the next Calc", Result, h_ikb_UnsetWords, void *kb) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb); if (i >= 0) g_ikb[i].released_due = 1; pthread_mutex_unlock(&g_ikb_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard25SetCustomizedDictionariesERKNS0_23CustomizedDictionarySetE", "inline keyboard dictionaries (applet storage): the host keeps none", Result, h_ikb_SetDict, void *kb, const void *d) { (void)kb; (void)d; return RES_OK; }
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard27UnsetCustomizedDictionariesEv", "inline keyboard dictionaries: none kept", Result, h_ikb_UnsetDict, void *kb) { (void)kb; return RES_OK; }
// Appearance setters (sent to the applet with the next request): the host shows no keyboard, so they are ignored
#define IKB_IGNORE(mangled, cname, ...) HLE_FORCE(mangled, "inline keyboard appearance setting (the host does not show the keyboard, ignored)", void, cname, void *kb, __VA_ARGS__) { (void)kb; }
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard13SetWindowModeENS1_10WindowModeE", h_ikb_SetWinMode, int m)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard14SetFooterAlphaEf", h_ikb_SetFooterA, float a)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard14SetKeytopAlphaEf", h_ikb_SetKeyA, float a)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard14SetKeytopScaleEf", h_ikb_SetKeyScale, float a)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard18SetKeytopTranslateEff", h_ikb_SetKeyMove, float x, float y)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard15SetTouchEnabledEb", h_ikb_SetTouch, unsigned on)
IKB_IGNORE("_ZN2nn5swkbd14InlineKeyboard26SetHardwareKeyboardEnabledEb", h_ikb_SetHwKbd, unsigned on)
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard26IsUsedTouchPointByKeyboardEii", "inline keyboard touch hit test: the keyboard is never shown", unsigned, h_ikb_TouchHit, void *kb, int x, int y) { (void)kb; (void)x; (void)y; return 0; }
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard12GetMaxHeightEv", "inline keyboard height on screen: 400 of the 720 lines (the keyboard is never shown)", int, h_ikb_MaxH, void *kb) { (void)kb; return 400; }
// InputText (InputText::Set, sdk 8.2.0 at sdk+0x38b360): the text inline, at most 500 UTF-16 units and a terminating 0; +0x3ec is cleared with it
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard12SetInputTextERKNS0_9InputTextE", "inline keyboard: set text (not shown); Appear's changed-string answer and input box initial text hold it", void, h_ikb_SetText, void *kb, const void *t) {
    pthread_mutex_lock(&g_ikb_mu); int i = ikb_slot(kb);
    if (i >= 0) {
        ikb_str_arg *e = &g_ikb[i].input_text; memset(e, 0, sizeof *e);
        int n = 0;
        if (t) { const uint16_t *src = (const uint16_t *)t; while (n < 500 && src[n]) { e->str[n] = src[n]; n++; } }
        e->length = n; e->cursor = n;
    }
    pthread_mutex_unlock(&g_ikb_mu);
}
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard12SetCursorPosEi", "inline keyboard: set cursor (the host does not show it, ignored)", void, h_ikb_SetCursor, void *kb, int pos) { (void)kb; (void)pos; }
HLE_FORCE("_ZN2nn5swkbd14InlineKeyboard8GetImageEPvm", "inline keyboard image: none (returns false)", unsigned, h_ikb_GetImage, void *kb, void *buf, size_t n) { (void)kb; (void)buf; (void)n; return 0; }
// The keyboard draws into a 1280 × 720 picture on hardware; Monster Hunter Rise makes three textures of this size for it (a 0 × 0 answer made its texture creation return null, then a null read at main+0x7713044)
HLE_FORCE("_ZNK2nn5swkbd14InlineKeyboard13GetWindowSizeEPiS2_", "inline keyboard window size: 1280 × 720 as on hardware (no picture is ever delivered)", void, h_ikb_WinSize, const void *kb, int *w, int *h) { (void)kb; if (w) *w = 1280; if (h) *h = 720; }

// ---------- Input Method Framework (nn::imf) & ModelessKeyboard (Switch 2 / SDK 21+, Monster Hunter Wilds) ----------
// Switch 2 games use nn::swkbd::ModelessKeyboard together with an nn::imf Swkbd session instead of InlineKeyboard:
//   - ModelessKeyboard::Initialize(work, size) normally launches the swkbd library applet (CreateLibraryApplet -> StartLibraryAppletImmediately, crashing on null applet proxy);
//     its callbacks (Initialized / EntryConfirmed / EntryCanceled / ForcedFinalize) each take an 8-byte arg struct containing only void *userData (SDK 21.4.3 sdk+0x5c8200..0x5c83a8).
//   - ModelessKeyboard::Calc() returns the keyboard state (0 uninitialized, 1 appearing, 2 shown, 4 hidden/ready; Impl::Appear at sdk+0x5c7d9c checks state == 4).
//   - The typed UTF-8 text is exchanged through nn::imf: CreateSession(&handle, ServiceId::Swkbd, work, size), then the UI polls ReadMessage(&msg, &handle):
//     Message layout (sdk+0x743400..0x743498): +0x00 u8 type, +0x08 i32 sel_start, +0x0c i32 sel_end, +0x10 i32 text_start, +0x14 i32 text_end, +0x18 i32 comp_start, +0x1c i32 comp_end.
//     MessageType values (verified in Monster Hunter Wilds main+0xd9c8df8..0xd9c9090): 1 RequestSelection, 2 UpdateSelection, 3 RequestText (game calls WriteText), 4 ReplaceText (game calls ReadText),
//     5 CompositionStart, 6 CompositionEnd, 7 CompositionUpdate.
typedef struct {
    uint8_t type, _pad[7];
    int32_t sel_start, sel_end, text_start, text_end, comp_start, comp_end;
} imf_message;
_Static_assert(sizeof(imf_message) == 0x20 && offsetof(imf_message, sel_start) == 0x08 && offsetof(imf_message, text_start) == 0x10 && offsetof(imf_message, comp_end) == 0x1c, "nn::imf::Message layout");

enum { IMF_MSG_UPDATE_SEL = 2, IMF_MSG_REQ_TEXT = 3, IMF_MSG_REPLACE_TEXT = 4, IMF_MAX_TEXT = 1536 };
static struct {
    uint64_t handle;
    imf_message q[4];
    int q_head, q_count;
    char init_text[IMF_MAX_TEXT];
    int init_len, init_got;
    char out_text[IMF_MAX_TEXT];
    int out_len, out_read;
    int sel_start, sel_end;
} g_imf[4];
static pthread_mutex_t g_imf_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_imf_next = 1;

static int imf_find_locked(uint64_t h) {
    if (!h) return -1;
    for (int i = 0; i < 4; i++) if (g_imf[i].handle == h) return i;
    return -1;
}
static int imf_active_locked(void) {
    for (int i = 0; i < 4; i++) if (g_imf[i].handle) return i;
    return -1;
}
static void imf_push_locked(int i, imf_message m) {
    if (i < 0 || g_imf[i].q_count >= 4) return;
    g_imf[i].q[(g_imf[i].q_head + g_imf[i].q_count) & 3] = m;
    g_imf[i].q_count++;
}

HLE_FORCE("_ZN2nn3imf13CreateSessionEPNS0_13SessionHandleERKNS0_9ServiceIdEPvm", "nn::imf session created locally for host software keyboard", void, h_imf_CreateSession, uint64_t *out_handle, const void *service_id, void *work, size_t size) {
    (void)service_id; (void)work; (void)size;
    pthread_mutex_lock(&g_imf_mu);
    uint64_t h = 0;
    for (int i = 0; i < 4; i++) {
        if (!g_imf[i].handle) {
            memset(&g_imf[i], 0, sizeof g_imf[i]);
            h = g_imf_next++;
            g_imf[i].handle = h;
            break;
        }
    }
    pthread_mutex_unlock(&g_imf_mu);
    if (out_handle) *out_handle = h;
    LOG("imf: CreateSession → handle %llu%s", (unsigned long long)h, h ? "" : " [RED] table full");
}
HLE_FORCE("_ZN2nn3imf13DeleteSessionERKNS0_13SessionHandleE", "nn::imf session deleted", void, h_imf_DeleteSession, const uint64_t *handle) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h);
    if (i >= 0) memset(&g_imf[i], 0, sizeof g_imf[i]);
    pthread_mutex_unlock(&g_imf_mu);
}
HLE_FORCE("_ZN2nn3imf14IsSessionInUseERKNS0_13SessionHandleE", "nn::imf session active check", unsigned, h_imf_IsSessionInUse, const uint64_t *handle) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    unsigned used = imf_find_locked(h) >= 0;
    pthread_mutex_unlock(&g_imf_mu);
    return used;
}
HLE_FORCE("_ZN2nn3imf11ReadMessageEPNS0_7MessageERKNS0_13SessionHandleE", "nn::imf dequeue next keyboard message", unsigned, h_imf_ReadMessage, void *out_msg, const uint64_t *handle) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h);
    unsigned got = 0;
    if (i >= 0 && g_imf[i].q_count > 0) {
        imf_message m = g_imf[i].q[g_imf[i].q_head];
        g_imf[i].q_head = (g_imf[i].q_head + 1) & 3;
        g_imf[i].q_count--;
        if (out_msg) memcpy(out_msg, &m, sizeof m);
        got = 1;
    }
    pthread_mutex_unlock(&g_imf_mu);
    return got;
}
HLE_FORCE("_ZN2nn3imf8ReadTextEPciRKNS0_13SessionHandleE", "nn::imf read committed UTF-8 text", int, h_imf_ReadText, char *out, int cap, const uint64_t *handle) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h), n = 0;
    if (i >= 0 && out && cap > 0) {
        n = g_imf[i].out_len < cap ? g_imf[i].out_len : cap;
        if (n > 0) memcpy(out, g_imf[i].out_text, (size_t)n);
        g_imf[i].out_read = 1;
    }
    pthread_mutex_unlock(&g_imf_mu);
    return n;
}
HLE_FORCE("_ZN2nn3imf8ReadTextEPciiRKNS0_13SessionHandleE", "nn::imf read committed UTF-8 text from offset", int, h_imf_ReadTextOff, char *out, int cap, int offset, const uint64_t *handle) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h), n = 0;
    if (i >= 0 && out && cap > 0 && offset >= 0 && offset < g_imf[i].out_len) {
        int rem = g_imf[i].out_len - offset;
        n = rem < cap ? rem : cap;
        memcpy(out, g_imf[i].out_text + offset, (size_t)n);
        if (offset + n >= g_imf[i].out_len) g_imf[i].out_read = 1;
    }
    pthread_mutex_unlock(&g_imf_mu);
    return n;
}
HLE_FORCE("_ZN2nn3imf9WriteTextERKNS0_13SessionHandleEPKci", "nn::imf receive initial UTF-8 text from game", int, h_imf_WriteText, const uint64_t *handle, const char *text, int len) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h), n = 0;
    if (i >= 0) {
        if (text && len > 0) {
            n = len < IMF_MAX_TEXT - 1 ? len : IMF_MAX_TEXT - 1;
            memcpy(g_imf[i].init_text, text, (size_t)n);
        }
        g_imf[i].init_text[n] = 0;
        g_imf[i].init_len = n;
        g_imf[i].init_got = 1;
    }
    pthread_mutex_unlock(&g_imf_mu);
    return n;
}
HLE_FORCE("_ZN2nn3imf12SetSelectionERKNS0_13SessionHandleEii", "nn::imf record text selection range", void, h_imf_SetSelection, const uint64_t *handle, int start, int end) {
    uint64_t h = handle ? *handle : 0;
    pthread_mutex_lock(&g_imf_mu);
    int i = imf_find_locked(h);
    if (i >= 0) { g_imf[i].sel_start = start; g_imf[i].sel_end = end; }
    pthread_mutex_unlock(&g_imf_mu);
}
HLE_FORCE("_ZN2nn3imf15PassHidStateSetEPNS0_11HidStateSetERKNS0_13SessionHandleERKS1_", "nn::imf pass HID state through unchanged (no on-screen applet)", void, h_imf_PassHidStateSet, void *out_set, const uint64_t *handle, const void *in_set) {
    (void)handle;
    if (out_set && in_set) {
        if (out_set != in_set) memcpy(out_set, in_set, 0x800);
        memset((char *)out_set + 0x800, 0, 0x800);   // HidStateSet is 0x1000 bytes (sdk+0x740b40 / 0x740eb0): active 0x800-byte unit + zeroed 0x800-byte scratch
    }
}
HLE_FORCE("_ZN2nn3imf20TerminateCompositionERKNS0_13SessionHandleE", "nn::imf terminate composition (no-op)", void, h_imf_TerminateComposition, const uint64_t *handle) { (void)handle; }

typedef struct { void *user_data; } mkb_cb_arg;
typedef void (*mkb_cb)(const mkb_cb_arg *);
enum mkb_pending { MKB_IDLE, MKB_SHOW, MKB_REQ_INIT, MKB_ASK, MKB_WAIT_READ };
static struct {
    const void *kb;
    mkb_cb init_cb, forced_fin_cb, confirm_cb, cancel_cb;
    void *init_ud, *forced_fin_ud, *confirm_ud, *cancel_ud;
    int state, init_due;
    enum mkb_pending pending;
    uint64_t phase_ns;
} g_mkb[4];
static pthread_mutex_t g_mkb_mu = PTHREAD_MUTEX_INITIALIZER;

static uint64_t mkb_now_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}
static int mkb_slot_locked(const void *kb) {
    for (int i = 0; i < 4; i++) if (g_mkb[i].kb == kb) return i;
    for (int i = 0; i < 4; i++) if (!g_mkb[i].kb) { g_mkb[i].kb = kb; return i; }
    return -1;
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard10InitializeEPvm", "modeless keyboard: no applet started (host uses native input box + nn::imf), reports success", unsigned, h_mkb_Init, void *kb, void *work, size_t size) {
    (void)size;
    if (!work) return 0;
    pthread_mutex_lock(&g_mkb_mu);
    int i = mkb_slot_locked(kb);
    if (i >= 0) {
        g_mkb[i].state = 0;
        g_mkb[i].init_due = 1;
        g_mkb[i].pending = MKB_IDLE;
        g_mkb[i].phase_ns = 0;
    }
    pthread_mutex_unlock(&g_mkb_mu);
    if (kb) memcpy(kb, &work, sizeof work);
    LOG("swkbd: modeless keyboard Initialize %p%s", kb, i < 0 ? " [RED] registration table full" : "");
    return i >= 0 ? 1u : 0u;
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard8FinalizeEv", "modeless keyboard: clear registration", void, h_mkb_Fin, void *kb) {
    pthread_mutex_lock(&g_mkb_mu);
    for (int i = 0; i < 4; i++) if (g_mkb[i].kb == kb) memset(&g_mkb[i], 0, sizeof g_mkb[i]);
    pthread_mutex_unlock(&g_mkb_mu);
    if (kb) { void *z = NULL; memcpy(kb, &z, sizeof z); }
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboardD1Ev", "modeless keyboard destructor: clear registration", void, h_mkb_Dtor1, void *kb) { h_mkb_Fin(kb); }
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboardD2Ev", "modeless keyboard base destructor: clear registration", void, h_mkb_Dtor2, void *kb) { h_mkb_Fin(kb); }
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard22SetInitializedCallbackEPFvPKNS0_14InitializedArgEEPv", "modeless keyboard: record Initialized callback", void, h_mkb_SetInitCb, void *kb, mkb_cb fn, void *ud) {
    pthread_mutex_lock(&g_mkb_mu); int i = mkb_slot_locked(kb); if (i >= 0) { g_mkb[i].init_cb = fn; g_mkb[i].init_ud = ud; } pthread_mutex_unlock(&g_mkb_mu);
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard25SetForcedFinalizeCallbackEPFvPKNS0_17ForcedFinalizeArgEEPv", "modeless keyboard: record ForcedFinalize callback", void, h_mkb_SetForcedFinCb, void *kb, mkb_cb fn, void *ud) {
    pthread_mutex_lock(&g_mkb_mu); int i = mkb_slot_locked(kb); if (i >= 0) { g_mkb[i].forced_fin_cb = fn; g_mkb[i].forced_fin_ud = ud; } pthread_mutex_unlock(&g_mkb_mu);
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard25SetEntryConfirmedCallbackEPFvPKNS0_17EntryConfirmedArgEEPv", "modeless keyboard: record EntryConfirmed callback", void, h_mkb_SetConfirmCb, void *kb, mkb_cb fn, void *ud) {
    pthread_mutex_lock(&g_mkb_mu); int i = mkb_slot_locked(kb); if (i >= 0) { g_mkb[i].confirm_cb = fn; g_mkb[i].confirm_ud = ud; } pthread_mutex_unlock(&g_mkb_mu);
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard24SetEntryCanceledCallbackEPFvPKNS0_16EntryCanceledArgEEPv", "modeless keyboard: record EntryCanceled callback", void, h_mkb_SetCancelCb, void *kb, mkb_cb fn, void *ud) {
    pthread_mutex_lock(&g_mkb_mu); int i = mkb_slot_locked(kb); if (i >= 0) { g_mkb[i].cancel_cb = fn; g_mkb[i].cancel_ud = ud; } pthread_mutex_unlock(&g_mkb_mu);
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard6AppearERKNS0_19ModelessKeyboardArgE", "modeless keyboard: arm prompt for Calc", unsigned, h_mkb_Appear, void *kb, const void *arg) {
    (void)arg;
    pthread_mutex_lock(&g_mkb_mu);
    int i = mkb_slot_locked(kb);
    unsigned ok = 0;
    if (i >= 0 && g_mkb[i].state == 4) {
        g_mkb[i].state = 1;
        g_mkb[i].pending = MKB_SHOW;
        g_mkb[i].phase_ns = 0;
        ok = 1;
    }
    pthread_mutex_unlock(&g_mkb_mu);
    LOG("swkbd: modeless keyboard Appear %p → %s", kb, ok ? "ok" : "ignored (not hidden)");
    return ok;
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard9DisappearEv", "modeless keyboard: hide", unsigned, h_mkb_Disappear, void *kb) {
    pthread_mutex_lock(&g_mkb_mu);
    int i = mkb_slot_locked(kb);
    unsigned ok = 0;
    if (i >= 0) {
        g_mkb[i].pending = MKB_IDLE;
        g_mkb[i].state = 4;
        ok = 1;
    }
    pthread_mutex_unlock(&g_mkb_mu);
    return ok;
}
HLE_FORCE("_ZN2nn5swkbd16ModelessKeyboard4CalcEv", "modeless keyboard per-frame update: drives Initialized, native input box + nn::imf text delivery, and EntryConfirmed/Canceled", int, h_mkb_Calc, void *kb) {
    mkb_cb cb = NULL;
    mkb_cb_arg arg = { NULL };
    int do_ask = 0, st = 0;
    pthread_mutex_lock(&g_mkb_mu);
    int i = mkb_slot_locked(kb);
    if (i >= 0) {
        if (g_mkb[i].init_due) {
            g_mkb[i].state = 4;
            if (g_mkb[i].init_cb) {
                g_mkb[i].init_due = 0;
                cb = g_mkb[i].init_cb;
                arg.user_data = g_mkb[i].init_ud;
            }
            st = g_mkb[i].state;
        } else if (g_mkb[i].pending == MKB_SHOW) {
            g_mkb[i].state = 2;
            g_mkb[i].pending = MKB_REQ_INIT;
            g_mkb[i].phase_ns = mkb_now_ns();
            pthread_mutex_lock(&g_imf_mu);
            int s = imf_active_locked();
            if (s >= 0) {
                g_imf[s].init_got = 0;
                g_imf[s].init_len = 0;
                g_imf[s].init_text[0] = 0;
                imf_message req = { .type = IMF_MSG_REQ_TEXT, .text_start = 0, .text_end = IMF_MAX_TEXT - 1 };
                imf_push_locked(s, req);
            }
            pthread_mutex_unlock(&g_imf_mu);
            st = g_mkb[i].state;
        } else if (g_mkb[i].pending == MKB_REQ_INIT) {
            int ready = 0;
            pthread_mutex_lock(&g_imf_mu);
            int s = imf_active_locked();
            ready = (s < 0) || g_imf[s].init_got || (mkb_now_ns() - g_mkb[i].phase_ns >= 80000000ull);
            pthread_mutex_unlock(&g_imf_mu);
            if (ready) { g_mkb[i].pending = MKB_ASK; do_ask = 1; }
            st = g_mkb[i].state;
        } else if (g_mkb[i].pending == MKB_WAIT_READ) {
            int done = 0;
            pthread_mutex_lock(&g_imf_mu);
            int s = imf_active_locked();
            done = (s < 0) || (g_imf[s].q_count == 0 && (g_imf[s].out_len == 0 || g_imf[s].out_read))
                   || (mkb_now_ns() - g_mkb[i].phase_ns >= 500000000ull);
            pthread_mutex_unlock(&g_imf_mu);
            if (done) {
                g_mkb[i].pending = MKB_IDLE;
                g_mkb[i].state = 4;
                cb = g_mkb[i].confirm_cb;
                arg.user_data = g_mkb[i].confirm_ud;
            }
            st = g_mkb[i].state;
        } else {
            st = g_mkb[i].state;
        }
    }
    pthread_mutex_unlock(&g_mkb_mu);
    if (cb) { cb(&arg); return st; }
    if (!do_ask) return st;

    char init_utf8[IMF_MAX_TEXT] = "", text[IMF_MAX_TEXT] = "";
    int init_len = 0;
    pthread_mutex_lock(&g_imf_mu);
    int s = imf_active_locked();
    if (s >= 0 && g_imf[s].init_len > 0) {
        init_len = g_imf[s].init_len;
        memcpy(init_utf8, g_imf[s].init_text, (size_t)init_len + 1);
    }
    pthread_mutex_unlock(&g_imf_mu);

    const char *script = getenv("DM_KBD");
    int r = script ? (snprintf(text, sizeof text, "%s", script), 1)
                   : box_input("", "", "", init_utf8, 0, 500, text, (int)sizeof text);
    LOG("swkbd: modeless keyboard %p initial '%s' → %s%s%s", kb, init_utf8,
        r > 0 ? "OK '" : r == 0 ? "cancel" : "no window, cancel", r > 0 ? text : "", r > 0 ? "'" : "");

    if (r <= 0) {
        pthread_mutex_lock(&g_mkb_mu);
        if (i >= 0 && g_mkb[i].kb == kb && g_mkb[i].pending == MKB_ASK) {
            g_mkb[i].pending = MKB_IDLE;
            g_mkb[i].state = 4;
            cb = g_mkb[i].cancel_cb;
            arg.user_data = g_mkb[i].cancel_ud;
        }
        pthread_mutex_unlock(&g_mkb_mu);
        if (cb) cb(&arg);
        return 4;
    }

    int tlen = (int)strlen(text);
    pthread_mutex_lock(&g_imf_mu);
    s = imf_active_locked();
    if (s >= 0) {
        g_imf[s].q_head = g_imf[s].q_count = 0;
        if (init_len > 0) {
            imf_message sel = { .type = IMF_MSG_UPDATE_SEL, .sel_start = 0, .sel_end = init_len };
            imf_push_locked(s, sel);
        }
        memcpy(g_imf[s].out_text, text, (size_t)tlen + 1);
        g_imf[s].out_len = tlen;
        g_imf[s].out_read = 0;
        imf_message rep = { .type = IMF_MSG_REPLACE_TEXT, .text_start = 0, .text_end = tlen };
        imf_push_locked(s, rep);
    }
    pthread_mutex_unlock(&g_imf_mu);

    pthread_mutex_lock(&g_mkb_mu);
    if (i >= 0 && g_mkb[i].kb == kb && g_mkb[i].pending == MKB_ASK) {
        if (s >= 0) {
            g_mkb[i].pending = MKB_WAIT_READ;
            g_mkb[i].phase_ns = mkb_now_ns();
            st = g_mkb[i].state;
        } else {
            g_mkb[i].pending = MKB_IDLE;
            g_mkb[i].state = 4;
            cb = g_mkb[i].confirm_cb;
            arg.user_data = g_mkb[i].confirm_ud;
            st = 4;
        }
    }
    pthread_mutex_unlock(&g_mkb_mu);
    if (cb) cb(&arg);
    return st;
}
