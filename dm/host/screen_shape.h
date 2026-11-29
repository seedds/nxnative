// The screen shape DM_SCREEN_ASPECT asks for, decided for one build (loader.c dm_fps_state_apply; checked by tests/t_screen_shape.c)
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { DM_SHAPE_16_9, DM_SHAPE_TALLER, DM_SHAPE_BAD, DM_SHAPE_NO_STUBS };

// as: the value of DM_SCREEN_ASPECT; declared: the build's stubs follow it (the SCREEN_ASPECT capability in main's fixups table, patch_nso.py ctx.capabilities).
// Unset, empty, "0" or an unresolved "auto": DM_SHAPE_16_9. A width / height outside 1.3 to under 1.77, or not a number: DM_SHAPE_BAD. A valid one sets *a; for a build that
// declares the capability it also sets *oh, the output height of the 1920-wide picture, a multiple of 48 so the 2/3-size layout space (1280 wide) stays whole (1.43: 1344,
// 1.6: 1200), and returns DM_SHAPE_TALLER. A build without it renders 16:9 whatever the state page holds, so it gets DM_SHAPE_NO_STUBS and *oh stays 0
static inline int dm_screen_shape(const char *as, int declared, float *a, uint32_t *oh) {
    *a = 0; *oh = 0;
    if (!as || !*as || !strcmp(as, "0") || !strcmp(as, "auto")) return DM_SHAPE_16_9;
    char *end; float r = strtof(as, &end);
    if (end == as || *end || !(r >= 1.3f && r < 1.77f)) return DM_SHAPE_BAD;
    *a = r;
    if (!declared) return DM_SHAPE_NO_STUBS;
    *oh = (uint32_t)(1920.0f / r / 48.0f + 0.5f) * 48;
    return DM_SHAPE_TALLER;
}
