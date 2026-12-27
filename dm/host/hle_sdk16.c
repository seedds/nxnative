// System service interfaces used by games on newer SDKs (16.x): oe / time / pl (shared font) / vi vsync / diag.
// On the real device all of these go through Horizon system services (IPC); the host gives values directly or makes them "unavailable".
#include "hle.h"
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <pthread/qos.h>
#include <stdatomic.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

// ---------- oe ----------
HLE_FORCE("_ZN2nn2oe15SetCpuBoostModeENS0_12CpuBoostModeE", "CPU boost mode; the host does not scale clocks", void, h_oe_CpuBoost, int m) { (void)m; }
// DisplayVersion = char[16] (the application's display version): the 16-byte string from control.nacp (+0x3060), as Horizon serves it (Fate/hollow ataraxia REMASTERED 1.0.2 ships
// "1.0.2 b723" and parses the trailing build number 723 for its savedata version check); without control data (dumps / NUPs), falls back to the profile's build rows by main's build ID, else 1.0.0
HLE_FORCE("_ZN2nn2oe17GetDisplayVersionEPNS0_14DisplayVersionE", "display version (from control.nacp, else the main build ID)", void, h_oe_DispVer, char *v) {
    char nacp[16];
    if (!dm_control_read(0x3060, nacp, sizeof nacp, NULL, 0) && nacp[0]) {
        size_t n = strnlen(nacp, 15);
        memset(v, 0, 16); memcpy(v, nacp, n); return;
    }
    const dm_game_t *gp = dm_game_cur();
    const char *ver = "1.0.0";
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main"))
        for (int j = 0; j < gp->ndisplay_versions; j++) if (gp->display_versions[j].key && !strcmp(g_mod[i].build_id, gp->display_versions[j].key)) ver = gp->display_versions[j].val;
    memset(v, 0, 16); strlcpy(v, ver, 16);
}
HLE_FORCE("_ZN2nn2oe24GetExpectedVolumeBalanceEPfS1_", "system / application volume balance; the host always reports 1:1", void, h_oe_GetVolBal, float *sys, float *app) { *sys = 1.0f; *app = 1.0f; }
HLE_FORCE("_ZN2nn2oe24SetExpectedVolumeBalanceEff", "volume balance; the host ignores it", void, h_oe_SetVolBal, float sys, float app) { (void)sys; (void)app; }
// Program total active time (nn::TimeSpan, nanoseconds): the host's monotonic time since startup
HLE_FORCE("_ZN2nn2oe25GetProgramTotalActiveTimeEv", "total active time → time since the host started", int64_t, h_oe_ActiveTime, void) { return (int64_t)(now_ns() - g_t0_ns); }
// Enter/LeaveExitRequestHandlingSection live in hle_oe.c beside the notification queue

// ---------- time ----------
// CalendarTime = { int16 year; int8 month, day, hour, minute, second }, returned by value (within 8 bytes, in x0)
HLE_FORCE("_ZN2nn4time19ToCalendarTimeInUtcERKNS0_9PosixTimeE", "absolute seconds → UTC calendar (host gmtime_r)", uint64_t, h_time_ToCalUtc, const int64_t *t) {
    time_t v = (time_t)*t; struct tm tm; gmtime_r(&v, &tm);
    return (uint64_t)(uint16_t)(tm.tm_year + 1900) | (uint64_t)(uint8_t)(tm.tm_mon + 1) << 16 | (uint64_t)(uint8_t)tm.tm_mday << 24 |
           (uint64_t)(uint8_t)tm.tm_hour << 32 | (uint64_t)(uint8_t)tm.tm_min << 40 | (uint64_t)(uint8_t)tm.tm_sec << 48;
}
// LocationName (nn::time::GetDeviceLocationName) lives in hle_time.c beside ClockSnapshot and detail::GetDeviceLocationNameAndUpdatedTime
HLE_FORCE("_ZN2nn4time8FinalizeEv", "pairs with Initialize; the host has no session", Result, h_time_Finalize, void) { return RES_OK; }
// "Ensure network clock availability" async task: no request is sent; the finish event fires immediately and the result is failure. The object itself is untouched (constructor / destructor no-ops), the event lives in host static storage
static _Alignas(16) uint8_t g_ev_netclock[0x100];
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTaskC1Ev", "network clock task constructor; the host opens no session", void, h_time_NcCtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTaskD1Ev", "network clock task destructor; no session to close", void, h_time_NcDtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTask10InitializeENS_2os14EventClearModeE", "network clock task init (offline)", Result, h_time_NcInit, void *self, int mode) { (void)self; (void)mode; return RES_OK; }
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTask9StartTaskEv", "network clock task start: finishes at once with failure", Result, h_time_NcStart, void *self) { (void)self; hle_signal_system_event(g_ev_netclock); return RES_OK; }
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTask14GetFinishEventEv", "network clock task finish event: already signalled", void *, h_time_NcEvent, void *self) { (void)self; hle_signal_system_event(g_ev_netclock); return g_ev_netclock; }
HLE_FORCE("_ZN2nn4time39AsyncEnsureNetworkClockAvailabilityTask9GetResultEv", "network clock task result: offline, failure", Result, h_time_NcResult, void *self) { (void)self; return RES_FAIL; }

