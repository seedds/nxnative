// Controller On-Screen Keyboard (OSK) state machine (English + Symbols + Japanese Hiragana / Katakana).
// Pure C with zero platform dependencies so dm/host/tests/t_swkbd_osk.c exercises navigation,
// 3-state Shift (off / one-shot / Caps Lock) + auto-capitalize, movable caret editing, hold-B
// repeat delete, dakuten/small-kana cycling, preferred_x column memory, min/max UTF-16 length
// rules, and A/B settle guarding without a window or controller. Opt-in on macOS via DM_SWKBD_OSK=1.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define OSK_TEXT_CAP 3072
#define OSK_ROWS 6
#define OSK_MAX_COLS 10
#define OSK_REPEAT_DELAY 0.35   // seconds before held D-pad/stick/B starts repeating
#define OSK_REPEAT_RATE  0.09   // seconds between D-pad repeats
#define OSK_DEL_RATE     0.07   // seconds between held-B delete repeats

typedef enum {
    OSK_IDLE,     // closed, game owns input
    OSK_OPEN,     // overlay open, guest thread waits
    OSK_SETTLE,   // answered and hidden; waits until all closing buttons are released
} osk_phase;

typedef enum {
    OSK_LAYOUT_EN_LOWER = 0,
    OSK_LAYOUT_EN_UPPER,
    OSK_LAYOUT_SYM,
    OSK_LAYOUT_HIRA,
    OSK_LAYOUT_KATA,
    OSK_LAYOUT_COUNT
} osk_layout;

typedef enum {
    OSK_SHIFT_OFF = 0,
    OSK_SHIFT_ONCE,   // auto-returns to lowercase after inserting one letter
    OSK_SHIFT_LOCK,   // stays uppercase until toggled off
} osk_shift_mode;

typedef enum {
    OSK_KEY_TEXT = 0,
    OSK_KEY_SPACE,
    OSK_KEY_DEL,
    OSK_KEY_MOD,      // EN: 3-state Shift/Caps, HIRA/KATA: dakuten/handakuten/small-kana cycle, SYM: back to ABC
    OSK_KEY_SYM,      // toggle 123# symbols / numpad page
    OSK_KEY_LANG,     // cycle EN -> HIRA -> KATA -> EN
    OSK_KEY_CANCEL,
    OSK_KEY_OK,
} osk_key_kind;

typedef struct {
    osk_key_kind kind;
    const char *label;   // UTF-8 text displayed on the key (and inserted when kind == OSK_KEY_TEXT)
    int weight;          // relative width on the row (1 = normal key)
} osk_key;

typedef struct {
    int count;
    const osk_key keys[OSK_MAX_COLS];
} osk_row;

enum {
    OSK_IN_UP     = 1u << 0,
    OSK_IN_DOWN   = 1u << 1,
    OSK_IN_LEFT   = 1u << 2,
    OSK_IN_RIGHT  = 1u << 3,
    OSK_IN_A      = 1u << 4,   // activate focused key
    OSK_IN_B      = 1u << 5,   // delete codepoint before caret (hold to repeat)
    OSK_IN_X      = 1u << 6,   // space
    OSK_IN_Y      = 1u << 7,   // cycle Shift (EN) / dakuten+small-kana cycle (HIRA/KATA)
    OSK_IN_MINUS  = 1u << 8,   // cycle language layout
    OSK_IN_PLUS   = 1u << 9,   // confirm (OK) if min_chars met
    OSK_IN_CANCEL = 1u << 10,  // cancel immediately (Esc / Cancel key)
    OSK_IN_L      = 1u << 11,  // move caret left one codepoint
    OSK_IN_R      = 1u << 12,  // move caret right one codepoint
    OSK_IN_ZL     = 1u << 13,  // clear all text
};

enum {
    OSK_EV_NONE    = 0,
    OSK_EV_MOVE    = 1u << 0,
    OSK_EV_TYPE    = 1u << 1,
    OSK_EV_DEL     = 1u << 2,
    OSK_EV_MODE    = 1u << 3,
    OSK_EV_OK      = 1u << 4,
    OSK_EV_CANCEL  = 1u << 5,
    OSK_EV_BLOCKED = 1u << 6,
};

#define OSK_DIR_MASK (OSK_IN_UP | OSK_IN_DOWN | OSK_IN_LEFT | OSK_IN_RIGHT)

