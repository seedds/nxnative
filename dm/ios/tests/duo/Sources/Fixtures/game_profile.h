#pragma once

// Synthetic defaults for the production virtual gamepad; no extracted game data.
#define DM_GAME_PROGRAM_ID 0ull
#define DM_GAME_PAD_LAYOUT 1
#define DM_GAME_PORTRAIT_PAD 1   // the production pad is the later portrait generation
#define DM_GAME_SCREEN_ASPECT 1   // and its build carries the screen-shape stubs
#define DM_GAME_SCREEN_UNION 1   // whose window holds every shape the range allows, so the picture follows the phone turning
#define DM_GAME_MEM_ALIAS 0x10000000ull
#define DM_GAME_MEM_STACK 0ull
