// A game framework's side of DmGame.h: compiled into DmGame.framework with the host, front_ios.m and the game's modules (project-framework.yml). It does for the
// app that loads it what main.m does for nxnative's own iPhone app (the environment, the log, the boot thread), and gives front_ios.m and DmGamepad.m what
// main.m and the Swift launcher give them there; the app draws its own settings, menu and messages.
#import <UIKit/UIKit.h>
#include <crt_externs.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "dm.h"
#include "front.h"
#include "dm_input.h"
#include "save_sync.h"
#include "session_events.h"
#include "DmGame.h"

int dm_main(int argc, char **argv);   // dm/host/main.c, compiled in with -Dmain=dm_main
UIViewController *front_ios_root(void);
void front_ios_focus_event(int ev);
void front_ios_audio_session(void);
void dm_ldn_leave(const char *why);

static char *g_argv[3]; static int g_boot_ok;
// What dm_game_start found and dm_game_end puts back, so a later session from another copy of the framework starts from the app's own settings: the environment (this file and
// the host set DM_SAVE and the others without overwriting, and env.txt's switches; a second session would take the first's), the working directory and stderr (the session's log)
static char **g_env0; static char g_cwd0[1024]; static int g_stderr0 = -1;
static UIViewController *g_root;
static void (*g_event)(dm_game_event, void *); static void *g_event_ctx;
static void (*g_menu)(void *); static void *g_menu_ctx;

int dm_game_api(void) { return DM_GAME_API; }
void dm_game_set_event_handler(void (*handler)(dm_game_event, void *), void *ctx) { g_event = handler; g_event_ctx = ctx; }
void dm_game_set_menu_handler(void (*handler)(void *), void *ctx) { g_menu = handler; g_menu_ctx = ctx; }

static void tell(dm_game_event ev) {
    dispatch_async(dispatch_get_main_queue(), ^{ if (g_event && !dm_dormant()) g_event(ev, g_event_ctx); });
}

static NSString *framework_dir(void) {
    Dl_info i;
    if (!dladdr((const void *)dm_game_start, &i) || !i.dli_fname) return nil;
    return [@(i.dli_fname) stringByDeletingLastPathComponent];
}