// The host has none of the original system shared fonts (0 standard / 1 Simplified Chinese / 2 Simplified Chinese extension / 3 Traditional Chinese / 4 Korean / 5 Nintendo extension) and uses stand-ins,
//   one file per type in $DM_FONT_DIR (font_file), all made by dm/tools/make_shared_fonts.py: types 0-4 are unhinted cuts of one source font (macOS's Arial Unicode), each with its type's characters,
//   type 5 holds button icons at the original private-use code points (make_ext_font.py; U+E0E0 = A button). A game sizes each nn::fontll engine's work memory for Nintendo's font of the type it loads,
//   and Arial Unicode as it is needs more than that (Mario Tennis Fever's 50 KB engine: 56-60 KB, LoadFont 201, then nro0+0xaef8a8 crashed on a null pointer); the cuts fit, on the game's own buffers
//   (docs/reference/services.md, "Shared font stand-ins sized for the game's font engines"). DM_SHARED_FONT (one font for types 0-4) and DM_SHARED_FONT_EXT (type 5) override the folder.
//   A type with no file takes the standard font, and that one macOS's Arial Unicode as it is, with a yellow line: some games' engines cannot load it (that path does not exist on iOS; the app ships dm/font/).
//   Without the extension font button icons draw as "?", everything else works.
// The game's own text uses the fonts in its RomFS; shared fonts are only used in a few places such as system names and button icons.
// Format: each font is BFTTF - an 8-byte header + the TTF (obfuscated by per-word XOR in the system archive). Wonder calls nn::fontll::ScalableFontEngineHelper::Decode(address, size) on the address
//   (SMBW sdk +0x3093c0), which deobfuscates in place and returns address + 8. Decode first checks the first word: if it is already the "decoded" marker (little-endian 0x18029a7f) it returns address + 8 without touching the data.
//   So the host provides the "decoded" marker + the TTF as is; the second word holds the obfuscated length as in the original (key 0x49621806: stored as bswap(length ^ key)). A raw TTF would be XORed into garbage as if it were ciphertext,
//   and the font engine then crashes on a wild pointer (SMBW main +0x107dbc0). Games that read the address as a TTF get it past the header (font_skip below).
typedef struct { uint8_t *p; size_t n; } font_t;
static font_t font_map(const char *p) {
    font_t f = {0}; int fd = open(p, O_RDONLY); struct stat st;
    if (fd < 0 || fstat(fd, &st)) { if (fd >= 0) close(fd); return f; }
    size_t n = (size_t)st.st_size;
    uint8_t *m = mmap(NULL, n + 8, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED) { LOG("[RED] shared font memory allocation failed (%zu bytes)", n + 8); close(fd); return f; }
    size_t got = 0; while (got < n) { ssize_t r = pread(fd, m + 8 + got, n - got, (off_t)got); if (r <= 0) break; got += (size_t)r; }
    close(fd);
    if (got != n) { LOG("[RED] shared font read short: %s (%zu / %zu bytes)", p, got, n); munmap(m, n + 8); return f; }
    uint32_t done = 0x18029a7fu, len = __builtin_bswap32((uint32_t)n ^ 0x49621806u);
    memcpy(m, &done, 4); memcpy(m + 4, &len, 4);
    f.p = m; f.n = n + 8; return f;
}
static font_t font_open(const char *path, const char *file) {   // path (an override), else $DM_FONT_DIR/file when file is given
    char buf[1024]; const char *dir = getenv("DM_FONT_DIR");
    if ((!path || !*path) && file && dir && *dir) { snprintf(buf, sizeof buf, "%s/%s", dir, file); path = buf; }
    if (!path || !*path) return (font_t){0};
    font_t f = font_map(path);
    if (f.p) LOG("shared font (%s): %s (%zu bytes, BFTTF 'decrypted' header + TTF as is)", file ? file : "fallback", path, f.n - 8);
    return f;
}
static pthread_mutex_t font_mu = PTHREAD_MUTEX_INITIALIZER;
#define FONT_TYPES 6
static const char *const font_file[FONT_TYPES] = {"standard.ttf", "chinese_simplified.ttf", "chinese_simplified_ext.ttf", "chinese_traditional.ttf", "korean.ttf", "nintendo_ext.ttf"};
static font_t font_by_type[FONT_TYPES];   // what each type is served: its own file, or the standard font's mapping
static font_t font_open_type(int type) {   // font_mu held; an empty font_t: the type takes the standard font
    if (type == 5) {
        font_t f = font_open(getenv("DM_SHARED_FONT_EXT"), font_file[5]);
        if (!f.p) LOG("[YELLOW] Nintendo extended shared font missing (dm/tools/make_shared_fonts.py makes nintendo_ext.ttf): button icons will be drawn as '?'");
        return f;
    }
    const char *one = getenv("DM_SHARED_FONT");   // one font for types 0-4
    if (type) return one && *one ? (font_t){0} : font_open(NULL, font_file[type]);
    font_t f = font_open(one, font_file[0]);
    if (!f.p && (f = font_open("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", NULL)).p)
        LOG("[YELLOW] no standard.ttf in DM_FONT_DIR: the shared fonts are macOS's Arial Unicode as it is, which some games' font engines cannot load (dm/tools/make_shared_fonts.py makes the set)");
    if (!f.p) LOG("[RED] cannot open the standard shared font (DM_FONT_DIR with dm/tools/make_shared_fonts.py's fonts, or DM_SHARED_FONT naming a TTF)");
    return f;
}
static font_t font_get(int type) {
    static int done[FONT_TYPES];
    if (type < 0 || type >= FONT_TYPES) type = 0;
    pthread_mutex_lock(&font_mu);
    if (!done[0]) { done[0] = 1; font_by_type[0] = font_open_type(0); }
    if (!done[type]) { done[type] = 1; font_t f = font_open_type(type); font_by_type[type] = f.p ? f : font_by_type[0]; }
    font_t f = font_by_type[type];
    pthread_mutex_unlock(&font_mu);
    return f;
}
// ScalableFontEngine::LoadFont takes the TTF itself, so a game that imports Decode (and gets the header, font_skip below) but hands the address straight to LoadFont gets it past the header:
//   The Legend of Zelda: Echoes of Wisdom (1.1.0, SDK 20.5.1) records shared fonts as type 0, calls no Decode for them, and with the header LoadFont failed with 403 and SetFont with 301 on every font,
//   every glyph lookup then returned null and main+0x8b37c crashed at address 0x38 (GitHub PR #55). Only the host's own BFTTF bases qualify; Decode's result (base + 8), game-owned font data and NULL pass as is.
static const void *font_payload(const void *p) {
    const void *r = p;
    pthread_mutex_lock(&font_mu);
    for (int t = 0; p && t < FONT_TYPES; t++) if (p == font_by_type[t].p) { r = (const uint8_t *)p + 8; break; }
    pthread_mutex_unlock(&font_mu);
    return r;
}
static uint32_t (*font_load)(void *, char *, const void *, unsigned, unsigned);
static pthread_once_t font_load_once = PTHREAD_ONCE_INIT;
static void font_load_init(void) {
    font_load = guest_sym("_ZN2nn6fontll18ScalableFontEngine8LoadFontEPcPKvjj");
    if (!font_load) die("ScalableFontEngine::LoadFont not found in the guest");
}
HLE_FORCE("_ZN2nn6fontll18ScalableFontEngine8LoadFontEPcPKvjj", "shared font BFTTF allocation base → TTF payload; parsing and errors stay in the SDK", uint32_t, h_font_LoadFont, void *self, char *name, const void *data, unsigned index, unsigned capacity) {
    pthread_once(&font_load_once, font_load_init);
    return font_load(self, name, font_payload(data), index, capacity);
}
// The address points straight at the TTF (past the 8-byte header) and the size excludes the header, except for a game on SDK 11 or later whose main imports ScalableFontEngineHelper::Decode
//   (dm_sdk_major, dm_game_imports; the profile's shared_font overrides). Super Mario 3D World + Bowser's Fury (SDK 10) records shared fonts as type 0 (main+0x975658), calls no Decode and hands the address
//   as is to ScalableFontEngine::LoadFont; with the header LoadFont fails with error 403 and SetFont with 301, every lookup of the "?" glyph then misses, and main+0x6c73c0 crashes on a null pointer.
//   Odyssey (7), Link's Awakening (8), Age of Calamity (9) and Three Houses (6) take it the same way. Unity's player hands the address and size of every type straight to FreeType's FT_New_Memory_Face
//   (Patrick's Parabox, SDK 13, Unity 2020.3: main+0x2390b0 maps its OS font names Switch_Font_STD … Switch_Font_NIN_Extended to types 0-5, then main+0x23b2e0), as libnx homebrew does with the same pl offsets;
//   with the header every face failed, so text the game's own font lacks (the Japanese, Korean and Chinese names in its language menu) drew nothing. Its main imports no Decode, as none of the Unity games'
//   does (Engage, Ace Attorney Investigations Collection, Brain Memory Training Academy); Wonder, Breath of the Wild, Tears of the Kingdom and Pokémon Legends: Z-A import it and pass the header to it
static size_t font_skip(void) {
    static int skip = -1;
    if (skip < 0) {
        if (DM_GAME_SHARED_FONT_TTF >= 0) {
            skip = DM_GAME_SHARED_FONT_TTF ? 8 : 0; LOG("shared font: %s (game profile shared_font)", skip ? "the TTF itself" : "BFTTF header + TTF");
        } else {
            int m = dm_sdk_major(), dec = dm_game_imports("_ZN2nn6fontll24ScalableFontEngineHelper6Decode"); skip = DM_SDK_OLD(m) || !dec ? 8 : 0;
            LOG("shared font: %s (SDK %d, main %s ScalableFontEngineHelper::Decode)", skip ? "the TTF itself" : "BFTTF header + TTF", m, dec ? "imports" : "does not import");
        }
    }
    return (size_t)skip;
}
HLE_FORCE("_ZN2nn2pl22GetSharedFontLoadStateENS0_14SharedFontTypeE", "shared font load state: loaded (1)", int, h_pl_LoadState, int type) { return font_get(type).p ? 1 : 0; }
HLE_FORCE("_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE", "shared font address → BFTTF header (archive shared_font ttf: the TTF itself)", const void *, h_pl_Addr, int type) { const uint8_t *p = font_get(type).p; return p ? p + font_skip() : NULL; }
// SDK 22's request to load the Switch 1 fonts into a buffer of the game's goes through the pl service, which the host does not serve, and any failure aborts (PR 1434): the stand-in fonts come from host memory, so the buffer is left as it is
HLE_FORCE("_ZN2nn2pl17RequestLoadNxFontEPvm", "load the shared fonts into the game's buffer; the stand-in fonts need none of it", void, h_pl_ReqNxFont, void *buf, size_t size) { (void)buf; (void)size; }
HLE_FORCE("_ZN2nn2pl17GetSharedFontSizeENS0_14SharedFontTypeE", "shared font size → 8-byte header + stand-in font file size (archive shared_font ttf: without the header)", size_t, h_pl_Size, int type) { font_t f = font_get(type); return f.p ? f.n - font_skip() : 0; }
// Every shared font at once (Rhythm Heaven Groove, SDK 21): the SDK asks the pl service for GetSharedFontInOrderOfPriority and, when the fonts are loaded, fills min(count, max) SharedFontData {u32 type; const void *address; size_t size}
//   (0x18 bytes) with the shared memory base + each font's offset (sdk+0x40f270), then returns whether they are loaded; the game retries every 10 ms until they are (main+0x501f04). The service's offsets point past each font's 8-byte
//   BFTTF header, and the game hands each address straight to ScalableFontEngine::LoadFont (main+0x501ff0), so this always gives the TTF itself, whatever the profile's shared_font. Unhooked, the SDK opens the pl service and aborts
//   in nn::sm::Initialize. All six types in their numeric order, whatever the language, as the pl service reimplementations do; a type with no stand-in of its own gives the standard font
typedef struct { uint32_t type, pad; const void *address; size_t size; } pl_font_data_t;
HLE_FORCE("_ZN2nn2pl13GetSharedFontEPiPNS0_14SharedFontDataEiNS_8settings12LanguageCodeE", "every shared font: the stand-in TTFs (past the BFTTF header), types 0-5 in order", unsigned, h_pl_GetSharedFont, int *count, pl_font_data_t *out, int max, uint64_t lang) {
    (void)lang; int n = 0;
    for (int t = 0; t < 6; t++) {
        font_t f = font_get(t); if (!f.p) continue;
        if (n < max) out[n] = (pl_font_data_t){ (uint32_t)t, 0, f.p + 8, f.n - 8 };
        n++;
    }
    *count = n; return n > 0;
}
// One built-in font (SDK 21's pl, Switch 2 and Switch 1 overloads; Splatoon Raiders, sdk+0x59a2b0 and sdk+0x59a670): fills {u8, u8, pad, const void *address, u64 size} from the service's reply and returns whether
//   it is loaded. Unhooked, the SDK connects to pl:u and aborts. The two bytes are the low bits of the reply's first word, which the game does not read (main+0x36c8518). Types 0-5 are the shared font types, by the
//   file names main maps to them (main+0x36c8020: nintendo_udsg-r_std, _org_zh-cn, _ext_zh-cn, udjxh-db_zh-tw, udsg-r_ko, nintendo_ext). The address is the same form as GetSharedFontAddress
typedef struct { uint8_t type, flag, pad[6]; const void *address; uint64_t size; } pl_builtin_font_t;
static unsigned pl_builtin_font(pl_builtin_font_t *out, int type) {
    font_t f = font_get(type); if (!f.p) return 0;
    *out = (pl_builtin_font_t){ .type = (uint8_t)type, .address = f.p + font_skip(), .size = f.n - font_skip() };
    return 1;
}
HLE_FORCE("_ZN2nn2pl18GetBuiltInFontDataEPNS0_17BuiltInFontDataNxENS0_17BuiltInFontTypeNxEb", "one built-in font (Switch 1 type): the stand-in TTFs", unsigned, h_pl_BuiltInNx, pl_builtin_font_t *out, int type, unsigned b) { (void)b; return pl_builtin_font(out, type); }
HLE_FORCE("_ZN2nn2pl18GetBuiltInFontDataEPNS0_20BuiltInFontDataOunceENS0_20BuiltInFontTypeOunceEb", "one built-in font (Switch 2 type): the stand-in TTFs", unsigned, h_pl_BuiltInOunce, pl_builtin_font_t *out, int type, unsigned b) { (void)b; return pl_builtin_font(out, type); }
// Several built-in fonts by a list of types (SDK 21's pl; Kirby and the Forgotten Land's Nintendo Switch 2 Edition, 04004D300C5AE001, calls the Switch 2 overload at boot, sdk+0x4fc780 in its v65536;
//   Splatoon Raiders' sdk+0x59a3c0 and, for Switch 1 types, sdk+0x59a720): the SDK takes at most 6 Switch 2 or 7 Switch 1 types, sends them to pl:u as one byte each, fills *count entries of
//   0x18 bytes in order, each as GetBuiltInFontData fills one, and returns whether the fonts are loaded; a failed request aborts. The Switch 2 overload has the service write *count whatever
//   the answer, the Switch 1 overload writes it only when the fonts are loaded. Unhooked, both abort on pl:u as GetBuiltInFontData does. Each type is filled as the takeover above fills it,
//   in the order asked; a type with no stand-in font is left out of the count
static unsigned pl_builtin_font_set(int *count, pl_builtin_font_t *out, const uint8_t *types, int n, int max, int count_if_unloaded) {
    int k = 0;
    for (int i = 0; i < n && i < max; i++) k += (int)pl_builtin_font(&out[k], types[i]);
    if (k > 0 || count_if_unloaded) *count = k;
    return k > 0;
}
HLE_FORCE("_ZN2nn2pl21GetBuiltInFontDataSetEPiPNS0_20BuiltInFontDataOunceEPKNS0_20BuiltInFontTypeOunceEiNS_8settings12LanguageCodeEb", "built-in fonts by a list of types (Switch 2 types, at most 6): the stand-in TTFs", unsigned, h_pl_BuiltInSetOunce, int *count, pl_builtin_font_t *out, const uint8_t *types, int n, uint64_t lang, unsigned b) {
    (void)lang; (void)b; return pl_builtin_font_set(count, out, types, n, 6, 1);
}
HLE_FORCE("_ZN2nn2pl21GetBuiltInFontDataSetEPiPNS0_17BuiltInFontDataNxEPKNS0_17BuiltInFontTypeNxEiNS_8settings12LanguageCodeEb", "built-in fonts by a list of types (Switch 1 types, at most 7): the stand-in TTFs", unsigned, h_pl_BuiltInSetNx, int *count, pl_builtin_font_t *out, const uint8_t *types, int n, uint64_t lang, unsigned b) {
    (void)lang; (void)b; return pl_builtin_font_set(count, out, types, n, 7, 0);
}
// Whether running on a Switch 2 (codename Ounce) (returns bool): the host reports false, as a Switch 1. Mario 1.2.1 uses it to decide whether to count add-on content (the upgrade pack) and suggest the Switch 2 Edition
HLE_FORCE("_ZN2nn2pl16IsRunningOnOunceEv", "running on Switch 2: no", unsigned, h_pl_IsOunce, void) { return 0; }
// The Legend of Zelda: Breath of the Wild (SDK 20): asks for the shared fonts to be loaded before querying their state; the host's stand-in fonts are there on demand. VR mode (the Labo VR goggles): the host never enters VR; the query is always false,
// and BeginVrMode returns what the SDK's own returns when pctl::CheckStereoVisionPermission refuses (hle_misc.c), 0xd08e (BotW's sdk+0x412970; Super Smash Bros. Ultimate tests it with cbz); EndVrMode is a no-op
HLE_FORCE("_ZN2nn2pl21RequestSharedFontLoadENS0_14SharedFontTypeE", "request shared font load; the stand-in font is always available, no-op", void, h_pl_ReqLoad, int type) { (void)type; }
HLE_FORCE("_ZN2nn2pl8IsVrModeEv", "VR mode: no", unsigned, h_pl_IsVr, void) { return 0; }
HLE_FORCE("_ZN2nn2pl11BeginVrModeEv", "enter VR mode (through am); the host does not: stereo vision not permitted", Result, h_pl_BeginVr, void) { LOG("pl::BeginVrMode (the host does not enter VR)"); return 0xd08e; }
HLE_FORCE("_ZN2nn2pl9EndVrModeEv", "leave VR mode (through am)", void, h_pl_EndVr, void) {}

