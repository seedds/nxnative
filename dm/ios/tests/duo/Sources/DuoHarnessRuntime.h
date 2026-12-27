#pragma once
#import <Foundation/Foundation.h>
#include "front.h"
#include "dm_input.h"

typedef struct {
    uint64_t buttons;
    int32_t lx, ly, rx, ry;
    int touch_count;
    dm_touch touches[16];
    uint64_t touch_update_count;
    int last_touch_count;
    dm_touch last_touches[16];
} DuoHarnessInput;

typedef struct {
    uint64_t buttons;
    int32_t lx, ly, rx, ry;
} DuoHarnessPlayerInput;

typedef struct {
    float acceleration[3];
    float rotation[3];
} DuoHarnessMotion;

typedef struct {
    DuoHarnessInput input;
    DuoHarnessPlayerInput players[DM_PLAYERS];
    uint32_t connected_players;
    DuoHarnessMotion controller_motion[DM_PLAYERS];
    uint32_t controller_motion_mask;
} DuoHarnessState;

DuoHarnessInput duo_harness_input(void);
int duo_harness_audio_suspended(void);   // what front_ios.m last told the sound (dm_audio_suspend)
void dm_set_opmode(int mode);
int dm_opmode(void);
DuoHarnessState duo_harness_state(void);
void duo_harness_clear(void);
void duo_harness_quit_reset(int exit_locked);
int duo_harness_exit_request_count(void);
void (*duo_harness_exit_done_cb(void))(void);
int duo_harness_save_sync_flush_count(void);
int duo_harness_shutdown_count(void);
int duo_harness_shutdown_after_flush(void);
const char *duo_harness_shutdown_reason(void);
void front_ios_quit_reset_for_test(uint64_t timeout_ns);

FOUNDATION_EXPORT NSString * const DuoHarnessInputDidChangeNotification;
