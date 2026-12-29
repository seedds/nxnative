// RE Engine v131072 composites its HUD after the scene upscale. Only the final 1920x1080
// RG11B10Float pass needs correction. Offscreen masks use clip coordinates before the viewport.
#pragma once

static inline enum wide_ui_kind re4_ui_pass(const char *vs, const char *fs, unsigned w, unsigned h) {
    if (w != 1920 || h != 1080 || !vs) return WIDE_SCENE;
    if (!strcmp(vs, "11d0d33479653e9e_b")) {
        // The pause and inventory backdrops sample a half-resolution copy of the entire scene.
        if (fs && !strcmp(fs, "72fbdba6c66ac0a3_b")) return WIDE_SCENE;
        if (fs && !strcmp(fs, "df3b0df4579298e7_b")) return WIDE_SPRITE;
        return WIDE_CENTER;
    }
    return !strcmp(vs, "dfad1ea812dab455_b") || !strcmp(vs, "ae41c4f52d4a6588_b") ? WIDE_CENTER : WIDE_SCENE;
}

// The arrow and button use their own projected X. Ordinary text and icons have zero depth.
// Three full-height gradient strips shade the left edge of the pause menu over the scene.
static inline double re4_ui_anchor(const float p[4], int small_texture, double *scale) {
    if (p[3] != 1) return 0.5;
    if (p[2] > 0 && p[2] < 1 && p[0] >= 0 && p[0] <= 1920) return p[0] / 1920.0;
    if (small_texture && p[1] == 0 && p[2] == 0 && (p[0] == 0 || p[0] == 300 || p[0] == 600))
        *scale = 1;
    return 0.5;
}

static const wide_ui_t re4_ui = {
    .build = "beb533cc1045e1ef3f33080b52df2324",
    .pass = re4_ui_pass, .anchor = re4_ui_anchor,
    .cb_size = 288, .translation_offset = 11 * 16, .texture_slot = 128,
};
