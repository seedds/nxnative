// nn::oe (application operating environment): on the real device the console state is queried through the am/oe services; the host gives fixed state directly.
// oe::Initialize is in hle_sdkinit.c, not here.
// Environment switches: DM_OPMODE=0 handheld / 1 console (default: the profile's op_mode, console unless set; console corresponds to the console-mode render profile); DM_LANG=language code (default: first supported language in control.nacp, else en-US; the apps set it from Info.plist DMLanguage).
#include "hle.h"
#include "front.h"
#include "account_users.h"

// The operation mode is runtime state (the front end can change it: iOS overheat downgrade switches to handheld): the single source is here, taken once from DM_OPMODE at startup, the environment variable is not read again afterwards
#include <stdatomic.h>
#include <errno.h>
#include <TargetConditionals.h>
#include <unistd.h>
static int write_launch_file(const char *path, const void *header, size_t hlen, const void *param, size_t n) {
    char *tmp;
    if (asprintf(&tmp, "%s.XXXXXX", path) < 0) return 0;
    int fd = mkstemp(tmp), ok = 0;
    if (fd >= 0) {
        FILE *f = fdopen(fd, "wb");
        if (f) {
            ok = (!hlen || fwrite(header, 1, hlen, f) == hlen) && (!n || fwrite(param, 1, n, f) == n);
            if (fclose(f)) ok = 0;
            if (ok) ok = rename(tmp, path) == 0;
        } else close(fd);
        if (!ok) unlink(tmp);
    }
    free(tmp);
    return ok;
}
#if !TARGET_OS_IPHONE
#include <crt_externs.h>
#include <mach-o/dyld.h>
#endif
static _Atomic int g_opmode = -1;
int dm_opmode(void) {
    int m = g_opmode;
    if (m < 0) { const char *e = getenv("DM_OPMODE"); int v = e ? atoi(e) : DM_GAME_OPMODE; int exp = -1; atomic_compare_exchange_strong(&g_opmode, &exp, v); m = g_opmode; }
    return m;
}
// ---------- System notification queue (AppletMessage): front end state changes → fetched by the game every frame with TryPopNotificationMessage ----------
// Message numbers the host sends: 4 exit (the player quit while the game holds the exit lock), 15 focus change, 30 operation mode change, 31 performance mode change, 95 startup logo disappeared
enum { MSG_EXIT = 4, MSG_FOCUS = 15, MSG_OPMODE = 30, MSG_PERFMODE = 31, MSG_STARTUP_LOGO = 95 };
#define MQ 32
static pthread_mutex_t g_mq_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_mq_ready = PTHREAD_COND_INITIALIZER;
static uint32_t g_mq[MQ]; static int g_mqh, g_mqn;
static _Atomic int g_ntf_opmode, g_ntf_perfmode;          // only pushed after the game turns it on with Set*NotificationEnabled
// Notification event (Hades main+0x3ed18c polls it every frame and pops one message each time it fires): the SDK's version returns the event oe::Initialize would have
// created, and the host's oe::Initialize is a no-op, so TryWaitSystemEvent asserted on it. A host-owned auto-clear SystemEvent instead, which follows the queue as the am service's
// does: signalled while a notification is queued, cleared when the last one is popped. Monster Hunter Rise's MessageSuperviseThread (main+0x6bc8fc4) waits on it with WaitAny,
// which does not clear it, then pops until the queue is empty; when the event was only ever signalled, the first focus change on iOS left it set and the thread spun on a core
// (995 ms/s, 5-6 W on an iPhone). The count is read and the event set or cleared under g_mq_lock, so a push racing a pop cannot leave it cleared over a queued notification
// (lock order g_mq_lock → G → g_se_lock; nothing takes g_mq_lock while holding G)
static void *g_mq_ev;
static void mq_ev_sync(void) {   // g_mq_lock held
    if (!g_mq_ev) return;
    if (g_mqn) hle_signal_system_event(g_mq_ev); else hle_clear_system_event(g_mq_ev);
}
static void mq_push(uint32_t m) {
    pthread_mutex_lock(&g_mq_lock);
    // 15/30/31 are invalidation notifications meaning "query the current state", not events carrying historical values.
    // While one of the same type has not been taken yet, the first queue position is kept: a consumer loop only reads the latest state, repeated notifications write back the same thing, and with the same size there is no further resize.
    // Only these three state notifications are merged; future per-occurrence events (such as Resume/Exit) must not use this rule.
    // Legitimate state producers only send these three, so at most three of them are pending, and any number of focus losses/restores no longer hits the 32-slot limit; after a pop, new changes are enqueued as usual.
    // Per-occurrence messages (95, startup logo disappeared) keep a position each.
    if (m == MSG_FOCUS || m == MSG_OPMODE || m == MSG_PERFMODE)
        for (int i = 0; i < g_mqn; i++)
            if (g_mq[(g_mqh + i) % MQ] == m) { mq_ev_sync(); pthread_mutex_unlock(&g_mq_lock); return; }
    if (g_mqn == MQ) die("oe notification queue overflow (is the game not popping?)");
    g_mq[(g_mqh + g_mqn++) % MQ] = m;
    pthread_cond_signal(&g_mq_ready);
    mq_ev_sync();
    pthread_mutex_unlock(&g_mq_lock);
}
// ---------- Exit request handling section (Horizon's LockExit / UnlockExit, nn::oe::Enter/LeaveExitRequestHandlingSection) ----------
// A game inside this section asks Horizon not to end it at once when the player closes the software: Horizon sends AppletMessage 4 (ExitRequest)
// and waits until the game leaves the section (to flush in-memory saves or state) or 15 s pass. Kingdom Hearts II Final Mix buffers saves in memory
// between periodic flushes and writes them on message 4 (GitHub issue #4008). The front end asks dm_oe_request_exit before quitting:
// 0 = no exit lock held (quit now); 1 = message 4 queued (once) and done() runs when depth drops to 0. The front end owns the 15 s timeout.
static pthread_mutex_t g_exit_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_exit_depth;               // nesting depth of Enter/LeaveExitRequestHandlingSection (clamped at 0)
static int g_exit_asked;               // message 4 has been queued for the player's quit
static void (*g_exit_done)(void);      // front end continuation, called once when depth returns to 0 after a request
static uint64_t g_exit_t0;
static int g_exit_logs;
static void oe_exit_section(int delta) {
    void (*done)(void) = NULL;
    uint64_t elapsed = 0;
    int depth = 0, log_this = 0, underflow = 0;
    pthread_mutex_lock(&g_exit_lock);
    if (delta > 0) {
        g_exit_depth += delta;
        depth = g_exit_depth;
        log_this = g_exit_logs < 8;
        if (log_this) g_exit_logs++;
    } else if (g_exit_depth > 0) {
        g_exit_depth += delta;
        if (g_exit_depth < 0) g_exit_depth = 0;
        depth = g_exit_depth;
        log_this = g_exit_logs < 8;
        if (log_this) g_exit_logs++;
        if (g_exit_depth == 0 && g_exit_asked && g_exit_done) {
            done = g_exit_done;
            g_exit_done = NULL;
            elapsed = now_ns() - g_exit_t0;
        }
    } else {
        underflow = 1;
    }
    pthread_mutex_unlock(&g_exit_lock);
    if (underflow) LOG("oe: LeaveExitRequestHandlingSection called at depth 0 (ignored)");
    else if (log_this) LOG("oe: exit request handling section %s (depth %d)", delta > 0 ? "entered" : "left", depth);
    if (done) {
        LOG("oe: the game left the exit request handling section %.2f s after the exit request: quitting", elapsed / 1e9);
        done();
    }
}
HLE_FORCE("_ZN2nn2oe31EnterExitRequestHandlingSectionEv", "exit request handling section (LockExit): a quit sends message 4 and waits for the game to leave it", void, h_oe_EnterExit, void) { oe_exit_section(+1); }
HLE_FORCE("_ZN2nn2oe31LeaveExitRequestHandlingSectionEv", "exit request handling section (UnlockExit): after a quit's message 4, leaving it ends the program", void, h_oe_LeaveExit, void) { oe_exit_section(-1); }
int dm_oe_request_exit(void (*done)(void)) {
    int push = 0;
    pthread_mutex_lock(&g_exit_lock);
    if (g_exit_depth <= 0) {
        pthread_mutex_unlock(&g_exit_lock);
        return 0;
    }
    if (!g_exit_asked) {
        g_exit_asked = 1;
        g_exit_done = done;
        g_exit_t0 = now_ns();
        push = 1;
    }
    pthread_mutex_unlock(&g_exit_lock);
    if (push) {
        LOG("oe: quit requested while the game holds the exit lock: message 4 (Exit) queued, waiting for the game to leave the section");
        mq_push(MSG_EXIT);
    }
    return 1;
}
void dm_set_opmode(int m) {   // called by the front end (overheat downgrade etc.): change the state and push 30 / 31 according to the switches the game has turned on
    int old = dm_opmode(); if (old == m) return;
    dm_touch_mode_change();   // before the mode, so no handheld read finds a tap made in console mode
    g_opmode = m;
    LOG("oe operation mode %d → %d", old, m);
    dm_hid_opmode_changed();   // player 1's npad moved: the style events first, so the game finds the new npads when the notification sends it to look
    if (g_ntf_opmode) mq_push(MSG_OPMODE);
    if (g_ntf_perfmode) mq_push(MSG_PERFMODE);
}
// FocusState: 1 InFocus, 2 OutOfFocus, 3 Background. The front end calls dm_focus_set (iOS lifecycle / Mac window losing focus)
static _Atomic int g_focus = 1; static _Atomic uint64_t g_focus_in_ns;   // the front end's state; time of its most recent entry into InFocus
// Focus handling mode the game set (-1: none). The SDK's oe::SetFocusHandlingMode (SDK 18 sdk+0x3c5770) turns it into am's SetFocusHandlingMode(notify, ?, suspend) and
// SetOutOfFocusSuspendingEnabled: 0 → (0, 0, 1), 1 → (1, 1, 0), 2 → (1, 0, 1), 3 → (0, 0, 1) + out-of-focus suspending. Only 1 and 2 ask for focus notifications.
// Mode 3 also suspends the application during foreground library applets. Super Mario Galaxy 2 sets 3, and
// its Wii layer's pause on focus 2 (main+0x663ba0) never finished: the main loop waits for the GX thread to pause (main+0x5ce870), which waits for work the paused CPU never sends
static _Atomic int g_focus_mode = -1;
static int focus_notifies(void) { int m = atomic_load(&g_focus_mode); return m != 0 && m != 3; }   // no mode set: notify, as before
// Library applets the game has open (dm_applet_enter / dm_applet_leave, DM_APPLET in hle.h). On Horizon an applet the application starts takes its focus: am sends message 15
// with OutOfFocus when it opens (libnx: AppletFocusState_OutOfFocus, "LibraryApplet open") and 15 with InFocus when it closes, and the application's Show call returns once it
// has closed. The host's stand-ins answer on the caller's thread, so the game sees that pair around the call. Mario Kart 8 Deluxe applies the controller applet's answer only
// after the InFocus notification (its notification thread main+0x8ea560 sets the flag main+0x87b5d0 takes each frame); with none its 2P character select never took input
// (GitHub issue #550). The game sees the front end's state, or 2 while an applet is open over an application in focus; a change of what it sees is one notification 15
static int g_applets; static _Atomic int g_seen = 1; static pthread_mutex_t g_seen_lock = PTHREAD_MUTEX_INITIALIZER;
static void applet_suspend_sync(void) {   // g_seen_lock held
    guest_clock_freeze_for(DM_CLOCK_APPLET, g_applets > 0 && atomic_load(&g_focus_mode) == 3);
}
static void focus_sync(int applets) {   // applets: +1 an applet opens, -1 one closes, 0 the front end's state changed
    pthread_mutex_lock(&g_seen_lock);
    g_applets += applets;
    if (g_applets < 0) die("dm_applet_leave without dm_applet_enter");
    int w = atomic_load(&g_focus), s = w == 1 && g_applets ? 2 : w, changed = atomic_exchange(&g_seen, s) != s;
    if (applets) applet_suspend_sync();   // AlwaysSuspend: also park the guest while the native applet owns the foreground
    pthread_mutex_unlock(&g_seen_lock);
    if (!changed) return;   // pushed outside the lock: 15 only says "query the state again", so pushes from two threads need no order
    LOG("oe focus state → %d%s", s, applets > 0 ? " (library applet open)" : applets < 0 ? " (library applet closed)" : "");
    if (focus_notifies()) mq_push(MSG_FOCUS);
}
void dm_applet_enter(const char *name) { LOG("oe library applet: %s", name); focus_sync(1); }
void dm_applet_leave(void) { focus_sync(-1); }
int dm_focus_now(void) { return atomic_load(&g_focus); }   // the front end's state, not an applet's: the display link follows the window
int dm_focus_seen(void) { return atomic_load(&g_seen); }   // 1 only when focused and no library applet (keyboard, dialog, etc.) is open
uint64_t dm_focus_in_since(void) { return atomic_load(&g_focus_in_ns); }   // graphics layer display link watchdog: stalls are only computed while active, counted from activation (nvn_mtl.m mtl_present_wait)
void dm_focus_set(int st) {
    if (st < 1 || st > 3) die("dm_focus_set: invalid state %d", st);
    if (st == 1) atomic_store(&g_focus_in_ns, now_ns());
    if (atomic_exchange(&g_focus, st) == st) return;
    focus_sync(0);
}
static int opmode(void) { return dm_opmode(); }