// ---------- ec: shop applet (the upgrade-to-Switch-2-Edition page) ----------
// The shop is out of scope: no-op. The game does not look at the return value (both overloads are handled as returning nothing)
HLE_FORCE("_ZN2nn2ec40ShowShopApplicationInformationForUpgradeENS0_14UpgradeEditionE", "shop upgrade page, out of scope; no-op", void, h_ec_ShowUpg, int ed) { DM_APPLET("shop"); LOG("ec::ShowShopApplicationInformationForUpgrade(%d) (cut)", ed); }
HLE_FORCE("_ZN2nn2ec40ShowShopApplicationInformationForUpgradeENS0_14UpgradeEditionERKNS_7account10UserHandleE", "shop upgrade page (given user), out of scope; no-op", void, h_ec_ShowUpgU, int ed, const void *user) { DM_APPLET("shop"); (void)user; LOG("ec::ShowShopApplicationInformationForUpgrade(%d, user) (cut)", ed); }

// ---------- nfc: the NFC library beside nfp ----------
// A game can call nn::nfc itself next to nn::nfp (Hyrule Warriors: Definitive Edition, on entering amiibo); left in the SDK, nfc::Initialize connects to nfc:user, which the host lacks → abort.
// Without an amiibo on the reader the host answers NFC switched off (#708); once an amiibo is scanned (menu, DM_AMIIBO, or DM_CTL) IsNfcEnabled answers true so the game can try reading it.
static _Atomic int g_nfc_state;   // 0 uninitialized, 1 initialized
static void nfp_env_once(void);
int dm_amiibo_name(char *out, size_t cap);
HLE_FORCE("_ZN2nn3nfc10InitializeEv", "NFC library init; the host has no physical NFC reader", void, h_nfc_Init, void) {
    atomic_store(&g_nfc_state, 1); LOG("nfc::Initialize: no physical NFC reader (virtual amiibo via menu, DM_AMIIBO, or DM_CTL)");
}
HLE_FORCE("_ZN2nn3nfc8FinalizeEv", "NFC library finalize; no service session to close", void, h_nfc_Fini, void) { atomic_store(&g_nfc_state, 0); }
HLE_FORCE("_ZN2nn3nfc8GetStateEv", "NFC library state: uninitialized (0) / initialized (1)", int, h_nfc_State, void) { return atomic_load(&g_nfc_state); }
HLE_FORCE("_ZN2nn3nfc12IsNfcEnabledEv", "NFC switched on or off (returns bool): on when a virtual amiibo is on the reader, else off", unsigned, h_nfc_Enabled, void) {
    nfp_env_once(); return (unsigned)dm_amiibo_name(NULL, 0);
}

