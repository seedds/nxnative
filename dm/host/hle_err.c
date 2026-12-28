// nn::err: the error library applet. On Horizon, a game's Show call launches the error applet (StartLibraryApplet / JoinLibraryApplet / CloseLibraryApplet; e.g. Ocarina of Time's
// sdk build ID 1643a838814f9c10c696f930ed681e7fa3fb9af8 at sdk+0x405510), displaying the error code (and for ApplicationErrorArg, the game's messages) until the player closes it.
// Here each stand-in takes applet focus (DM_APPLET("error")), releases its guest core while blocked (dm_thread_native_wait), logs the error, and presents a blocking native dialog
// via front_message (front.h). Without a window, or under scripted input (DM_KEYS / DM_CTL: nobody at the keyboard/screen), nothing is shown and the call returns at once,
// matching the controller applet (hle_hid.c). Network service errors stay log-only in hle_offline.c because the host itself cuts online services.
#include "hle.h"
#include "front.h"
#include "dm_input.h"

// Default for front ends (and unit tests) that do not implement front_message: nothing shown, log line only.
__attribute__((weak)) int front_message(const char *title, const char *text) { (void)title; (void)text; return -1; }

// ErrorCode formatting as nn::err::GetErrorCodeString (sdk+0x405100): "%04u-%04u" for category 2000..2999 and number <= 9999, else "2999-9999".
// ErrorCode is {uint32_t category, uint32_t number}, passed in one 64-bit register (MakeErrorCode, sdk+0x403c00).
#define ERR_CATEGORY_MIN 2000u
#define ERR_CATEGORY_MAX 2999u
#define ERR_NUMBER_MAX 9999u
#define ERR_CODE_LEN 16
void err_code_string(char out[ERR_CODE_LEN], uint64_t code) {
    uint32_t category = (uint32_t)code, number = (uint32_t)(code >> 32);
    if (category < ERR_CATEGORY_MIN || category > ERR_CATEGORY_MAX || number > ERR_NUMBER_MAX) { category = ERR_CATEGORY_MAX; number = ERR_NUMBER_MAX; }
    snprintf(out, ERR_CODE_LEN, "%04u-%04u", category, number);
}
// ConvertResultToErrorCode (sdk+0x4050e0): category = 2000 + module (bits 0..8), number = description (bits 9..21).
uint64_t err_code_of_result(Result r) { return (ERR_CATEGORY_MIN + (r & 0x1ff)) | (uint64_t)((r >> 9) & 0x1fff) << 32; }

// Strict UTF-8 check over n bytes (rejects overlong sequences, UTF-16 surrogates, and code points past U+10FFFF). Guest text is always passed as data, never as a format string.
int err_utf8_valid(const char *s, size_t n) {
    const uint8_t *p = (const uint8_t *)s, *end = p + n;
    while (p < end) {
        uint8_t c = *p++;
        if (c < 0x80) continue;
        int more = c >= 0xc2 && c <= 0xdf ? 1 : c >= 0xe0 && c <= 0xef ? 2 : c >= 0xf0 && c <= 0xf4 ? 3 : -1;
        if (more < 0 || end - p < more) return 0;
        uint8_t lo = 0x80, hi = 0xbf;
        if (c == 0xe0) lo = 0xa0; else if (c == 0xed) hi = 0x9f; else if (c == 0xf0) lo = 0x90; else if (c == 0xf4) hi = 0x8f;
        if (p[0] < lo || p[0] > hi) return 0;
        for (int i = 1; i < more; i++) if ((p[i] & 0xc0) != 0x80) return 0;
        p += more;
    }
    return 1;
}

// nn::err::ApplicationErrorArg (Horizon error applet ApplicationErrorArg / ErrorApplicationConfig, 0x1014 bytes; verified in Ocarina of Time's sdk):
//   +0x000 u8  header type / version (2, constructor sdk+0x405580)
//   +0x008 u32 application error code number (SetApplicationErrorCodeNumber, sdk+0x4058b0)
//   +0x00c u64 language code (GetLanguageCode, sdk+0x405be0)
//   +0x014 char[0x800] dialog message (SetDialogMessage, sdk+0x4058c0: at most 0x7ff bytes + NUL)
//   +0x814 char[0x800] full-screen details message (SetFullScreenMessage, sdk+0x4059d0: at most 0x7ff bytes + NUL)
#define APP_ARG_VERSION 2
#define APP_ARG_NUMBER 0x8
#define APP_ARG_DIALOG 0x14
#define APP_ARG_FULL_SCREEN 0x814
#define APP_ARG_MESSAGE_CAP 0x800
#define ERR_TEXT_CAP (2 * APP_ARG_MESSAGE_CAP + 2)

