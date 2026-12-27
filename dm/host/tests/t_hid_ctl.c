// DM_CTL's line dispatch (hle_hid.c ctl_main) in both modes, through the real thread reading a real control file. t_hid.c's harness is reused whole (its main renamed), since
// lockstep is chosen once per process (dm_lockstep caches it): lockstep off in a child process, DM_LOCKSTEP=1 in this one.
// - Lockstep off: agent-control lines ("pause") do nothing but say they want DM_LOCKSTEP (no pause armed, the game not standing), and a press with a hold in seconds takes
//   main's timed path (script_set: its press latch) and adds no read step.
// - Lockstep: a press sent while the game runs, with read 40 done (g_vread 40, its steps already played), is first played at read 41, so it is stamped r41 in the step and in the
//   DM_CTL_REC record; sent while the game stands at read 40 (the pause point fires before read 40's steps are played), it is stamped r40.
// - Lockstep: `P2 A` (player 2) is refused with a red line and adds nothing; `Plus~r10` is player 1's read step (a key name, not a player prefix).
// - Both: "drag" is refused in lockstep (host time, not recorded) and plays as main's without it (28).
// - Lockstep: a press sent while the game runs, raced against a real game thread reading player 1, is stamped with the read at which the game first presses it (22).
// t_hid.c's usleep is the test's (no sleep): the control thread polls without pausing. It runs until the process ends
#define main t_hid_main
#include "t_hid.c"
#undef main
#include <sys/wait.h>

static char ctl_path[512];
static void ctl_append(const char *line) { FILE *f = fopen(ctl_path, "a"); if (!f) { fprintf(stderr, "cannot write %s\n", ctl_path); _exit(2); } fprintf(f, "%s\n", line); fclose(f); }
static int wait_for(int (*cond)(void)) { for (int i = 0; i < 2000 && !cond(); i++) { struct timespec t = {0, 1000000}; nanosleep(&t, NULL); } return cond(); }
static int one_step(void) { pthread_mutex_lock(&g_sync_mu); int n = g_nsteps; pthread_mutex_unlock(&g_sync_mu); return n == 1; }
static int plus_step(void) { pthread_mutex_lock(&g_sync_mu); int f = 0; for (int i = 0; i < g_nsteps; i++) f |= g_steps[i].btn == DM_BTN_PLUS; pthread_mutex_unlock(&g_sync_mu); return f; }
static int a_latched(void) { return (atomic_load(&g_sc_latch[0]) & DM_BTN_A) != 0; }
static void start_ctl(void) {
    snprintf(ctl_path, sizeof ctl_path, "%s/t_hid_ctl.XXXXXX", getenv("TMPDIR") ? getenv("TMPDIR") : "/tmp");
    int fd = mkstemp(ctl_path); if (fd < 0) { fprintf(stderr, "mkstemp failed\n"); _exit(2); } close(fd);
    char *own = strdup(ctl_path); if (!own) _exit(2);   // each control thread keeps its own file's path (ctl_main reads the string it is given at every poll)
    pthread_t th; if (pthread_create(&th, NULL, ctl_main, own)) _exit(2); pthread_detach(th);
}