typedef struct {
    osk_phase phase;
    osk_layout layout;
    osk_layout prev_non_sym;   // layout to return to when leaving SYM page
    osk_shift_mode shift;
    int row, col;
    float preferred_x;         // normalized [0..1] visual center column for up/down movement
    int caret;                 // byte offset in text, always on a UTF-8 codepoint boundary
    int min_chars;             // minimum UTF-16 units required for OK (0 = allow empty)
    int max_chars;             // maximum UTF-16 units allowed (0 = unlimited up to OSK_TEXT_CAP)
    int ok;                    // 1 = confirmed, 0 = canceled
    int dirty;                 // set when any visible state changed
    int blocked_hint;          // 1 = user tried OK under min_chars or typed at max_chars (cleared on next edit)
    int flash_row, flash_col;  // last activated key coordinates for brief press pulse (-1 = none)
    uint32_t events;           // OSK_EV_* accumulated since last UI consumption
    uint32_t prev_btn;         // buttons held on previous step
    uint32_t held_dir;         // direction held for repeat
    double dir_next;           // next D-pad repeat timestamp
    double del_next;           // next held-B delete repeat timestamp
    char text[OSK_TEXT_CAP];
} swkbd_osk;

// ---- UTF-8 / UTF-16 helpers ----
static inline int osk_utf8_dec(const char *s, size_t n, uint32_t *cp) {
    if (!n) return 0;
    const uint8_t *p = (const uint8_t *)s;
    if (p[0] < 0x80) { *cp = p[0]; return 1; }
    if ((p[0] & 0xE0) == 0xC0 && n >= 2 && (p[1] & 0xC0) == 0x80) {
        *cp = ((uint32_t)(p[0] & 0x1F) << 6) | (p[1] & 0x3F); return 2;
    }
    if ((p[0] & 0xF0) == 0xE0 && n >= 3 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80) {
        *cp = ((uint32_t)(p[0] & 0x0F) << 12) | ((uint32_t)(p[1] & 0x3F) << 6) | (p[2] & 0x3F); return 3;
    }
    if ((p[0] & 0xF8) == 0xF0 && n >= 4 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80 && (p[3] & 0xC0) == 0x80) {
        *cp = ((uint32_t)(p[0] & 0x07) << 18) | ((uint32_t)(p[1] & 0x3F) << 12) | ((uint32_t)(p[2] & 0x3F) << 6) | (p[3] & 0x3F); return 4;
    }
    *cp = p[0];
    return 1;
}

static inline int osk_utf8_enc(uint32_t cp, char out[4]) {
    if (cp < 0x80) { out[0] = (char)cp; return 1; }
    if (cp < 0x800) { out[0] = (char)(0xC0 | (cp >> 6)); out[1] = (char)(0x80 | (cp & 0x3F)); return 2; }
    if (cp < 0x10000) {
        out[0] = (char)(0xE0 | (cp >> 12)); out[1] = (char)(0x80 | ((cp >> 6) & 0x3F)); out[2] = (char)(0x80 | (cp & 0x3F)); return 3;
    }
    out[0] = (char)(0xF0 | (cp >> 18)); out[1] = (char)(0x80 | ((cp >> 12) & 0x3F));
    out[2] = (char)(0x80 | ((cp >> 6) & 0x3F)); out[3] = (char)(0x80 | (cp & 0x3F)); return 4;
}

static inline int osk_utf16_len(const char *s) {
    size_t n = strlen(s), i = 0; int u = 0;
    while (i < n) {
        uint32_t cp = 0; int k = osk_utf8_dec(s + i, n - i, &cp);
        if (k <= 0) break;
        u += cp >= 0x10000 ? 2 : 1;
        i += (size_t)k;
    }
    return u;
}

static inline int osk_prev_cp_off(const char *s, int pos) {
    if (pos <= 0) return 0;
    int i = pos;
    while (i > 0 && ((uint8_t)s[i - 1] & 0xC0) == 0x80) i--;
    return i > 0 ? i - 1 : 0;
}

static inline int osk_next_cp_off(const char *s, int pos) {
    int n = (int)strlen(s);
    if (pos >= n) return n;
    uint32_t cp = 0;
    int k = osk_utf8_dec(s + pos, (size_t)(n - pos), &cp);
    return pos + (k > 0 ? k : 1);
}

