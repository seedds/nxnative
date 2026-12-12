// Mac app launcher (CFBundleExecutable of the .app that dm/mac/pack_app.py packs): sets the host's environment from the bundle, then runs the Mac host (Contents/MacOS/dmhost) as a child.
// The host is not exec'ed: macOS privacy checks (TCC) attribute a child's file access to the app that launched it, while a launcher that hands its process over (a shell script exec'ing
// dmhost) gets EPERM on every open on a removable volume, with no prompt, signed or not. The launcher forwards SIGTERM / SIGINT / SIGHUP to the host and returns its exit code.
// Bundle layout: the signed data bundles in Contents/PlugIns hold RomFS (GameData), shader libraries (ShaderLibraries), DLC (AddOnContent), the pipeline archive (PipelineArchive) and
// other programs' RomFS (GameDataPrograms) (pack_app.py). Older apps hold them in Contents/Resources. Resources/dm holds the rewritten modules, the shader tables and pairs, font/ and env.txt;
// Resources/control.nacp and Resources/html stay in Resources (passed as DM_CONTROL_NACP and DM_HTML). Saves, the pipeline list and temporary files go to ~/Library/Application Support/nxnative/<title ID>/, the host's output to ~/Library/Logs/nxnative/<title ID>.log
// (the previous run's kept as <title ID>.prev.log). Environment switches: one KEY=VALUE per line in <Application Support folder>/env.txt, then Resources/dm/env.txt (the first one wins; neither
// replaces a variable already set), as the iOS app reads Documents/env.txt and dm/env.txt. Then dm/mac/Launcher.swift (sharing dm/ios/Sources/LauncherSettings.swift's LauncherModel)
// resolves the app's settings from Resources/dm/launcher.json: saved choices (launcher.<VAR> strings in the app's preferences domain, checked against launcher.json; DM_SAVED_CHOICES=0
// ignores them) and, for any unset setting, launcher.json's tested default.
// DM_KEYMAP and DM_PAD_MAP are saved choices too (launcher.DM_KEYMAP, launcher.DM_PAD_MAP) but have no launcher.json rows: saved_controls() checks them with the host's own
// parser (dm/host/input_map.h input_map_valid) on every launch (with or without the window), ignores any value the host would not take whole, and follows DM_SAVED_CHOICES=0.
// So the order is: the launch environment, the player's env.txt, the bundle's, saved choices, launcher.json's tested defaults, then the host's fallbacks (docs/frontends.md, Saved choices).
// Before the host starts, dm_mac_launcher runs in this process and puts the resolved settings into the environment while keeping what the launch environment and env files set
// (DM_ENV_LAUNCH_KEYS, DM_ENV_FILE_KEYS). DM_LAUNCHER=0 or --no-launcher (open <app> --args --no-launcher) starts the game without the window, applying the same resolved saved choices and
// defaults without writing preferences; so does "Show this window at launch" turned off.
#include <CoreFoundation/CoreFoundation.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "account_users.h"
#include "dm_lan_peers.h"
#include "input_map.h"
#include "romfs_image.h"
#include "save_sync.h"
#include "session_events.h"

extern char **environ;
void dm_mac_record_launch_keys(void);   // Launcher.swift: records settings from dm/launcher.json already set in the launch environment into DM_ENV_LAUNCH_KEYS
int dm_mac_launcher(int show_window);   // Launcher.swift: 1 = start the game (resolved settings in the environment), 0 = the player quit
void dm_prewarm_upload_schedule(void);
int dm_prewarm_manifest_update_cli(void);   // Launcher.swift: --update-prewarm, one JSON line on stdout, the exit status
int dm_mac_microphone_consent(void);
static pid_t g_child;
static char *g_file_keys;   // the variables the env files set (DM_ENV_FILE_KEYS)

static void add_key(char **list, const char *k) {   // a space-separated list of names
    char *s;
    if (asprintf(&s, "%s%s%s", *list ? *list : "", *list ? " " : "", k) < 0) { fputs("[RED] launcher: out of memory\n", stderr); exit(1); }
    free(*list); *list = s;
}