static const char *app_message(const uint8_t *arg, size_t off, char out[APP_ARG_MESSAGE_CAP]) {
    size_t n = strnlen((const char *)arg + off, APP_ARG_MESSAGE_CAP - 1);
    if (!n) return NULL;
    if (!err_utf8_valid((const char *)arg + off, n)) {
        LOG("[RED] err: the application error's message at +%#zx is not valid UTF-8; shown without it", off);
        return NULL;
    }
    memcpy(out, arg + off, n); out[n] = 0;
    return out;
}

// Pure formatter: reads ApplicationErrorArg into caller-provided buffers (safe on HLE_FORCE's 512 KB host stack, no shared mutable state).
// control.nacp +0x30A8 holds ApplicationErrorCodeCategory (char[8], e.g. "AW7KA"): on Horizon, application errors with a category and code 1..9999 format as "2-<Category>-%04u".
#define NACP_APP_ERR_CATEGORY 0x30a8
static int app_error_category(char out[9]) {
    uint8_t raw[8] = {0};
    if (dm_control_read(NACP_APP_ERR_CATEGORY, raw, sizeof raw, NULL, 0) != 0) return 0;
    size_t n = 0;
    while (n < sizeof raw && raw[n]) {
        if (raw[n] < 0x21 || raw[n] > 0x7e) return 0;
        out[n] = (char)raw[n];
        n++;
    }
    if (!n) return 0;
    out[n] = 0;
    return 1;
}

void err_app_dialog(const void *arg_, char *title, size_t title_cap, char *text, size_t text_cap) {
    if (!arg_) {
        LOG("[RED] err: ShowApplicationError called with a null argument; shown without its code number and messages");
        snprintf(title, title_cap, "Error"); snprintf(text, text_cap, "The game reported an error.");
        return;
    }
    const uint8_t *arg = arg_;
    if (arg[0] != APP_ARG_VERSION) {
        LOG("[RED] err: ApplicationErrorArg version %u, whose layout is not known: shown without its code number and messages", arg[0]);
        snprintf(title, title_cap, "Error"); snprintf(text, text_cap, "The game reported an error.");
        return;
    }
    uint32_t number; memcpy(&number, arg + APP_ARG_NUMBER, 4);
    char cat[9];
    if (number >= 1 && number <= ERR_NUMBER_MAX && app_error_category(cat))
        snprintf(title, title_cap, "Error code 2-%s-%04u", cat, number);
    else
        snprintf(title, title_cap, "Error code %u", number);
    char dialog[APP_ARG_MESSAGE_CAP], full[APP_ARG_MESSAGE_CAP];
    const char *d = app_message(arg, APP_ARG_DIALOG, dialog), *f = app_message(arg, APP_ARG_FULL_SCREEN, full);
    if (d && f && strcmp(d, f)) snprintf(text, text_cap, "%s\n\n%s", d, f);
    else if (d || f) snprintf(text, text_cap, "%s", d ? d : f);
    else snprintf(text, text_cap, "The game reported an error.");
}

// Serialize concurrent error dialogs across guest threads and release the guest core while waiting on g_show or front_message, so peers on the same core keep running.
static pthread_mutex_t g_show = PTHREAD_MUTEX_INITIALIZER;
static int scripted_input(void) { const char *keys = getenv("DM_KEYS"), *ctl = getenv("DM_CTL"); return (keys && *keys) || (ctl && *ctl); }

static int err_show_text(const char *title, const char *text) {
    dm_thread_native_wait(1);
    pthread_mutex_lock(&g_show);
    LOG("err: the game shows an error: %s: %s", title, text);
    int r = -1;
    if (!scripted_input()) {
        int box = front_metal_layer() != NULL;
        if (box) dm_input_hold(1);
        r = front_message(title, text);
        if (box) dm_input_hold(0);
    }   // blocks until dismissed, and what is pressed meanwhile is not the game's; -1: no window or unable to present
    LOG("err: %s", r > 0 ? "the player closed the error dialog" : "no dialog (no window or scripted input), the call returns");
    pthread_mutex_unlock(&g_show);
    dm_thread_native_wait(0);
    return r > 0;
}

int err_show_code(uint64_t code, const char *text) {
    char title[ERR_CODE_LEN + 16], c[ERR_CODE_LEN];
    err_code_string(c, code);
    snprintf(title, sizeof title, "Error code %s", c);
    return err_show_text(title, text);
}

int err_show_app(const void *arg) {
    char title[64], text[ERR_TEXT_CAP];
    err_app_dialog(arg, title, sizeof title, text, sizeof text);
    return err_show_text(title, text);
}