// ---- Japanese dakuten / handakuten / small-kana cycling ----
static inline uint32_t osk_hira_cycle(uint32_t c) {
    switch (c) {
    case 0x3042: return 0x3041; case 0x3041: return 0x3042; // あ ↔ ぁ
    case 0x3044: return 0x3043; case 0x3043: return 0x3044; // い ↔ ぃ
    case 0x3046: return 0x3045; case 0x3045: return 0x3094; case 0x3094: return 0x3046; // う → ぅ → ゔ → う
    case 0x3048: return 0x3047; case 0x3047: return 0x3048; // え ↔ ぇ
    case 0x304A: return 0x3049; case 0x3049: return 0x304A; // お ↔ ぉ
    case 0x304B: return 0x304C; case 0x304C: return 0x304B; // か ↔ が
    case 0x304D: return 0x304E; case 0x304E: return 0x304D; // き ↔ ぎ
    case 0x304F: return 0x3050; case 0x3050: return 0x304F; // く ↔ ぐ
    case 0x3051: return 0x3052; case 0x3052: return 0x3051; // け ↔ げ
    case 0x3053: return 0x3054; case 0x3054: return 0x3053; // こ ↔ ご
    case 0x3055: return 0x3056; case 0x3056: return 0x3055; // さ ↔ ざ
    case 0x3057: return 0x3058; case 0x3058: return 0x3057; // し ↔ じ
    case 0x3059: return 0x305A; case 0x305A: return 0x3059; // す ↔ ず
    case 0x305B: return 0x305C; case 0x305C: return 0x305B; // せ ↔ ぜ
    case 0x305D: return 0x305E; case 0x305E: return 0x305D; // そ ↔ ぞ
    case 0x305F: return 0x3060; case 0x3060: return 0x305F; // た ↔ だ
    case 0x3061: return 0x3062; case 0x3062: return 0x3061; // ち ↔ ぢ
    case 0x3064: return 0x3065; case 0x3065: return 0x3063; case 0x3063: return 0x3064; // つ → づ → っ → つ
    case 0x3066: return 0x3067; case 0x3067: return 0x3066; // て ↔ で
    case 0x3068: return 0x3069; case 0x3069: return 0x3068; // と ↔ ど
    case 0x306F: return 0x3070; case 0x3070: return 0x3071; case 0x3071: return 0x306F; // は → ば → ぱ → は
    case 0x3072: return 0x3073; case 0x3073: return 0x3074; case 0x3074: return 0x3072; // ひ → び → ぴ → ひ
    case 0x3075: return 0x3076; case 0x3076: return 0x3077; case 0x3077: return 0x3075; // ふ → ぶ → ぷ → ふ
    case 0x3078: return 0x3079; case 0x3079: return 0x307A; case 0x307A: return 0x3078; // へ → べ → ぺ → へ
    case 0x307B: return 0x307C; case 0x307C: return 0x307D; case 0x307D: return 0x307B; // ほ → ぼ → ぽ → ほ
    case 0x3084: return 0x3083; case 0x3083: return 0x3084; // や ↔ ゃ
    case 0x3086: return 0x3085; case 0x3085: return 0x3086; // ゆ ↔ ゅ
    case 0x3088: return 0x3087; case 0x3087: return 0x3088; // よ ↔ ょ
    case 0x308F: return 0x308E; case 0x308E: return 0x308F; // わ ↔ ゎ
    default: return 0;
    }
}

static inline uint32_t osk_kana_cycle(uint32_t c) {
    if (c >= 0x3041 && c <= 0x3094) return osk_hira_cycle(c);
    if (c >= 0x30A1 && c <= 0x30F4) {
        uint32_t h = osk_hira_cycle(c - 0x60);
        return h ? h + 0x60 : 0;
    }
    return 0;
}

// ---- Static layout tables ----
#define K(s)  {OSK_KEY_TEXT, (s), 1}
#define KA(k, s, w) {(k), (s), (w)}

