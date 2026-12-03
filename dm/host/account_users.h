// Local account identities, optional nicknames, preselected user (DM_USER), and durable registration,
// shared by the host (account, fs) and the Mac/iOS launchers.
// User 1 keeps the original host UID and save path; additional slots keep PR #2846's UIDs and <DM_SAVE>_userN paths.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#define DM_USERS 8
#define DM_NICK_MAX 32   // nn::account::Nickname max UTF-8 bytes (excluding NUL)
#define DM_UID0 UINT64_C(0x78626c0000000001)
#define DM_UID1 UINT64_C(0x53574e4154495645)
static inline int dm_uid_user(const void *uid) {
    if (!uid) return -1;
    uint64_t v[2]; memcpy(v, uid, sizeof v);
    return v[1] == DM_UID1 && v[0] >= DM_UID0 && v[0] < DM_UID0 + DM_USERS ? (int)(v[0] - DM_UID0) : -1;
}
// A bit per registered user, or 0 on an unreadable/corrupt registry. Never includes session state.
unsigned dm_account_users(void);
// Reloads the registry from disk (for launchers after external edits or between sessions).
unsigned dm_account_users_reload(void);
// Registered UID -> slot (0..DM_USERS-1), -1 for an unknown UID. NULL is not a guest account.
int dm_account_user(const void *uid);
// Register an unused slot (1..DM_USERS-1) durably before exposing it to a game. 0 on success, -1 on failure.
int dm_account_create_user(int user);
// Register the next free slot (1..DM_USERS-1) with an optional custom nickname (NULL or "" keeps the default).
// Returns the 0-based slot on success, or -1 if full, invalid nickname, or I/O error.
int dm_account_add_user(const char *nick);
// Set or clear (NULL or "") the custom nickname for a registered slot (0..DM_USERS-1). 0 on success, -1 on failure.
int dm_account_set_nickname(int user, const char *nick);
// 1 if nick is 1..DM_NICK_MAX valid UTF-8 bytes without ASCII control characters or leading/trailing space.
int dm_account_nick_valid(const char *nick);
// Effective nickname for slot (0..DM_USERS-1): slot 0 uses DM_NICK if non-empty, else custom nick, else "Player";
// slots 1..7 use custom nick, else "Player <slot+1>". Always NUL-terminated when cap > 0.
void dm_account_nickname(int user, char *out, size_t cap);
// Stored custom nickname only (empty string when using default). Returns 1 if a custom nickname is stored, 0 otherwise.
int dm_account_custom_nickname(int user, char *out, size_t cap);
// Parse 1-based DM_USER string ("1".."8") into 0-based slot (0..7), or -1 if unset or invalid.
int dm_account_parse_user_env(const char *value);
// Effective preselected user slot (0..DM_USERS-1) from DM_USER, falling back to 0 when unset, invalid, or unregistered.
int dm_account_preselected_user(void);
// Per-user committed save directory: slot 0 -> <save>, slot 1..7 -> <save>_user<slot+1> (trailing slashes stripped).
// 0 on success, -1 on invalid arguments or buffer overflow.
int dm_account_save_dir(char *out, size_t cap, const char *save, int user);