// oe::Initialize is replaced by the host, so SDK wrappers must never access its
// uncreated am ApplicationFunctions. These two only toggle Horizon's crash-report
// service (command 90), not process signal handling. There is no such service on
// the host; native crash diagnostics remain enabled. Found on FIFA 23, SDK 13.3.5.
HLE_FORCE("_ZN2nn2oe17EnableCrashReportEv", "Horizon crash-report service switch; no host service", void, h_oe_EnableCrashReport, void) {}
HLE_FORCE("_ZN2nn2oe18DisableCrashReportEv", "Horizon crash-report service switch; no host service", void, h_oe_DisableCrashReport, void) {}

// The SDK's backlight calls dereference am's absent CommonStateGetter.
// The host does not control a Switch LCD; leave the host display on.
HLE_FORCE("_ZN2nn2oe20SwitchLcdBacklightOnEv", "turn the handheld screen on (through am); the host has no Switch LCD", void, h_oe_LcdOn, void) {}
HLE_FORCE("_ZN2nn2oe21SwitchLcdBacklightOffEv", "turn the handheld screen off (through am); the host has no Switch LCD", void, h_oe_LcdOff, void) {}
// Screenshot / video recording switches: the host has no system screenshot service, no-op
// Star Fox (SDK 21): the game marks the sections where it shows the player's own photographs (GameChat's camera pictures on screen); the system keeps those out of captures. No captures here
HLE_FORCE("_ZN2nn2oe32BeginPresentPhotographedContentsEv", "photographed contents on screen: noted nowhere (no capture service)", void, h_oe_PhotoBegin, void) {}
HLE_FORCE("_ZN2nn2oe30EndPresentPhotographedContentsEv", "photographed contents off screen", void, h_oe_PhotoEnd, void) {}
HLE_FORCE("_ZN2nn2oe41ExitApplicationAndGoBackToInStoreDemoMenuEv", "the in-store demo's exit: the host runs no demo menu, the call is logged and ignored", void, h_oe_DemoExit, void) {
    static int once; if (!once++) LOG("[RED] oe: ExitApplicationAndGoBackToInStoreDemoMenu called: ignored (no in-store demo menu)");
}
HLE_FORCE("_ZN2nn2oe17FinishStartupLogoEv", "dismiss the system boot screen (through the am application proxy); the host has no boot screen", void, h_oe_FinishLogo, void) {}   // Metroid Dread calls it at main+0xadfed0
HLE_FORCE("_ZN2nn2oe35EnableStartupLogoDisappearedMessageEv", "startup logo is already absent: deliver its notification through the host's queue, without an am proxy",
          void, h_oe_EnableStartupLogoMessage, void) { mq_push(MSG_STARTUP_LOGO); }