// dm/env.txt in the framework (the NSP script's --env-file): build-time defaults, after what the app set
static void bundle_switches(NSString *dm) {
    NSString *text = [NSString stringWithContentsOfFile:[dm stringByAppendingPathComponent:@"env.txt"] encoding:NSUTF8StringEncoding error:nil];
    for (NSString *line in [text componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        NSRange eq = [line rangeOfString:@"="];
        if ([line hasPrefix:@"#"] || eq.location == NSNotFound || eq.location == 0) continue;
        NSString *k = [[line substringToIndex:eq.location] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
        setenv(k.UTF8String, [line substringFromIndex:eq.location + 1].UTF8String, 0);
    }
}

static void root_env(const char *name, NSString *root, NSString *leaf) { setenv(name, [root stringByAppendingPathComponent:leaf].fileSystemRepresentation, 0); }

static void env_keep(void) {
    int n = 0; for (char **e = *_NSGetEnviron(); *e; e++) n++;
    g_env0 = calloc((size_t)n + 1, sizeof *g_env0);
    for (int i = 0; i < n; i++) g_env0[i] = strdup((*_NSGetEnviron())[i]);
    if (!getcwd(g_cwd0, sizeof g_cwd0)) g_cwd0[0] = 0;
    g_stderr0 = dup(STDERR_FILENO);
}
static const char *env_kept(const char *name, size_t len) {
    for (char **e = g_env0; e && *e; e++) if (!strncmp(*e, name, len) && (*e)[len] == '=') return *e + len + 1;
    return NULL;
}
static void env_put_back(void) {   // main thread, the image dormant
    int n = 0; for (char **e = *_NSGetEnviron(); *e; e++) n++;
    char **now = calloc((size_t)n + 1, sizeof *now);
    for (int i = 0; i < n; i++) now[i] = strdup((*_NSGetEnviron())[i]);
    for (int i = 0; i < n; i++) {
        char *eq = strchr(now[i], '='); if (!eq) continue;
        *eq = 0;
        const char *was = env_kept(now[i], strlen(now[i]));
        if (!was) unsetenv(now[i]);
        else if (strcmp(was, eq + 1)) setenv(now[i], was, 1);
    }
    for (char **e = g_env0; e && *e; e++) {   // what the session removed
        char *eq = strchr(*e, '='); if (!eq) continue;
        char name[256]; size_t len = (size_t)(eq - *e); if (len >= sizeof name) continue;
        memcpy(name, *e, len); name[len] = 0;
        if (!getenv(name)) setenv(name, eq + 1, 1);
    }
    for (int i = 0; i < n; i++) free(now[i]);
    free(now);
    if (g_cwd0[0]) chdir(g_cwd0);
    fflush(stderr);
    if (g_stderr0 >= 0) { dup2(g_stderr0, STDERR_FILENO); close(g_stderr0); g_stderr0 = -1; }
}

const char *dm_game_start(void) {
    static int once;
    if (once++) return "a game already started in this process";
    env_keep();
    NSFileManager *fm = NSFileManager.defaultManager;
    NSString *res = framework_dir(), *dm = [res stringByAppendingPathComponent:@"dm"];
    const char *r = getenv("DM_ROOT");
    if (!res) return "the framework cannot find its own folder";
    if (!r || !*r) return "DM_ROOT is not set: the folder this game keeps its saves, log and settings in";
    NSString *root = @(r);
    if (![fm createDirectoryAtPath:root withIntermediateDirectories:YES attributes:nil error:nil]) return "DM_ROOT cannot be made";
    const char *chosen = getenv("DM_LOG");
    NSString *log;
    if (chosen && *chosen) {   // the app names each session's file and keeps what it wants, as with the Mac launcher
        log = @(chosen);
        [fm createDirectoryAtPath:log.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
    } else {
        log = [root stringByAppendingPathComponent:@"log.txt"];
        NSString *prev = [root stringByAppendingPathComponent:@"log.prev.txt"];
        [fm removeItemAtPath:prev error:nil]; [fm moveItemAtPath:log toPath:prev error:nil];
    }
    if (freopen(log.fileSystemRepresentation, "w", stderr)) setvbuf(stderr, NULL, _IOLBF, 0);
    bundle_switches(dm);
    dm_session_events_init(r, dm_save_title(), 1);
    if ([fm fileExistsAtPath:[dm stringByAppendingPathComponent:@"programs.txt"]]) {
        fprintf(stderr, "[RED] boot: a game of several programs is not supported in a game framework\n");
        dm_session_events_end_boot_failed();
        return "a game of several programs is not supported in a game framework";
    }
    const char *romfs = getenv("DM_ROMFS"); struct stat st;
    if (!romfs || stat(romfs, &st)) {
        fprintf(stderr, "[RED] boot: no game files at DM_ROMFS=%s\n", romfs ?: "(not set)");
        dm_session_events_end_boot_failed();
        return "the game files are not at DM_ROMFS";
    }
    root_env("DM_SAVE", root, @"save");
    root_env("DM_TEMP", root, @"temp");
    root_env("DM_ALBUM_DIR", root, @"album");
    root_env("DM_SDCARD", root, @"sdmc");
    root_env("DM_SYSTEM_DIR", root, @"system");
    setenv("DM_GUEST_FILE_DIR", NSTemporaryDirectory().fileSystemRepresentation, 0);
    root_env("DM_FONT_DIR", dm, @"font");
    root_env("DM_NVN_SHMAP", dm, @"shader_map.tsv");
    NSString *control = [dm stringByAppendingPathComponent:@"control.nacp"];
    if ([fm fileExistsAtPath:control]) setenv("DM_CONTROL_NACP", control.fileSystemRepresentation, 0);
    NSString *lang = [[NSBundle bundleWithPath:res] objectForInfoDictionaryKey:@"DMLanguage"];
    if ([lang isKindOfClass:NSString.class] && lang.length) setenv("DM_LANG", lang.UTF8String, 0);
    fprintf(stderr, "boot: game framework %s, game files %s, shader libraries %s, pipeline archive %s\n", res.fileSystemRepresentation, romfs,
            getenv("DM_MSL_DIR") ?: "(none)", getenv("DM_PSO_BUNDLE") ?: "(none)");
    front_hud_env();
    chdir(r);
    g_argv[0] = strdup("dmhost"); g_argv[1] = strdup(dm.fileSystemRepresentation);
    dm_host_preload_start(2, g_argv);   // module tables, relocation and take-over in the background while the game view comes up
    g_boot_ok = 1;
    g_root = front_ios_root();
    return NULL;
}

void *dm_game_view_controller(void) { return (__bridge void *)g_root; }
void dm_game_focus(int event) { if (!dm_dormant()) front_ios_focus_event(event); }
void dm_game_hold_input(int hold) { if (!dm_dormant()) dm_input_hold(hold ? 1 : 0); }

void dm_game_stop(void) {
    if (!save_sync_flush(10000)) LOG("game framework: the save did not reach the cloud before the stop; it goes at the next start");
    dm_host_shutdown("the app's stop");
    for (;;) pause();
}

// dm_game_end: on its own thread, which stays parked once the image is dormant (hle_lifecycle.c dm_host_end); the main thread drops the framework's view controller, puts back
// what dm_game_start changed, and tells the app
typedef struct { void (*done)(void *); void *ctx; } end_t;
static void ended(void *arg) {
    end_t *e = arg;
    dispatch_async(dispatch_get_main_queue(), ^{
        g_root = nil;
        env_put_back();
        e->done(e->ctx);
    });
}
static void *end_thread(void *arg) {
    pthread_setname_np("dm game end");
    if (!save_sync_flush(10000)) LOG("game framework: the save did not reach the cloud before the end; it goes at the next start");
    if (g_boot_ok) dm_host_end("the app's end", ended, arg);
    else { ended(arg); for (;;) pause(); }   // no session started: nothing runs, nothing to stop
    return NULL;
}
void dm_game_end(void (*done)(void *ctx), void *ctx) {
    static _Atomic int once; if (atomic_exchange(&once, 1) || !done) return;
    end_t *e = malloc(sizeof *e); e->done = done; e->ctx = ctx;
    pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setstacksize(&a, 1u << 20);
    pthread_t t;
    if (pthread_create(&t, &a, end_thread, e)) { LOG("[RED] game framework: no thread for the end; the process exits as a quit does"); dm_game_stop(); }
    pthread_detach(t);
}

// ---- what front_ios.m and DmGamepad.m take from main.m and the Swift files in nxnative's own app ----
static void *boot_thread(void *p) {
    (void)p;
    static char alt[65536]; stack_t ss = {.ss_sp = alt, .ss_size = sizeof alt}; sigaltstack(&ss, 0);   // crash printing must work on the host thread too
    int rc = dm_main(2, g_argv);
    fprintf(stderr, "boot: dm_main returned %d\n", rc);
    return NULL;
}
void front_ios_boot(void) {
    static int once; if (once++ || !g_boot_ok) return;
    front_ios_audio_session();
    pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setstacksize(&a, 64u << 20);
    pthread_t t; pthread_create(&t, &a, boot_thread, NULL); pthread_detach(t);
}
int front_ios_boot_ok(void) { return g_boot_ok; }
const char *front_ios_boot_message(void) { return NULL; }
const char *front_ios_device_check(void) { return NULL; }   // the app checks the device before it offers the game
bool front_ios_hud_enabled_from_saved_choice(void) { return false; }
bool dm_show_launcher(void *view_controller, void (*done)(void)) { (void)view_controller; (void)done; return false; }   // the app showed its settings before the start
void dm_prewarm_upload_schedule(void) {}
void *dm_game_menu(void) { return NULL; }
void front_menu_open(void) { if (g_menu && !dm_dormant()) g_menu(g_menu_ctx); }

void front_first_frame(void) { tell(DM_GAME_EVENT_FIRST_FRAME); }

// iOS stopped running this process's GPU work (nvn_mtl.m gpu_lost_check): the saves go out, the other consoles see it leave local play, and the app says why
// before it ends the game (dm_game_stop); with no handler the process ends with status 70, as the Mac front end's does
void front_gpu_lost(void) {
    static _Atomic int once; if (atomic_exchange(&once, 1)) return;
    dm_session_events_end_gpu_lost();
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        dm_ldn_leave("iOS revoked the GPU");
        if (!save_sync_flush(10000)) LOG("game framework: the save did not reach the cloud after the GPU was lost; it goes at the next start");
        if (!g_event) _exit(70);
        tell(DM_GAME_EVENT_GPU_LOST);
    });
}