static void forward(int sig) { if (g_child > 0) kill(g_child, sig); }

static int info_string(const char *key, char *out, size_t n) {   // a string key of the bundle's Info.plist
    CFBundleRef b = CFBundleGetMainBundle(); if (!b) return 0;
    CFStringRef k = CFStringCreateWithCString(NULL, key, kCFStringEncodingUTF8);
    CFTypeRef v = CFBundleGetValueForInfoDictionaryKey(b, k); CFRelease(k);
    return v && CFGetTypeID(v) == CFStringGetTypeID() && CFStringGetCString(v, out, (CFIndex)n, kCFStringEncodingUTF8) && *out;
}

static void boot_failed(const char *id) {
    dm_session_events_init(NULL, id && *id ? id : NULL, 0);
    dm_session_events_end_boot_failed();
}

static void alert(const char *title, const char *msg) {   // a dialog (the app has no window of its own), and the same line on stderr
    fprintf(stderr, "[RED] %s\n", msg);
    char *script = "on run argv\ndisplay alert (item 1 of argv) message (item 2 of argv) as critical\nend run";
    char *argv[] = {"osascript", "-e", script, (char *)title, (char *)msg, NULL}; pid_t pid; int st;
    if (!posix_spawnp(&pid, "osascript", NULL, NULL, argv, environ)) while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
}

static int modules_present(const char *dm) {   // the packer's inventory detects even a missing binary/table pair
    CFBundleRef b = CFBundleGetMainBundle(); if (!b) return 0;
    CFTypeRef files = CFBundleGetValueForInfoDictionaryKey(b, CFSTR("DMModuleFiles"));
    if (!files || CFGetTypeID(files) != CFArrayGetTypeID() || !CFArrayGetCount(files)) return 0;
    for (CFIndex i = 0; i < CFArrayGetCount(files); i++) {
        CFTypeRef v = CFArrayGetValueAtIndex(files, i); char name[PATH_MAX], path[PATH_MAX]; struct stat st;
        if (CFGetTypeID(v) != CFStringGetTypeID() || !CFStringGetCString(v, name, sizeof name, kCFStringEncodingUTF8) || !*name || strchr(name, '/')) return 0;
        int n = snprintf(path, sizeof path, "%s/%s", dm, name);
        if (n < 0 || (size_t)n >= sizeof path || stat(path, &st) || !S_ISREG(st.st_mode) || access(path, R_OK)) return 0;
    }
    return 1;
}

static void nested_asset(char *out, size_t size, const char *contents, const char *bundle, const char *name) {
    snprintf(out, size, "%s/PlugIns/%s.bundle/Contents/Resources/%s", contents, bundle, name);
}

static int bundle_directory(char *out, size_t size, const char *contents, const char *res, const char *bundle, const char *name) {
    struct stat st;
    nested_asset(out, size, contents, bundle, name);
    if (!stat(out, &st) && S_ISDIR(st.st_mode)) return 1;
    snprintf(out, size, "%s/%s", res, name);
    return !stat(out, &st) && S_ISDIR(st.st_mode);
}

static void mkdirs(const char *path) {   // mkdir -p
    char p[PATH_MAX]; snprintf(p, sizeof p, "%s", path);
    for (char *s = p + 1; *s; s++) if (*s == '/') { *s = 0; mkdir(p, 0755); *s = '/'; }
    mkdir(p, 0755);
}