// am retains the requested inactivity extension even when auto-sleep is disabled.
// SDK 12.3.9 maps the normal setter to mode 1, Unsafe to mode 2, and false to 0.
// Xenoblade Chronicles 3 reads it after the opening movie (sdk+0x3391f0).
static _Atomic int g_inactivity_mode;
HLE_FORCE("_ZN2nn2oe44SetUserInactivityDetectionTimeExtendedUnsafeEb", "inactivity extension mode 2 or 0; the host never turns the screen off", void, h_oe_InactivityExt, unsigned on) { g_inactivity_mode = (on & 1) ? 2 : 0; }
HLE_FORCE("_ZN2nn2oe38SetUserInactivityDetectionTimeExtendedEb", "inactivity extension mode 1 or 0; the host never turns the screen off", void, h_oe_InactivityExtSafe, unsigned on) { g_inactivity_mode = on & 1; }
HLE_FORCE("_ZN2nn2oe43GetUserInactivityDetectionTimeExtensionModeEv", "inactivity extension mode requested by the application", int, h_oe_InactivityMode, void) { return g_inactivity_mode; }
HLE_FORCE("_ZN2nn2oe15EnableRecordingEv", "video recording switch; the host has no system recording", void, h_oe_EnableRec, void) {}
// Applet resource user ID (ARUID, the number am assigns to this process): the host has no am, and the SDK's own getter returns 0. SDK 20's OpenAudioRenderer (the CPU rendering + manual execution path, sdk+0x221730)
//   aborts when it gets 0 (The Legend of Zelda: Breath of the Wild 1.9.0); SDK 16 did not check. Report a fixed non-zero ID, used only as an identifier
HLE_FORCE("_ZN2nn6applet23GetAppletResourceUserIdEv", "applet resource user ID; the host returns a fixed non-zero value", uint64_t, h_applet_Aruid, void) { return DM_APPLET_RESOURCE_USER_ID; }
// Launch parameter (present only when another program launched this one with one; returns bool): the host never passes one
// Launch parameter (present only when another program launched this one with one; returns bool): DM_LAUNCH_PARAM=<file>, written by oe::ExecuteProgram on the way here (below), else what
// the profile's launch_param describes, for a program of a multi-program application run by itself: Super Mario 3D All-Stars' games quit without the launcher's language and two volumes
// (fields: lang8, the language code GetDesiredLanguage gives; f32:<value>; u32:<value>; hex:<bytes>). Handed over once, as a popped parameter
static uint64_t h_oe_GetLang(void);
HLE_FORCE("_ZN2nn2oe21TryPopLaunchParameterEPmPvm", "launch parameter: what the program that started this one handed over, else the profile's launch_param; once", unsigned, h_oe_PopLaunchParam, size_t *out, uint8_t *buf, size_t n) {
    static _Atomic int popped; if (out) *out = 0;
    const char *f = getenv("DM_LAUNCH_PARAM");
    if ((!(f && *f) && !*DM_GAME_LAUNCH_PARAM) || atomic_exchange(&popped, 1)) return 0;
    if (f && *f) {
        FILE *fp = fopen(f, "rb");
        if (!fp) { LOG("[RED] oe::TryPopLaunchParameter: cannot open DM_LAUNCH_PARAM %s", f); return 0; }
        size_t got = buf ? fread(buf, 1, n, fp) : 0; fclose(fp);
        LOG("oe::TryPopLaunchParameter: %zu bytes from %s", got, f);
        if (!got) return 0;   // started with no parameter
        if (out) *out = got;
        return 1;
    }
    uint8_t p[256]; size_t len = 0; char spec[512]; strlcpy(spec, DM_GAME_LAUNCH_PARAM, sizeof spec);
    for (char *t = strtok(spec, " "); t && len < sizeof p - 8; t = strtok(NULL, " ")) {
        if (!strcmp(t, "lang8")) { uint64_t v = h_oe_GetLang(); memcpy(p + len, &v, 8); len += 8; }
        else if (!strncmp(t, "f32:", 4)) { float v = strtof(t + 4, NULL); memcpy(p + len, &v, 4); len += 4; }
        else if (!strncmp(t, "u32:", 4)) { uint32_t u = (uint32_t)strtoul(t + 4, NULL, 0); memcpy(p + len, &u, 4); len += 4; }
        else if (!strncmp(t, "hex:", 4)) for (const char *h = t + 4; h[0] && h[1] && len < sizeof p; h += 2) { unsigned b; sscanf(h, "%2x", &b); p[len++] = (uint8_t)b; }
        else LOG("[RED] launch_param: field %s not understood", t);
    }
    if (len > n) len = n;
    memcpy(buf, p, len); if (out) *out = len;
    LOG("oe::TryPopLaunchParameter: %zu bytes from the profile (%s)", len, DM_GAME_LAUNCH_PARAM);
    return 1;
}
// Tears of the Kingdom (SDK 20.5.22): the index of the program that launched this one in a multi-program application. The SDK asks the applet proxy, which the host never opens
// (null read in applet::GetPreviousProgramIndex right after the window setup); -1 = launched from the home menu
HLE_FORCE("_ZN2nn2oe23GetPreviousProgramIndexEv", "previous program index: the program that started this one (DM_PREV_PROGRAM), else launched from HOME, -1", int, h_oe_PrevProgram, void) {
    const char *e = getenv("DM_PREV_PROGRAM"); return e && *e ? atoi(e) : -1;
}
// The programs of a multi-program application on the Mac: DM_PROGRAMS=<file> has one row per packed program, "<index>\t<KEY=VALUE>\t…": exe= its host, arg= its rewritten modules, cwd= its
// run folder, and its environment (DM_ROOT, DM_ROMFS, DM_SAVE, DM_MSL_DIR, …; the NSP script writes it). Each program has a host of its own, as a host is built for one profile.
// oe::ExecuteProgram ends this program and starts the named one in its place, as Horizon does: execve of its host after the graceful exit, with this environment less every key a row sets,
// then the row's keys, DM_LAUNCH_PARAM=<cwd>/launch_param.bin and DM_PREV_PROGRAM.
// The call never returns on Horizon, and the code after it is not code to run: a trap (Super Mario 3D All-Stars' launcher, main+0x10a58) or the next function (ROMANCE OF THE THREE KINGDOMS 8
// REMAKE, main+0xa31914). A program with no row (Super Mario 3D All-Stars' Galaxy, 32-bit ARM, which Apple silicon cannot run): the application's first program starts instead, as after a
// restart from HOME. No table (a program run by itself): ExecuteProgram of its own index starts this host again, with its own arguments and folder; another program cannot start, and this one ends.
// oe::RequestToRelaunchApplication is the same start of program 0 with no parameter and no previous program (GetPreviousProgramIndex -1, as from HOME), and DM_RELAUNCH=1 instead of
// DM_LAUNCH_PARAM and DM_PREV_PROGRAM (DM_CTL resumes at the end of its file after either, instead of replaying the presses that led here).
// The iPhone cannot start a process: with DM_EXEC_OUT=<file> (main.m, an app holding several programs) the program index, pushed users and parameters go to that file, the front end names the next
// program and schedules a notification that opens the app (front_program_handoff), the app ends, and its next start reads the file and runs that program. A program the app lacks: its first
// program, with no parameters. An app of one program cannot start itself again: the front end asks the player to open the app again (front_program_handoff with no DM_EXEC_OUT), and the app ends.
#if !TARGET_OS_IPHONE
// cwd NULL: stay in this folder. The plan owns what it allocates (prog_plan_free): env (its entries point into environ, tsv or own), the table tsv that exe, cwd and arg point into,
// and own, the start keys (DM_LAUNCH_PARAM, DM_PREV_PROGRAM, optional DM_OPEN_USERS). The host makes one plan and replaces itself with it (execve); a caller that makes another frees the first
typedef struct { const char *exe, *cwd; char **argv, **env; char *argv2[3]; char self[4096]; char *tsv, *own[3]; } prog_plan;
static void prog_plan_free(prog_plan *p) { free(p->env); free(p->tsv); for (int i = 0; i < 3; i++) free(p->own[i]); memset(p, 0, sizeof *p); }
static int prog_row_sets(const char *row, const char *kv) {
    size_t kl = strcspn(kv, "=");
    for (const char *f = strchr(row, '\t'); f && f[1]; f = strchr(f + 1, '\t')) if (!strncmp(f + 1, kv, kl) && f[1 + kl] == '=') return 1;
    return 0;
}
static int prog_start_key(const char *kv) {
    return !strncmp(kv, "DM_LAUNCH_PARAM=", 16) || !strncmp(kv, "DM_PREV_PROGRAM=", 16) ||
           !strncmp(kv, "DM_RELAUNCH=", 12) || !strncmp(kv, "DM_OPEN_USERS=", 14);
}
int front_fullscreen_handoff(void);   // front_mac.m: -1 = no window (leave DM_FULLSCREEN as is), 0 = window, 1 = fullscreen
int save_sync_choice_used(void);      // save_sync.c: 1 once this process's save mount evaluated a one-shot cloud:/local: DM_SAVE_SYNC_CHOICE
__attribute__((weak)) void front_before_exec(void) {}   // front_mac.m: cleanly exit native fullscreen before execve replaces the process image
// The plan of the program that starts: rows[hit] of the table (hit -1: this host itself, again; the rows point into out->tsv). Its environment is this one less the keys a start sets and
// every key a row sets, then the row's keys, then the start's own (DM_RELAUNCH=1, or DM_LAUNCH_PARAM, DM_PREV_PROGRAM and optional DM_OPEN_USERS with the parameters in <its folder>/launch_param.bin,
// plus DM_FULLSCREEN=0/1 from the live Mac window when one exists, and DM_SAVE_SYNC_CHOICE=ask once this process consumed a one-shot cloud:/local: choice). 0: no plan (out keeps what it holds, for the caller's prog_plan_free)
static int prog_plan_make(char **rows, int nr, int hit, prog_plan *out, const void *param, size_t n, int relaunch, unsigned open_users, const char *call) {
    extern char **environ;
    size_t ne = 0; while (environ[ne]) ne++;
    int fs = front_fullscreen_handoff();
    int retire_choice = save_sync_choice_used();
    char **env = out->env = calloc(ne + 72, sizeof *env); size_t k = 0;
    if (!env) die("%s: out of memory", call);
    for (size_t i = 0; i < ne; i++) {
        int drop = prog_start_key(environ[i]) ||
                   (fs >= 0 && !strncmp(environ[i], "DM_FULLSCREEN=", 14)) ||
                   (retire_choice && !strncmp(environ[i], "DM_SAVE_SYNC_CHOICE=", 20));
        for (int r = 0; r < nr && !drop; r++) drop = prog_row_sets(rows[r], environ[i]);
        if (!drop) env[k++] = environ[i];
    }
    char here[4096]; const char *dir = here;
    if (hit >= 0) {
        const char *arg = NULL; int field = 0, prog = atoi(rows[hit]);
        for (char *f = strtok(rows[hit], "\t"); f; f = strtok(NULL, "\t")) {
            if (!field++) continue;
            if (!strncmp(f, "exe=", 4)) out->exe = f + 4;
            else if (!strncmp(f, "arg=", 4)) arg = f + 4;
            else if (!strncmp(f, "cwd=", 4)) out->cwd = f + 4;
            else if (strchr(f, '=') && k < ne + 64) env[k++] = f;
        }
        if (!out->exe || !arg || !out->cwd) { LOG("[RED] %s: DM_PROGRAMS's row of program %d lacks exe=, arg= or cwd=", call, prog); return 0; }
        out->argv2[0] = (char *)out->exe; out->argv2[1] = (char *)arg; out->argv = out->argv2; dir = out->cwd;
    } else {
        uint32_t sz = sizeof out->self;
        if (_NSGetExecutablePath(out->self, &sz)) { LOG("[RED] %s: the host's path does not fit", call); return 0; }
        if (!relaunch && !getcwd(here, sizeof here)) { LOG("[RED] %s: no current folder", call); return 0; }
        out->exe = out->self; out->argv = *_NSGetArgv();   // main leaves its argv as it was given, and the host never changes folder
    }
    if (relaunch) env[k++] = "DM_RELAUNCH=1";
    else {
        char *pp = NULL, *pe = NULL, *pv = NULL, *ou = NULL;
        if (asprintf(&pp, "%s/launch_param.bin", dir) < 0 || asprintf(&pe, "DM_LAUNCH_PARAM=%s", pp) < 0 || asprintf(&pv, "DM_PREV_PROGRAM=%d", (int)(DM_GAME_PROGRAM_ID & 0xfff)) < 0) die("%s: out of memory", call);
        if (open_users && asprintf(&ou, "DM_OPEN_USERS=%x", open_users) < 0) die("%s: out of memory", call);
        if (!write_launch_file(pp, NULL, 0, param, n)) {
            LOG("[RED] %s: cannot write %s", call, pp);
            free(pp); free(pe); free(pv); free(ou);
            return 0;
        }
        free(pp); env[k++] = out->own[0] = pe; env[k++] = out->own[1] = pv;
        if (ou) env[k++] = out->own[2] = ou;
    }
    if (fs >= 0) env[k++] = fs ? "DM_FULLSCREEN=1" : "DM_FULLSCREEN=0";
    if (retire_choice) env[k++] = "DM_SAVE_SYNC_CHOICE=ask";
    env[k] = NULL;
    return 1;
}
// The Mac's plan for starting program `index` in this one's place, into P (an earlier plan there is freed first); 0: nothing can start, this program just ends (P holds nothing)
static int oe_plan(int index, const void *param, size_t n, int relaunch, prog_plan *P, const char *call) {
    prog_plan_free(P);
    int cur = (int)(DM_GAME_PROGRAM_ID & 0xfff);   // the program index is the program ID less the application's
    const char *pf = getenv("DM_PROGRAMS");
    if (!pf || !*pf) {   // a program run by itself
        if (!relaunch && index != cur) return 0;
        if (!prog_plan_make(NULL, 0, -1, P, param, n, relaunch, relaunch ? 0 : dm_account_pushed_users(), call)) { prog_plan_free(P); return 0; }
        LOG("%s: this program ends and starts again", call);
        return 1;
    }
    char *tsv = NULL; FILE *fp = fopen(pf, "rb");
    long sz = fp && !fseek(fp, 0, SEEK_END) ? ftell(fp) : -1;   // -1: no file, or one that cannot seek
    if (sz >= 0 && (tsv = P->tsv = calloc(1, (size_t)sz + 1))) { fseek(fp, 0, SEEK_SET); if (fread(tsv, 1, (size_t)sz, fp) != (size_t)sz) tsv[0] = 0; }
    if (fp) fclose(fp);
    if (!tsv) { LOG("[RED] %s: cannot read DM_PROGRAMS %s", call, pf); return 0; }
    char *rows[64]; int nr = 0, hit = -1, first = -1;
    for (char *ln = strtok(tsv, "\n"); ln && nr < 64; ln = strtok(NULL, "\n")) {
        if (*ln < '0' || *ln > '9') continue;
        if (atoi(ln) == index) hit = nr;
        if (atoi(ln) == 0) first = nr;
        rows[nr++] = ln;
    }
    int fallback = 0;
    if (hit < 0) {
        LOG("[RED] %s: this application has no such program here; its first program starts instead", call);
        hit = first; param = NULL; n = 0; fallback = 1;
    }
    if (hit < 0 || !prog_plan_make(rows, nr, hit, P, param, n, relaunch, (relaunch || fallback) ? 0 : dm_account_pushed_users(), call)) { prog_plan_free(P); return 0; }
    if (relaunch) LOG("%s: the application starts again from its first program, %s", call, P->exe);
    else LOG("%s: this program ends, %s starts", call, P->exe);
    return 1;
}
__attribute__((weak)) void save_store_release_all(void) {}   // save_sync.c; t_oe and t_notify_sched link this file without it
static void prog_exec(void *p) {
    const prog_plan *P = p;
    front_before_exec();
    if (P->cwd && chdir(P->cwd)) LOG("[RED] oe: cannot enter %s", P->cwd);
    save_store_release_all();
    execve(P->exe, P->argv, P->env);
    LOG("[RED] oe: cannot start %s (errno %d)", P->exe, errno);
}
#endif
// The original record starts with a nonnegative index and arbitrary bytes. Only a negative first word can distinguish an extended header.
enum { PROGRAM_WITH_USERS = -1 };
typedef struct { int32_t tag, index; uint32_t users; } prog_users;
size_t dm_program_header(const void *data, size_t len, int32_t *index, unsigned *users) {
    int32_t first;
    if (len < sizeof first) return 0;
    memcpy(&first, data, sizeof first);
    if (first >= 0) { *index = first; *users = 0; return sizeof first; }
    prog_users h;
    if (first != PROGRAM_WITH_USERS || len < sizeof h) return 0;
    memcpy(&h, data, sizeof h);
    if (h.index < 0 || !h.users || h.users >= (1u << DM_USERS)) return 0;
    *index = h.index; *users = h.users;
    return sizeof h;
}
static const char *prog_name(int index) {   // the profile's name of a program of this app (game.py profile), NULL when it has no such program
    if (dm_game_program_count() <= 1) return NULL;
    const dm_game_t *g = dm_game_by_program(index);
    return g ? g->name : NULL;
}
__attribute__((weak)) void front_program_handoff(int index, const char *name) { (void)index; (void)name; }   // front.h; the iOS front end has it
enum oe_start_kind { OE_EXECUTE, OE_RELAUNCH, OE_RESTART };
static void oe_start(int index, const void *param, size_t n, enum oe_start_kind kind) {
    int relaunch = kind == OE_RELAUNCH;
    if (relaunch) { index = 0; param = NULL; n = 0; }
    const char *what = relaunch ? "oe::RequestToRelaunchApplication" : kind == OE_RESTART ? "oe::RestartProgram" : "oe::ExecuteProgram";
    char hex[3 * 32 + 1] = "", call[192]; for (size_t i = 0; i < n && i < 32; i++) snprintf(hex + 3 * i, 4, " %02x", ((const uint8_t *)param)[i]);
    if (relaunch) snprintf(call, sizeof call, "%s", what); else snprintf(call, sizeof call, "%s(%d, %zu bytes of parameters:%s)", what, index, n, hex);
    int cur = (int)(DM_GAME_PROGRAM_ID & 0xfff);
    dm_gfx_quit_begin();   // this program ends: the pipeline archive starts writing now, beside the iPhone's notice (front_program_handoff, 1.5-3 s), and the exit waits for the rest
#if !TARGET_OS_IPHONE
    static prog_plan P;
    if (oe_plan(index, param, n, relaunch, &P, call)) { dm_host_shutdown_then(what, prog_exec, &P); for (;;) pause(); }
#endif
    const char *rec = getenv("DM_EXEC_OUT");
    if (rec && *rec) {   // the iPhone, an app holding several programs
        const char *name = prog_name(index); int32_t ix = name ? index : 0;
        if (!name) LOG("[RED] %s: this application has no such program here; its first program starts instead", call);
        prog_users h = {PROGRAM_WITH_USERS, ix, name && !relaunch ? dm_account_pushed_users() : 0};
        if (write_launch_file(rec, h.users ? (const void *)&h : &ix, h.users ? sizeof h : sizeof ix, param, name ? n : 0)) {
            LOG("%s: program %d recorded, this program ends", call, ix);
            front_program_handoff(ix, prog_name(ix));
        } else LOG("[RED] %s: cannot write DM_EXEC_OUT %s", call, rec);
    } else if (kind == OE_RESTART) {   // iOS, one program: the next opening consumes the restart parameter
        const char *path = getenv("DM_RESTART_OUT");
        if (path && *path && write_launch_file(path, NULL, 0, param, n)) {
            LOG("%s: restart recorded for the next app launch", call);
            front_program_handoff(cur, NULL);
        } else LOG("[RED] %s: cannot record the restart parameter", call);
    } else if (relaunch || index == cur) {   // the iPhone, an app of one program
        LOG("[RED] %s: this program cannot start itself again here; it ends", call);
        front_program_handoff(cur, prog_name(cur));
    } else LOG("[RED] %s: the host has only this program; it ends", call);
    dm_host_shutdown(what);
    for (;;) pause();   // another thread is ending the host
}
void dm_oe_execute(int index, const void *param, size_t n) { oe_start(index, param, n, OE_EXECUTE); }
HLE_FORCE("_ZN2nn2oe14ExecuteProgramEiPKvm", "end this program and start another of the application (DM_PROGRAMS on the Mac); never returns", void, h_oe_ExecProgram, int index, const void *param, size_t n) { dm_oe_execute(index, param, n); }
// DELTARUNE launches its chapters by restarting the current program with a command line.
HLE_FORCE("_ZN2nn2oe14RestartProgramEPKvm", "restart the current program with its launch parameter; never returns", void, h_oe_RestartProgram, const void *param, size_t n) {
    oe_start((int)(DM_GAME_PROGRAM_ID & 0xfff), param, n, OE_RESTART);
}
// Super Smash Bros. Ultimate 13.0.5 calls it after Options > Language > Yes ("the software will restart"), once the new language is saved. The SDK asks the am application proxy, which the
// host never opens: applet::RequestToLaunchApplication read through the null proxy (sdk+0x804c8, SIGSEGV at address 0)
HLE_FORCE("_ZN2nn2oe28RequestToRelaunchApplicationEv", "end this application and start it again from its first program, no launch parameter (on the Mac an execve of the host); never returns", void, h_oe_Relaunch, void) { oe_start(0, NULL, 0, OE_RELAUNCH); }
// The SDK 3 entry point transfers a work buffer to the am capture applet. The host has no system recorder or application proxy, so leave the caller's buffer alone.
HLE_FORCE("_ZN2nn2oe23EnableGamePlayRecordingEPvm", "start system video recording with a work buffer; the host has no system recording", void, h_oe_EnableGameplayRec, void *work, size_t size) { (void)work; (void)size; }
HLE_FORCE("_ZN2nn2oe16DisableRecordingEv", "video recording switch; the host has no system recording", void, h_oe_DisableRec, void) {}
// Silence the game's sound in system video captures (through am; FINAL FANTASY RESONANCE imports both): the host records nothing
HLE_FORCE("_ZN2nn2oe13MuteRecordingEv", "mute the sound of system video recording; the host has no system recording", void, h_oe_MuteRec, void) {}
HLE_FORCE("_ZN2nn2oe15UnmuteRecordingEv", "unmute the sound of system video recording; the host has no system recording", void, h_oe_UnmuteRec, void) {}
HLE_FORCE("_ZN2nn2oe16EnableScreenShotEv", "screenshot switch; the host has no system screenshot", void, h_oe_EnableShot, void) {}
HLE_FORCE("_ZN2nn2oe17DisableScreenShotEv", "screenshot switch; the host has no system screenshot", void, h_oe_DisableShot, void) {}
// Super Mario Odyssey: HOME button blocking around its own menus, screenshot orientation, and the auto-sleep query (all through am)
HLE_FORCE("_ZN2nn2oe23BeginBlockingHomeButtonEv", "temporarily block the HOME button (through am); the host has no HOME button", void, h_oe_BlockHome, void) {}
HLE_FORCE("_ZN2nn2oe21EndBlockingHomeButtonEv", "restore the HOME button (through am)", void, h_oe_UnblockHome, void) {}
HLE_FORCE("_ZN2nn2oe29SetScreenShotImageOrientationENS_5album16ImageOrientationE", "screenshot orientation (through am); the host has no system screenshot", void, h_oe_ShotOrient, int o) { (void)o; }
// DRAGON QUEST XI S: auto-sleep disabled sections (through am). The host never sleeps the device; the query reports whether a section is open, as the applet does
static _Atomic int g_nosleep;
HLE_FORCE("_ZN2nn2oe29BeginAutoSleepDisabledSectionEv", "open an auto-sleep disabled section (through am); the host never auto-sleeps, counted for the query", void, h_oe_NoSleepBegin, void) { g_nosleep++; }
HLE_FORCE("_ZN2nn2oe27EndAutoSleepDisabledSectionEv", "close an auto-sleep disabled section (through am)", void, h_oe_NoSleepEnd, void) { if (g_nosleep > 0) g_nosleep--; }
HLE_FORCE("_ZN2nn2oe19IsAutoSleepDisabledEv", "whether an auto-sleep disabled section is open", unsigned, h_oe_NoSleepQ, void) { return g_nosleep > 0; }
HLE_FORCE("_ZN2nn2oe37IsUserInactivityDetectionTimeExtendedEv", "whether the application requested an inactivity extension", unsigned, h_oe_InactivityExtQ, void) { return g_inactivity_mode != 0; }
// Hyrule Warriors: Age of Calamity (SDK 9.6.0, main+0x8d1238): the copyright frame buffer, an overlay the system draws only into screenshots and recordings. The SDK hands the buffer to am as transfer memory
// (svcCreateTransferMemory, then a null applet proxy). The host has no system capture, so it keeps nothing
HLE_FORCE("_ZN2nn2oe30InitializeCopyrightFrameBufferEPvm", "copyright overlay buffer (for screenshots / recording, through am); the host has no system screenshot", void, h_oe_CopyrightInit, void *buf, size_t n) { (void)buf; (void)n; }
HLE_FORCE("_ZN2nn2oe17SetCopyrightImageEPKvmiiiiNS0_16WindowOriginModeE", "copyright overlay image; the host has no system screenshot", void, h_oe_CopyrightImage, const void *p, size_t n, int x, int y, int w, int h, int origin) { (void)p; (void)n; (void)x; (void)y; (void)w; (void)h; (void)origin; }
HLE_FORCE("_ZN2nn2oe22SetCopyrightVisibilityEb", "copyright overlay visibility; the host has no system screenshot", void, h_oe_CopyrightVisible, int on) { (void)on; }

