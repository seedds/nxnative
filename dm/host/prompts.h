// Button prompts: which controller a game's on-screen prompts are drawn for. A game draws its prompts itself (A right, B bottom, X top, Y left: the Switch's), so a different layout is a
// replacement of the game's own files: a RomFS overlay folder (DM_BUTTON_PROMPTS_DIR, made by the game's profile from the player's RomFS: dm/games/<id>/xbox_prompts.py) in front of the RomFS.
// DM_BUTTON_PROMPTS: auto (the default) draws the Xbox set while an Xbox pad is connected at the start, xbox always, switch never. A game with no folder keeps its own prompts.
// The choice is made once, before the game starts, because the game reads its fonts and layouts at boot; it is then written back into DM_BUTTON_PROMPTS as xbox or switch.
// With the Xbox set the game's A sits at the bottom, where GameController's buttonA is, so pad_apple.h maps the pad by name and not by position (dm_pad_labelled).
#pragma once
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Whether the game draws Xbox prompts: mode is DM_BUTTON_PROMPTS (NULL, "auto", "xbox" or "switch"), have_dir whether the game has a prompts folder, xbox_pad whether an Xbox pad is connected
static inline int dm_prompts_choose(const char *mode, int have_dir, int xbox_pad) {
    if (!have_dir || (mode && !strcmp(mode, "switch"))) return 0;
    if (mode && !strcmp(mode, "xbox")) return 1;
    return xbox_pad;
}

// Whether the choice made is the Xbox set (what dm_prompts_apply left in DM_BUTTON_PROMPTS)
static inline int dm_prompts_xbox(void) { const char *m = getenv("DM_BUTTON_PROMPTS"); return m && !strcmp(m, "xbox"); }

// Put the choice in effect: the folder after the player's own overlay folders (they still win), DM_BUTTON_PROMPTS = xbox | switch. Returns the choice
static inline int dm_prompts_apply(int xbox, const char *dir) {
    if (xbox) {
        const char *roots = getenv("DM_ROMFS_OVERLAY"); char buf[2048];
        snprintf(buf, sizeof buf, "%s%s%s", roots && *roots ? roots : "", roots && *roots ? ":" : "", dir);
        setenv("DM_ROMFS_OVERLAY", buf, 1);
    }
    setenv("DM_BUTTON_PROMPTS", xbox ? "xbox" : "switch", 1);
    return xbox;
}

// The whole decision for a host that can tell whether an Xbox pad is connected (pads() is asked only when it matters: DM_BUTTON_PROMPTS is auto and the game has the folder)
static inline int dm_prompts_resolve(int (*pads)(void)) {
    const char *mode = getenv("DM_BUTTON_PROMPTS"), *dir = getenv("DM_BUTTON_PROMPTS_DIR");
    int have = dir && *dir && !access(dir, R_OK), automatic = !mode || (strcmp(mode, "xbox") && strcmp(mode, "switch"));   // an unknown word is auto, as in dm_prompts_choose
    return dm_prompts_apply(dm_prompts_choose(mode, have, have && automatic ? pads() : 0), dir);
}
