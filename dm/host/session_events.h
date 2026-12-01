// Opt-in NDJSON session lifecycle events (DM_EVENTS; docs/frontends.md).
// Pre-opens one O_APPEND|O_CLOEXEC descriptor and pre-formats static build metadata at init
// so every end path (including crash signal handlers) is lock-free, allocation-free, and async-signal-safe.
#pragma once

// Initialize from DM_EVENTS (no-op when unset or empty; idempotent once called).
// base_dir: if non-NULL, resolves a relative DM_EVENTS path beneath it (iOS Documents).
// fallback_title_id: used when Info.plist has no DMTitleID (runs outside a bundle).
// register_atexit: nonzero for the host process (writes quit on normal exit after start);
//                  zero for the Mac launcher (which only writes pre-spawn boot_failed).
void dm_session_events_init(const char *base_dir, const char *fallback_title_id, int register_atexit);

// Record session start once, immediately before the game runs.
void dm_session_events_start(void);

// Record session end at most once per process (all async-signal-safe).
void dm_session_events_end_quit(void);
void dm_session_events_end_crash_sig(int sig);
void dm_session_events_end_crash_exit(int exit_code);
void dm_session_events_end_gpu_lost(void);
void dm_session_events_end_boot_failed(void);