// nn::err::ErrorResultVariant: {uint32_t state; union { Result r; ErrorCode c; } at +4} (constructors sdk+0x405c00 / sdk+0x405c20; GetState sdk+0x405ca0).
// The SDK's ShowError(ErrorResultVariant) (sdk+0x403f30) shows state 1 (Result) or state 2 (ErrorCode) and aborts on any other state; the host logs that case.
int err_show_variant(const void *v_) {
    if (!v_) {
        LOG("[RED] err: ShowError called with a null ErrorResultVariant; nothing shown");
        return 0;
    }
    const uint8_t *v = v_; uint32_t state; memcpy(&state, v, 4);
    if (state == 1) { Result r; memcpy(&r, v + 4, 4); return err_show_code(err_code_of_result(r), "The game reported this error."); }
    if (state == 2) { uint64_t code; memcpy(&code, v + 4, 8); return err_show_code(code, "The game reported this error."); }
    LOG("[RED] err: ShowError of an ErrorResultVariant in state %u, which holds no error (the SDK aborts on it); nothing shown", state);
    return 0;
}

// Version error Results handed to the applet by the SDK: 0xc8a2 (2162-0100), 0xcaa2 (2162-0101), and 0xcca2 (2162-0102; verified across six Switch 2 SDKs, module 162, descriptions 100..102).
#define RES_APP_VERSION 0xc8a2u
#define RES_AOC_VERSION 0xcaa2u
#define RES_AOC_UPGRADE_VERSION 0xcca2u

HLE_FORCE("_ZN2nn3err9ShowErrorENS_6ResultE", "error applet: a dialog with the Result's code (front_message)", void, h_err_ShowError, Result r) {
    DM_APPLET("error");
    LOG("err::ShowError Result=%#x (module %u, description %u)", r, r & 0x1ff, (r >> 9) & 0x1fff);
    err_show_code(err_code_of_result(r), "The game reported this error.");
}
HLE_FORCE("_ZN2nn3err9ShowErrorENS0_9ErrorCodeE", "error applet: a dialog with the error code (front_message)", void, h_err_ShowCode, uint64_t code) {
    DM_APPLET("error");
    err_show_code(code, "The game reported this error.");
}
HLE_FORCE("_ZN2nn3err9ShowErrorERKNS0_18ErrorResultVariantE", "error applet: a dialog with the variant's code (front_message)", void, h_err_ShowVar, const void *v) {
    DM_APPLET("error");
    err_show_variant(v);
}
HLE_FORCE("_ZN2nn3err40ShowUnacceptableAddOnContentVersionErrorEv", "add-on content version error applet: a dialog with its code (front_message)", void, h_err_AocVer, void) {
    DM_APPLET("error");
    err_show_code(err_code_of_result(RES_AOC_VERSION), "The add-on content cannot be used with this version of the game.");
}
// A Switch 2 Edition's program calls this when its upgrade add-on is older than it needs: Super Mario Bros. Wonder's Switch 2 program 1.2.1 reads aocup:/System/AocUpgradeVersion.txt
// and stops below 3 (main+0x132b9b4). Keep the [RED] diagnostic line and show the SDK's Result code (0xcca2 -> 2162-0102) with the actionable message.
HLE_FORCE("_ZN2nn3err50ShowUnacceptableAddOnContentForUpgradeVersionErrorEv", "upgrade add-on too old error applet: a dialog with its code (front_message)", void, h_err_AocUpgVer, void) {
    DM_APPLET("error");
    LOG("[RED] game asks to show an error: its upgrade add-on content is older than this program needs (pack the add-on of the same version as the game)");
    err_show_code(err_code_of_result(RES_AOC_UPGRADE_VERSION), "The upgrade add-on content is older than this version of the game needs. Pack the add-on of the same version as the game.");
}
HLE_FORCE("_ZN2nn3err39ShowUnacceptableApplicationVersionErrorEv", "game version error applet: a dialog with its code (front_message)", void, h_err_AppVer, void) {
    DM_APPLET("error");
    err_show_code(err_code_of_result(RES_APP_VERSION), "This version of the game cannot be used.");
}
// Pokémon Legends: Z-A (SDK 19): the application's own error screen (an error code number and two messages in ApplicationErrorArg) goes through the error applet as well.
HLE_FORCE("_ZN2nn3err20ShowApplicationErrorERKNS0_19ApplicationErrorArgE", "application error applet: a dialog with the game's code number and message (front_message)", void, h_err_ShowApp, const void *arg) {
    DM_APPLET("error");
    err_show_app(arg);
}
// Network service error overloads (ShowNetworkServiceError(ErrorCode / Result)) stay log-only in hle_offline.c.
