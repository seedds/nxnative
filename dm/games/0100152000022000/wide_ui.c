// Build-gated MK8D 4.0.1 Pane constructor helper. Only full-screen backing
// pictures expand. The decorative menu background alone uses uniform cover;
// interactive widgets, title logo and race HUD retain their authored size.
// Compiled freestanding; patches.py embeds the relocation-free instructions.
typedef unsigned int u32;
static __attribute__((always_inline)) int match(const char *n, const char *s) {
    // Clang fully unrolls these constant-name comparisons at -O2.
    for (unsigned i = 0; i < 24; ++i) {
        if (n[i] != s[i]) return 0;
        if (!s[i]) return 1;
    }
    return 0;
}
void wide_backing(void *pane, u32 width, const char *resource) {
    char *p = pane;
    if (!width || *(float *)(p + 0x50) != 1280.0f || *(float *)(p + 0x54) != 720.0f) return;
    const char *n = p + 0xb8;
    // Only mn_Background_00: RootPane -> N_All_00 -> N_Monogram_00 ->
    // P_BlueBG_00, with 84-byte pan1 and 8-byte pas1 sections. Its background
    // artwork and animated boards use a uniform cover scale. Foreground menus,
    // title logo, race view and HUD are separate layouts and keep their scale.
    if (match(n, "RootPane") && resource &&
        *(const u32 *)(resource + 4) == 84 &&
        *(const u32 *)(resource + 84) == 0x31736170 &&
        *(const u32 *)(resource + 88) == 8 &&
        *(const u32 *)(resource + 92) == 0x316e6170 &&
        *(const u32 *)(resource + 96) == 84 && match(resource + 104, "N_All_00") &&
        *(const u32 *)(resource + 176) == 0x31736170 &&
        *(const u32 *)(resource + 180) == 8 &&
        *(const u32 *)(resource + 184) == 0x316e6170 &&
        *(const u32 *)(resource + 188) == 84 && match(resource + 196, "N_Monogram_00") &&
        *(const u32 *)(resource + 268) == 0x31736170 &&
        *(const u32 *)(resource + 272) == 8 &&
        *(const u32 *)(resource + 276) == 0x31636970 &&
        match(resource + 288, "P_BlueBG_00")) {
        float scale = (float)width / 1280.0f;
        *(float *)(p + 0x48) *= scale;
        *(float *)(p + 0x4c) *= scale;
    }
    if (match(n, "P_BlueBG_00") || match(n, "P_TiteleBGBack_00") ||
        match(n, "P_BG_00") || match(n, "P_FadeBG_00") || match(n, "P_BlackOutBG_00"))
        *(float *)(p + 0x50) = (float)width;
}