// OperationMode: 0 Handheld, 1 Console; PerformanceMode: 0 Normal, 1 Boost (one-to-one with the operation mode)
HLE_FORCE("_ZN2nn2oe16GetOperationModeEv", "operation mode query; a fixed value from DM_OPMODE", int, h_oe_GetOpMode, void) { return opmode(); }
// Profile perf_mode boost: Boost whatever the operation mode, a combination a Switch 1 never reports, so a profile choice and not a default. Rhythm Heaven Groove keeps one flag per mode
//   (main+0xa764 / main+0xa784): console means a TV, which gets a latency calibration (main+0x20d0, scene script main+0x4c0820), and Boost alone picks its 1920x1080 draw size
//   (table main+0xada6d0, else 1280x720). Handheld with Boost: no TV calibration on a phone, full-size drawing
HLE_FORCE("_ZN2nn2oe18GetPerformanceModeEv", "performance mode query; same as the operation mode (profile perf_mode boost: Boost)", int, h_oe_GetPerfMode, void) { return DM_GAME_PERF_BOOST ? 1 : opmode(); }
// SDK 11 calls of Monster Hunter Rise: the CPU overclock query reads an apm session the host never opened (null read in sdk+0x35258 at the start of nnMain, main+0x6bc8650);
// the default display resolution is the TV's (1080p docked) or the panel's (720p handheld) and only changes with the operation mode
// Taiko Risshiden V DX (SDK 12.3.3) turns it on in nnMain (main+0x2e1e4c): the setter goes through the same apm session (null read at sdk+0x362b8). The host does not scale clocks;
// the query reports what was set, as apm does
static unsigned char g_cpu_oc;
HLE_FORCE("_ZN2nn2oe21IsCpuOverclockEnabledEv", "CPU overclock state (through apm): what SetCpuOverclockEnabled set, off at start", unsigned, h_oe_CpuOc, void) { return g_cpu_oc; }
HLE_FORCE("_ZN2nn2oe22SetCpuOverclockEnabledEb", "CPU overclock switch (through apm); the host does not scale clocks", void, h_oe_SetCpuOc, unsigned on) { g_cpu_oc = on & 0xff; }
// Switch 2 SDKs: the graphics scale, which the SDK takes from am's IGraphicsScalingParametersFunctions (a session the host never opened: null read in
// oe::GetGraphicsScalingParameters). The SDK maps the parameter's first word 10 / 20 / 30 to scale 0 / 1 / 2. Which tier a console reports when is not measured. The games that
// read it render at full size and count their whole GPU time with tier 0, and less with 1 and 2, so it is taken as how much of the GPU the game may use, not as the operation
// mode (an inference from their code; a system that needs the GPU itself, as for GameChat's video, would lower it, which the host never does): the host answers 0 in both
// modes. Donkey Kong Bananza takes it as its display manager's scale index (+0x1c7, main+0x549348): its frame buffer is the display's size times {1.0, 0.8, 2/3}[tier]
// (main+0x30f840; docked 2304x1296 with tier 1, 2880x1620 with 0), and as an index into {3, 12, 16} (main+0x1d1a604) whose value less 3 (0, 9, 13) its dynamic resolution
// adds to its GPU time (main+0x549614). Star Fox keeps only "tier 0" (byte +0xa of its event 5, main+0xba69970) and renders 0.8 times smaller below it: docked, 768x432 for
// its 1920x1080 window where tier 0 gives 960x540, its handheld size. Ocarina of Time draws 2048x1152 with tier 1 and 2560x1440 with 0. The host answered 1 docked until
// these were found. DM_GFX_SCALE sets a tier, to see what a game does with a reduced one
static int gfx_scale(void) { const char *e = getenv("DM_GFX_SCALE"); int v = e ? atoi(e) : 0; return v >= 0 && v <= 2 ? v : 0; }
HLE_FORCE("_ZN2nn2oe23GetCurrentGraphicsScaleEv", "graphics scale (Switch 2, through am): 0, the whole GPU (DM_GFX_SCALE sets 1 or 2)", int, h_oe_GfxScale, void) { return gfx_scale(); }
HLE_FORCE("_ZN2nn2oe42SetGraphicsScaleChangedNotificationEnabledEb", "graphics scale change notification (Switch 2, through am); the host's scale never changes",
          void, h_oe_GfxScaleNotify, unsigned on) { (void)on; }
