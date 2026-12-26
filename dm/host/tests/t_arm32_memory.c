// The memory hle_arm32.c hands out in a 32-bit game's 4 GiB window, through the real host code: the aux pool that movie input and the system fonts share.
// Each case runs in a process of its own, because the host ends the game (FATAL, abort) when a pool runs out.
#define DM_ARM32_IMPL
#include "../hle.h"
#include "../arm32.h"
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

pthread_key_t g_key18, g_keytls, g_keytlr, g_keygate;
_Alignas(4096) uint64_t dm_gate_top[1024];
const uint8_t dm_gate_stubs[16 * 1024];
uint32_t svc_thread_main_init(void);
void guest_thread_init(void);
int svc_thread(int num, uint64_t *regs);
uint64_t svc_dispatch(int num, uint64_t *regs) { return (uint64_t)svc_thread(num, regs); }   // hle_svc.c in the host: only thread SVCs are called here
uint64_t guest_ticks(void) { return 0; }
Result sf_send_sync_request(uint32_t h, uint32_t *m, uint64_t size) { (void)h; (void)m; (void)size; abort(); }
uint32_t arm32_pop_notification(void) { abort(); }

static int g_fails, g_checks;
#define CHECK(c, ...) do { g_checks++; int ok_ = (c); if (!ok_) g_fails++; printf("%s ", ok_ ? "✓" : "✗"); printf(__VA_ARGS__); printf("\n"); } while (0)

static void guest_start(void) {
    arm32_runtime_init(); g_is_arm32 = 1;
    guest_thread_init(); svc_thread_main_init();
    arm32_thread_init(ARM32_STACK_START + 0x00400000u);   // main.c guest_main
}

// ---- The aux pool: movie input and system fonts ----
enum { FONTS = 6, INPUTS = 14, INPUT = 4 << 20, PACKET = 128 << 10 };   // INPUT: hle_movie.c MD_INCAP; PACKET: what the movie player writes at the start of each input buffer
static const uint32_t font_size[FONTS] = {2019452, 1717520, 4254288, 3782356, 1867492, 5904};   // the set dm/tools/make_shared_fonts.py makes
static uint8_t *font_host[FONTS];
HLE_FORCE("_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE", "the test's fonts", const void *, t_font_address, int type) { return font_host[type]; }
HLE_FORCE("_ZN2nn2pl17GetSharedFontSizeENS0_14SharedFontTypeE", "the test's fonts", size_t, t_font_size, int type) { return font_size[type]; }
static uint8_t *font_guest[FONTS], *input[INPUTS];
static void fonts_load(void) {   // the game asks for every system font, as its SDK call does: arm32_hle_dispatch copies each into the window
    uint32_t get = arm32_hle_register("_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE");
    for (int t = 0; t < FONTS; t++) font_guest[t] = arm32_ptr(arm32_call(get, (uint32_t)t, 0, 0, 0));
}
static void movie_open(void) {   // an H.264 decoder's 10 input buffers and its AAC decoder's 4, taken as hle_movie.c md_alloc_in takes them, with a packet in each
    for (int i = 0; i < INPUTS; i++) { input[i] = arm32_ptr(arm32_alloc_aux(INPUT, 4096)); assert(input[i]); memset(input[i], 0xC0 + i, PACKET); }
}
static void fonts_check(const char *when) {
    int bad = 0; size_t bytes = 0, all = 0;
    for (int t = 0; t < FONTS; t++) {
        size_t n = 0; for (uint32_t k = 0; k < font_size[t]; k++) n += font_guest[t][k] != font_host[t][k];
        bad += n != 0; bytes += n; all += font_size[t];
    }
    CHECK(!bad, "%s: %d of the %d system fonts damaged, %zu of their %zu bytes overwritten", when, bad, FONTS, bytes, all);
}
static void input_check(const char *when) {
    int bad = 0; size_t bytes = 0;
    for (int i = 0; i < INPUTS; i++) { size_t n = 0; for (int k = 0; k < PACKET; k++) n += input[i][k] != 0xC0 + i; bad += n != 0; bytes += n; }
    CHECK(!bad, "%s: %d of the movie's %d packets damaged, %zu bytes overwritten", when, bad, INPUTS, bytes);
}
static void fonts_make(void) {
    for (int t = 0; t < FONTS; t++) { font_host[t] = malloc(font_size[t]); assert(font_host[t]); for (uint32_t k = 0; k < font_size[t]; k++) font_host[t][k] = (uint8_t)(k * 7 + k / 251 + (uint32_t)t * 31); }
}
static void case_fonts_first(void) {
    fonts_make(); guest_start();
    fonts_load(); fonts_check("the fonts as loaded");
    movie_open(); fonts_check("a movie opened after the fonts"); input_check("the same movie");
}
static void case_movie_first(void) {
    fonts_make(); guest_start();
    movie_open(); fonts_load();
    input_check("fonts loaded while a movie is open"); fonts_check("the same fonts");
}

int main(void) {
    static const struct { const char *name; void (*fn)(void); } cases[] = {
        {"system fonts, then a movie", case_fonts_first},
        {"a movie, then system fonts", case_movie_first},
    };
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (pthread_key_create(&g_key18, NULL) || pthread_key_create(&g_keytls, NULL) || pthread_key_create(&g_keytlr, NULL) || pthread_key_create(&g_keygate, NULL)) return 2;
    int bad = 0, n = (int)(sizeof cases / sizeof *cases);
    for (int i = 0; i < n; i++) {
        fflush(stdout);
        pid_t pid = fork(); assert(pid >= 0);
        if (!pid) { alarm(300); cases[i].fn(); fflush(stdout); _exit(g_fails || !g_checks); }
        int st = 0; while (waitpid(pid, &st, 0) != pid) {}
        int ok = WIFEXITED(st) && !WEXITSTATUS(st); bad += !ok;
        if (WIFSIGNALED(st)) printf("✗ the host ended the game (signal %d)\n", WTERMSIG(st));
        printf("%s %s\n", ok ? "passed:" : "FAILED:", cases[i].name);
    }
    printf("t_arm32_memory: %d cases, %d failed\n", n, bad); return bad != 0;
}