static const osk_row *osk_rows(osk_layout layout) {
    static const osk_row en_lo[OSK_ROWS] = {
        {10, {K("1"), K("2"), K("3"), K("4"), K("5"), K("6"), K("7"), K("8"), K("9"), K("0")}},
        {10, {K("q"), K("w"), K("e"), K("r"), K("t"), K("y"), K("u"), K("i"), K("o"), K("p")}},
        {10, {K("a"), K("s"), K("d"), K("f"), K("g"), K("h"), K("j"), K("k"), K("l"), K("-")}},
        {10, {K("z"), K("x"), K("c"), K("v"), K("b"), K("n"), K("m"), K("_"), K("."), K("!")}},
        {10, {K("'"), K(","), K("?"), K(":"), K(";"), K("/"), K("@"), K("&"), K("("), K(")")}},
        {7,  {KA(OSK_KEY_LANG, "\xE3\x81\x82", 1), KA(OSK_KEY_SYM, "123#", 1), KA(OSK_KEY_MOD, "Shift", 2), KA(OSK_KEY_SPACE, "Space", 2), KA(OSK_KEY_DEL, "Del", 1), KA(OSK_KEY_CANCEL, "Cancel", 1), KA(OSK_KEY_OK, "OK", 2)}},
    };
    static const osk_row en_hi[OSK_ROWS] = {
        {10, {K("1"), K("2"), K("3"), K("4"), K("5"), K("6"), K("7"), K("8"), K("9"), K("0")}},
        {10, {K("Q"), K("W"), K("E"), K("R"), K("T"), K("Y"), K("U"), K("I"), K("O"), K("P")}},
        {10, {K("A"), K("S"), K("D"), K("F"), K("G"), K("H"), K("J"), K("K"), K("L"), K("-")}},
        {10, {K("Z"), K("X"), K("C"), K("V"), K("B"), K("N"), K("M"), K("_"), K("."), K("!")}},
        {10, {K("'"), K(","), K("?"), K(":"), K(";"), K("/"), K("@"), K("&"), K("("), K(")")}},
        {7,  {KA(OSK_KEY_LANG, "\xE3\x81\x82", 1), KA(OSK_KEY_SYM, "123#", 1), KA(OSK_KEY_MOD, "SHIFT", 2), KA(OSK_KEY_SPACE, "Space", 2), KA(OSK_KEY_DEL, "Del", 1), KA(OSK_KEY_CANCEL, "Cancel", 1), KA(OSK_KEY_OK, "OK", 2)}},
    };
    static const osk_row sym[OSK_ROWS] = {
        {10, {K("1"), K("2"), K("3"), K("4"), K("5"), K("6"), K("7"), K("8"), K("9"), K("0")}},
        {10, {K("!"), K("@"), K("#"), K("$"), K("%"), K("^"), K("&"), K("*"), K("("), K(")")}},
        {10, {K("-"), K("_"), K("="), K("+"), K("["), K("]"), K("{"), K("}"), K("\\"), K("|")}},
        {10, {K(";"), K(":"), K("'"), K("\""), K(","), K("."), K("<"), K(">"), K("/"), K("?")}},
        {10, {K("`"), K("~"), K("\xC2\xA5"), K("\xE2\x82\xAC"), K("\xC2\xA3"), K("\xE2\x98\x85"), K("\xE2\x99\xA5"), K("\xE2\x99\xAA"), K("\xC2\xB0"), K("\xC3\x97")}}, // ` ~ ¥ € £ ★ ♥ ♪ ° ×
        {7,  {KA(OSK_KEY_LANG, "\xE3\x81\x82", 1), KA(OSK_KEY_SYM, "ABC", 1), KA(OSK_KEY_MOD, "ABC", 2), KA(OSK_KEY_SPACE, "Space", 2), KA(OSK_KEY_DEL, "Del", 1), KA(OSK_KEY_CANCEL, "Cancel", 1), KA(OSK_KEY_OK, "OK", 2)}},
    };
    // Switch-style 50-on grid (5 vowel rows x 10 consonant columns, left to right)
    static const osk_row hira[OSK_ROWS] = {
        {10, {K("\xE3\x81\x82"), K("\xE3\x81\x8B"), K("\xE3\x81\x95"), K("\xE3\x81\x9F"), K("\xE3\x81\xAA"), K("\xE3\x81\xAF"), K("\xE3\x81\xBE"), K("\xE3\x82\x84"), K("\xE3\x82\x89"), K("\xE3\x82\x8F")}}, // あかさたなはまやらわ
        {10, {K("\xE3\x81\x84"), K("\xE3\x81\x8D"), K("\xE3\x81\x97"), K("\xE3\x81\xA1"), K("\xE3\x81\xAB"), K("\xE3\x81\xB2"), K("\xE3\x81\xBF"), K("\xE3\x83\xBC"), K("\xE3\x82\x8A"), K("\xE3\x82\x92")}}, // いきしちにひみーりを
        {10, {K("\xE3\x81\x86"), K("\xE3\x81\x8F"), K("\xE3\x81\x99"), K("\xE3\x81\xA4"), K("\xE3\x81\xAC"), K("\xE3\x81\xB5"), K("\xE3\x82\x80"), K("\xE3\x82\x86"), K("\xE3\x82\x8B"), K("\xE3\x82\x93")}}, // うくすつぬふむゆるん
        {10, {K("\xE3\x81\x88"), K("\xE3\x81\x91"), K("\xE3\x81\x9B"), K("\xE3\x81\xA6"), K("\xE3\x81\xAD"), K("\xE3\x81\xB8"), K("\xE3\x82\x81"), K("\xE3\x80\x81"), K("\xE3\x82\x8C"), K("\xEF\xBC\x81")}}, // えけせてねへめ、れ！
        {10, {K("\xE3\x81\x8A"), K("\xE3\x81\x93"), K("\xE3\x81\x9D"), K("\xE3\x81\xA8"), K("\xE3\x81\xAE"), K("\xE3\x81\xBB"), K("\xE3\x82\x82"), K("\xE3\x82\x88"), K("\xE3\x82\x8D"), K("\xE3\x80\x82")}}, // おこそとのほもよろ。
        {7,  {KA(OSK_KEY_LANG, "\xE3\x82\xA2", 1), KA(OSK_KEY_SYM, "123#", 1), KA(OSK_KEY_MOD, "\xE3\x82\x9B\xE3\x82\x9C\xE5\xB0\x8F", 2), KA(OSK_KEY_SPACE, "Space", 2), KA(OSK_KEY_DEL, "Del", 1), KA(OSK_KEY_CANCEL, "Cancel", 1), KA(OSK_KEY_OK, "OK", 2)}},
    };
    static const osk_row kata[OSK_ROWS] = {
        {10, {K("\xE3\x82\xA2"), K("\xE3\x82\xAB"), K("\xE3\x82\xB5"), K("\xE3\x82\xBF"), K("\xE3\x83\x8A"), K("\xE3\x83\x8F"), K("\xE3\x83\x9E"), K("\xE3\x83\xA4"), K("\xE3\x83\xA9"), K("\xE3\x83\xAF")}}, // アカサタナハマヤラワ
        {10, {K("\xE3\x82\xA4"), K("\xE3\x82\xAD"), K("\xE3\x82\xB7"), K("\xE3\x83\x81"), K("\xE3\x83\x8B"), K("\xE3\x83\x92"), K("\xE3\x83\x9F"), K("\xE3\x83\xBC"), K("\xE3\x83\xAA"), K("\xE3\x83\xB2")}}, // イキシチニヒミリーヲ
        {10, {K("\xE3\x82\xA6"), K("\xE3\x82\xAF"), K("\xE3\x82\xB9"), K("\xE3\x83\x84"), K("\xE3\x83\x8C"), K("\xE3\x83\x95"), K("\xE3\x83\xA0"), K("\xE3\x83\xA6"), K("\xE3\x83\xAB"), K("\xE3\x83\xB3")}}, // ウクスツヌフムユルン
        {10, {K("\xE3\x82\xA8"), K("\xE3\x82\xB1"), K("\xE3\x82\xBB"), K("\xE3\x83\x86"), K("\xE3\x83\x8D"), K("\xE3\x83\x98"), K("\xE3\x83\xA1"), K("\xE3\x83\xBB"), K("\xE3\x83\xAC"), K("\xEF\xBC\x81")}}, // エケセテネヘメ・レ！
        {10, {K("\xE3\x82\xAA"), K("\xE3\x82\xB3"), K("\xE3\x82\xBD"), K("\xE3\x83\x88"), K("\xE3\x83\x8E"), K("\xE3\x83\x9B"), K("\xE3\x83\xA2"), K("\xE3\x83\xA8"), K("\xE3\x83\xAD"), K("\xE3\x80\x82")}}, // オコソトノホモヨロ。
        {7,  {KA(OSK_KEY_LANG, "EN", 1), KA(OSK_KEY_SYM, "123#", 1), KA(OSK_KEY_MOD, "\xE3\x82\x9B\xE3\x82\x9C\xE5\xB0\x8F", 2), KA(OSK_KEY_SPACE, "Space", 2), KA(OSK_KEY_DEL, "Del", 1), KA(OSK_KEY_CANCEL, "Cancel", 1), KA(OSK_KEY_OK, "OK", 2)}},
    };
    switch (layout) {
    case OSK_LAYOUT_EN_UPPER: return en_hi;
    case OSK_LAYOUT_SYM:      return sym;
    case OSK_LAYOUT_HIRA:     return hira;
    case OSK_LAYOUT_KATA:     return kata;
    default:                  return en_lo;
    }
}
#undef K
#undef KA

