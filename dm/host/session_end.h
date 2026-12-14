// What a front end's launcher and the host's end share: whether this image is dormant, and how a subsystem registers its stop. dm.h includes it; the launcher's own units
// (session_events.c) take only this, so they need no game profile.
#pragma once

// From the quiesce of a session's end on, every callback into this image returns at once
int dm_dormant(void);
// A subsystem that started a thread, timer, dispatch source, observer, device or socket registers how it stops for good: DM_END_WAKE before the guest threads are paused, to make
// a blocking host call they wait in return (a socket shut down, a lookup cancelled), DM_END_STOP after they are and before the image's threads are suspended, DM_END_RELEASE after
// that, to give back what it holds, DM_END_UNMAP last, for memory that Metal buffers or textures may stand on until RELEASE let them go (pages under a live no-copy buffer stay
// charged past munmap). Each runs once, on the end's thread, in reverse order of registration
enum { DM_END_WAKE, DM_END_STOP, DM_END_RELEASE, DM_END_UNMAP };
void dm_end_on(int stage, const char *what, void (*fn)(void));