// ---------- nfp: amiibo ----------
// From Mario 1.2.1 the game initializes nfp at boot (v0 did not use it). The real SDK would connect to the sm: service, which the host lacks → abort, so the whole family is taken over.
// The host has no NFC reader: it reports one NFC device on the currently connected controller (same as hle_hid.c). With no amiibo file scanned its detection finds no tag, as real hardware with no
// amiibo at hand: the game's "touch an amiibo" screen appears as usual and cancelling leaves it, and operations that need a tag return "tag not found".
// GetState is the library's own state, as on Horizon: 0 until Initialize, 1 until Finalize. Breath of the Wild (main+0x128ec7c) and Tears of the Kingdom (main+0xca5200) call Initialize and attach their
// availability change event only when GetState is not 1; answering 1 before Initialize skipped the attach, and TotK's poll of that event (main+0x1fb991c) aborted in TryWaitSystemEvent (#613).
// A virtual amiibo (dm_amiibo_scan: the Mac window's Amiibo menu, DM_AMIIBO, DM_CTL "amiibo <file>") is a raw NTAG215 dump. Its UID, model block and write counter are plain and answered as they are.
// The owner, nickname and application area are encrypted with keys the host does not have: the host answers a registered amiibo owned by the default Mii, and keeps each amiibo's application
// area in <DM_SYSTEM_DIR>/host/amiibo/<UID>.area (empty until a game creates it, committed only by Create/Recreate/Flush). Open: reading a dump's own encrypted data (docs/reference/services.md)
#define NFP_RES(d) (115u | (uint32_t)(d) << 9)   // module 115 (nfp)
#define NFP_RES_WRONG_AREA_SIZE  NFP_RES(68)
#define NFP_RES_WRONG_STATE      NFP_RES(73)
#define NFP_RES_WRITE_FAILED     NFP_RES(88)
#define NFP_RES_TAG_NOT_FOUND    NFP_RES(97)
#define NFP_RES_AREA_NOT_CREATED NFP_RES(128)
#define NFP_RES_WRONG_AREA_ID    NFP_RES(152)
#define NFP_RES_AREA_EXISTS      NFP_RES(168)
enum { NFP_STATE_INIT = 0, NFP_STATE_SEARCH = 1, NFP_STATE_FOUND = 2, NFP_STATE_REMOVED = 3, NFP_STATE_MOUNTED = 4 };
#define NFP_AREA_SIZE 0xD8u
typedef struct { uint32_t id; uint8_t reserved[4]; } NfpDeviceHandle;
#define NFP_DEVICE_ID 0x4e465030u   // 'NFP0'
static pthread_mutex_t g_nfp_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_nfp_state;
static _Atomic int g_nfp_lib;   // the library state GetState answers: 0 uninitialized, 1 initialized
static struct {
    int present; char name[128]; uint8_t dump[0x60];
    int area_made, area_open, area_dirty; uint32_t area_id; uint8_t area[NFP_AREA_SIZE];
    uint64_t lift_ns, gen;   // lift_ns: now_ns() deadline to auto-lift after first Mount (0 = unarmed); gen: cancels stale dispatch_after_f timers
} g_tag;
static uint64_t g_nfp_ev_on, g_nfp_ev_off;
// A virtual amiibo scan models a physical tap: it waits indefinitely until the game finds and mounts it, then lifts automatically after a short hold window
// (NFP_STATE_REMOVED, DeactivateEvent signalled), so games that keep StartDetection open across scans (Tears of the Kingdom, Breath of the Wild) or wait on
// DeactivateEvent / GetDeviceState do not loop on a figure nobody lifts, and scanning another amiibo is not blocked. Unflushed area writes (area_dirty) defer
// lifting until Flush or Unmount.
#define NFP_TAP_HOLD_NS 500000000ull   // 0.5 s from first Mount
static uint64_t g_nfp_tap_hold_ns = NFP_TAP_HOLD_NS;
uint32_t hle_hid_connected_npad(void);
__attribute__((weak)) void dm_mii_default_charinfo(void *out) { memset(out, 0, 0x58); }   // hle_mii.c defines it; standalone host tests get a zeroed fallback
__attribute__((weak)) const char *dm_system_dir(char *buf, size_t n) {                    // hle_fs.c defines it; standalone host tests match its contract (returns $DM_SYSTEM_DIR without touching buf)
    const char *e = getenv("DM_SYSTEM_DIR"); if (e) return e;
    const char *r = getenv("DM_ROOT"), *h = getenv("HOME");
    snprintf(buf, n, "%s%s/run/platform/system", r && *r ? r : h && *h ? h : "/tmp", r && *r ? "" : "/dm-work");
    return buf;
}

static void nfp_uid(uint8_t uid[7]) { memcpy(uid, g_tag.dump, 3); memcpy(uid + 3, g_tag.dump + 4, 4); }
static int nfp_area_path(char *out, size_t n, int create_dirs) {
    char t[1024]; const char *sys = dm_system_dir(t, sizeof t);
    if (!*sys) return 0;
    uint8_t u[7]; nfp_uid(u);
    int k = snprintf(out, n, "%s/host/amiibo/%02X%02X%02X%02X%02X%02X%02X.area", sys, u[0], u[1], u[2], u[3], u[4], u[5], u[6]);
    if (k < 0 || (size_t)k >= n) return 0;
    if (create_dirs) {
        char *end = strrchr(out, '/');
        for (char *s = out + 1; end && s < end; s++) if (*s == '/') { *s = 0; mkdir(out, 0755); *s = '/'; }
        if (end) { *end = 0; mkdir(out, 0755); *end = '/'; }
    }
    return 1;
}
static void nfp_area_load(void) {
    g_tag.area_made = g_tag.area_open = g_tag.area_dirty = 0; g_tag.area_id = 0; memset(g_tag.area, 0, sizeof g_tag.area);
    char p[1100]; uint8_t raw[4 + NFP_AREA_SIZE];
    if (!nfp_area_path(p, sizeof p, 0)) return;
    FILE *f = fopen(p, "rb");
    if (!f) return;
    if (fread(raw, 1, sizeof raw, f) == sizeof raw) { memcpy(&g_tag.area_id, raw, 4); memcpy(g_tag.area, raw + 4, NFP_AREA_SIZE); g_tag.area_made = 1; }
    fclose(f);
}
static int nfp_area_save(void) {
    char p[1100], tmp[1110]; uint8_t raw[4 + NFP_AREA_SIZE];
    if (!nfp_area_path(p, sizeof p, 1) || snprintf(tmp, sizeof tmp, "%s.tmp", p) >= (int)sizeof tmp) {
        LOG("[RED] nfp: amiibo area path too long: kept for this run only"); return -1;
    }
    memcpy(raw, &g_tag.area_id, 4); memcpy(raw + 4, g_tag.area, NFP_AREA_SIZE);
    FILE *f = fopen(tmp, "wb");
    int ok = f && fwrite(raw, 1, sizeof raw, f) == sizeof raw;
    if (f && fclose(f)) ok = 0;
    if (ok && rename(tmp, p)) ok = 0;
    if (!ok) { unlink(tmp); LOG("[RED] nfp: cannot write %s: %s", p, strerror(errno)); return -1; }
    g_tag.area_dirty = 0; return 0;
}

// With g_nfp_mu held: lift the virtual tag off the reader and return the deactivate event binding to signal after unlocking (0 if none).
static uint64_t nfp_lift_locked(const char *why) {
    uint64_t ev = 0;
    if (g_tag.present) {
        g_tag.present = 0; g_tag.area_open = 0; g_tag.area_dirty = 0; g_tag.lift_ns = 0; g_tag.gen++;
        LOG("nfp: amiibo %s taken off the reader%s%s", g_tag.name, why ? ": " : "", why ? why : "");
        if (g_nfp_state == NFP_STATE_FOUND || g_nfp_state == NFP_STATE_MOUNTED) { g_nfp_state = NFP_STATE_REMOVED; ev = g_nfp_ev_off; }
    }
    return ev;
}
static void nfp_tap_timer(void *ctx) {
    uint64_t gen = (uint64_t)(uintptr_t)ctx, ev = 0;
    pthread_mutex_lock(&g_nfp_mu);
    if (g_tag.present && g_tag.gen == gen && !g_tag.area_dirty && g_tag.lift_ns && now_ns() >= g_tag.lift_ns)
        ev = nfp_lift_locked("tap finished");
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
}
// With g_nfp_mu held: arm (or re-arm) the single-shot tap-lift timer from now.
static void nfp_arm_lift_locked(void) {
    uint64_t hold = g_nfp_tap_hold_ns;
    g_tag.lift_ns = now_ns() + hold;
    uint64_t gen = ++g_tag.gen;
    dispatch_after_f(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(hold + 1000000ull)),
                     dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), (void *)(uintptr_t)gen, nfp_tap_timer);
}
// With g_nfp_mu held: if the tap window has expired and no write is dirty, lift the tag now. Returns the deactivate binding to signal after unlocking.
static uint64_t nfp_expire_locked(void) {
    if (g_tag.present && !g_tag.area_dirty && g_tag.lift_ns && now_ns() >= g_tag.lift_ns)
        return nfp_lift_locked("tap finished");
    return 0;
}

int dm_amiibo_scan(const char *path) {
    if (!path || !*path) return 0;
    uint8_t raw[0x60]; FILE *f = fopen(path, "rb");
    size_t n = f ? fread(raw, 1, sizeof raw, f) : 0; long size = 0;
    if (f) { fseek(f, 0, SEEK_END); size = ftell(f); fclose(f); }
    if (n != sizeof raw || size < 520 || size > 4096 || raw[0x0C] != 0xF1 || raw[0x0D] != 0x10 || raw[0x0E] != 0xFF || raw[0x0F] != 0xEE || raw[0x5B] != 0x02) {
        LOG("[RED] nfp: %s is not an amiibo dump (a raw NTAG215 image of 520 to 572 bytes)", path); return 0;
    }
    uint64_t ev_off = 0, ev_on = 0;
    pthread_mutex_lock(&g_nfp_mu);
    ev_off = nfp_expire_locked();
    if (g_nfp_state == NFP_STATE_FOUND || g_nfp_state == NFP_STATE_MOUNTED) {
        LOG("nfp: %s ignored: %s is still active on the reader (remove it or wait for the game to finish)", path, g_tag.name);
        pthread_mutex_unlock(&g_nfp_mu); return -1;
    }
    memcpy(g_tag.dump, raw, sizeof raw); g_tag.present = 1; g_tag.lift_ns = 0; g_tag.gen++;
    const char *base = strrchr(path, '/'); snprintf(g_tag.name, sizeof g_tag.name, "%s", base ? base + 1 : path);
    char *dot = strrchr(g_tag.name, '.'); if (dot) *dot = 0;
    nfp_area_load();
    LOG("nfp: amiibo %s on the reader (model %02x%02x%02x%02x %02x%02x%02x%02x%s)", g_tag.name, raw[0x54], raw[0x55], raw[0x56], raw[0x57], raw[0x58], raw[0x59], raw[0x5A], raw[0x5B],
        g_tag.area_made ? ", with a saved application area" : "");
    if (g_nfp_state == NFP_STATE_SEARCH || g_nfp_state == NFP_STATE_REMOVED) {
        g_nfp_state = NFP_STATE_FOUND; ev_on = g_nfp_ev_on;
        LOG("nfp: amiibo %s found by the game", g_tag.name);
    }
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev_off) hle_signal_system_event_binding(ev_off);
    if (ev_on) hle_signal_system_event_binding(ev_on);
    return 1;
}
void dm_amiibo_remove(void) {
    pthread_mutex_lock(&g_nfp_mu);
    uint64_t ev = nfp_lift_locked(NULL);
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
}
int dm_amiibo_name(char *out, size_t cap) {
    pthread_mutex_lock(&g_nfp_mu);
    uint64_t ev = nfp_expire_locked();
    int have = g_tag.present;
    if (out && cap) { if (have) snprintf(out, cap, "%s", g_tag.name); else out[0] = 0; }
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
    return have;
}
static void nfp_env_once(void) {
    static _Atomic int env;
    const char *e = getenv("DM_AMIIBO");
    if (e && *e && !atomic_exchange(&env, 1)) dm_amiibo_scan(e);
}