static void normal_mode(void) {   // 16
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0; g_keys_reads = g_keys_fsteps = 0; keys_sync_reset();
    script_set(0, 0, 0, 0, 0); atomic_store(&g_sc_latch[0], 0);
    start_ctl();
    ctl_append("pause"); ctl_append("A~0.05");
    int pressed = wait_for(a_latched);
    CHECK(pressed && !atomic_load(&g_cp_armed) && !dm_ctl_paused() && !g_keys_reads && g_nsteps == 0 && !atomic_load(&g_sync_on),
          "without lockstep, agent-control lines do not arm a pause or add read steps");
    if (!pressed || atomic_load(&g_cp_armed) || g_keys_reads || g_nsteps) fprintf(stderr, "  (timed press latched %d, armed %d, paused %d, read steps %d, steps %d)\n",
        pressed, atomic_load(&g_cp_armed), dm_ctl_paused(), g_keys_reads, g_nsteps);
    unlink(ctl_path);
}
static void lockstep_mode(void) {   // 15
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0; g_keys_reads = g_keys_fsteps = 0; g_keys_players = 0; keys_sync_reset();
    FILE *rec = tmpfile(); if (!rec) { CHECK(0, "a session record file can be made (tmpfile)"); return; } g_cp_rec = rec;
    atomic_store(&g_vread, 40); atomic_store(&g_cp_paused, 0);   // the game runs; read 40 is done
    start_ctl();
    ctl_append("A~r2");
    int got1 = wait_for(one_step); double at_run = got1 ? g_steps[0].at : -1;
    pthread_mutex_lock(&g_sync_mu); g_nsteps = 0; g_keys_reads = 0; pthread_mutex_unlock(&g_sync_mu);
    atomic_store(&g_vread, 60); atomic_store(&g_cp_paused, 1);   // the game stands at read 60, before its steps are played (no thread waits here: the flag alone)
    ctl_append("B~r2");
    int got2 = wait_for(one_step); double at_stand = got2 ? g_steps[0].at : -1;
    atomic_store(&g_cp_paused, 0);
    char text[256]; read_back(rec, text, sizeof text); g_cp_rec = NULL; fclose(rec);
    CHECK(got1 && at_run == 41 && !strncmp(text, "r41:A~r2,\n", 10), "a DM_CTL press sent while the game runs is stamped at the read it first plays");
    CHECK(got2 && at_stand == 60 && strstr(text, "r60:B~r2,\n"), "a DM_CTL press sent while the game stands is stamped at the read it stands at");
    fprintf(stderr, "  (running at read 40: stamped %.0f; standing at read 60: stamped %.0f; record: %s)\n", at_run, at_stand, text);
    // 17: standing at read 70, "P2 A" (a press for player 2, which lockstep's agent control does not make exact) is refused: no step, no timed press for player 2; then
    // "Plus~r10" (a key name starting with P, not a player prefix) lands as player 1's read step at 70, held 10 reads
    pthread_mutex_lock(&g_sync_mu); g_nsteps = 0; g_keys_reads = 0; pthread_mutex_unlock(&g_sync_mu);
    atomic_store(&g_sc_latch[1], 0); script_set_player(1, 0, 0, 0, 0, 0); atomic_store(&g_sc_latch[1], 0);
    atomic_store(&g_vread, 70); atomic_store(&g_cp_paused, 1);
    ctl_append("P2 A"); ctl_append("Plus~r10");
    int plus = wait_for(plus_step); struct timespec t = {0, 50000000}; nanosleep(&t, NULL);   // and a moment for anything after it
    pthread_mutex_lock(&g_sync_mu); int ns = g_nsteps; key_step s0 = ns ? g_steps[0] : (key_step){0}; int rd = g_keys_reads; pthread_mutex_unlock(&g_sync_mu);
    uint64_t p2 = atomic_load(&g_sc_latch[1]) | atomic_load(&g_sc_btn[1]);
    atomic_store(&g_cp_paused, 0);
    CHECK(plus && ns == 1 && rd && s0.at == 70 && s0.hold == 10 && s0.btn == DM_BTN_PLUS && s0.player == 0 && s0.frame && s0.fhold && !p2,
          "in lockstep, `P2 A` is refused and `Plus~r10` is a read step");
    fprintf(stderr, "  (steps %d, the first at %.0f hold %.0f buttons %#llx player %d; player 2's scripted buttons %#llx)\n", ns, s0.at, s0.hold, (unsigned long long)s0.btn, s0.player, (unsigned long long)p2);
    unlink(ctl_path);
}

