// Opt-in NDJSON session lifecycle events (DM_EVENTS; docs/frontends.md).
// Pre-opens one O_APPEND|O_CLOEXEC descriptor and pre-formats static build metadata at init
// so every end path (including crash signal handlers) is lock-free, allocation-free, and async-signal-safe.
#pragma once
#include <CoreFoundation/CoreFoundation.h>

// The bundle that holds the host: the app's own, or the game framework an app loaded (its Info.plist names the game and the build)
CFBundleRef dm_host_bundle(void);

// Initialize from DM_EVENTS (no-op when unset or empty; idempotent once called).
// base_dir: if non-NULL, resolves a relative DM_EVENTS path beneath it (iOS Documents).
// fallback_title_id: used when Info.plist has no DMTitleID (runs outside a bundle).
// register_atexit: nonzero for the host process (writes quit on normal exit after start);
//                  zero for the Mac launcher (which only writes pre-spawn boot_failed).
void dm_session_events_init(const char *base_dir, const char *fallback_title_id, int register_atexit);

// Record session start once, immediately before the game runs.
void dm_session_events_start(void);

// Record the game's first frame on screen once, after start (dm_session_first_frame, hle_lifecycle.c).
void dm_session_events_frame(void);
// Record a save commit of user (0-based; the device save counts as user 0's), the process's n-th (hle_fs.c).
void dm_session_events_commit(int user, int n);
// Record that commit n of user has its copy in DM_SAVE_SNAPSHOTS/<name>, with its save's hash (save_sync.c, off the game thread).
void dm_session_events_snapshot(int user, int n, const char *hash, const char *name);

// Record session end at most once per process (all async-signal-safe).
void dm_session_events_end_quit(void);
void dm_session_events_end_crash_sig(int sig);
void dm_session_events_end_crash_exit(int exit_code);
void dm_session_events_end_gpu_lost(void);
void dm_session_events_end_boot_failed(void);
