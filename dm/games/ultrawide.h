// Metal UI layouts for builds that widen the camera in the guest and correct the HUD
// during final composition. Games doing both in the guest need no entry here.
#pragma once
#include <stdint.h>
#include <string.h>

enum wide_ui_kind { WIDE_SCENE, WIDE_CENTER, WIDE_SPRITE };
typedef struct {
    const char *build;
    enum wide_ui_kind (*pass)(const char *vs, const char *fs, unsigned w, unsigned h);
    double (*anchor)(const float translation[4], int small_texture, double *scale);
    int cb_size, translation_offset, texture_slot;
} wide_ui_t;

#include "0400569027BF4000/ultrawide.h"

static inline const wide_ui_t *wide_ui_lookup(const char *build, unsigned w, unsigned h) {
    if (!build || !h || (uint64_t)w * 9 <= (uint64_t)h * 16) return NULL;
    if (!strcmp(build, re4_ui.build)) return &re4_ui;
    return NULL;
}
