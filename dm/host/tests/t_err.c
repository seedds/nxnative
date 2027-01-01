// Error applet contract test (hle_err.c): resolves every nn::err Show stand-in from the real __DATA,swforce registrations and invokes it as a game does.
// Checks Result/ErrorCode formatting, ErrorResultVariant, version errors (including Switch 2 upgrade add-on mismatch), ApplicationErrorArg fields/UTF-8/bounds/nulls,
// scripted-input and no-window bypasses, balanced DM_APPLET focus and dm_thread_native_wait core release, and serialization across concurrent guest threads.
#include "../hle.h"
#include <mach-o/getsect.h>
#include <mach-o/ldsyms.h>
#include <pthread.h>
#include <stdatomic.h>
#include <unistd.h>

int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }   // hle_bigstack.c: no guest stack in unit tests

static _Atomic int applets;
void dm_applet_enter(const char *name) { (void)name; atomic_fetch_add(&applets, 1); }
void dm_applet_leave(void) { atomic_fetch_sub(&applets, 1); }

static _Atomic int held;
void dm_input_hold(int on) { atomic_fetch_add(&held, on ? 1 : -1); }   // hle_hid.c: the dialog keeps the game from the controllers
static int has_window = 1;
void *front_metal_layer(void) { return has_window ? &has_window : NULL; }

static _Atomic int native_waiting;
void dm_thread_native_wait(int entering) { atomic_fetch_add(&native_waiting, entering ? 1 : -1); }

static _Atomic int calls, in_front, max_concurrent, seen_wait, seen_applet, seen_held;
static int reply = 1, hold_us;
static char got_title[256], got_text[8192];
int front_message(const char *title, const char *text) {
    int cur = atomic_fetch_add(&in_front, 1) + 1;
    int prev = atomic_load(&max_concurrent);
    while (cur > prev && !atomic_compare_exchange_weak(&max_concurrent, &prev, cur)) {}
    atomic_store(&seen_wait, atomic_load(&native_waiting));
    atomic_store(&seen_applet, atomic_load(&applets)); atomic_store(&seen_held, atomic_load(&held));
    atomic_fetch_add(&calls, 1);
    snprintf(got_title, sizeof got_title, "%s", title);
    snprintf(got_text, sizeof got_text, "%s", text);
    if (hold_us > 0) usleep((useconds_t)hold_us);
    atomic_fetch_sub(&in_front, 1);
    return reply;
}

static int checks, fails;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("  FAIL: "); printf(__VA_ARGS__); printf("\n"); } } while (0)

static void *hook(const char *name) {
    unsigned long bytes = 0;
    const hle_force_ent *e = (const hle_force_ent *)getsectiondata(&_mh_execute_header, "__DATA", "swforce", &bytes);
    void *fn = NULL;
    for (size_t i = 0; e && i < bytes / sizeof *e; i++) if (!strcmp(e[i].name, name)) fn = e[i].fn;
    CHECK(fn, "%s is taken over", name);
    return fn;
}

static char logbuf[16384];
static FILE *log_file; static int saved_err;
static void log_begin(void) {
    log_file = tmpfile();
    if (!log_file) { perror("t_err: tmpfile"); exit(1); }
    if (fflush(stderr) == EOF || (saved_err = dup(STDERR_FILENO)) < 0 || dup2(fileno(log_file), STDERR_FILENO) < 0) {
        perror("t_err: redirect stderr");
        exit(1);
    }
    atomic_store(&calls, 0); atomic_store(&seen_wait, 0); atomic_store(&seen_applet, 0); atomic_store(&seen_held, 0);
    got_title[0] = got_text[0] = 0;
}
static void log_end(void) {
    if (fflush(stderr) == EOF || dup2(saved_err, STDERR_FILENO) < 0) {
        fputs("t_err: cannot finish capturing stderr\n", stdout);
        exit(1);
    }
    close(saved_err);
    if (fseek(log_file, 0, SEEK_SET) != 0) { perror("t_err: seek captured stderr"); exit(1); }
    size_t n = fread(logbuf, 1, sizeof logbuf - 1, log_file);
    if (ferror(log_file)) { fputs("t_err: cannot read captured stderr\n", stderr); exit(1); }
    logbuf[n] = 0;
    fclose(log_file);
}