static void env_file(const char *path) {   // KEY=VALUE lines, # starts a comment; a variable already set stays
    FILE *f = fopen(path, "r"); if (!f) return;
    char ln[4096];
    while (fgets(ln, sizeof ln, f)) {
        char *s = ln; while (*s == ' ' || *s == '\t') s++;
        char *e = s + strlen(s); while (e > s && (e[-1] == '\n' || e[-1] == '\r' || e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
        char *eq = strchr(s, '=');
        if (*s == '#' || !eq || eq == s) continue;
        *eq = 0; char *k = s; for (char *t = eq - 1; t > k && (*t == ' ' || *t == '\t'); t--) *t = 0;
        if (!getenv(k)) { setenv(k, eq + 1, 0); add_key(&g_file_keys, k); fprintf(stderr, "launcher: env %s=%s (%s)\n", k, eq + 1, path); }
    }
    fclose(f);
}

// Saved control remaps (launcher.DM_KEYMAP, launcher.DM_PAD_MAP): validated whole by the host's parser (input_map.h), applied after launch env and env.txt on both windowed and no-window launches.
static void saved_control(CFStringRef domain, const char *env, int pad) {
    CFStringRef key = CFStringCreateWithFormat(NULL, NULL, CFSTR("launcher.%s"), env);
    if (!key) return;
    CFPropertyListRef v = CFPreferencesCopyAppValue(key, domain); CFRelease(key);
    if (!v) return;
    char s[1024];
    if (CFGetTypeID(v) != CFStringGetTypeID() || !CFStringGetCString(v, s, sizeof s, kCFStringEncodingUTF8))
        fprintf(stderr, "launcher: saved choice for %s ignored: not a string of at most %zu bytes\n", env, sizeof s - 1);
    else if (!input_map_valid(s, pad))
        fprintf(stderr, "launcher: saved choice %s=%s ignored: the host does not take it\n", env, s);
    else if (getenv(env))
        fprintf(stderr, "launcher: saved choice %s=%s not used: %s=%s is set (environment or env.txt)\n", env, s, env, getenv(env));
    else {
        setenv(env, s, 0);
        fprintf(stderr, "launcher: env %s=%s (saved choice)\n", env, s);
    }
    CFRelease(v);
}

static void saved_controls(void) {
    CFBundleRef bundle = CFBundleGetMainBundle();
    CFStringRef domain = bundle ? CFBundleGetIdentifier(bundle) : NULL;
    if (!domain) return;
    const char *off = getenv("DM_SAVED_CHOICES");
    if (off && !strcmp(off, "0")) { fprintf(stderr, "launcher: saved controls ignored (DM_SAVED_CHOICES=0)\n"); return; }
    CFPreferencesAppSynchronize(domain);
    saved_control(domain, "DM_KEYMAP", 0);
    saved_control(domain, "DM_PAD_MAP", 1);
}

// Local account (LauncherUsers.swift AccountUserRow, account.user in the app's preferences): selects DM_USER (1..8) for
// OpenPreselectedUser / TryOpenPreselectedUser and per-user cloud sync, with or without the window. A DM_USER set in the launch
// environment or an env file wins; invalid or unregistered slots fall back to user 1 (0). Returns the active 0-based slot.
static int account_user(void) {
    unsigned mask = dm_account_users_reload();
    const char *env = getenv("DM_USER");
    if (env && *env) {
        int slot = dm_account_parse_user_env(env);
        if (slot >= 0 && (mask & (1u << slot))) {
            char nick[64]; dm_account_nickname(slot, nick, sizeof nick);
            fprintf(stderr, "launcher: user %d (%s, from environment/env.txt)\n", slot + 1, nick);
            return slot;
        }
        fprintf(stderr, "launcher: DM_USER=%s ignored (%s); using user 1\n", env, slot < 0 ? "expected 1..8" : "not registered");
        return 0;
    }
    CFStringRef domain = CFBundleGetIdentifier(CFBundleGetMainBundle());
    if (!domain || !mask) return 0;
    CFPropertyListRef v = CFPreferencesCopyAppValue(CFSTR("account.user"), domain); char s[32];
    int slot = 0;
    if (v && CFGetTypeID(v) == CFStringGetTypeID() && CFStringGetCString(v, s, sizeof s, kCFStringEncodingUTF8) && *s) {
        int parsed = dm_account_parse_user_env(s);
        if (parsed >= 0 && (mask & (1u << parsed))) {
            slot = parsed;
            if (slot > 0) {
                char num[4], nick[64]; snprintf(num, sizeof num, "%d", slot + 1);
                setenv("DM_USER", num, 1);
                dm_account_nickname(slot, nick, sizeof nick);
                fprintf(stderr, "launcher: user %d (%s)\n", slot + 1, nick);
            }
        } else {
            fprintf(stderr, "launcher: saved account.user=%s ignored (%s); using user 1\n", s, parsed < 0 ? "expected 1..8" : "not registered");
        }
    }
    if (v) CFRelease(v);
    return slot;
}

// Cloud saves: the folder chosen in the settings window (Launcher.swift CloudSavesRow, cloudSaves.folder in the app's preferences) becomes DM_SAVE_SYNC
// (dm/host/save_sync.h), with or without the window; a DM_SAVE_SYNC the launch environment or an env file set wins. A front end may write the key too (docs/frontends.md, The cloud saves folder)
static void cloud_saves_folder(void) {
    CFStringRef domain = CFBundleGetIdentifier(CFBundleGetMainBundle());
    if (getenv("DM_SAVE_SYNC") || !domain) return;
    CFPropertyListRef v = CFPreferencesCopyAppValue(CFSTR("cloudSaves.folder"), domain); char s[PATH_MAX];
    if (v && CFGetTypeID(v) == CFStringGetTypeID() && CFStringGetCString(v, s, sizeof s, kCFStringEncodingUTF8) && *s) {
        setenv("DM_SAVE_SYNC", s, 1); fprintf(stderr, "launcher: cloud saves through %s\n", s);
    }
    if (v) CFRelease(v);
}

// Run after either launch path has applied its choices, before spawning dmhost. The bundle
// owns the OS permission request. Denial disables capture for this run, without changing the saved choice.
static void microphone_at_launch(void) {
    const char *enabled = getenv("DM_MIC");
    if (!enabled || strcmp(enabled, "1")) return;
    if (!CFBundleGetValueForInfoDictionaryKey(CFBundleGetMainBundle(), CFSTR("NSMicrophoneUsageDescription")) ||
        !dm_mac_microphone_consent()) {
        setenv("DM_MIC", "0", 1);
        return;
    }
    const char *ignore = getenv("DM_SAVED_CHOICES");
    CFStringRef domain = CFBundleGetIdentifier(CFBundleGetMainBundle());
    if (getenv("DM_MIC_DEVICE") || (ignore && !strcmp(ignore, "0")) || !domain) return;
    CFPropertyListRef value = CFPreferencesCopyAppValue(CFSTR("launcher.DM_MIC_DEVICE"), domain);
    char uid[256];
    if (value && CFGetTypeID(value) == CFStringGetTypeID() && CFStringGetCString(value, uid, sizeof uid, kCFStringEncodingUTF8) && *uid)
        setenv("DM_MIC_DEVICE", uid, 0);
    if (value) CFRelease(value);
}

// Permission only. The game process advertises; this process stays alive beside it and must not register a second console.
// A prompt that has not been answered yet does not hold the launch. The player's choice stays lan.
static void lan_at_launch(void) {
    const char *enabled = getenv("DM_NETWORK");
    if (!enabled || strcmp(enabled, "lan")) return;
    dm_lan_apply_saved_peers();
    dm_lan_request_access();
}

// Mods (docs/frontends.md, Mods): <sup>/mods.txt names the mods that are on, one folder of <sup>/mods per line, the first winning where two have the same file. Of each one:
//   - romfs/ (or the folder itself when it has no romfs/, exefs/ or aoc/) becomes a DM_ROMFS_OVERLAY folder
//   - exefs/ is not read at launch: its IPS and pchtxt patches are baked into the modules when the game is built (scripts/build_ipa_from_nsp.py --exefs-patches, DM_EXEFS_PATCHES)
//   - aoc/<index>/ becomes a DM_AOC_OVERLAY_<index> folder, over the add-on content of that index (hle_fs.c)
// A variable the launch environment or an env file set wins over the list
static void env_append(char **v, size_t *n, const char *p) {
    size_t k = strlen(p); char *o = realloc(*v, *n + k + 2); if (!o) return;
    *v = o; if (*n) o[(*n)++] = ':'; memcpy(o + *n, p, k + 1); *n += k;
}
static int is_dir(const char *p) { struct stat st; return !stat(p, &st) && S_ISDIR(st.st_mode); }
#define AOC_MAX 256
static void mods_overlay(const char *sup) {
    char p[PATH_MAX], ln[512], *rom = NULL, *aoc[AOC_MAX] = { 0 }; size_t nrom = 0, naoc[AOC_MAX] = { 0 };
    int keep_rom = getenv("DM_ROMFS_OVERLAY") != NULL;
    snprintf(p, sizeof p, "%s/mods.txt", sup);
    FILE *f = fopen(p, "r"); if (!f) return;
    while (fgets(ln, sizeof ln, f)) {
        char *s = ln; while (*s == ' ' || *s == '\t') s++;
        char *e = s + strlen(s); while (e > s && (e[-1] == '\n' || e[-1] == '\r' || e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
        if (!*s || *s == '#' || strchr(s, '/') || strchr(s, ':') || !strcmp(s, ".") || !strcmp(s, "..")) continue;
        char mod[PATH_MAX]; snprintf(mod, sizeof mod, "%s/mods/%s", sup, s);
        if (!is_dir(mod)) { fprintf(stderr, "[RED] launcher: mod %s: no folder %s\n", s, mod); continue; }
        char ex[PATH_MAX], ao[PATH_MAX]; snprintf(p, sizeof p, "%s/romfs", mod); snprintf(ex, sizeof ex, "%s/exefs", mod); snprintf(ao, sizeof ao, "%s/aoc", mod);
        int has_rom = is_dir(p), has_exe = is_dir(ex), has_aoc = is_dir(ao);
        if (has_rom) env_append(&rom, &nrom, p);
        else if (!has_exe && !has_aoc) env_append(&rom, &nrom, mod);   // the game's files directly in the mod's folder
        if (has_aoc) for (int i = 0; i < AOC_MAX; i++) { snprintf(p, sizeof p, "%s/%d", ao, i); if (is_dir(p)) env_append(&aoc[i], &naoc[i], p); }
        fprintf(stderr, "launcher: mod %s (%s%s%s%s)\n", s, mod, has_rom || (!has_exe && !has_aoc) ? ", files" : "", has_exe ? ", exefs patches (baked in at build)" : "", has_aoc ? ", add-on content files" : "");
    }
    fclose(f);
    if (rom && !keep_rom) setenv("DM_ROMFS_OVERLAY", rom, 1);
    for (int i = 0; i < AOC_MAX; i++) if (aoc[i]) {
        char key[40]; snprintf(key, sizeof key, "DM_AOC_OVERLAY_%d", i);
        if (!getenv(key)) setenv(key, aoc[i], 1);
        free(aoc[i]);
    }
    free(rom);
}

// A game of several programs (Super Mario 3D All-Stars): pack_app.py's table of them, with this app's paths filled in (it may move), for oe::ExecuteProgram (DM_PROGRAMS, hle_oe.c)
static void programs_table(const char *contents, const char *res, const char *sup) {
    char in[PATH_MAX], out[PATH_MAX]; snprintf(in, sizeof in, "%s/dm/programs.tsv", res); snprintf(out, sizeof out, "%s/programs.tsv", sup);
    FILE *f = fopen(in, "r"); if (!f) return;
    FILE *o = fopen(out, "w"); if (!o) { fprintf(stderr, "[RED] launcher: cannot write %s\n", out); fclose(f); return; }
    int c;
    while ((c = fgetc(f)) != EOF) {
        if (c != '@') { fputc(c, o); continue; }
        int k = fgetc(f), e = fgetc(f); const char *v = k == 'R' ? res : k == 'C' ? contents : k == 'S' ? sup : NULL;
        if (v && e == '@') fputs(v, o); else { fputc(c, o); if (k != EOF) fputc(k, o); if (e != EOF) fputc(e, o); }
    }
    fclose(f); fclose(o); setenv("DM_PROGRAMS", out, 0);
}

// Set the effective DM_SAVE before any launcher component (settings window, account selection, cloud save check,
// prewarm upload/update) reads it: unset or empty defaults to <sup>/save; a relative path anchors to <sup>,
// matching where the launcher chdirs before spawning dmhost.
static int resolve_save_env(const char *sup) {
    char resolved[PATH_MAX];
    const char *raw = getenv("DM_SAVE");
    if (!raw || !*raw) {
        if (!sup || !*sup) return 0;
        int n = snprintf(resolved, sizeof resolved, "%s/save", sup);
        if (n < 0 || (size_t)n >= sizeof resolved) return 0;
        setenv("DM_SAVE", resolved, 1);
        return 1;
    }
    if (raw[0] == '/') return 1;
    if (!sup || !*sup) return 0;
    int n = snprintf(resolved, sizeof resolved, "%s/%s", sup, raw);
    if (n < 0 || (size_t)n >= sizeof resolved) return 0;
    setenv("DM_SAVE", resolved, 1);
    return 1;
}

int main(int argc, char **argv) {
    char self[PATH_MAX], exe[PATH_MAX]; uint32_t n = sizeof self;
    if (_NSGetExecutablePath(self, &n) || !realpath(self, exe)) return 1;
    char contents[PATH_MAX], res[PATH_MAX], host[PATH_MAX], dm[PATH_MAX], romfs[PATH_MAX], p[PATH_MAX];
    snprintf(contents, sizeof contents, "%s", exe); *strrchr(contents, '/') = 0; *strrchr(contents, '/') = 0;   // .../Contents/MacOS/<launcher> → .../Contents
    snprintf(res, sizeof res, "%s/Resources", contents); snprintf(host, sizeof host, "%s/MacOS/dmhost", contents);
    snprintf(dm, sizeof dm, "%s/dm", res);
    char name[256] = "nxnative", id[64] = "", marker[512] = "", lang[32] = "";
    if (!info_string("CFBundleName", name, sizeof name)) snprintf(name, sizeof name, "nxnative");
    info_string("DMRomfsMarker", marker, sizeof marker); info_string("DMLanguage", lang, sizeof lang);
    if (!info_string("DMTitleID", id, sizeof id) || strchr(id, '/')) { boot_failed(NULL); alert(name, "This app has no title ID in its Info.plist (DMTitleID): pack it again with build_ipa_from_nsp.py --platform mac-app."); return 1; }
    for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--update-prewarm")) {
        // A front end's request (docs/frontends.md, DMLauncherCommands): the update the window's "Update prewarm list" button runs, without the window or the game. Before the
        // game-data checks, which alert, and before the log is rotated: the game's last log stays. The list goes beside the save (PrewarmManifestUpdate.destinationFile)
        const char *h = getenv("HOME");
        char sup[PATH_MAX] = "";
        if (h && *h) {
            snprintf(sup, sizeof sup, "%s/Library/Application Support/nxnative/%s", h, id);
            snprintf(p, sizeof p, "%s/env.txt", sup); env_file(p);
        }
        snprintf(p, sizeof p, "%s/env.txt", dm); env_file(p);
        free(g_file_keys); g_file_keys = NULL;
        if (!resolve_save_env(sup)) return 1;
        return dm_prewarm_manifest_update_cli();
    }
    struct stat st;
    nested_asset(romfs, sizeof romfs, contents, "GameData", "romfs.img");
    romfs_img *image = romfs_image_open(romfs);
    if (!image) {
        snprintf(romfs, sizeof romfs, "%s/romfs.img", res);
        image = romfs_image_open(romfs);
    }
    int valid_romfs = image != NULL;
    romfs_image_close(image);
    if (!valid_romfs) {
        valid_romfs = bundle_directory(romfs, sizeof romfs, contents, res, "GameData", "romfs");
        if (valid_romfs && *marker) {
            snprintf(p, sizeof p, "%s/%s", romfs, marker);
            valid_romfs = !stat(p, &st);
        }
    }
    if (access(host, X_OK) || !valid_romfs || !modules_present(dm)) {
        boot_failed(id);
        alert(name, "The game data inside this app is missing or incomplete (RomFS, Contents/Resources/dm or Contents/MacOS/dmhost): pack it again with build_ipa_from_nsp.py --platform mac-app.");
        return 1;
    }
    const char *home = getenv("HOME"); if (!home || !*home) { boot_failed(id); return 1; }
    char sup[PATH_MAX], save[PATH_MAX], temp[PATH_MAX], logs[PATH_MAX], log[PATH_MAX], prev[PATH_MAX];
    snprintf(sup, sizeof sup, "%s/Library/Application Support/nxnative/%s", home, id);
    snprintf(save, sizeof save, "%s/save", sup); snprintf(temp, sizeof temp, "%s/temp", sup);
    snprintf(logs, sizeof logs, "%s/Library/Logs/nxnative", home);
    snprintf(log, sizeof log, "%s/%s.log", logs, id); snprintf(prev, sizeof prev, "%s/%s.prev.log", logs, id);
    mkdirs(save); mkdirs(temp); mkdirs(logs);
    rename(log, prev);
    int fd = open(log, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); close(fd); setvbuf(stdout, NULL, _IOLBF, 0); }
    fprintf(stderr, "launcher: %s (%s), host %s\n", name, id, host);
    dm_mac_record_launch_keys();   // the settings the launch environment already set: fixed across env files and launcher defaults
    snprintf(p, sizeof p, "%s/env.txt", sup); env_file(p);
    snprintf(p, sizeof p, "%s/env.txt", dm); env_file(p);
    setenv("DM_ENV_FILE_KEYS", g_file_keys ? g_file_keys : "", 1);
    free(g_file_keys);
    resolve_save_env(sup);   // before the window, account selection, cloud check and prewarm: anchors relative DM_SAVE to sup
    int window = !(getenv("DM_LAUNCHER") && !strcmp(getenv("DM_LAUNCHER"), "0"));
    for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--no-launcher")) window = 0;
    if (!window) fprintf(stderr, "launcher: no settings window (DM_LAUNCHER=0 or --no-launcher)\n");
    if (!dm_mac_launcher(window)) return 0;   // Quit: no game
    saved_controls();
    int active_user = account_user();
    dm_prewarm_upload_schedule();
    cloud_saves_folder();
    microphone_at_launch();
    lan_at_launch();
    setenv("DM_ROOT", sup, 0); setenv("DM_ROMFS", romfs, 0); setenv("DM_TEMP", temp, 0);
    snprintf(p, sizeof p, "%s/Pictures/nxnative/%s", home, id); setenv("DM_ALBUM_DIR", p, 0);   // local album screenshots (hle_album.c); created lazily on first save
    mods_overlay(getenv("DM_ROOT"));
    snprintf(p, sizeof p, "%s/Library/Application Support/nxnative/system", home); setenv("DM_SYSTEM_DIR", p, 0);   // the player's own console files, for every game
    bundle_directory(p, sizeof p, contents, res, "ShaderLibraries", "msl"); setenv("DM_MSL_DIR", p, 0);
    snprintf(p, sizeof p, "%s/font", dm); setenv("DM_FONT_DIR", p, 0);
    snprintf(p, sizeof p, "%s/shader_map.tsv", dm); if (!stat(p, &st)) setenv("DM_NVN_SHMAP", p, 0);
    snprintf(p, sizeof p, "%s/shader_missing.txt", sup); setenv("DM_NVN_MISSING_KEYS", p, 0);   // the shaders this app's library lacked, for the next --seen-shaders build: a log is gone after two more starts (nvn_mtl.m shader_missing_note)
    snprintf(p, sizeof p, "%s/nvn-compiler/python/bin/python3", res);
    if (!access(p, X_OK)) {
        setenv("DM_NVN_RUNTIME_PYTHON", p, 0);
        snprintf(p, sizeof p, "%s/nvn-compiler/dm/gfx/tools/dmsh_live.py", res);
        setenv("DM_NVN_RUNTIME_COMPILER", p, 0);
        setenv("DM_NVN_RUNTIME_SOURCE", "1", 0);
    }
    if (bundle_directory(p, sizeof p, contents, res, "AddOnContent", "aoc")) setenv("DM_AOC_DIR", p, 0);
    if (bundle_directory(p, sizeof p, contents, res, "PipelineArchive", "pso")) setenv("DM_PSO_BUNDLE", p, 0);   // the bases of every shader pair: the first start builds none
    if (bundle_directory(p, sizeof p, contents, res, "GameDataPrograms", "romfs_programs")) setenv("DM_ROMFS_PROGRAMS", p, 0);
    snprintf(p, sizeof p, "%s/control.nacp", res); if (!stat(p, &st) && S_ISREG(st.st_mode)) setenv("DM_CONTROL_NACP", p, 0);
    snprintf(p, sizeof p, "%s/html", res); if (!stat(p, &st) && S_ISDIR(st.st_mode)) setenv("DM_HTML", p, 0);
    if (*lang) setenv("DM_LANG", lang, 0);
    setenv("DM_WINDOW", "1", 0); setenv("DM_AUDIO", "1", 0);
    programs_table(contents, res, sup);
    if (chdir(sup)) { fprintf(stderr, "[RED] launcher: cannot enter %s\n", sup); boot_failed(id); return 1; }
    struct sigaction sa = {.sa_handler = forward};   // no SA_RESTART: waitpid below sees EINTR and waits again
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL); sigaction(SIGINT, &sa, NULL); sigaction(SIGHUP, &sa, NULL);
    char *host_argv[] = {host, dm, NULL};
    int err = posix_spawn(&g_child, host, NULL, NULL, host_argv, environ);
    if (err) { fprintf(stderr, "[RED] launcher: cannot start %s: %s\n", host, strerror(err)); boot_failed(id); return 1; }
    int status;
    while (waitpid(g_child, &status, 0) < 0) if (errno != EINTR) return 1;
    // Cloud saves (DM_SAVE_SYNC, dm/host/save_sync.h): what the host committed and had not sent yet goes now, after a crash too (the committed save is whole whatever the host was doing)
    // DM_SAVE as the host had it: an env file or the launch environment may have set another folder than this app's own.
    // Always check active_user; also check any other registered user that already has a <save>.sync baseline (e.g., edited via ShowUserSelector or MountDeviceSaveData during the session),
    // without silently uploading an untouched, never-synced user's save.
    const char *base_save = getenv("DM_SAVE");
    if (base_save && *base_save) {
        unsigned mask = dm_account_users_reload();
        if (!mask) mask = 1u << active_user;
        mask |= 1u << active_user;
        int synced = 1;
        int sync_on = getenv("DM_SAVE_SYNC") != NULL;
        for (int u = 0; u < DM_USERS; u++) {
            if (!(mask & (1u << u))) continue;
            char user_save[PATH_MAX], sync_base[PATH_MAX];
            if (dm_account_save_dir(user_save, sizeof user_save, base_save, u)) continue;
            if (u != active_user) {
                if (!sync_on || snprintf(sync_base, sizeof sync_base, "%s.sync", user_save) >= (int)sizeof sync_base || access(sync_base, F_OK)) continue;
            }
            if (!save_sync_after_exit_user(user_save, id, u)) synced = 0;
        }
        if (!synced) fprintf(stderr, "launcher: the save did not reach the cloud; it goes at the next start\n");
    }
    if (WIFSIGNALED(status)) { fprintf(stderr, "launcher: the host stopped on signal %d\n", WTERMSIG(status)); return 128 + WTERMSIG(status); }
    fprintf(stderr, "launcher: the host exited with %d\n", WEXITSTATUS(status));
    return WEXITSTATUS(status);
}
