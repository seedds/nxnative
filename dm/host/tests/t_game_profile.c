// Unit tests for runtime game_profile.tsv loading (dm/host/game_profile.c).
#include <game_profile.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (%s:%d)\n", msg, __FILE__, __LINE__); } } while (0)

static void write_file(const char *path, const char *txt) {
    FILE *f = fopen(path, "w");
    if (!f) { perror(path); abort(); }
    fputs(txt, f);
    fclose(f);
}

int main(void) {
    char tmp[] = "/tmp/t_game_profile.XXXXXX";
    CHECK(mkdtemp(tmp) != NULL, "mkdtemp");
    char p1[512], p2[512], p3[512], bad[512];
    snprintf(p1, sizeof p1, "%s/single.tsv", tmp);
    snprintf(p2, sizeof p2, "%s/multi.tsv", tmp);
    snprintf(p3, sizeof p3, "%s/derived.tsv", tmp);
    snprintf(bad, sizeof bad, "%s/bad.tsv", tmp);

    // 1. Default profile before loading any file
    unsetenv("DM_GAME_PROFILE");
    unsetenv("DM_PROGRAM");
    CHECK(DM_GAME_SHARED_FONT_TTF == -1, "default shared_font_ttf is unset (-1)");
    CHECK(DM_GAME_NVN_API_MAJOR == 0, "default nvn_api_major is unset (0)");
    CHECK(DM_GAME_CLOCK_POLL == 0, "default clock_poll is off");
    CHECK(dm_game_program_count() == 1, "default program count is 1");
    CHECK(!dm_game_is_loaded_from_file(), "not loaded from file initially");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "0000000000002000"), "default app title_id");

    // 1b. Explicit missing DM_GAME_PROFILE fails dm_game_init rather than falling through
    setenv("DM_GAME_PROFILE", "/tmp/does_not_exist_nxnative_profile.tsv", 1);
    CHECK(dm_game_init(tmp) == 0, "missing DM_GAME_PROFILE fails dm_game_init");
    unsetenv("DM_GAME_PROFILE");

    // 2. Single-program profile with optional overrides, build_modules, display_versions, upscaler_keys
    write_file(p1,
        "# comment line\n"
        "[program 0]\n"
        "id\t0100ABCDEF012000\n"
        "title_id\t0100abcdef012000\n"
        "name\tTest Game\n"
        "program_id\t0x0100ABCDEF012000\n"
        "modules\tmain subsdk0 sdk\n"
        "build_module\taaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\tmain sdk\n"
        "display_version\taaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\t1.2.3\n"
        "romfs_marker\tSystem/Boot\n"
        "mem_reserve\t0x180000000\n"
        "mem_alias\t0x20000000\n"
        "mem_alias_align\t0x40000000\n"
        "mem_39bit\t1\n"
        "fps_max\t120\n"
        "fps_target\t60\n"
        "fps_hold\t0\n"
        "clock_poll\t1\n"
        "shared_font_ttf\t1\n"
        "nvn_api_major\t53\n"
        "nvn_api_minor\t313\n"
        "shader_key_skip_off\t0x770\n"
        "shader_key_skip_len\t0x78\n"
        "upscaler_keys\t1111111111111111,2222222222222222\n"
        "upscaler_n\t2\n");
    CHECK(dm_game_load_file(p1) == 1, "load single-program profile");
    CHECK(dm_game_is_loaded_from_file() == 1, "loaded_from_file is set");
    CHECK(!strcmp(DM_GAME_ID, "0100ABCDEF012000"), "id");
    CHECK(!strcmp(DM_GAME_TITLE_ID, "0100ABCDEF012000"), "title_id uppercased");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "0100ABCDEF012000"), "app_title_id");
    CHECK(!strcmp(DM_GAME_NAME, "Test Game"), "name");
    CHECK(DM_GAME_PROGRAM_ID == 0x0100ABCDEF012000ull, "program_id");
    CHECK(DM_GAME_NMOD == 3 && !strcmp(dm_game_cur()->modules[1], "subsdk0"), "modules");
    CHECK(dm_game_cur()->nbuild_modules == 1 && !strcmp(dm_game_cur()->build_modules[0].val, "main sdk"), "build_module");
    CHECK(dm_game_cur()->ndisplay_versions == 1 && !strcmp(dm_game_cur()->display_versions[0].val, "1.2.3"), "display_version");
    CHECK(!strcmp(DM_GAME_ROMFS_MARKER, "System/Boot"), "romfs_marker");
    CHECK(DM_GAME_MEM_RESERVE == 0x180000000ull && DM_GAME_MEM_ALIAS == 0x20000000ull && DM_GAME_MEM_ALIAS_ALIGN == 0x40000000ull, "memory fields");
    CHECK(DM_GAME_MEM_39BIT == 1 && DM_GAME_FPS_MAX == 120 && DM_GAME_FPS_TARGET == 60 && DM_GAME_FPS_HOLD == 0, "fps/39bit");
    CHECK(DM_GAME_CLOCK_POLL == 1, "clock_poll");
    CHECK(DM_GAME_SHARED_FONT_TTF == 1, "shared_font_ttf override");
    CHECK(DM_GAME_NVN_API_MAJOR == 53 && DM_GAME_NVN_API_MINOR == 313, "nvn_api override");
    CHECK(DM_GAME_SHADER_KEY_SKIP_OFF == 0x770u && DM_GAME_SHADER_KEY_SKIP_LEN == 0x78u, "shader_key_skip");
    CHECK(DM_GAME_UPSCALER_N == 2 && !strcmp(DM_GAME_UPSCALER_KEYS, "1111111111111111,2222222222222222"), "upscaler");

    // 2b. Derived-alias profile: distinct profile ID, application title ID, and program ID
    write_file(p3,
        "[program 0]\n"
        "id\t01005CA01580E000\n"
        "title_id\t010066E01650A000\n"
        "name\tPersona 5 Royal\n"
        "program_id\t0x010066E01650A001\n"
        "modules\tmain sdk\n");
    CHECK(dm_game_load_file(p3) == 1, "load derived-alias profile");
    CHECK(!strcmp(DM_GAME_ID, "01005CA01580E000"), "derived profile ID");
    CHECK(!strcmp(DM_GAME_TITLE_ID, "010066E01650A000"), "derived title_id");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "010066E01650A000"), "derived app_title_id");
    CHECK(DM_GAME_PROGRAM_ID == 0x010066E01650A001ull, "derived program_id");

    // 3. Multi-program profile + DM_PROGRAM switching + dm_game_by_program
    write_file(p2,
        "[program 0]\n"
        "id\t010049900F546000\n"
        "title_id\t010049900F546000\n"
        "name\tLauncher\n"
        "program_id\t0x010049900F546000\n"
        "modules\tmain sdk\n"
        "[program 3]\n"
        "id\t010049900F546003\n"
        "title_id\t010049900F546003\n"
        "name\tGalaxy\n"
        "program_id\t0x010049900F546003\n"
        "modules\tmain sdk\n"
        "pad_layout\t2\n"
        "opmode\t0\n");
    setenv("DM_PROGRAM", "3", 1);
    CHECK(dm_game_load_file(p2) == 1, "load multi-program profile");
    CHECK(dm_game_program_count() == 2, "program count is 2");
    CHECK(!strcmp(DM_GAME_ID, "010049900F546003") && !strcmp(DM_GAME_NAME, "Galaxy"), "DM_PROGRAM=3 selected");
    CHECK(!strcmp(DM_GAME_TITLE_ID, "010049900F546003"), "program 3 own title_id");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "010049900F546000"), "app_title_id stays program 0's title_id");
    CHECK(DM_GAME_PAD_LAYOUT == 2 && DM_GAME_OPMODE == 0, "program 3 fields");
    CHECK(DM_GAME_SHARED_FONT_TTF == -1 && DM_GAME_NVN_API_MAJOR == 0, "unset optional fields stay unset per program");
    CHECK(dm_game_by_program(0) && !strcmp(dm_game_by_program(0)->name, "Launcher"), "by_program(0)");
    CHECK(dm_game_by_program(3) && !strcmp(dm_game_by_program(3)->name, "Galaxy"), "by_program(3)");
    CHECK(dm_game_by_program(9) == NULL, "by_program(missing) is NULL");

    // Switching DM_PROGRAM and calling dm_game_init refreshes the active fast pointer.
    setenv("DM_PROGRAM", "0", 1);
    CHECK(dm_game_init(NULL) == 1, "dm_game_init succeeds when already loaded");
    CHECK(!strcmp(DM_GAME_ID, "010049900F546000") && !strcmp(DM_GAME_NAME, "Launcher"), "DM_PROGRAM=0 refreshed on dm_game_init");

    // 4. Malformed profiles are rejected atomically without clobbering the loaded profile
    const char *bad_cases[] = {
        "garbage without tabs\n",
        "# comments only\n\n",
        "id\t0100ABCDEF012000\n",
        "[program 0]\nid\t0100ABCDEF012000\nname\tMissing Title\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tZero Modules\nprogram_id\t0x0100ABCDEF012000\nmodules\t\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tNo Modules Key\nprogram_id\t0x0100ABCDEF012000\n",
        "[program 0]\nid\tNOT_HEX\ntitle_id\t0100ABCDEF012000\nname\tBad ID\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\tSHORT\nname\tBad Title\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tZero Prog\nprogram_id\t0\nmodules\tmain\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tBad Int\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\nfps_max\tfast\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tUnknown Key\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\nunknown_field\t1\n",
        "[program 1]\nid\t0100ABCDEF012001\ntitle_id\t0100ABCDEF012001\nname\tNo Prog 0\nprogram_id\t0x0100ABCDEF012001\nmodules\tmain\n",
        "[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tDup\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\n[program 0]\nid\t0100ABCDEF012000\ntitle_id\t0100ABCDEF012000\nname\tDup2\nprogram_id\t0x0100ABCDEF012000\nmodules\tmain\n",
    };
    for (size_t i = 0; i < sizeof bad_cases / sizeof bad_cases[0]; i++) {
        write_file(bad, bad_cases[i]);
        CHECK(dm_game_load_file(bad) == 0, "reject malformed/incomplete profile");
        CHECK(!strcmp(DM_GAME_ID, "010049900F546000") && DM_GAME_NMOD == 2, "failed load preserves previous valid profile");
    }

    // 5. Override takes precedence and restores cleanly
    dm_game_t ov;
    dm_game_default_fill(&ov);
    ov.id = "OVERRIDE00000000";
    ov.title_id = "0100999900000000";
    dm_game_set_override(&ov);
    CHECK(!strcmp(DM_GAME_ID, "OVERRIDE00000000"), "override active");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "0100999900000000"), "override app_title_id");
    dm_game_set_override(NULL);
    CHECK(!strcmp(DM_GAME_ID, "010049900F546000"), "override cleared");
    CHECK(!strcmp(DM_GAME_APP_TITLE_ID, "010049900F546000"), "app_title_id restored");

    unlink(p1);
    unlink(p2);
    unlink(p3);
    unlink(bad);
    rmdir(tmp);
    printf("game_profile: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