static inline const char *osk_layout_name(osk_layout layout) {
    switch (layout) {
    case OSK_LAYOUT_EN_LOWER: return "EN";
    case OSK_LAYOUT_EN_UPPER: return "ABC";
    case OSK_LAYOUT_SYM:      return "123";
    case OSK_LAYOUT_HIRA:     return "\xE3\x81\x82";
    case OSK_LAYOUT_KATA:     return "\xE3\x82\xA2";
    default:                  return "EN";
    }
}

static inline int osk_can_confirm(const swkbd_osk *o) {
    return osk_utf16_len(o->text) >= o->min_chars;
}

static inline int osk_blocks_input(osk_phase p) { return p != OSK_IDLE; }

static inline int osk_can_mod_kana(const swkbd_osk *o) {
    if (o->layout != OSK_LAYOUT_HIRA && o->layout != OSK_LAYOUT_KATA) return 0;
    if (o->caret <= 0) return 0;
    int off = osk_prev_cp_off(o->text, o->caret);
    uint32_t cp = 0;
    osk_utf8_dec(o->text + off, (size_t)(o->caret - off), &cp);
    return osk_kana_cycle(cp) != 0;
}

static inline float osk_key_center_x(const osk_row *row, int col) {
    int total = 0, before = 0;
    for (int i = 0; i < row->count; i++) {
        if (i < col) before += row->keys[i].weight;
        total += row->keys[i].weight;
    }
    if (total <= 0) return 0.0f;
    return (before + 0.5f * row->keys[col].weight) / (float)total;
}

