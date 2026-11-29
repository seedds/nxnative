// The controllers as the settings window sees them (Launcher.swift PadInputs: the Controller mapping sheet's press-to-bind and its controller test): every connected
// controller read as the host reads it (pad_apple.h dm_pad_state), buttons ORed and each stick axis the most deflected. Linked beside launcher.c by pack_app.py
#import <GameController/GameController.h>
#include <stdlib.h>
#include "pad_apple.h"
#include "pad_map.h"

void dm_launcher_pads(uint64_t *buttons, int32_t *axes) {
    *buttons = 0; for (int i = 0; i < 4; i++) axes[i] = 0;
    for (GCController *c in GCController.controllers) {
        GCExtendedGamepad *g = c.extendedGamepad; if (!g) continue;
        int32_t st[4]; *buttons |= dm_pad_state(g, st);
        for (int i = 0; i < 4; i++) if (abs(st[i]) > abs(axes[i])) axes[i] = st[i];
    }
}
uint32_t dm_launcher_pad_sources(void) { uint64_t b; int32_t a[4]; dm_launcher_pads(&b, a); return pm_sources(b, a); }   // the pad sources held (pad_map.h), a stick past half
