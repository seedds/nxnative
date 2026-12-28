// Account contracts: persistent registration, explicit choices and live sessions.
#include "../hle_account.c"
#include <assert.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

void hle_signal_system_event(void *g) { (void)g; }
void dm_applet_enter(const char *name) { (void)name; }
void dm_applet_leave(void) {}
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
static int waiting, has_window = 1;
void *front_metal_layer(void) { return has_window ? (void *)1 : NULL; }
void dm_thread_native_wait(int entering) { waiting += entering ? 1 : -1; assert(waiting >= 0); }
static int held; void dm_input_hold(int on) { held += on ? 1 : -1; assert(held >= 0); }   // hle_hid.c: the picker keeps the game from the controllers
static int choice, calls, can_create, can_skip, shown, use_picker_default;
static unsigned choices, shown_open;
static char shown_nicks[8][33];
int front_user_select(const front_user *users, int n, int create, int skip) {
    assert(waiting == 1 && held == 1); calls++; can_create = create; can_skip = skip; shown = n; choices = shown_open = 0;
    memset(shown_nicks, 0, sizeof shown_nicks);
    for (int i = 0; i < n; i++) {
        choices |= 1u << users[i].slot;
        if (users[i].open) shown_open |= 1u << users[i].slot;
        strlcpy(shown_nicks[users[i].slot], users[i].nickname, sizeof shown_nicks[0]);
    }
    if (use_picker_default) {
        int def = front_user_default_index(users, n, create);
        if (def < 0) return FRONT_USER_CANCEL;
        return def < n ? users[def].slot : FRONT_USER_CREATE;
    }
    return choice;
}
static void *session_thread(void *unused) {
    (void)unused;
    for (int i = 0; i < 100; i++) {
        UserHandle h; assert(h_acc_OpenUser(&h, &k_uid) == RES_OK); h_acc_CloseUser(&h); h_acc_CloseUser(&h);
    }
    return NULL;
}
struct pop_race_arg { UserHandle users[8]; int n; };
static void *pop_race_thread(void *p) {
    struct pop_race_arg *a = p;
    h_acc_PopOpen(&a->n, a->users, 8);
    h_acc_PushOpen();
    return NULL;
}
static void child_env(const char *exe, const char *mode, const char *save, const char *open_users) {
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        if (open_users) setenv("DM_OPEN_USERS", open_users, 1); else unsetenv("DM_OPEN_USERS");
        execl(exe, exe, mode, save, NULL); _exit(127);
    }
    int status; assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}