// The frame length the game aims at (Switch 2 SDKs): oe::SetGraphicsTargetFrameRate maps up to 59 fps to mode 1, up to 119 to mode 2 and above to mode 3, SetGraphicsTargetFrameRateAuto
// to mode 0, and both call this, which locks the gs graphics server's context and sends it the mode. The host has no graphics server (nv::InitializeGraphics), so the context is null and
// the lock crashed: Hyrule Warriors: Age of Imprisonment sets 60 / its present interval at boot (main+0x1e5d244). The host paces by the window's present interval, so the mode is only noted
HLE_FORCE("_ZN2nn2gs3sdk26SetGraphicsFrameLengthModeENS1_23GraphicsFrameLengthModeE", "target frame length (Switch 2, gs): noted; the host paces by the present interval",
          void, h_gs_FrameLength, int mode) {
    static int last = -1; if (mode != last) { LOG("gs: graphics frame length mode %d (0 auto, 1 30 fps, 2 60 fps, 3 120 fps)", mode); last = mode; }
}
// A Switch 2 game docked reads the TV's resolution here, as the console reports it: the tier QueryDisplayBufferMaxResolution and ListDisplays give (hle_vi.c: DM_DISPLAY_RES, else the
// largest the host display holds). Hogwarts Legacy (Switch 2) sizes its DLSS output from it: with 1920x1080 it rendered 960x540, with 2560x1440 1280x720, as Digital Foundry measured
// on a 1440p TV. Handheld, and every Switch 1 game, keeps 1280x720 and 1920x1080.
HLE_FORCE("_ZN2nn2oe27GetDefaultDisplayResolutionEPiS1_", "default display resolution: docked 1920x1080 (a Switch 2 game: the TV tier, hle_vi.c), handheld 1280x720", void, h_oe_DefRes, int *w, int *h) {
    int con = opmode() == 1, tw = 1920, th = 1080;
    if (con && dm_sdk_ounce() && dm_vi_docked_res(&tw, &th)) {
        static atomic_int once;
        if (!atomic_exchange(&once, 1)) LOG("oe::GetDefaultDisplayResolution: %dx%d (docked, the Switch 2 TV tier)", tw, th);
    }
    if (w) *w = con ? tw : 1280; if (h) *h = con ? th : 720;
}
HLE_FORCE("_ZN2nn2oe38GetDefaultDisplayResolutionChangeEventEPNS_2os11SystemEventE", "default display resolution change event: bound, never signaled (the operation mode notification carries the change)",
          void, h_oe_DefResEv, void *ev) { hle_bind_system_event(ev, 0); }