static void (*show_result)(Result), (*show_code)(uint64_t), (*show_variant)(const void *), (*show_app)(const void *);
static void (*aoc_version)(void), (*aoc_upgrade_version)(void), (*app_version)(void);
static uint64_t code(uint32_t category, uint32_t number) { return category | (uint64_t)number << 32; }

static void expect_dialog(const char *what, const char *title, const char *text) {
    CHECK(atomic_load(&calls) == 1, "%s: one dialog (%d)", what, atomic_load(&calls));
    CHECK(!strcmp(got_title, title), "%s: title '%s', expected '%s'", what, got_title, title);
    if (text) CHECK(!strcmp(got_text, text), "%s: text '%.80s', expected '%.80s'", what, got_text, text);
    CHECK(atomic_load(&seen_wait) == 1 && atomic_load(&native_waiting) == 0, "%s: native wait active in dialog (%d) and balanced (%d)", what, atomic_load(&seen_wait), atomic_load(&native_waiting));
    CHECK(atomic_load(&seen_applet) == 1 && atomic_load(&applets) == 0, "%s: applet open in dialog (%d) and balanced (%d)", what, atomic_load(&seen_applet), atomic_load(&applets));
    CHECK(atomic_load(&seen_held) == 1 && atomic_load(&held) == 0, "%s: input held in dialog (%d) and given back (%d)", what, atomic_load(&seen_held), atomic_load(&held));
}
static void result_case(Result r, const char *title) { log_begin(); show_result(r); log_end(); expect_dialog("ShowError(Result)", title, NULL); }
static void code_case(uint64_t c, const char *title) { log_begin(); show_code(c); log_end(); expect_dialog("ShowError(ErrorCode)", title, NULL); }

static uint8_t app[0x1014];
static void app_arg(uint8_t version, uint32_t number, const char *dialog, const char *full) {
    memset(app, 0, sizeof app); app[0] = version; memcpy(app + 8, &number, 4); memcpy(app + 0xc, "en-US", 5);
    if (dialog) memcpy(app + 0x14, dialog, strlen(dialog));
    if (full) memcpy(app + 0x814, full, strlen(full));
}
static void app_case(const char *what, const char *title, const char *text) { log_begin(); show_app(app); log_end(); expect_dialog(what, title, text); }

static void *concurrent_worker(void *arg) {
    show_result(*(Result *)arg);
    return NULL;
}

static void write_nacp(const char *path, const void *cat, size_t n) {
    uint8_t buf[0x4000]; memset(buf, 0, sizeof buf);
    if (cat && n) memcpy(buf + 0x30a8, cat, n > 8 ? 8 : n);
    FILE *f = fopen(path, "wb");
    CHECK(f != NULL, "create temp control.nacp");
    if (f) { fwrite(buf, 1, sizeof buf, f); fclose(f); }
}