static inline int osk_closest_col(const osk_row *row, float x) {
    int best = 0;
    float best_d = 1e9f;
    for (int i = 0; i < row->count; i++) {
        float cx = osk_key_center_x(row, i);
        float d = cx > x ? cx - x : x - cx;
        if (d < best_d) { best_d = d; best = i; }
    }
    return best;
}

static inline void osk_sync_en_layout(swkbd_osk *o) {
    if (o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER)
        o->layout = (o->shift == OSK_SHIFT_OFF) ? OSK_LAYOUT_EN_LOWER : OSK_LAYOUT_EN_UPPER;
}

static inline int osk_is_ascii_alpha(const char *s) {
    unsigned char c = (unsigned char)s[0];
    return s[1] == '\0' && ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'));
}

static inline int osk_insert_utf8(swkbd_osk *o, const char *s) {
    if (!s || !*s) return 0;
    size_t cur = strlen(o->text), add = strlen(s);
    if (cur + add + 1 > sizeof o->text) {
        o->blocked_hint = 1; o->events |= OSK_EV_BLOCKED; o->dirty = 1;
        return 0;
    }
    if (o->max_chars > 0 && osk_utf16_len(o->text) + osk_utf16_len(s) > o->max_chars) {
        o->blocked_hint = 1; o->events |= OSK_EV_BLOCKED; o->dirty = 1;
        return 0;
    }
    if (o->caret < 0) o->caret = 0;
    if ((size_t)o->caret > cur) o->caret = (int)cur;
    memmove(o->text + o->caret + add, o->text + o->caret, cur - (size_t)o->caret + 1);
    memcpy(o->text + o->caret, s, add);
    o->caret += (int)add;
    o->blocked_hint = 0;
    o->events |= OSK_EV_TYPE;
    // One-shot Shift drops back to lowercase after typing a letter; auto-cap after space
    if (o->layout == OSK_LAYOUT_EN_UPPER && o->shift == OSK_SHIFT_ONCE && osk_is_ascii_alpha(s)) {
        o->shift = OSK_SHIFT_OFF;
        osk_sync_en_layout(o);
    } else if (o->layout == OSK_LAYOUT_EN_LOWER && o->shift == OSK_SHIFT_OFF && s[0] == ' ' && s[1] == '\0') {
        o->shift = OSK_SHIFT_ONCE;
        osk_sync_en_layout(o);
    }
    o->dirty = 1;
    return 1;
}

static inline int osk_backspace(swkbd_osk *o) {
    size_t cur = strlen(o->text);
    if (o->caret <= 0 || !cur) return 0;
    int off = osk_prev_cp_off(o->text, o->caret);
    memmove(o->text + off, o->text + o->caret, cur - (size_t)o->caret + 1);
    o->caret = off;
    o->blocked_hint = 0;
    o->events |= OSK_EV_DEL;
    // Re-arm auto-cap when cleared back to empty in EN
    if (o->text[0] == '\0' && (o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER) && o->shift == OSK_SHIFT_OFF) {
        o->shift = OSK_SHIFT_ONCE;
        osk_sync_en_layout(o);
    }
    o->dirty = 1;
    return 1;
}

static inline void osk_clear(swkbd_osk *o) {
    if (!o->text[0]) return;
    o->text[0] = '\0';
    o->caret = 0;
    o->blocked_hint = 0;
    o->events |= OSK_EV_DEL;
    if ((o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER) && o->shift == OSK_SHIFT_OFF) {
        o->shift = OSK_SHIFT_ONCE;
        osk_sync_en_layout(o);
    }
    o->dirty = 1;
}

static inline void osk_caret_move(swkbd_osk *o, int dir) {
    int n = (int)strlen(o->text);
    int next = dir < 0 ? osk_prev_cp_off(o->text, o->caret) : osk_next_cp_off(o->text, o->caret);
    if (next != o->caret && next >= 0 && next <= n) {
        o->caret = next;
        o->events |= OSK_EV_MOVE;
        o->dirty = 1;
    }
}

