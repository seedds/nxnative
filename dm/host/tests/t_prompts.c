// Button prompts (prompts.h): which set the game draws for each DM_BUTTON_PROMPTS and pad; the overlay folder lands after the player's own; the choice is written back
#include "../prompts.h"
#include <stdio.h>
#include <sys/stat.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static int asked;
static int pad_yes(void) { asked++; return 1; }
static int pad_no(void) { asked++; return 0; }

static void set_or_unset(const char *name, const char *value) { if (value) setenv(name, value, 1); else unsetenv(name); }

static void env(const char *mode, const char *dir, const char *roots) {
    set_or_unset("DM_BUTTON_PROMPTS", mode); set_or_unset("DM_BUTTON_PROMPTS_DIR", dir); set_or_unset("DM_ROMFS_OVERLAY", roots);
    asked = 0;
}

int main(void) {
    // the choice by itself: a game with no folder never draws Xbox prompts; xbox and switch are as asked; auto follows the pad
    CHECK(!dm_prompts_choose("xbox", 0, 1), "no folder: the game's own whatever was asked");
    CHECK(dm_prompts_choose("xbox", 1, 0), "xbox is Xbox without a pad");
    CHECK(!dm_prompts_choose("switch", 1, 1), "switch is the game's own with an Xbox pad");
    CHECK(dm_prompts_choose("auto", 1, 1) && !dm_prompts_choose("auto", 1, 0), "auto follows the pad");
    CHECK(dm_prompts_choose(NULL, 1, 1) && !dm_prompts_choose(NULL, 1, 0), "unset is auto");
    CHECK(!dm_prompts_choose("nonsense", 1, 0) && dm_prompts_choose("nonsense", 1, 1), "an unknown word is auto");

    char dir[256]; snprintf(dir, sizeof dir, "%s/t_prompts.%d", getenv("TMPDIR") ? getenv("TMPDIR") : "/tmp", (int)getpid()); mkdir(dir, 0755);

    env(NULL, dir, NULL);   // auto with an Xbox pad: the folder alone is the overlay, and the choice is written back
    CHECK(dm_prompts_resolve(pad_yes) == 1 && asked == 1, "auto, Xbox pad: Xbox");
    CHECK(!strcmp(getenv("DM_ROMFS_OVERLAY"), dir) && !strcmp(getenv("DM_BUTTON_PROMPTS"), "xbox") && dm_prompts_xbox(), "the overlay is the folder, DM_BUTTON_PROMPTS is xbox");

    env("auto", dir, "/a:/b");   // after the player's own folders: they keep winning
    CHECK(dm_prompts_resolve(pad_yes) == 1, "auto, Xbox pad, own overlay: Xbox");
    { char want[600]; snprintf(want, sizeof want, "/a:/b:%s", dir); CHECK(!strcmp(getenv("DM_ROMFS_OVERLAY"), want), "the folder comes after the player's overlay folders"); }

    env("auto", dir, "/a");   // no Xbox pad: nothing is added, and it is written back as switch
    CHECK(dm_prompts_resolve(pad_no) == 0 && asked == 1, "auto, no Xbox pad: the game's own");
    CHECK(!strcmp(getenv("DM_ROMFS_OVERLAY"), "/a") && !strcmp(getenv("DM_BUTTON_PROMPTS"), "switch") && !dm_prompts_xbox(), "overlay untouched, DM_BUTTON_PROMPTS is switch");

    env("xbox", dir, NULL);   // asked for: the pad is not even asked
    CHECK(dm_prompts_resolve(pad_no) == 1 && asked == 0, "xbox: Xbox, no pad asked");
    env("switch", dir, NULL);
    CHECK(dm_prompts_resolve(pad_yes) == 0 && asked == 0 && !getenv("DM_ROMFS_OVERLAY"), "switch: the game's own, no pad asked, no overlay");

    env("xbox", NULL, NULL);   // no folder: the game's own, and the mapping must not follow a request that did nothing
    CHECK(dm_prompts_resolve(pad_yes) == 0 && !dm_prompts_xbox() && !getenv("DM_ROMFS_OVERLAY"), "xbox with no folder: the game's own");
    env("xbox", "/nonexistent/prompts", NULL);
    CHECK(dm_prompts_resolve(pad_yes) == 0 && !dm_prompts_xbox(), "xbox with a folder that is not there: the game's own");

    rmdir(dir);
    printf("button prompts: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