int main(void) {
    unsetenv("DM_KEYS"); unsetenv("DM_CTL");
    setenv("DM_CONTROL_NACP", "/nonexistent/t_err/control.nacp", 1);
    show_result = hook("_ZN2nn3err9ShowErrorENS_6ResultE");
    show_code = hook("_ZN2nn3err9ShowErrorENS0_9ErrorCodeE");
    show_variant = hook("_ZN2nn3err9ShowErrorERKNS0_18ErrorResultVariantE");
    show_app = hook("_ZN2nn3err20ShowApplicationErrorERKNS0_19ApplicationErrorArgE");
    aoc_version = hook("_ZN2nn3err40ShowUnacceptableAddOnContentVersionErrorEv");
    aoc_upgrade_version = hook("_ZN2nn3err50ShowUnacceptableAddOnContentForUpgradeVersionErrorEv");
    app_version = hook("_ZN2nn3err39ShowUnacceptableApplicationVersionErrorEv");
    if (fails) { printf("t_err: %d of %d checks failed\n", fails, checks); return 1; }

    printf("1 ShowError(Result): category 2000 + module, number = description\n");
    result_case(0x2a2, "Error code 2162-0001");
    result_case(2 | 1234u << 9, "Error code 2002-1234");
    result_case(0x1ff | 0x1fffu << 9 | 0xffc00000u, "Error code 2511-8191");

    printf("2 ShowError(ErrorCode): console formatting and 2999-9999 clamp\n");
    code_case(code(2306, 1234), "Error code 2306-1234");
    code_case(code(2999, 9999), "Error code 2999-9999");
    code_case(code(2000, 0), "Error code 2000-0000");
    code_case(code(1999, 5), "Error code 2999-9999");
    code_case(code(3000, 5), "Error code 2999-9999");
    code_case(code(2100, 10000), "Error code 2999-9999");

    printf("3 ShowError(ErrorResultVariant): {state, Result or ErrorCode at +4}\n");
    uint8_t v[12] = {0}; uint32_t state = 1, r = 0x2a2; memcpy(v, &state, 4); memcpy(v + 4, &r, 4);
    log_begin(); show_variant(v); log_end(); expect_dialog("variant with Result", "Error code 2162-0001", NULL);
    uint64_t c = code(2124, 3); state = 2; memcpy(v, &state, 4); memcpy(v + 4, &c, 8);
    log_begin(); show_variant(v); log_end(); expect_dialog("variant with ErrorCode", "Error code 2124-0003", NULL);
    state = 0; memcpy(v, &state, 4);
    log_begin(); show_variant(v); log_end();
    CHECK(atomic_load(&calls) == 0 && strstr(logbuf, "[RED]") && atomic_load(&native_waiting) == 0 && atomic_load(&applets) == 0, "empty variant: no dialog, red line");
    log_begin(); show_variant(NULL); log_end();
    CHECK(atomic_load(&calls) == 0 && strstr(logbuf, "[RED]") && atomic_load(&native_waiting) == 0 && atomic_load(&applets) == 0, "null variant: no dialog, red line");

    printf("4 version errors: SDK Results (2162-0100, 2162-0101, 2162-0102)\n");
    log_begin(); aoc_version(); log_end(); expect_dialog("add-on content version", "Error code 2162-0101", NULL);
    log_begin(); app_version(); log_end(); expect_dialog("game version", "Error code 2162-0100", NULL);
    log_begin(); aoc_upgrade_version(); log_end();
    expect_dialog("upgrade add-on version", "Error code 2162-0102", "The upgrade add-on content is older than this version of the game needs. Pack the add-on of the same version as the game.");
    CHECK(strstr(logbuf, "[RED]") != NULL, "upgrade add-on version keeps its [RED] diagnostic log");

    printf("5 ShowApplicationError: code number, messages, UTF-8, bounds, unknown version, null\n");
    app_arg(2, 12345, "Save data is damaged.", "The save data could not be read. Start a new game.");
    app_case("both messages", "Error code 12345", "Save data is damaged.\n\nThe save data could not be read. Start a new game.");
    app_arg(2, 7, "Only the dialog message.", NULL); app_case("dialog message only", "Error code 7", "Only the dialog message.");
    app_arg(2, 7, NULL, "Only the full-screen message."); app_case("full-screen message only", "Error code 7", "Only the full-screen message.");
    app_arg(2, 7, "Same.", "Same."); app_case("identical messages", "Error code 7", "Same.");
    app_arg(2, 0, NULL, NULL); app_case("no message", "Error code 0", "The game reported an error.");
    app_arg(2, 1, "%s%n%x", NULL); app_case("format string as literal text", "Error code 1", "%s%n%x");
    app_arg(2, 1, "\xE5\x90\x8D \xC3\x9C", NULL); app_case("valid UTF-8 kept", "Error code 1", "\xE5\x90\x8D \xC3\x9C");
    static const char *const bad[] = {"\xC3\x28", "\xC0\xAF", "\xED\xA0\x80", "\xF4\x90\x80\x80", "ok \xE5\x90", "\xFF", "\x80"};
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        app_arg(2, 9, bad[i], "Shown instead.");
        app_case("invalid dialog message dropped", "Error code 9", "Shown instead.");
        CHECK(strstr(logbuf, "[RED]") != NULL, "invalid UTF-8 case %zu: red line", i);
    }
    app_arg(2, 3, NULL, "Full"); memset(app + 0x14, 'A', 0x800);
    log_begin(); show_app(app); log_end();
    CHECK(atomic_load(&calls) == 1 && strspn(got_text, "A") == 0x7ff && !strcmp(got_text + 0x7ff, "\n\nFull"), "dialog message without NUL cut at 0x7ff (%zu)", strspn(got_text, "A"));
    memset(app + 0x814, 'B', 0x800);
    log_begin(); show_app(app); log_end();
    CHECK(atomic_load(&calls) == 1 && strlen(got_text) == 0x7ff * 2 + 2 && !memcmp(got_text + 0x801, "BBBB", 4), "both fields without NUL cut at 0x7ff (%zu)", strlen(got_text));
    app_arg(1, 5, "Unknown layout", NULL);
    log_begin(); show_app(app); log_end();
    expect_dialog("unknown argument version", "Error", "The game reported an error.");
    CHECK(strstr(logbuf, "[RED]") != NULL, "unknown argument version: red line");
    log_begin(); show_app(NULL); log_end();
    expect_dialog("null ApplicationErrorArg", "Error", "The game reported an error.");
    CHECK(strstr(logbuf, "[RED]") != NULL, "null ApplicationErrorArg: red line");

    printf("5b ShowApplicationError with control.nacp ApplicationErrorCodeCategory (+0x30A8)\n");
    char nacp_path[128]; snprintf(nacp_path, sizeof nacp_path, "/tmp/t_err_nacp_%d.nacp", (int)getpid());
    write_nacp(nacp_path, "AW7KA", 5);
    setenv("DM_CONTROL_NACP", nacp_path, 1);
    app_arg(2, 7, "Dialog.", NULL); app_case("category + code 7", "Error code 2-AW7KA-0007", "Dialog.");
    app_arg(2, 9999, "Max.", NULL); app_case("category + code 9999", "Error code 2-AW7KA-9999", "Max.");
    app_arg(2, 0, "Zero.", NULL); app_case("category + code 0 falls back", "Error code 0", "Zero.");
    app_arg(2, 10000, "Large.", NULL); app_case("category + code > 9999 falls back", "Error code 10000", "Large.");
    write_nacp(nacp_path, "", 0);
    app_arg(2, 7, "Empty cat.", NULL); app_case("empty category falls back", "Error code 7", "Empty cat.");
    write_nacp(nacp_path, "AB\x01""CD", 5);
    app_arg(2, 7, "Bad cat.", NULL); app_case("non-printable category falls back", "Error code 7", "Bad cat.");
    unlink(nacp_path);
    setenv("DM_CONTROL_NACP", "/nonexistent/t_err/control.nacp", 1);

    printf("6 scripted input or no window: no dialog, log preserved, state balanced\n");
    setenv("DM_KEYS", "1:A", 1);
    log_begin(); show_result(0x2a2); log_end();
    CHECK(atomic_load(&calls) == 0 && strstr(logbuf, "2162-0001") && atomic_load(&applets) == 0 && atomic_load(&native_waiting) == 0, "DM_KEYS: no dialog, code logged");
    unsetenv("DM_KEYS"); setenv("DM_CTL", "/tmp/ctl", 1);
    app_arg(2, 42, "Logged.", NULL);
    log_begin(); show_app(app); log_end();
    CHECK(atomic_load(&calls) == 0 && strstr(logbuf, "Error code 42") && strstr(logbuf, "Logged.") && atomic_load(&native_waiting) == 0, "DM_CTL: no dialog, code and message logged");
    unsetenv("DM_CTL"); reply = -1; has_window = 0;
    log_begin(); show_code(code(2306, 1)); log_end();
    CHECK(atomic_load(&calls) == 1 && strstr(logbuf, "2306-0001") && strstr(logbuf, "no dialog") && atomic_load(&applets) == 0 && atomic_load(&native_waiting) == 0 && atomic_load(&seen_held) == 0 && atomic_load(&held) == 0, "no window: logged and returned without holding input");
    has_window = 1;

    printf("7 concurrent guest threads serialize dialogs cleanly\n");
    reply = 1; hold_us = 20000; atomic_store(&max_concurrent, 0);
    log_begin();
    Result r1 = 0x2a2, r2 = 2 | 1234u << 9;
    pthread_t t1, t2;
    pthread_create(&t1, NULL, concurrent_worker, &r1);
    pthread_create(&t2, NULL, concurrent_worker, &r2);
    pthread_join(t1, NULL); pthread_join(t2, NULL);
    log_end();
    hold_us = 0;
    CHECK(atomic_load(&calls) == 2 && atomic_load(&max_concurrent) == 1 && atomic_load(&applets) == 0 && atomic_load(&native_waiting) == 0,
          "concurrent ShowError serialized (calls=%d max_concurrent=%d applets=%d waiting=%d)",
          atomic_load(&calls), atomic_load(&max_concurrent), atomic_load(&applets), atomic_load(&native_waiting));

    printf("t_err: %d of %d checks failed\n", fails, checks);
    return fails != 0;
}