static Result nfp_no_tag(const char *what) {
    static _Atomic int logged; if (!atomic_exchange(&logged, 1)) LOG("nfp: %s and other operations that need an amiibo tag → no tag found (none is on the reader)", what);
    return NFP_RES_TAG_NOT_FOUND;
}
// 0 with the lock held when the tag is there (and mounted, if asked); else the result to return, the lock released
static Result nfp_need(const char *what, int mounted) {
    pthread_mutex_lock(&g_nfp_mu);
    uint64_t ev = nfp_expire_locked();
    int have = g_nfp_state == NFP_STATE_FOUND || g_nfp_state == NFP_STATE_MOUNTED;
    if (have && (!mounted || g_nfp_state == NFP_STATE_MOUNTED)) return RES_OK;
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
    return have ? NFP_RES_WRONG_STATE : nfp_no_tag(what);
}
static void nfp_today(uint8_t *out) {
    time_t t = time(NULL); struct tm tm; localtime_r(&t, &tm);
    uint16_t y = (uint16_t)(tm.tm_year + 1900); memcpy(out, &y, 2); out[2] = (uint8_t)(tm.tm_mon + 1); out[3] = (uint8_t)tm.tm_mday;
}
static void nfp_register_info(uint8_t *out) {
    memset(out, 0, 0x100); dm_mii_default_charinfo(out); nfp_today(out + 0x58); strcpy((char *)out + 0x5C, "nxnative");
}