// 28: "drag" moves a finger at host time and is not written to DM_CTL_REC, so in lockstep it is refused (the exact touch path is a T<x>x<y> press); lockstep off it plays as
// main's (one finger down, moved, lifted). A press after it marks that the control thread has handled the drag
static int b_latched(void) { return (atomic_load(&g_sc_latch[0]) & DM_BTN_B) != 0; }
static int b_step(void) { pthread_mutex_lock(&g_sync_mu); int f = 0; for (int i = 0; i < g_nsteps; i++) f |= g_steps[i].btn == DM_BTN_B; pthread_mutex_unlock(&g_sync_mu); return f; }
static void drag_case(int lockstep) {
    int downs = touch_downs; touch_down = 0;
    start_ctl();
    if (lockstep) {
        pthread_mutex_lock(&g_sync_mu); g_nsteps = 0; g_keys_reads = 0; pthread_mutex_unlock(&g_sync_mu);
        atomic_store(&g_vread, 80); atomic_store(&g_cp_paused, 1);
        ctl_append("drag 0.1 0.1 0.5 0.5 0.05"); ctl_append("B~r1");
        int marked = wait_for(b_step); atomic_store(&g_cp_paused, 0);
        CHECK(marked && touch_downs == downs && !touch_down, "in lockstep a drag is refused");
        fprintf(stderr, "  (lockstep: the drag put %d finger(s) down; the press after it handled %d)\n", touch_downs - downs, marked);
    } else {
        atomic_store(&g_sc_latch[0], 0);
        ctl_append("drag 0.1 0.1 0.5 0.5 0.05"); ctl_append("B~0.01");
        int marked = wait_for(b_latched);
        CHECK(marked && touch_downs == downs + 1 && !touch_down && touch_x == 0.5f && touch_y == 0.5f, "a drag puts one finger down, moves it and lifts it (main)");
    }
    unlink(ctl_path);
}
// 22: a press sent while the game runs, with the game side a real thread reading player 1 (fill: the read count, the pause point, keys_sync) as fast as it can. Each round the
// control thread stamps the press; the game thread notes the first read at which player 1 holds it. Over 2000 rounds the stamp must equal that read every time (the record
// is the stamp, and the replay plays it at the stamped read). A round starts once the press before it was played and let go (keys_sync idle, the usual state between presses)
static _Atomic int race_stop; static _Atomic uint64_t race_first;
static void *race_game(void *arg) {
    (void)arg;
    while (!atomic_load(&race_stop)) {
        uint64_t b = buttons_of(0, STYLE_FULLKEY), r = atomic_load(&g_vread);
        if ((b & DM_BTN_A) && !atomic_load(&race_first)) atomic_store(&race_first, r);
    }
    return NULL;
}
static int sync_idle(void) { return !atomic_load(&g_sync_on); }
static int seen(void) { return atomic_load(&race_first) != 0; }
static void press_race(void) {
    g_mode = 1; ids((const uint32_t[]){0, 1, 2, NPAD_HANDHELD}, 4); atomic_store(&g_script_players, 0); dm_pad_players(0x1);
    pthread_mutex_lock(&g_sync_mu); g_nsteps = 0; g_keys_reads = g_keys_fsteps = 0; g_keys_players = 0; keys_sync_reset(); pthread_mutex_unlock(&g_sync_mu);
    atomic_store(&g_cp_paused, 0); atomic_store(&g_sync_on, 0);
    start_ctl();
    pthread_t game; if (pthread_create(&game, NULL, race_game, NULL)) _exit(2);
    int rounds = 0, differ = 0, lost = 0; double first_stamp = 0; uint64_t first_read = 0;
    for (; rounds < 2000; rounds++) {
        if (!wait_for(sync_idle)) { lost++; fprintf(stderr, "  (round %d: keys_sync still busy, %d steps)\n", rounds, g_nsteps); break; }
        pthread_mutex_lock(&g_sync_mu); g_nsteps = 0; keys_sync_reset(); pthread_mutex_unlock(&g_sync_mu);
        atomic_store(&race_first, 0);
        ctl_append("A~r2");
        if (!wait_for(one_step) || !wait_for(seen)) { lost++; fprintf(stderr, "  (round %d: %d steps, first read with the press %llu, read %llu)\n", rounds, g_nsteps, (unsigned long long)atomic_load(&race_first), (unsigned long long)atomic_load(&g_vread)); break; }
        pthread_mutex_lock(&g_sync_mu); double at = g_steps[0].at; pthread_mutex_unlock(&g_sync_mu);
        uint64_t first = atomic_load(&race_first);
        if ((double)first != at && !differ++) { first_stamp = at; first_read = first; }
    }
    atomic_store(&race_stop, 1); pthread_join(game, NULL);
    CHECK(!lost && !differ, "a DM_CTL press sent while the game runs is stamped with the next read the game scans");
    fprintf(stderr, "  (%d rounds, %d where the stamp and the first read with the press differ%s", rounds, differ, lost ? ", a round lost" : "");
    if (differ) fprintf(stderr, "; the first: stamped %.0f, pressed first at read %llu", first_stamp, (unsigned long long)first_read);
    fprintf(stderr, ")\n");
    unlink(ctl_path);
}

int main(void) {
    alarm(120);
    int pfd[2]; if (pipe(pfd)) return 2;
    fflush(stdout); fflush(stderr);
    pid_t pid = fork(); if (pid < 0) return 2;
    if (!pid) {
        alarm(120); close(pfd[0]); unsetenv("DM_LOCKSTEP");
        normal_mode();
        drag_case(0);
        int v[2] = {checks, fails}; ssize_t w = write(pfd[1], v, sizeof v); (void)w;
        fflush(stderr); _exit(0);
    }
    close(pfd[1]);
    int v[2] = {0, 0}, st = 0; ssize_t rd = read(pfd[0], v, sizeof v); waitpid(pid, &st, 0);
    if (rd != (ssize_t)sizeof v || !WIFEXITED(st)) { checks++; fails++; fprintf(stderr, "FAIL: the lockstep-off run did not finish (status %#x)\n", st); }
    else { checks += v[0]; fails += v[1]; }
    setenv("DM_LOCKSTEP", "1", 1);
    lockstep_mode();
    drag_case(1);
    press_race();
    printf("hid DM_CTL dispatch: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);   // the control thread runs until the process ends
}