static inline int osk_apply_mod(swkbd_osk *o) {
    if (o->layout == OSK_LAYOUT_SYM) {
        o->layout = o->prev_non_sym;
        const osk_row *rows = osk_rows(o->layout);
        o->col = osk_closest_col(&rows[o->row], o->preferred_x);
        o->events |= OSK_EV_MODE;
        o->dirty = 1;
        return 1;
    }
    if (o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER) {
        o->shift = (osk_shift_mode)((o->shift + 1) % 3);   // off -> once -> lock -> off
        osk_sync_en_layout(o);
        o->events |= OSK_EV_MODE;
        o->dirty = 1;
        return 1;
    }
    if (o->caret <= 0) return 0;
    size_t n = strlen(o->text);
    int off = osk_prev_cp_off(o->text, o->caret);
    uint32_t cp = 0;
    osk_utf8_dec(o->text + off, (size_t)(o->caret - off), &cp);
    uint32_t next = osk_kana_cycle(cp);
    if (!next) {
        o->events |= OSK_EV_BLOCKED;
        return 0;
    }
    char enc[4];
    int new_k = osk_utf8_enc(next, enc);
    size_t tail = n - (size_t)o->caret + 1;
    if ((size_t)off + (size_t)new_k + tail > sizeof o->text) return 0;
    memmove(o->text + off + new_k, o->text + o->caret, tail);
    memcpy(o->text + off, enc, (size_t)new_k);
    o->caret = off + new_k;
    o->events |= OSK_EV_TYPE;
    o->dirty = 1;
    return 1;
}

static inline void osk_toggle_sym(swkbd_osk *o) {
    if (o->layout == OSK_LAYOUT_SYM) {
        o->layout = o->prev_non_sym;
    } else {
        o->prev_non_sym = o->layout;
        o->layout = OSK_LAYOUT_SYM;
    }
    const osk_row *rows = osk_rows(o->layout);
    o->col = osk_closest_col(&rows[o->row], o->preferred_x);
    o->events |= OSK_EV_MODE;
    o->dirty = 1;
}

static inline void osk_cycle_lang(swkbd_osk *o) {
    if (o->layout == OSK_LAYOUT_SYM) o->layout = o->prev_non_sym;
    if (o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER) o->layout = OSK_LAYOUT_HIRA;
    else if (o->layout == OSK_LAYOUT_HIRA) o->layout = OSK_LAYOUT_KATA;
    else { o->layout = (o->shift == OSK_SHIFT_OFF) ? OSK_LAYOUT_EN_LOWER : OSK_LAYOUT_EN_UPPER; }
    o->prev_non_sym = o->layout;
    const osk_row *rows = osk_rows(o->layout);
    o->col = osk_closest_col(&rows[o->row], o->preferred_x);
    o->events |= OSK_EV_MODE;
    o->dirty = 1;
}

static inline void osk_move(swkbd_osk *o, int dr, int dc) {
    const osk_row *rows = osk_rows(o->layout);
    int r = o->row, c = o->col;
    if (dr != 0) {
        r += dr;
        if (r < 0) r = OSK_ROWS - 1;
        if (r >= OSK_ROWS) r = 0;
        c = osk_closest_col(&rows[r], o->preferred_x);
    }
    if (dc != 0) {
        int count = rows[r].count;
        c += dc;
        if (c < 0) c = count - 1;
        if (c >= count) c = 0;
        o->preferred_x = osk_key_center_x(&rows[r], c);
    }
    if (r != o->row || c != o->col) {
        o->row = r;
        o->col = c;
        o->events |= OSK_EV_MOVE;
        o->dirty = 1;
    }
}

static inline void osk_confirm(swkbd_osk *o) {
    if (osk_can_confirm(o)) { o->phase = OSK_SETTLE; o->ok = 1; o->events |= OSK_EV_OK; o->dirty = 1; }
    else { o->blocked_hint = 1; o->events |= OSK_EV_BLOCKED; o->dirty = 1; }
}

static inline void osk_cancel(swkbd_osk *o) {
    o->phase = OSK_SETTLE; o->ok = 0; o->events |= OSK_EV_CANCEL; o->dirty = 1;
}

static inline void osk_activate_at(swkbd_osk *o, int r, int c) {
    const osk_row *rows = osk_rows(o->layout);
    if (r < 0 || r >= OSK_ROWS || c < 0 || c >= rows[r].count) return;
    o->row = r;
    o->col = c;
    o->preferred_x = osk_key_center_x(&rows[r], c);
    o->flash_row = r;
    o->flash_col = c;
    const osk_key *k = &rows[r].keys[c];
    switch (k->kind) {
    case OSK_KEY_TEXT:   osk_insert_utf8(o, k->label); break;
    case OSK_KEY_SPACE:  osk_insert_utf8(o, " "); break;
    case OSK_KEY_DEL:    osk_backspace(o); break;
    case OSK_KEY_MOD:    osk_apply_mod(o); break;
    case OSK_KEY_SYM:    osk_toggle_sym(o); break;
    case OSK_KEY_LANG:   osk_cycle_lang(o); break;
    case OSK_KEY_CANCEL: osk_cancel(o); break;
    case OSK_KEY_OK:     osk_confirm(o); break;
    }
}

