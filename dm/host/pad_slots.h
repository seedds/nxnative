// Player slots of the physical controllers (front_mac.m; pure, so tests/t_hid.c checks it without controllers): each controller holds one slot, slot p is player p + 1
// (hle_hid.c dm_player_npad gives its npad). A connecting controller takes, in this order: a free slot whose last holder had its name (the same controller reconnected gets its
// player back; GameController gives a controller no identity across a reconnect, so two controllers of one model may trade places), player 1 when it is free, the lowest slot
// no controller has held yet (so a slot stays kept for a controller that went away while others are in use), then the lowest free slot. With every slot held it gets none (-1).
// A disconnected controller frees its slot and leaves its name on it. The owner is any pointer that stays the same while the controller is connected (the front end keeps the
// GCController); a holder that never disconnects (the keyboard with DM_KBD_PLAYER=own) takes slot 0 first and keeps it.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "dm_input.h"

typedef struct {
    const void *owner[DM_PLAYERS];
    char last[DM_PLAYERS][64];
    const void *held[DM_PLAYERS * 2];   // owners holding a button across pad_slots_reset: wait for buttons == 0 before rejoining
} pad_slots;

static int pad_slot_of(const pad_slots *s, const void *owner) {
    for (int i = 0; owner && i < DM_PLAYERS; i++) if (s->owner[i] == owner) return i;
    return -1;
}
static void pad_slots_reset(pad_slots *s) { memset(s, 0, sizeof *s); }
static void pad_slot_hold_until_release(pad_slots *s, const void *owner) {
    if (!owner) return;
    for (size_t i = 0; i < sizeof s->held / sizeof s->held[0]; i++) if (s->held[i] == owner) return;
    for (size_t i = 0; i < sizeof s->held / sizeof s->held[0]; i++) if (!s->held[i]) { s->held[i] = owner; return; }
}
static int pad_slot_ready(pad_slots *s, const void *owner, uint64_t buttons) {
    for (size_t i = 0; owner && i < sizeof s->held / sizeof s->held[0]; i++) if (s->held[i] == owner) {
        if (!buttons) s->held[i] = NULL;
        return 0;
    }
    return buttons != 0;
}
static int pad_slot_take(pad_slots *s, const void *owner, const char *name) {
    int p = pad_slot_of(s, owner); if (p >= 0 || !owner) return p;
    if (!name) name = "";
    for (int i = 0; p < 0 && *name && i < DM_PLAYERS; i++) if (!s->owner[i] && !strcmp(s->last[i], name)) p = i;
    if (p < 0 && !s->owner[0]) p = 0;
    for (int i = 0; p < 0 && i < DM_PLAYERS; i++) if (!s->owner[i] && !s->last[i][0]) p = i;
    for (int i = 0; p < 0 && i < DM_PLAYERS; i++) if (!s->owner[i]) p = i;
    if (p < 0) return -1;
    s->owner[p] = owner; snprintf(s->last[p], sizeof s->last[p], "%s", name);
    return p;
}
// DM_PAD_PRESS_TO_JOIN=1 (front_mac.m): a controller takes the lowest free slot at its first button press, whatever slot its name held before
static int pad_slot_take_lowest(pad_slots *s, const void *owner, const char *name) {
    int p = pad_slot_of(s, owner); if (p >= 0 || !owner) return p;
    for (int i = 0; i < DM_PLAYERS; i++) if (!s->owner[i]) { s->owner[i] = owner; snprintf(s->last[i], sizeof s->last[i], "%s", name ? name : ""); return i; }
    return -1;
}
static int pad_slot_free(pad_slots *s, const void *owner) {
    for (size_t i = 0; owner && i < sizeof s->held / sizeof s->held[0]; i++) if (s->held[i] == owner) s->held[i] = NULL;
    int p = pad_slot_of(s, owner); if (p >= 0) s->owner[p] = NULL;
    return p;
}
static uint32_t pad_slot_mask(const pad_slots *s) {   // bit p: slot p is held
    uint32_t m = 0; for (int i = 0; i < DM_PLAYERS; i++) if (s->owner[i]) m |= 1u << i;
    return m;
}