HLE_FORCE("_ZN2nn3nfp10InitializeEv", "amiibo library init; the host has one NFC device, which finds the amiibo file the player scans", void, h_nfp_Init, void) {
    atomic_store(&g_nfp_lib, 1); LOG("nfp::Initialize: one NFC device, which finds a scanned amiibo file");
    nfp_env_once();
}
// Kirby Air Riders initializes it with this one instead; the host has no extended application area
HLE_FORCE("_ZN2nn3nfp37InitializeWithExtendedApplicationAreaEv", "amiibo library init with the extended application area; the same device", void, h_nfp_InitExt, void) { h_nfp_Init(); }
HLE_FORCE("_ZN2nn3nfp29AttachAvailabilityChangeEventEPNS_2os15SystemEventTypeE", "NFC availability change event; bound to a kernel event, never signalled", void, h_nfp_AttachAvail, void *ev) { hle_bind_system_event(ev, 0); }
HLE_FORCE("_ZN2nn3nfp11ListDevicesEPNS0_12DeviceHandleEPii", "NFC device list: one device", Result, h_nfp_List, NfpDeviceHandle *out, int *n, int max) {
    *n = 0; if (max >= 1) { memset(&out[0], 0, sizeof out[0]); out[0].id = NFP_DEVICE_ID; *n = 1; }
    return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp9GetNpadIdEPjRKNS0_12DeviceHandleE", "controller the NFC device is on: the one connected now", Result, h_nfp_NpadId, uint32_t *out, const NfpDeviceHandle *h) { (void)h; *out = hle_hid_connected_npad(); return RES_OK; }
HLE_FORCE("_ZN2nn3nfp14StartDetectionERKNS0_12DeviceHandleE", "start tag detection: finds the scanned amiibo, if one is on the reader", Result, h_nfp_Start, const NfpDeviceHandle *h) { (void)h;
    uint64_t ev = 0;
    pthread_mutex_lock(&g_nfp_mu);
    g_nfp_state = NFP_STATE_SEARCH; g_tag.area_open = 0; g_tag.lift_ns = 0; g_tag.gen++;
    if (g_tag.present) { g_nfp_state = NFP_STATE_FOUND; ev = g_nfp_ev_on; LOG("nfp: amiibo %s found by the game", g_tag.name); }
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
    return RES_OK;
}
// A detection that found the amiibo ends with it: the next one needs a new scan, as a player lifts the figure off between uses (unflushed area writes are dropped)
HLE_FORCE("_ZN2nn3nfp13StopDetectionERKNS0_12DeviceHandleE", "stop tag detection", Result, h_nfp_Stop, const NfpDeviceHandle *h) { (void)h;
    pthread_mutex_lock(&g_nfp_mu);
    if (g_nfp_state >= NFP_STATE_FOUND && g_tag.present) g_tag.present = 0;
    g_nfp_state = NFP_STATE_INIT; g_tag.area_open = 0; g_tag.area_dirty = 0; g_tag.lift_ns = 0; g_tag.gen++;
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp14GetDeviceStateERKNS0_12DeviceHandleE", "device state: initialized / searching / tag found / removed / mounted", int, h_nfp_State, const NfpDeviceHandle *h) { (void)h;
    pthread_mutex_lock(&g_nfp_mu);
    uint64_t ev = nfp_expire_locked();
    int s = g_nfp_state;
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
    return s;
}
HLE_FORCE("_ZN2nn3nfp10GetTagInfoEPNS0_7TagInfoERKNS0_12DeviceHandleE", "tag info: the dump's UID, an NFC-A type 2 tag", Result, h_nfp_TagInfo, uint8_t *out, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("GetTagInfo", 0); if (r) return r;
    memset(out, 0, 0x58); nfp_uid(out); out[0x0A] = 7; uint32_t protocol = 1, type = 2; memcpy(out + 0x20, &protocol, 4); memcpy(out + 0x24, &type, 4);
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
// ModelInfo from the tag's model block (character ID 2 bytes, variant, figure type, model number big-endian, series): +0 character ID as on the tag, +2 variant, +3 series,
// +4 model number byte-swapped to the console's order, +6 figure type (libnx NfpModelInfo, Ryujinx; yuzu's ModelInfo has the two the other way round). The host had yuzu's order (issue #3538):
// Mario Kart 8 Deluxe 4.0.1 reads +3 (main+0x48629c) and switches on the series values 4-19 (Splatoon, Animal Crossing, Zelda, Kirby, Pikmin, Metroid), which a figure type (0-3) never is
HLE_FORCE("_ZN2nn3nfp12GetModelInfoEPNS0_9ModelInfoERKNS0_12DeviceHandleE", "model info: the dump's model block", Result, h_nfp_ModelInfo, uint8_t *out, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("GetModelInfo", 1); if (r) return r;
    const uint8_t *m = g_tag.dump + 0x54;
    memset(out, 0, 0x40); memcpy(out, m, 3); out[3] = m[6]; out[4] = m[5]; out[5] = m[4]; out[6] = m[3];
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
static Result nfp_mount(void) {
    Result r = nfp_need("Mount", 0); if (r) return r;
    if (g_nfp_state != NFP_STATE_FOUND) { pthread_mutex_unlock(&g_nfp_mu); return NFP_RES_WRONG_STATE; }
    if (!g_tag.lift_ns) nfp_arm_lift_locked();
    g_nfp_state = NFP_STATE_MOUNTED; g_tag.area_open = 0;
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp5MountERKNS0_12DeviceHandleENS0_9ModelTypeENS0_11MountTargetE", "mount the scanned amiibo", Result, h_nfp_Mount, const NfpDeviceHandle *h, int model, int target) { (void)h; (void)model; (void)target; return nfp_mount(); }
// Breath of the Wild (SDK 20) attaches the tag events and polls them: bound here, signalled when a scanned amiibo is found or taken away (unbound, the SDK's code reads a null pointer at sdk+0x3f2a78)
HLE_FORCE("_ZN2nn3nfp19AttachActivateEventEPNS_2os15SystemEventTypeERKNS0_12DeviceHandleE", "tag placed event: signalled when a scanned amiibo is found", Result, h_nfp_AttachAct, void *ev, const NfpDeviceHandle *h) { (void)h;
    hle_bind_system_event(ev, 0); uint64_t b = hle_system_event_binding(ev);
    pthread_mutex_lock(&g_nfp_mu); g_nfp_ev_on = b; pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp21AttachDeactivateEventEPNS_2os15SystemEventTypeERKNS0_12DeviceHandleE", "tag removed event: signalled when the amiibo is taken away", Result, h_nfp_AttachDeact, void *ev, const NfpDeviceHandle *h) { (void)h;
    hle_bind_system_event(ev, 0); uint64_t b = hle_system_event_binding(ev);
    pthread_mutex_lock(&g_nfp_mu); g_nfp_ev_off = b; pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp5MountERKNS0_12DeviceHandleENS0_9ModelTypeE", "mount the scanned amiibo (two arguments)", Result, h_nfp_Mount2, const NfpDeviceHandle *h, int model) { (void)h; (void)model; return nfp_mount(); }
HLE_FORCE("_ZN2nn3nfp7UnmountERKNS0_12DeviceHandleE", "unmount the amiibo: it stays on the reader, unflushed area writes are dropped", Result, h_nfp_Unmount, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("Unmount", 1); if (r) return r;
    if (g_tag.area_dirty) nfp_area_load();
    g_nfp_state = NFP_STATE_FOUND; g_tag.area_open = 0;
    uint64_t ev = nfp_expire_locked();   // if dirty writes deferred an expired tap, lift now that Unmount discarded them
    pthread_mutex_unlock(&g_nfp_mu);
    if (ev) hle_signal_system_event_binding(ev);
    return RES_OK;
}
// CommonInfo: last write date (encrypted on the tag: today), write counter (plain, big-endian at 0x11), version, application area size
HLE_FORCE("_ZN2nn3nfp13GetCommonInfoEPNS0_10CommonInfoERKNS0_12DeviceHandleE", "common info: the dump's write counter, today's date", Result, h_nfp_CommonInfo, uint8_t *out, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("GetCommonInfo", 1); if (r) return r;
    memset(out, 0, 0x40); nfp_today(out); out[4] = g_tag.dump[0x12]; out[5] = g_tag.dump[0x11]; uint32_t size = NFP_AREA_SIZE; memcpy(out + 8, &size, 4);
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp15GetRegisterInfoEPNS0_12RegisterInfoERKNS0_12DeviceHandleE", "register info: the default Mii as the owner (the dump's own is encrypted)", Result, h_nfp_RegInfo, uint8_t *out, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("GetRegisterInfo", 1); if (r) return r;
    nfp_register_info(out);
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp8GetStateEv", "amiibo library state: uninitialized (0) / initialized (1)", int, h_nfp_LibState, void) { return atomic_load(&g_nfp_lib); }
HLE_FORCE("_ZN2nn3nfp8FinalizeEv", "amiibo library finalize: resets device state and event bindings", void, h_nfp_Fini, void) {
    atomic_store(&g_nfp_lib, 0);
    pthread_mutex_lock(&g_nfp_mu);
    if (g_nfp_state >= NFP_STATE_FOUND) g_tag.present = 0;
    g_nfp_state = NFP_STATE_INIT; g_tag.area_open = 0; g_tag.area_dirty = 0; g_tag.lift_ns = 0; g_tag.gen++;
    g_nfp_ev_on = 0; g_nfp_ev_off = 0;
    pthread_mutex_unlock(&g_nfp_mu);
}
HLE_FORCE("_ZN2nn3nfp5FlushERKNS0_12DeviceHandleE", "flush: the application area goes to its file", Result, h_nfp_Flush, const NfpDeviceHandle *h) { (void)h;
    Result r = nfp_need("Flush", 1); if (r) return r;
    int was_dirty = g_tag.area_dirty;
    if (g_tag.area_dirty && nfp_area_save()) r = NFP_RES_WRITE_FAILED;
    if (was_dirty && !g_tag.area_dirty && g_tag.lift_ns && now_ns() >= g_tag.lift_ns)
        nfp_arm_lift_locked();   // timer fired while dirty: give the game a tap window to Unmount / finish
    pthread_mutex_unlock(&g_nfp_mu); return r;
}
HLE_FORCE("_ZN2nn3nfp19OpenApplicationAreaERKNS0_12DeviceHandleEj", "open the amiibo's application area, if a game made one with this access ID", Result, h_nfp_OpenArea, const NfpDeviceHandle *h, uint32_t id) { (void)h;
    Result r = nfp_need("OpenApplicationArea", 1); if (r) return r;
    r = !g_tag.area_made ? NFP_RES_AREA_NOT_CREATED : g_tag.area_id != id ? NFP_RES_WRONG_AREA_ID : RES_OK;
    g_tag.area_open = r == RES_OK;
    LOG("nfp: OpenApplicationArea(%#x) on %s → %s", id, g_tag.name, r == RES_OK ? "opened" : g_tag.area_made ? "another game's" : "none yet (a dump's own is encrypted, the host starts each amiibo empty)");
    pthread_mutex_unlock(&g_nfp_mu); return r;
}
HLE_FORCE("_ZN2nn3nfp18GetApplicationAreaEPvPmRKNS0_12DeviceHandleEm", "read the application area", Result, h_nfp_GetArea, void *buf, uint64_t *n, const NfpDeviceHandle *h, uint64_t sz) { (void)h;
    if (n) *n = 0;
    Result r = nfp_need("GetApplicationArea", 1); if (r) return r;
    if (!g_tag.area_open) { pthread_mutex_unlock(&g_nfp_mu); return NFP_RES_AREA_NOT_CREATED; }
    if (sz > NFP_AREA_SIZE) sz = NFP_AREA_SIZE;
    if (buf && sz) memcpy(buf, g_tag.area, (size_t)sz); else sz = 0;
    if (n) *n = sz;
    pthread_mutex_unlock(&g_nfp_mu); return RES_OK;
}
HLE_FORCE("_ZN2nn3nfp18SetApplicationAreaERKNS0_12DeviceHandleEPKvm", "write the application area (committed by Flush)", Result, h_nfp_SetArea, const NfpDeviceHandle *h, const void *buf, uint64_t sz) { (void)h;
    Result r = nfp_need("SetApplicationArea", 1); if (r) return r;
    if (!g_tag.area_open) r = NFP_RES_AREA_NOT_CREATED;
    else if (sz > NFP_AREA_SIZE || (sz && !buf)) r = NFP_RES_WRONG_AREA_SIZE;
    else { memset(g_tag.area, 0, sizeof g_tag.area); if (sz) memcpy(g_tag.area, buf, (size_t)sz); g_tag.area_dirty = 1; }
    pthread_mutex_unlock(&g_nfp_mu); return r;
}
// ApplicationAreaCreateInfo: access ID (+0), initial data pointer (+8), initial data size as size_t (+0x10)
static Result nfp_create_area(const uint8_t *info, int again, const char *what) {
    Result r = nfp_need(what, 1); if (r) return r;
    if (!info) { pthread_mutex_unlock(&g_nfp_mu); return NFP_RES_WRONG_AREA_SIZE; }
    uint32_t id; const void *data; uint64_t size;
    memcpy(&id, info, 4); memcpy(&data, info + 8, 8); memcpy(&size, info + 0x10, 8);
    if (g_tag.area_made && !again) r = NFP_RES_AREA_EXISTS;
    else if (size > NFP_AREA_SIZE || (size && !data)) r = NFP_RES_WRONG_AREA_SIZE;
    else {
        int old_made = g_tag.area_made, old_open = g_tag.area_open, old_dirty = g_tag.area_dirty; uint32_t old_id = g_tag.area_id; uint8_t old_area[NFP_AREA_SIZE];
        memcpy(old_area, g_tag.area, sizeof old_area);
        memset(g_tag.area, 0, sizeof g_tag.area); if (size) memcpy(g_tag.area, data, (size_t)size);
        g_tag.area_id = id; g_tag.area_made = 1; g_tag.area_open = 0; g_tag.area_dirty = 1;
        if (nfp_area_save()) {
            memcpy(g_tag.area, old_area, sizeof old_area); g_tag.area_id = old_id; g_tag.area_made = old_made; g_tag.area_open = old_open; g_tag.area_dirty = old_dirty;
            r = NFP_RES_WRITE_FAILED;
        } else LOG("nfp: %s(%#x) on %s: %llu bytes", what, id, g_tag.name, (unsigned long long)size);
    }
    pthread_mutex_unlock(&g_nfp_mu); return r;
}
HLE_FORCE("_ZN2nn3nfp21CreateApplicationAreaERKNS0_12DeviceHandleERKNS0_25ApplicationAreaCreateInfoE", "create the application area in the amiibo's file", Result, h_nfp_CreateArea, const NfpDeviceHandle *h, const uint8_t *info) { (void)h; return nfp_create_area(info, 0, "CreateApplicationArea"); }
HLE_FORCE("_ZN2nn3nfp23RecreateApplicationAreaERKNS0_12DeviceHandleERKNS0_25ApplicationAreaCreateInfoE", "replace the application area in the amiibo's file", Result, h_nfp_RecreateArea, const NfpDeviceHandle *h, const uint8_t *info) { (void)h; return nfp_create_area(info, 1, "RecreateApplicationArea"); }
static Result nfp_no_ext(const char *what) { Result r = nfp_need(what, 1); if (r) return r; pthread_mutex_unlock(&g_nfp_mu); return NFP_RES_AREA_NOT_CREATED; }
HLE_FORCE("_ZN2nn3nfp26GetExtendedApplicationAreaEPvPmRKNS0_12DeviceHandleEm", "read extended application area: the host keeps none", Result, h_nfp_GetAreaExt, void *buf, uint64_t *n, const NfpDeviceHandle *h, uint64_t sz) { (void)buf; (void)h; (void)sz; if (n) *n = 0; return nfp_no_ext("GetExtendedApplicationArea"); }
HLE_FORCE("_ZN2nn3nfp26SetExtendedApplicationAreaERKNS0_12DeviceHandleEPKvm", "write extended application area: the host keeps none", Result, h_nfp_SetAreaExt, const NfpDeviceHandle *h, const void *buf, uint64_t sz) { (void)h; (void)buf; (void)sz; return nfp_no_ext("SetExtendedApplicationArea"); }
HLE_FORCE("_ZN2nn3nfp30GetExtendedApplicationAreaInfoEPNS0_27ExtendedApplicationAreaInfoERKNS0_12DeviceHandleE", "extended application area info: the host keeps none", Result, h_nfp_AreaExtInfo, void *out, const NfpDeviceHandle *h) { (void)out; (void)h; return nfp_no_ext("GetExtendedApplicationAreaInfo"); }
HLE_FORCE("_ZN2nn3nfp7RestoreERKNS0_12DeviceHandleE", "restore tag: a dump file is never damaged", Result, h_nfp_Restore, const NfpDeviceHandle *h) { (void)h; Result r = nfp_need("Restore", 0); if (r) return r; pthread_mutex_unlock(&g_nfp_mu); return RES_OK; }
HLE_FORCE("_ZN2nn3nfp13StartRestorerEPNS0_12DeviceHandleERKNS0_24AmiiboSettingsStartParamERKNS0_7TagInfoE", "amiibo restorer applet: unimplemented, no tag", Result, h_nfp_Restorer, NfpDeviceHandle *h, const void *p, const void *tag) { (void)h; (void)p; (void)tag; return nfp_no_tag("StartRestorer"); }
HLE_FORCE("_ZN2nn3nfp19StartGameDataEraserEPNS0_12DeviceHandleERKNS0_24AmiiboSettingsStartParamERKNS0_7TagInfoE", "amiibo game data eraser applet: unimplemented, no tag", Result, h_nfp_Eraser, NfpDeviceHandle *h, const void *p, const void *tag) { (void)h; (void)p; (void)tag; return nfp_no_tag("StartGameDataEraser"); }
HLE_FORCE("_ZN2nn3nfp29StartNicknameAndOwnerSettingsEPNS0_12DeviceHandleEPbPNS0_12RegisterInfoERKNS0_24AmiiboSettingsStartParamERKNS0_7TagInfoE", "amiibo nickname and owner settings applet: unimplemented, no tag", Result, h_nfp_Nick, NfpDeviceHandle *h, uint8_t *changed, void *reg, const void *p, const void *tag) { (void)h; (void)reg; (void)p; (void)tag; if (changed) *changed = 0; return nfp_no_tag("StartNicknameAndOwnerSettings"); }
HLE_FORCE("_ZN2nn3nfp29StartNicknameAndOwnerSettingsEPNS0_12DeviceHandleEPbPNS0_12RegisterInfoERKNS0_24AmiiboSettingsStartParamERKNS0_7TagInfoERKS4_", "amiibo nickname and owner settings applet (with the old register info): unimplemented, no tag", Result, h_nfp_Nick2, NfpDeviceHandle *h, uint8_t *changed, void *reg, const void *p, const void *tag, const void *old) { (void)h; (void)reg; (void)p; (void)tag; (void)old; if (changed) *changed = 0; return nfp_no_tag("StartNicknameAndOwnerSettings"); }

// ---------- vi: vsync event ----------
// The game passes a SystemEventType; after binding, a host thread fires it at 60 Hz, at 120 while 120 fps holds one tick of 1/120 s (nvn_vsync_hz; DM_VSYNC_HZ fixes another rate). While the display link presents, the event follows its ticks, as a
// Switch's follows its display: Super Mario Galaxy 2 runs the Wii's VI retrace (and with it each emulated frame) on this event, and on a clock of the host's own the frames drifted
// against the screen's vsyncs, two in some display-link ticks and none in others (iPhone: about one tick in seven, a stutter the frame-rate counter showed as 50 to 60).
// One thread per binding lifetime: repeated requests must not double its rate.
// A destroyed binding retires its worker even if another service reuses the same
// guest storage and handle number before the next tick (MacNativeGames dab728a).
void dm_host_helper_qos(qos_class_t q);   // hle_thread.c
typedef struct vsync_event { void *ev; uint64_t binding; struct vsync_event *next; int ls_slot; uint64_t ls_base; } vsync_event_t;   // ls_*: lockstep (vsync_thread)
static pthread_mutex_t g_vs_mu = PTHREAD_MUTEX_INITIALIZER;
static vsync_event_t *g_vs_events;
static int vsync_tick(vsync_event_t *v) {   // 0: the event is gone and this thread has left the table
    if (hle_signal_system_event_binding(v->binding)) return 1;
    pthread_mutex_lock(&g_vs_mu);
    vsync_event_t **p = &g_vs_events; while (*p && *p != v) p = &(*p)->next;
    if (*p) *p = v->next;
    pthread_mutex_unlock(&g_vs_mu);
    LOG("vi: vsync event %p destroyed by the game, its thread ends", v->ev);
    return 0;
}
__attribute__((weak)) int mtl_link_wait_vsync(uint64_t *seen, uint64_t timeout_ns) { (void)seen; (void)timeout_ns; return 0; }   // nvn_mtl.m
__attribute__((weak)) int nvn_vsync_hz(void) { return 60; }   // hle_nvn.c: 120 while 120 fps holds one tick of 1/120 s
// Sleep until dl (host monotonic ns) on time: macOS raw nanosleep carries up to ~25% timer slack
// (3-4 ms on a 16.67 ms vsync tick), which makes consecutive ticks land < 15 ms apart. Converge in
// 3/4 steps as hle_thread.c sleep_precise does.
static void vsync_sleep_until(uint64_t dl) {
    for (int i = 0; i < 16; i++) {
        uint64_t now = now_ns(); if (now + 20000 >= dl) return;
        uint64_t rem = dl - now, s = rem < 100000 ? rem : rem - rem / 4;
        struct timespec ts = {(time_t)(s / 1000000000ull), (long)(s % 1000000000ull)};
        nanosleep(&ts, NULL);
    }
}
// Lockstep (hle_thread.c host entries): the vsync thread takes part in the run order on the guest clock, one tick a period from the guest time of the game's
// GetDisplayVsyncEvent, so a game thread waiting on it wakes at a point of the game's own timeline, also before the first present
int dm_lockstep_host_slot(uint64_t *now); void dm_lockstep_host_begin(int slot, uint64_t gdl); void dm_lockstep_host_end(int slot);   // hle_thread.c
static void vsync_lockstep(vsync_event_t *v, const char *hz_env, uint64_t period) {
    for (uint64_t next = v->ls_base;;) {
        next += period; dm_lockstep_host_begin(v->ls_slot, next);
        int alive = vsync_tick(v);
        if (!hz_env) period = nvn_vsync_hz() == 120 ? 1000000000ull / 120 : 1000000000ull / 60;   // read on its turn: the game's own setting
        dm_lockstep_host_end(v->ls_slot);
        if (!alive) return;
    }
}
static void *vsync_thread(void *arg) {
    vsync_event_t *v = arg;
    dm_host_helper_qos(QOS_CLASS_USER_INTERACTIVE);   // the game paces frames on this event
    const char *e = getenv("DM_VSYNC_HZ"); double hz = e ? atof(e) : 60.0; if (hz <= 0) hz = 60.0;
    uint64_t period = (uint64_t)(1e9 / hz), next = now_ns() + period, seen = 0;
    if (dm_lockstep() && v->ls_slot >= 0) { vsync_lockstep(v, e, e ? period : 1000000000ull / 60); free(v); return NULL; }
    for (;;) {
        if (!e) period = nvn_vsync_hz() == 120 ? 1000000000ull / 120 : 1000000000ull / 60;   // follows 120 fps (a game that waits for each vblank is held to its rate)
        uint64_t lt = period > 1000000000ull / 60 ? 2 * period : 2 * (1000000000ull / 60);   // never less than two 60 Hz periods: a moved 120 Hz ProMotion callback (17-29 ms) is not a silent link
        if (!e && mtl_link_wait_vsync(&seen, lt)) { if (!vsync_tick(v)) break; next = now_ns() + period; continue; }
        vsync_sleep_until(next);
        if (!vsync_tick(v)) break;
        next += period; uint64_t after = now_ns(); if (after >= next) next = after + period;   // do not fire back-to-back catch-up ticks after a stall
    }
    free(v); return NULL;
}
// Image memory needed for an indirect layer (an applet's picture handed to the game to draw, such as the inline keyboard): on hardware it asks the vi service. Computed as linear RGBA8, 4 KB aligned (Super Mario 3D World + Bowser's Fury's inline keyboard asks for 1280x720)
HLE_FORCE("_ZN2nn2vi33GetIndirectImageMemoryRequirementEPmS1_ii", "indirect layer image memory: RGBA8 linear, 4 KB aligned", Result, h_vi_IndirectReq, size_t *size, size_t *align, int w, int h) {
    *size = ((size_t)(w > 0 ? w : 0) * (size_t)(h > 0 ? h : 0) * 4 + 0xfff) & ~(size_t)0xfff; *align = 0x1000; return RES_OK;
}
HLE_FORCE("_ZN2nn2vi20GetDisplayVsyncEventEPNS_2os15SystemEventTypeEPNS0_7DisplayE", "vsync event: a host thread signals it at 60 Hz", Result, h_vi_VsyncEvent, void *ev, void *disp) {
    (void)disp; hle_bind_system_event(ev, 1);
    uint64_t binding = hle_system_event_binding(ev);
    pthread_mutex_lock(&g_vs_mu);
    int running = 0; for (vsync_event_t *v = g_vs_events; v; v = v->next) running |= v->binding == binding;
    if (!running) {
        vsync_event_t *v = calloc(1, sizeof *v); if (!v) die("cannot allocate a vsync event");
        v->ev = ev; v->binding = binding; v->next = g_vs_events; g_vs_events = v;
        if (dm_lockstep()) v->ls_slot = dm_lockstep_host_slot(&v->ls_base);   // lockstep: taken here, on the game thread, at a fixed point of the run order
        pthread_t th; if (pthread_create(&th, NULL, vsync_thread, v)) die("cannot start the vsync thread"); pthread_detach(th);
    }
    pthread_mutex_unlock(&g_vs_mu);
    LOG("vi::GetDisplayVsyncEvent: %p signalled by the host at 60 Hz%s", ev, running ? " (its thread already runs)" : ""); return RES_OK;
}

// ---------- diag ----------
// The text after LogMetaData (NN_LOG) goes straight into the host log; an abort prints the call site and exits with a failure
HLE_FORCE("_ZN2nn4diag6detail7PutImplERKNS0_11LogMetaDataEPKcm", "game log → host log", void, h_diag_Put, const void *meta, const char *s, size_t n) {
    (void)meta; while (n && (s[n - 1] == '\n' || s[n - 1] == '\0')) n--; if (n) LOG("[game] %.*s", (int)n, s);
}
// Abort: report the call site (module + offset) and the guest backtrace, then exit
static void diag_abort(uint32_t res, void *lr) {
    module_t *m = module_of(lr);
    LOG("game called nn::diag abort: Result %#x, call site %s+%#llx", res, m ? m->name : "?", m ? (unsigned long long)((uint8_t *)lr - m->base) : (unsigned long long)(uintptr_t)lr);
    dm_backtrace((uint64_t)__builtin_frame_address(1));
    die("game aborted");
}
HLE_FORCE("_ZN2nn4diag6detail9AbortImplEv", "game aborted", void, h_diag_Abort0, void) { diag_abort(0, dm_bigstack_caller(__builtin_return_address(0))); }
HLE_FORCE("_ZN2nn4diag6detail9AbortImplEPKNS_6ResultE", "game aborted (with Result)", void, h_diag_AbortR, const uint32_t *r) { diag_abort(r ? *r : 0, dm_bigstack_caller(__builtin_return_address(0))); }
HLE_FORCE("_ZN2nn4diag12GetBacktraceEPmi", "backtrace; the host provides none (0 frames)", int, h_diag_Bt, uint64_t *out, int n) { (void)out; (void)n; return 0; }
// An assert, a C++ exception that nothing caught (std::terminate) or an SDK check reached VAbortImpl: print where it came from and the message's FORMAT, which
// names the failure on its own ("libc++abi: terminating due to uncaught exception of type ...", Well Dweller's first boot). The arguments the format would fill
// are not expanded: the host cannot read a __va_list the guest built (its register save area holds the guest's general-purpose registers, and the pointers in
// it are the ones libc++abi passed by value, so the host's vsnprintf prints rubbish where %s is).
HLE_FORCE("_ZN2nn4diag6detail10VAbortImplEPKcS3_S3_iPKNS_6ResultEPKNS_2os17UserExceptionInfoES3_RSt9__va_list", "SDK abort message", void, h_diag_VAbort,
          const char *fn, const char *expr, const char *file, int line, const void *res, const void *info, const char *fmt, void *ap) {
    (void)info; (void)ap;
    LOG("[diag] abort at %s: %s (%s:%d) message format %s", fn ? fn : "?", expr ? expr : "?", file ? file : "?", line, fmt ? fmt : "?");
    diag_abort(res ? *(const uint32_t *)res : 0, dm_bigstack_caller(__builtin_return_address(0)));   // VAbortImpl never returns to its caller
}
HLE_FORCE("_ZN2nn4diag13GetSymbolNameEPcmm", "symbol name; the host provides none (empty string)", uint64_t, h_diag_SymName, char *buf, size_t n, uint64_t addr) { (void)addr; if (buf && n) buf[0] = 0; return 0; }

// ---------- settings: language enum <-> language code ----------
// On the real device MakeLanguageCode asks the settings service; the table is public and fixed (nn::settings::Language order). LanguageCode = char[8].
// The settings-service fallback lists the first 18 codes. Make and the comparisons also know Polish (18) and Thai (19).
enum { LANG_FALLBACK_COUNT = 18 };
static const char *const k_lang_code[] = {"ja", "en-US", "fr", "de", "it", "es", "zh-CN", "ko", "nl", "pt", "ru", "zh-TW", "en-GB", "fr-CA", "es-419", "zh-Hans", "zh-Hant", "pt-BR", "pl", "th"};
// The real operators compare bytes with MakeLanguageCode(lang). Older games (Super Mario Odyssey, SDK 7.3.2) compare
// GetDesiredLanguage's code for Chinese only with Language::Chinese (6) and Taiwanese (11), so the system must hand
// them zh-CN / zh-TW, while DM_LANG carries zh-Hans / zh-Hant (the NSP script's spelling for the control data's
// Simplified and Traditional Chinese). Which spelling the system picks for a title is not known: both spellings of
// one script match here instead, in both operator directions. Do not rewrite GetDesiredLanguage or collapse Make /
// the available list: newer games use the distinct entries and their indices (SimplifiedChinese 15 / TraditionalChinese 16).
static unsigned language_code_matches(int32_t lang, const char *code) {
    if ((unsigned)lang >= sizeof k_lang_code / sizeof *k_lang_code) return 0;
    if (!strncmp(k_lang_code[lang], code, 8)) return 1;
    switch (lang) {
        case 6:  return !strncmp(code, "zh-Hans", 8);
        case 15: return !strncmp(code, "zh-CN", 8);
        case 11: return !strncmp(code, "zh-Hant", 8);
        case 16: return !strncmp(code, "zh-TW", 8);
        default: return 0;
    }
}
HLE_FORCE("_ZN2nn8settingseqERKNS0_8LanguageERKNS0_12LanguageCodeE", "language enum vs. language code comparison (returns bool)", unsigned, h_set_LangEq, const int32_t *lang, const char *code) {
    return language_code_matches(*lang, code);
}
// The reversed comparison and making a code from the enum (Super Mario 3D World + Bowser's Fury, SDK 10: its first comparison in nnMain connected to the settings service)
HLE_FORCE("_ZN2nn8settingseqERKNS0_12LanguageCodeERKNS0_8LanguageE", "language code vs. language enum comparison (returns bool)", unsigned, h_set_LangEq2, const char *code, const int32_t *lang) {
    return language_code_matches(*lang, code);
}
HLE_FORCE("_ZN2nn8settings12LanguageCode4MakeENS0_8LanguageE", "language enum → language code (8 bytes returned by value)", uint64_t, h_set_LangMake, int lang) {
    char code[8] = {0};
    if ((unsigned)lang < sizeof k_lang_code / sizeof *k_lang_code) strncpy(code, k_lang_code[lang], sizeof code);
    uint64_t v; memcpy(&v, code, 8); return v;
}
// Before SDK 4 the wrappers use set commands 1/3, whose list is fixed at
// 15 entries. SDK 4+ uses the extensible commands 5/6 instead.
static int settings_language_count(void) {
    int major = dm_sdk_major();
    return major > 0 && major < 4 ? 15 : LANG_FALLBACK_COUNT;
}
// The legacy settings-service list in nn::settings::Language order. The loader leaves verified self-contained SDK implementations bound to their guest exports.
// Returns how many were written (Paper Mario: The Thousand-Year Door, SDK 15:
// nnMain asks for 32 and takes the index of GetDesiredLanguage's code in the list as its language, main+0x327888; the SDK's own version aborted in sm::Initialize)
HLE_FORCE("_ZN2nn8settings25GetAvailableLanguageCodesEPNS0_12LanguageCodeEi", "available language codes (settings-service fallback)", int, h_set_AvailLang, char *out, int count) {
    int n = 0, limit = settings_language_count();
    for (; n < count && n < limit; n++) { memset(out + 8 * n, 0, 8); strncpy(out + 8 * n, k_lang_code[n], 8); }
    return n;
}
// How many codes that list holds (Catherine: Full Body, SDK 8.2.1: nnMain compares LanguageCode::Make(0 … count − 1) with GetDesiredLanguage's code and keeps the matching index,
// main+0x117590; the SDK's own version aborted in sm::Initialize)
HLE_FORCE("_ZN2nn8settings29GetAvailableLanguageCodeCountEv", "number of available language codes (settings-service fallback)", int, h_set_AvailLangN, void) {
    return settings_language_count();
}