HLE_FORCE("_ZN2nn2oe40SendServerMaintenanceOverlayNotificationENS_4time9PosixTimeES2_", "server maintenance overlay (through am); the host has no system overlay", void, h_oe_MaintOverlay, int64_t a, int64_t b) { (void)a; (void)b; }
// apm performance configurations: Normal 0x00010000 (CPU 1020 / GPU 384 / EMC 1600 MHz, the handheld default), Boost 0x00010001 (GPU 768 MHz, the docked default)
HLE_FORCE("_ZN2nn2oe27GetPerformanceConfigurationENS0_15PerformanceModeE", "query the CPU/GPU clock config (through apm); reports the default for the mode", int, h_oe_GetPerfCfg, int mode) { return mode == 1 ? 0x00010001 : 0x00010000; }
HLE_FORCE("_ZN2nn2oe24SetAlbumImageOrientationENS_5album16ImageOrientationE", "screenshot orientation (through am); the host has no system screenshot", void, h_oe_AlbumOrient, int o) { (void)o; }
// The Great Ace Attorney Chronicles (SDK 10), first thing in nnMain (main+0x6b188c): the SDK's version asks am through the applet proxy the host never made (null read at sdk+0x338070)
HLE_FORCE("_ZN2nn2oe34DisableAlbumImageTakenNotificationEv", "screenshot-taken notifications (through am); the host takes no system screenshots", void, h_oe_AlbumNotifyOff, void) {}
// Enable uses the same am application proxy (SDK 13.3.5 sdk+0x36ec50); the host produces no system-album notifications.
// Xenoblade Chronicles 3 (SDK 12.3.9) enables this at main+0x127fac4;
// the SDK otherwise dereferences the absent am SelfController at sdk+0x33b0f0.
// As with Disable, there is no producer: the host has no Horizon album captures.
HLE_FORCE("_ZN2nn2oe33EnableAlbumImageTakenNotificationEv", "screenshot-taken notifications (through am); the host takes no system screenshots", void, h_oe_AlbumNotifyOn, void) {}
HLE_FORCE("_ZN2nn2oe24IsInStoreDemoModeEnabledEv", "retail store demo mode (through am); never", unsigned, h_oe_StoreDemo, void) { return 0; }
HLE_FORCE("_ZN2nn2oe27SetPerformanceConfigurationENS0_15PerformanceModeEi", "set the CPU/GPU clock config; the host does not scale clocks", void, h_oe_SetPerfCfg, int mode, int cfg) {
    LOG("oe::SetPerformanceConfiguration mode=%d cfg=%#x (ignored)", mode, cfg);
}
// The one-argument overload sets the configuration of both modes (SDK 14.3, TUNIC's sdk+0x3a5630: a table lookup, then apm::SetPerformanceConfiguration for Normal and for Boost); SDK 21.4.7's
// goes through oe::detail::ApmSetPerformanceConfiguration. Both read the apm session the host never opened (Warhammer Survivors: null read at sdk+0x40720c as a scene begins)
HLE_FORCE("_ZN2nn2oe27SetPerformanceConfigurationEi", "set the CPU/GPU clock config of both modes (through apm); the host does not scale clocks", void, h_oe_SetPerfCfgBoth, int cfg) {
    LOG("oe::SetPerformanceConfiguration cfg=%#x (ignored)", cfg);
}