static void child(const char *exe, const char *mode, const char *save) { child_env(exe, mode, save, NULL); }
int main(int argc, char **argv) {
    unsetenv("DM_KEYS"); unsetenv("DM_CTL");
    if (argc == 3) {
        setenv("DM_SAVE", argv[2], 1);
        int n; Uid list[8], u2 = user_uid(1), out;
        uint8_t exists;
        if (!strcmp(argv[1], "--restart")) {
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 3);
            assert(h_acc_Exists(&exists, &u2) == RES_OK && exists);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
            assert(h_acc_LastOpened(&out) == RES_OK && !memcmp(&out, &k_uid, 16));
        } else if (!strcmp(argv[1], "--handoff")) {
            UserHandle users[8];
            h_acc_PopOpen(&n, users, 8);
            const char *open_users = getenv("DM_OPEN_USERS");
            assert(n == 2 && open_users && !strcmp(open_users, "5"));
            assert(dm_uid_user(&users[0]) == 0 && dm_uid_user(&users[1]) == 2 && users[0].v[2] != users[1].v[2]);
            Uid u3 = user_uid(2);
            assert(h_acc_LastOpened(&out) == RES_OK && !memcmp(&out, &u3, 16));
            h_acc_PopOpen(&n, users + 2, 6); assert(n == 0);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 2);
            h_acc_CloseUser(&users[0]); h_acc_CloseUser(&users[1]);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
        } else if (!strcmp(argv[1], "--handoff-race")) {
            struct pop_race_arg args[4] = {0}; pthread_t threads[4];
            for (int i = 0; i < 4; i++) assert(!pthread_create(&threads[i], NULL, pop_race_thread, &args[i]));
            for (int i = 0; i < 4; i++) assert(!pthread_join(threads[i], NULL));
            int total = 0, winners = 0;
            for (int i = 0; i < 4; i++) {
                total += args[i].n;
                if (args[i].n) {
                    winners++;
                    for (int j = 0; j < args[i].n; j++) h_acc_CloseUser(&args[i].users[j]);
                }
            }
            assert(winners == 1 && total == 2);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
        } else if (!strcmp(argv[1], "--handoff-bounded")) {
            UserHandle users[2];
            h_acc_PopOpen(&n, users, 1); assert(n == 1 && dm_uid_user(&users[0]) == 0);
            h_acc_PopOpen(&n, users + 1, 1); assert(n == 0);
            h_acc_CloseUser(&users[0]);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
        } else if (!strcmp(argv[1], "--handoff-unreg")) {
            UserHandle users[8];
            h_acc_PopOpen(&n, users, 8); assert(n == 1 && dm_uid_user(&users[0]) == 2);
            h_acc_CloseUser(&users[0]);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
        } else if (!strcmp(argv[1], "--corrupt")) {
            assert(h_acc_ListAll(&n, list, 8) == RES_FAIL && n == 0);
            choice = FRONT_USER_CREATE; assert(h_acc_ShowCreator() == RES_FAIL && calls == 0);
        } else if (!strcmp(argv[1], "--preselect")) {
            // Fresh process with DM_USER=2 and persisted UTF-8 nicknames in nxnative-users-2
            char nick[33];
            UserHandle h;
            assert(h_acc_LastOpened(&out) == RES_OK && !memcmp(&out, &u2, 16));
            assert(h_acc_TryOpenPre(&h) == 1 && dm_uid_user(&h) == 1);
            h_acc_CloseUser(&h);
            assert(h_acc_OpenPre(&h) == RES_OK && dm_uid_user(&h) == 1);
            h_acc_CloseUser(&h);
            assert(h_acc_GetNick(nick, &k_uid) == RES_OK && !strcmp(nick, "Hero"));
            assert(h_acc_GetNick(nick, &u2) == RES_OK && !strcmp(nick, "Jos\xc3\xa9"));
            Uid u4 = user_uid(3);
            assert(h_acc_GetNick(nick, &u4) == RES_OK && !strcmp(nick, "\xe7\x8e\xa9\xe5\xae\xb6""1"));
            // DM_NICK overrides slot 0 while keeping slot 1's stored nickname
            setenv("DM_NICK", "EnvHero", 1);
            assert(h_acc_GetNick(nick, &k_uid) == RES_OK && !strcmp(nick, "EnvHero"));
            assert(h_acc_GetNick(nick, &u2) == RES_OK && !strcmp(nick, "Jos\xc3\xa9"));
            unsetenv("DM_NICK");
            // Unregistered and invalid DM_USER fall back to user 1
            setenv("DM_USER", "6", 1);
            assert(h_acc_OpenPre(&h) == RES_OK && dm_uid_user(&h) == 0);
            h_acc_CloseUser(&h);
            setenv("DM_USER", "9", 1);
            assert(h_acc_OpenPre(&h) == RES_OK && dm_uid_user(&h) == 0);
            h_acc_CloseUser(&h);
            setenv("DM_USER", " 2", 1);
            assert(h_acc_OpenPre(&h) == RES_OK && dm_uid_user(&h) == 0);
            h_acc_CloseUser(&h);
        } else if (!strcmp(argv[1], "--picker-default")) {
            // Startup, first/third co-op join, rejoin, profile switch, and all-8-open flows
            // through ShowUserSelector with empty invalidUidList, keeping explicit registration.
            unsetenv("DM_USER");
            uint8_t settings[0x88] = {0};
            UserHandle h[DM_USERS];
            // 1. Startup (no user open): dialog appears and defaults to user 1 without creating user 2.
            use_picker_default = 1;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 1);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 2. User 1 opens; Player 2 presses + and cancels: dialog appears and registers nothing.
            assert(h_acc_OpenPre(&h[0]) == RES_OK && dm_uid_user(&h[0]) == 0);
            use_picker_default = 0; choice = FRONT_USER_CANCEL;
            assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && calls == 2 && shown == 1 && shown_open == 1 && can_create);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 3. Player 2 accepts default ("Add user"): registers and returns user 2 without opening it.
            use_picker_default = 1;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 3);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 2);
            assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 1);
            assert(h_acc_OpenUser(&h[1], &out) == RES_OK);
            // 4. Both users 1 and 2 open; Player 3 accepts default ("Add user"): creates user 3.
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 2 && calls == 4);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 3);
            // 5. User 2 closes; default reuses closed user 2 instead of creating user 4.
            h_acc_CloseUser(&h[1]);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 5);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 3);
            // 6. Profile switch while user 1 is open: dialog stays interactive so user 3 or user 1 can be chosen.
            use_picker_default = 0; choice = 2;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 2 && calls == 6);
            choice = 0;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 7);
            // 7. All 8 users registered and open (allow_create == 0): default falls back to user 1.
            for (int i = 1; i < DM_USERS; i++) {
                if (i >= 3) assert(dm_account_create_user(i) == 0);
                Uid u = user_uid(i); assert(h_acc_OpenUser(&h[i], &u) == RES_OK);
            }
            use_picker_default = 1;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && !can_create && calls == 8);
            for (int i = 0; i < DM_USERS; i++) h_acc_CloseUser(&h[i]);
        } else if (!strcmp(argv[1], "--noninteractive")) {
            // Non-interactive runs (headless or scripted DM_KEYS/DM_CTL) pick an existing eligible
            // user without invoking front_user_select and never register new profiles on disk.
            unsetenv("DM_USER"); unsetenv("DM_KEYS"); unsetenv("DM_CTL");
            uint8_t settings[0x88] = {0};
            UserHandle h0, h1;
            // 1. Headless single user: selects user 1 without calling front_user_select.
            has_window = 0; calls = 0;
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 0);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 2. Headless ShowUserCreator cancels without creating a profile on disk.
            assert(h_acc_ShowCreator() == RES_ACC_CANCELED && calls == 0);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 3. Single user already open: returns user 1 and never creates user 2.
            assert(h_acc_OpenPre(&h0) == RES_OK);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 0);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 4. All eligible users excluded (even with showSkipButton): cancels without creating or skipping.
            memcpy(settings, &k_uid, 16); settings[0x82] = 1;
            assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && calls == 0);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 1);
            // 5. Network-required with unqualified disallowed still fails.
            memset(settings, 0, sizeof settings); settings[0x81] = 1;
            assert(h_acc_ShowSel(&out, settings) == RES_FAIL && calls == 0);
            h_acc_CloseUser(&h0);
            // 6. Multiple users with DM_USER=2: prefers DM_USER when unopened, else unopened user, else DM_USER.
            assert(dm_account_create_user(1) == 0);
            memset(settings, 0, sizeof settings);
            setenv("DM_USER", "2", 1);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 0);
            // User 2 open, user 1 closed -> picks unopened user 1.
            assert(h_acc_OpenPre(&h1) == RES_OK && dm_uid_user(&h1) == 1);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 0);
            // Both open -> prefers DM_USER (user 2) without creating user 3.
            assert(h_acc_OpenUser(&h0, &k_uid) == RES_OK);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 0);
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 2);
            // DM_USER=2 excluded -> picks eligible user 1.
            memcpy(settings, &u2, 16);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 0);
            h_acc_CloseUser(&h0); h_acc_CloseUser(&h1);
            // 7. Windowed scripted runs (DM_KEYS / DM_CTL) also auto-select without calling front_user_select.
            has_window = 1; memset(settings, 0, sizeof settings);
            setenv("DM_KEYS", "1:A", 1);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 0);
            assert(h_acc_ShowCreator() == RES_ACC_CANCELED && calls == 0);
            unsetenv("DM_KEYS");
            setenv("DM_CTL", "/nonexistent", 1);
            assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1 && calls == 0);
            unsetenv("DM_CTL");
            // Empty DM_KEYS / DM_CTL with a window stays interactive.
            setenv("DM_KEYS", "", 1); setenv("DM_CTL", "", 1); choice = FRONT_USER_CANCEL;
            assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && calls == 1);
            unsetenv("DM_KEYS"); unsetenv("DM_CTL"); unsetenv("DM_USER");
            assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 2);
        } else {
            choice = FRONT_USER_CREATE;
            assert(h_acc_ShowCreator() == RES_FAIL); // missing parent, never publish an unpersisted user
            assert(h_acc_Exists(&exists, &u2) == RES_OK && !exists);
        }
        return 0;
    }
    char root[] = "/private/tmp/t_account.XXXXXX", save[1024], path[1100]; assert(mkdtemp(root));
    snprintf(save, sizeof save, "%s/save", root); setenv("DM_SAVE", save, 1);
    Uid out, list[8]; UserHandle h, other; int n;
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
    assert(h_acc_TryOpenPre(&h) && h_acc_OpenPre(&other) == RES_OK && h.v[2] != other.v[2]);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 1);
    h_acc_CloseUser(&h); h_acc_CloseUser(&h);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 1);
    h_acc_CloseUser(&other);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
    // SDK GetUserId copies even foreign/empty handles, without validating a token.
    const uint64_t third[] = {2, 8, 0, UINT64_MAX};
    for (unsigned i = 0; i < sizeof third / sizeof third[0]; i++) {
        h = (UserHandle){{0x7012222b20, 0x400000001, third[i]}};
        assert(h_acc_GetUserId(&out, &h) == RES_OK && out.v[0] == h.v[0] && out.v[1] == h.v[1] && h.v[2] == third[i]);
        h_acc_CloseUser(&h);
        h.v[0] = h.v[1] = 0; assert(h_acc_GetUserId(&out, &h) == RES_OK && !out.v[0] && !out.v[1]);
    }
    uint8_t settings[0x88] = {0};
    // Even one user must be chosen explicitly unless the game allows skipping UI.
    choice = FRONT_USER_CANCEL; out = user_uid(7);
    assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && dm_uid_user(&out) == 7 && calls == 1 && shown == 1 && can_create);
    settings[0x80] = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 0 && calls == 1);
    settings[0x83] = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && calls == 2);
    memset(settings, 0, sizeof settings); settings[0x82] = 1; choice = FRONT_USER_SKIP;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && !out.v[0] && !out.v[1] && can_skip);
    settings[0x82] = 0;
    assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && !can_skip);
    // A newly made UID is excluded too: skip slots 1 and 2, create slot 3 only.
    Uid u2 = user_uid(1), u3 = user_uid(2);
    memcpy(settings, &k_uid, 16); memcpy(settings + 16, &u2, 16); choice = FRONT_USER_CREATE;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 2 && shown == 0);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
    assert(h_acc_ListAll(&n, list, 8) == RES_OK && n == 2 && dm_uid_user(&list[1]) == 2);
    assert(h_acc_OpenUser(&h, &u2) == RES_FAIL);
    assert(h_acc_OpenUser(&h, &u3) == RES_OK && h_acc_OpenUser(&other, &u3) == RES_OK);
    assert(h_acc_LastOpened(&out) == RES_OK && !memcmp(&out, &u3, 16));
    assert(h_acc_EnsureNsa(&h) == 0x27c); // ResultCancelledByUser for an open local account
    h_acc_CloseUser(&h); h_acc_CloseUser(&h);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 1 && dm_uid_user(list) == 2);
    memset(settings, 0, sizeof settings); choice = 2;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && shown_open == 4);
    h_acc_CloseUser(&other);
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0);
    // Creation has real cancellation and durable registration, but opens no session.
    choice = FRONT_USER_CANCEL; assert(h_acc_ShowCreator() == RES_ACC_CANCELED);
    choice = FRONT_USER_CREATE; assert(h_acc_ShowCreator() == RES_OK);
    char nick[33]; assert(h_acc_GetNick(nick, &u2) == RES_OK && !strcmp(nick, "Player 2"));
    assert(h_acc_ListQual(&n, list, 1) == RES_OK && n == 1);
    assert(h_acc_ListAll(&n, NULL, 8) == RES_OK && n == 0);
    assert(h_acc_UserCount(&n) == RES_OK && n == 3);
    // Exclusions cannot be bypassed by a stale or faulty front-end answer.
    memcpy(settings, &u2, 16); choice = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && !(choices & 2));
    for (int i = 0; i < 8; i++) { Uid u = user_uid(i); memcpy(settings + i * 16, &u, 16); }
    int before = calls; choice = FRONT_USER_CREATE;
    assert(h_acc_ShowSel(&out, settings) == RES_ACC_CANCELED && calls == before);
    memset(settings, 0, sizeof settings); settings[0x81] = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_FAIL && calls == before);
    settings[0x84] = 1; choice = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && dm_uid_user(&out) == 1);
    pthread_t threads[4];
    for (int i = 0; i < 4; i++) assert(!pthread_create(&threads[i], NULL, session_thread, NULL));
    for (int i = 0; i < 4; i++) assert(!pthread_join(threads[i], NULL));
    assert(h_acc_ListOpen(&n, list, 8) == RES_OK && n == 0 && waiting == 0);
    child(argv[0], "--restart", save);
    // Strict parsing of DM_OPEN_USERS hex masks.
    assert(parse_open_users(NULL) == 0 && parse_open_users("") == 0 && parse_open_users("broken") == 0);
    assert(parse_open_users(" 1") == 0 && parse_open_users("+1") == 0 && parse_open_users("-1") == 0 && parse_open_users("-0") == 0);
    assert(parse_open_users("0x1") == 0 && parse_open_users("100") == 0 && parse_open_users("ffffffffffffffff") == 0);
    assert(parse_open_users("0") == 0 && parse_open_users("5") == 5 && parse_open_users("ff") == 0xff && parse_open_users("FF") == 0xff && parse_open_users("0005") == 5);
    // PushOpenUsers snapshots in memory without mutating environ or feeding same-process PopOpenUsers;
    // duplicate sessions deduplicate and the snapshot survives closing handles before ExecuteProgram.
    unsetenv("DM_OPEN_USERS");
    assert(dm_account_pushed_users() == 0);
    assert(h_acc_OpenUser(&h, &k_uid) == RES_OK && h_acc_OpenUser(&other, &u3) == RES_OK);
    UserHandle duplicate; assert(h_acc_OpenUser(&duplicate, &u3) == RES_OK);
    h_acc_PushOpen();
    assert(dm_account_pushed_users() == 0x5 && !getenv("DM_OPEN_USERS"));
    h_acc_CloseUser(&h); h_acc_CloseUser(&other); h_acc_CloseUser(&duplicate);
    assert(dm_account_pushed_users() == 0x5);
    UserHandle popped[2]; h_acc_PopOpen(&n, popped, 2); assert(n == 0);
    h_acc_PopOpen(NULL, NULL, 0);
    char mask_text[16]; snprintf(mask_text, sizeof mask_text, "%x", dm_account_pushed_users());
    child_env(argv[0], "--handoff", save, mask_text);
    child_env(argv[0], "--handoff-race", save, mask_text);
    child_env(argv[0], "--handoff-bounded", save, "ff");
    child_env(argv[0], "--handoff-unreg", save, "84");
    h_acc_PushOpen(); assert(dm_account_pushed_users() == 0);
    // Custom UTF-8 nicknames, validation, selector presentation, and DM_USER preselection across restarts
    assert(!dm_account_nick_valid(NULL) && !dm_account_nick_valid("") && !dm_account_nick_valid(" lead") && !dm_account_nick_valid("trail "));
    assert(!dm_account_nick_valid("bad\nline") && !dm_account_nick_valid("bad\ttab") && !dm_account_nick_valid("\xff"));
    assert(!dm_account_nick_valid("123456789012345678901234567890123"));
    assert(dm_account_nick_valid("12345678901234567890123456789012") && dm_account_nick_valid("Jos\xc3\xa9") && dm_account_nick_valid("\xe7\x8e\xa9\xe5\xae\xb6""1"));
    assert(dm_account_set_nickname(0, "Hero") == 0);
    assert(dm_account_set_nickname(1, "Jos\xc3\xa9") == 0);
    assert(dm_account_set_nickname(5, "Unreg") == -1);
    assert(dm_account_add_user("\xe7\x8e\xa9\xe5\xae\xb6""1") == 3);
    assert(dm_account_add_user("bad\nname") == -1);
    memset(settings, 0, sizeof settings); choice = 1;
    assert(h_acc_ShowSel(&out, settings) == RES_OK && !strcmp(shown_nicks[0], "Hero") && !strcmp(shown_nicks[1], "Jos\xc3\xa9") && !strcmp(shown_nicks[3], "\xe7\x8e\xa9\xe5\xae\xb6""1"));
    {
        pid_t pid = fork(); assert(pid >= 0);
        if (!pid) { setenv("DM_USER", "2", 1); execl(argv[0], argv[0], "--preselect", save, NULL); _exit(127); }
        int st; assert(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    }
    // Clearing all custom nicknames restores default names and writes v1 registry
    assert(dm_account_set_nickname(0, NULL) == 0 && dm_account_set_nickname(1, "") == 0 && dm_account_set_nickname(3, NULL) == 0);
    assert(h_acc_GetNick(nick, &k_uid) == RES_OK && !strcmp(nick, "Player"));
    assert(h_acc_GetNick(nick, &u2) == RES_OK && !strcmp(nick, "Player 2"));
    snprintf(path, sizeof path, "%s.users", save);
    {
        FILE *rf = fopen(path, "r"); char hdr[64] = ""; assert(rf && fgets(hdr, sizeof hdr, rf)); fclose(rf);
        assert(!strncmp(hdr, "nxnative-users-1 ", 17));
    }
    // Malformed nxnative-users-2 lines fail closed
    {
        FILE *f = fopen(path, "w"); assert(f); fputs("nxnative-users-2 03\nname 5 Ghost\n", f); fclose(f);
        child(argv[0], "--corrupt", save);
    }
    FILE *f = fopen(path, "w"); assert(f); fputs("broken registry\n", f); fclose(f);
    child(argv[0], "--corrupt", save);
    unlink(path);
    child(argv[0], "--picker-default", save);
    unlink(path);
    child(argv[0], "--noninteractive", save);
    unlink(path);
    snprintf(path, sizeof path, "%s/missing/save", root); child(argv[0], "--unwritable", path);
    rmdir(root);
    // Picker default selection prefers the first user not already open, then "Add user" when allowed,
    // falling back to 0 only when every listed user is open and creation is disallowed.
    {
        const front_user all_closed[] = {{0, 0, "Player"}, {1, 0, "Player 2"}};
        const front_user first_open[] = {{0, 1, "Player"}, {1, 0, "Player 2"}, {2, 0, "Player 3"}};
        const front_user second_open[] = {{0, 0, "Player"}, {1, 1, "Player 2"}};
        const front_user two_open[] = {{0, 1, "Player"}, {1, 1, "Player 2"}, {2, 0, "Player 3"}};
        const front_user single_open[] = {{0, 1, "Player"}};
        const front_user all_open[] = {{0, 1, "Player"}, {1, 1, "Player 2"}};
        assert(front_user_default_index(NULL, -1, 1) == -1);
        assert(front_user_default_index(NULL, 0, 0) == -1 && front_user_default_index(NULL, 0, 1) == 0);
        assert(front_user_default_index(all_closed, 0, 0) == -1 && front_user_default_index(all_closed, 0, 1) == 0);
        assert(front_user_default_index(NULL, 1, 1) == -1);
        assert(front_user_default_index(all_closed, 2, 0) == 0 && front_user_default_index(all_closed, 2, 1) == 0);
        assert(front_user_default_index(first_open, 3, 0) == 1 && front_user_default_index(first_open, 3, 1) == 1);
        assert(front_user_default_index(second_open, 2, 1) == 0);
        assert(front_user_default_index(two_open, 3, 0) == 2 && front_user_default_index(two_open, 3, 1) == 2);
        assert(front_user_default_index(single_open, 1, 1) == 1 && front_user_default_index(single_open, 1, 0) == 0);
        assert(front_user_default_index(all_open, 2, 1) == 2 && front_user_default_index(all_open, 2, 0) == 0);
    }
    puts("t_account: OK (selection, sessions, concurrent closes, fresh-process persistence)");
    return 0;
}
