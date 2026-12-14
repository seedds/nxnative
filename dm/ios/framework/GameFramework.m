// A game framework's side of DmGame.h: compiled into DmGame.framework with the host, front_ios.m and the game's modules (project-framework.yml). It does for the
// app that loads it what main.m does for nxnative's own iPhone app (the environment, the log, the boot thread), and gives front_ios.m and DmGamepad.m what
// main.m and the Swift launcher give them there; the app draws its own settings, menu and messages.
#import <UIKit/UIKit.h>
#include <dlfcn.h>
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
static UIViewController *g_root;
static void (*g_event)(dm_game_event, void *); static void *g_event_ctx;
static void (*g_menu)(void *); static void *g_menu_ctx;

int dm_game_api(void) { return DM_GAME_API; }
void dm_game_set_event_handler(void (*handler)(dm_game_event, void *), void *ctx) { g_event = handler; g_event_ctx = ctx; }
void dm_game_set_menu_handler(void (*handler)(void *), void *ctx) { g_menu = handler; g_menu_ctx = ctx; }

static void tell(dm_game_event ev) {
    dispatch_async(dispatch_get_main_queue(), ^{ if (g_event) g_event(ev, g_event_ctx); });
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

const char *dm_game_start(void) {
    static int once;
    if (once++) return "a game already started in this process";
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
void dm_game_focus(int event) { front_ios_focus_event(event); }
void dm_game_hold_input(int hold) { dm_input_hold(hold ? 1 : 0); }

void dm_game_stop(void) {
    if (!save_sync_flush(10000)) LOG("game framework: the save did not reach the cloud before the stop; it goes at the next start");
    dm_host_shutdown("the app's stop");
    for (;;) pause();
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
void front_menu_open(void) { if (g_menu) g_menu(g_menu_ctx); }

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