// Scripted state changes (verify lifecycle / overheat downgrade without a window): DM_OE_SCRIPT="focus=3@10,focus=1@20,opmode=0@30" (second N); bg=1 / bg=0 run the whole background round trip (see script_bg)
// Time counts from the game's first notification fetch. Coexists with front end calls.
#include <unistd.h>
// bg=1 / bg=0: the whole "to background / back to foreground" sequence, in the same order as the scene lifecycle in front_ios.m (resign active -> enter background; enter foreground -> become active), minus the audio session reset iOS does on returning.
// Used to reproduce "after going to the background and back" problems on the Mac (audio take-over and resume, guest clock freeze, graphics suspend); to imitate the process being suspended as well, send dmhost SIGSTOP / SIGCONT between the two items
static void script_bg(int on) {
    if (on) { dm_focus_set(2); dm_focus_set(3); dm_audio_suspend(1); guest_clock_freeze_for(1, 1); dm_gfx_suspend(1); }
    else { dm_gfx_suspend(0); guest_clock_freeze_for(1, 0); dm_audio_suspend(0); dm_focus_set(2); dm_focus_set(1); }
}
static void *oe_script(void *arg) {
    char *buf = arg; uint64_t t0 = now_ns();
    for (char *save, *tok = strtok_r(buf, ",", &save); tok; tok = strtok_r(NULL, ",", &save)) {
        char key[16]; int v; double at;
        if (sscanf(tok, "%15[a-z]=%d@%lf", key, &v, &at) != 3) die("DM_OE_SCRIPT entry '%s' should be key=value@seconds", tok);
        uint64_t due = t0 + (uint64_t)(at * 1e9), now = now_ns();
        if (due > now) usleep((useconds_t)((due - now) / 1000));
        if (!strcmp(key, "focus")) dm_focus_set(v);
        else if (!strcmp(key, "opmode")) dm_set_opmode(v);
        else if (!strcmp(key, "bg")) script_bg(v);
        else die("DM_OE_SCRIPT unknown key '%s' (focus / opmode / bg)", key);
    }
    return NULL;
}
static void oe_script_start(void) {
    const char *e = getenv("DM_OE_SCRIPT"); if (!e) return;
    pthread_t th; if (pthread_create(&th, NULL, oe_script, strdup(e))) die("DM_OE_SCRIPT thread");
    pthread_detach(th);
}
static pthread_once_t g_oe_once = PTHREAD_ONCE_INIT;

HLE_FORCE("_ZN2nn2oe20GetCurrentFocusStateEv", "foreground / background state; the front end's dm_focus_set, out of focus while a library applet is open", int, h_oe_GetFocus, void) { return atomic_load(&g_seen); }
HLE_FORCE("_ZN2nn2oe20SetFocusHandlingModeENS0_17FocusHandlingModeE", "focus handling mode; 1 and 2 get focus notifications, 0 and 3 none (see g_focus_mode)", void, h_oe_SetFocusMode, int m) {
    pthread_mutex_lock(&g_seen_lock);
    atomic_store(&g_focus_mode, m);
    if (g_applets) applet_suspend_sync();
    pthread_mutex_unlock(&g_seen_lock);
    LOG("oe::SetFocusHandlingMode %d (%s)", m, focus_notifies() ? "focus notifications" : "no focus notifications");
}