static inline void osk_activate(swkbd_osk *o) {
    osk_activate_at(o, o->row, o->col);
}

static inline void osk_open_with_layout(swkbd_osk *o, const char *initial, int min_chars, int max_chars, uint32_t btns_now, osk_layout layout) {
    memset(o, 0, sizeof *o);
    o->phase = OSK_OPEN;
    if (layout == OSK_LAYOUT_SYM || layout >= OSK_LAYOUT_COUNT) layout = OSK_LAYOUT_EN_LOWER;
    o->layout = layout;
    o->prev_non_sym = layout;
    o->row = 1;
    o->col = 0;
    o->flash_row = -1;
    o->flash_col = -1;
    o->min_chars = min_chars > 0 ? min_chars : 0;
    o->max_chars = max_chars > 0 ? max_chars : 0;
    o->prev_btn = btns_now;
    if (initial && *initial) {
        snprintf(o->text, sizeof o->text, "%s", initial);
        o->caret = (int)strlen(o->text);
    }
    // Auto-capitalize first letter when opening an empty EN field
    if (o->text[0] == '\0' && (o->layout == OSK_LAYOUT_EN_LOWER || o->layout == OSK_LAYOUT_EN_UPPER)) {
        o->shift = OSK_SHIFT_ONCE;
        osk_sync_en_layout(o);
    } else if (o->layout == OSK_LAYOUT_EN_UPPER) {
        o->layout = OSK_LAYOUT_EN_LOWER;
    }
    o->preferred_x = osk_key_center_x(&osk_rows(o->layout)[o->row], o->col);
    o->dirty = 1;
}

static inline void osk_open(swkbd_osk *o, const char *initial, int min_chars, int max_chars, uint32_t btns_now) {
    osk_open_with_layout(o, initial, min_chars, max_chars, btns_now, OSK_LAYOUT_EN_LOWER);
}

static inline osk_phase osk_step(swkbd_osk *o, uint32_t btns, double now) {
    if (o->phase == OSK_IDLE) return OSK_IDLE;
    if (o->phase == OSK_SETTLE) {
        if ((btns & (OSK_IN_A | OSK_IN_B | OSK_IN_PLUS | OSK_IN_CANCEL)) == 0) {
            o->phase = OSK_IDLE;
            o->dirty = 1;
        }
        o->prev_btn = btns;
        return o->phase;
    }

    uint32_t edge = btns & ~o->prev_btn;
    o->prev_btn = btns;

    // Direction handling with hold-repeat
    uint32_t dir = btns & OSK_DIR_MASK;
    uint32_t dir_edge = edge & OSK_DIR_MASK;
    uint32_t move = 0;
    if (dir_edge) {
        move = dir_edge;
        o->held_dir = dir_edge;
        o->dir_next = now + OSK_REPEAT_DELAY;
    } else if (dir && (dir & o->held_dir) && now >= o->dir_next) {
        move = o->held_dir;
        o->dir_next = now + OSK_REPEAT_RATE;
    } else if (!dir) {
        o->held_dir = 0;
    }
    if (move & OSK_IN_UP)    osk_move(o, -1, 0);
    if (move & OSK_IN_DOWN)  osk_move(o,  1, 0);
    if (move & OSK_IN_LEFT)  osk_move(o,  0, -1);
    if (move & OSK_IN_RIGHT) osk_move(o,  0,  1);

    if (edge & OSK_IN_CANCEL) { o->phase = OSK_SETTLE; o->ok = 0; o->events |= OSK_EV_CANCEL; o->dirty = 1; return o->phase; }
    if (edge & OSK_IN_PLUS) {
        if (osk_can_confirm(o)) { o->phase = OSK_SETTLE; o->ok = 1; o->events |= OSK_EV_OK; o->dirty = 1; }
        else { o->blocked_hint = 1; o->events |= OSK_EV_BLOCKED; o->dirty = 1; }
        return o->phase;
    }
    if (edge & OSK_IN_L)     osk_caret_move(o, -1);
    if (edge & OSK_IN_R)     osk_caret_move(o,  1);
    if (edge & OSK_IN_ZL)    osk_clear(o);
    if (edge & OSK_IN_MINUS) osk_cycle_lang(o);
    if (edge & OSK_IN_Y)     osk_apply_mod(o);
    if (edge & OSK_IN_X)     osk_insert_utf8(o, " ");
    // Backspace: immediate on press, repeats while held
    if (edge & OSK_IN_B) {
        osk_backspace(o);
        o->del_next = now + OSK_REPEAT_DELAY;
    } else if ((btns & OSK_IN_B) && now >= o->del_next) {
        osk_backspace(o);
        o->del_next = now + OSK_DEL_RATE;
    }
    if (edge & OSK_IN_A) osk_activate(o);
    return o->phase;
}