static unsigned mq_pop(uint32_t *msg, int block) {
    pthread_once(&g_oe_once, oe_script_start);
    pthread_mutex_lock(&g_mq_lock);
    while (block && !g_mqn) pthread_cond_wait(&g_mq_ready, &g_mq_lock);
    int ok = g_mqn > 0;
    if (ok) { *msg = g_mq[g_mqh]; g_mqh = (g_mqh + 1) % MQ; g_mqn--; }
    mq_ev_sync();   // also clear a stale signal when a pop finds the queue empty
    pthread_mutex_unlock(&g_mq_lock);
    if (ok) LOG("oe notification popped by the game: %u", *msg);   // state changes are rare, printing each one does not flood the log
    return ok;
}
HLE_FORCE("_ZN2nn2oe25TryPopNotificationMessageEPj", "system notification queue; front end state changes are queued", unsigned, h_oe_TryPopMsg, uint32_t *msg) {
    return mq_pop(msg, 0);
}
// The ARM32 SDK cannot wait on the host pointer returned by h_oe_GetMsgEv.
uint32_t arm32_pop_notification(void) {
    uint32_t message;
    if (!mq_pop(&message, 1)) die("blocking oe notification pop returned without a message");
    return message;
}
HLE_FORCE("_ZN2nn2oe27GetNotificationMessageEventEv", "notification event: the host's auto-clear SystemEvent, signalled while the queue holds notifications", void *, h_oe_GetMsgEv, void) {
    pthread_once(&g_oe_once, oe_script_start);   // DM_OE_SCRIPT also for games that wait on the event and pop only once it fires (Monster Hunter Rise)
    pthread_mutex_lock(&g_mq_lock);
    void *event = g_mq_ev;
    pthread_mutex_unlock(&g_mq_lock);
    if (event) return event;

    // Binding runs SDK code that can be paused in an SVC. Keep the queue lock out of that call and publish only a complete binding.
    void *candidate = calloc(1, 0x80);
    if (!candidate) die("oe notification event allocation failed");
    hle_bind_system_event(candidate, 1);
    pthread_mutex_lock(&g_mq_lock);
    if (!g_mq_ev) { g_mq_ev = candidate; mq_ev_sync(); }
    event = g_mq_ev;
    pthread_mutex_unlock(&g_mq_lock);
    if (event != candidate) { hle_destroy_system_event(candidate); free(candidate); }
    return event;
}
// SDK 13.3.5 sdk+0x36d6e0 waits in nn::os::WaitSystemEvent before fetching each notification from am. Use that same guest wait on our queue's event.
// The Dark Prince's IL2CPP collector could not suspend a waiter blocked in the former host condition variable. On the caller's stack the SDK wait enters the
// normal SVC gate, which can suspend it and report its guest registers and stack. Event setup and queue access still use the big-stack entries above.
HLE_FORCE_DIRECT("_ZN2nn2oe22PopNotificationMessageEv", "system notification queue (blocking); waits through the SDK on the queue's event", uint32_t, h_oe_PopMsg, void) {
    unsigned (*try_pop)(uint32_t *) = (void *)h_oe_TryPopMsg_bs;
    uint32_t message;
    if (try_pop(&message)) return message;
    void *(*get_event)(void) = (void *)h_oe_GetMsgEv_bs;
    void *event = get_event();
    void (*wait)(void *) = guest_sym("_ZN2nn2os15WaitSystemEventEPNS0_15SystemEventTypeE");
    if (!wait) die("nn::os::WaitSystemEvent missing");
    do { wait(event); } while (!try_pop(&message));
    return message;
}
// bool arguments: Switch callers do not extend them, declared as unsigned and only the low 8 bits are looked at
HLE_FORCE("_ZN2nn2oe28SetResumeNotificationEnabledEb", "resume notification switch; the host expresses resume as focus notification 15", void, h_oe_SetResumeNtf, unsigned on) { (void)on; }
HLE_FORCE("_ZN2nn2oe42SetOperationModeChangedNotificationEnabledEb", "operation mode change notification switch", void, h_oe_SetOpModeNtf, unsigned on) { g_ntf_opmode = on & 0xff; }
HLE_FORCE("_ZN2nn2oe44SetPerformanceModeChangedNotificationEnabledEb", "performance mode change notification switch", void, h_oe_SetPerfModeNtf, unsigned on) { g_ntf_perfmode = on & 0xff; }

// nn::settings::LanguageCode = struct { char string[8]; }, 8 bytes returned by value in x0.
// When DM_LANG is unset, pick the first language supported in control.nacp's SupportedLanguageFlag
// (+0x302C, NACP bit order matching dm/tools/nacp.py LANGUAGES: en-US, then en-GB, then the game's
// first supported language), matching Horizon and build_ipa_from_nsp.py's game_language("en-US").
static const char *oe_lang(void) {
    const char *e = getenv("DM_LANG");
    if (e && *e) return e;
    static const char *const k_nacp_lang[] = {
        "en-US", "en-GB", "ja", "fr", "de", "es-419", "es", "it",
        "nl", "fr-CA", "pt", "ru", "ko", "zh-Hant", "zh-Hans", "pt-BR",
        "pl", "th",
    };
    uint8_t b[4];
    if (!dm_control_read(0x302C, b, sizeof b, NULL, 0)) {
        uint32_t flag = (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
        for (unsigned i = 0; i < sizeof k_nacp_lang / sizeof *k_nacp_lang; i++)
            if (flag & (1u << i)) return k_nacp_lang[i];
    }
    return "en-US";
}
HLE_FORCE("_ZN2nn2oe18GetDesiredLanguageEv", "system language query; value from DM_LANG, else control.nacp", uint64_t, h_oe_GetLang, void) {
    const char *e = oe_lang();
    char code[8] = {0};
    strncpy(code, e, sizeof code - 1);
    uint64_t v; memcpy(&v, code, 8);
    return v;
}

// The console's region (Animal Crossing: New Horizons 3.0.3): the SDK asks settings::system::GetRegionCode, which reaches set:sys. A region that fits the language the game is given:
// 0 Japan, 1 the Americas, 2 Europe, 4 Hong Kong / Taiwan / Korea (nn::settings::system::RegionCode; 3 Australia and 5 China are left out, no language points at them alone)
HLE_FORCE("_ZN2nn2oe13GetRegionCodeEv", "console region (set:sys); from DM_LANG, else control.nacp", int, h_oe_GetRegion, void) {
    const char *e = oe_lang();
    int r = !strncmp(e, "ja", 2) ? 0 : !strncmp(e, "ko", 2) || !strncmp(e, "zh", 2) ? 4 : !strcmp(e, "en-US") || !strcmp(e, "fr-CA") || !strcmp(e, "es-419") || !strcmp(e, "pt-BR") ? 1 : 2;
    static int once; if (!once++) LOG("oe::GetRegionCode: %d for language %s", r, e);
    return r;
}

// Whether the console limits the game's own language choice: the SDK asks the am session at vtable +0x238, which the host does not open (oe::Initialize). Hyrule Warriors:
// Age of Imprisonment asks at boot (main+0x1af4504), after picking its language from GetDesiredLanguage. The host's language is DM_LANG alone and limits nothing
HLE_FORCE("_ZN2nn2oe26IsLanguageSelectionLimitedEv", "language selection limit (through am): none", unsigned, h_oe_LangLimited, void) { return 0; }

// Whether the console supports TensorRT: the SDK asks the am application proxy, null on the host (oe::Initialize). Super Mario Party Jamboree's Switch 2 program calls it at startup
HLE_FORCE("_ZN2nn2oe19IsTensorRtSupportedEv", "TensorRT support: none on the host", unsigned, h_oe_TensorRt, void) { return 0; }

// nn::util::Uuid 16 bytes: a fixed local value (only used to tell devices apart locally, networking is cut)
HLE_FORCE("_ZN2nn2oe17GetPseudoDeviceIdEPNS_4util4UuidE", "pseudo device ID; a fixed host value", void, h_oe_GetDevId, uint8_t *uuid) {
    static const uint8_t k[16] = {0x78, 0x62, 0x6c, 0x00, 0x53, 0x57, 0x4e, 0x41, 0x54, 0x49, 0x56, 0x45, 0x31, 0x30, 0x30, 0x31};
    memcpy(uuid, k, 16);
}
