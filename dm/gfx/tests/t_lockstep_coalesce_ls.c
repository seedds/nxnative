// hle_thread.c's dm_lockstep_running for t_lockstep_coalesce, in a file of its own: hle_nvn.c, which that test includes, carries the weak default (0) in the same translation
// unit. In the host lockstep runs from the main thread's first instruction; here from the start whenever DM_LOCKSTEP is set
#include <stdlib.h>
int dm_lockstep_running(void) { const char *e = getenv("DM_LOCKSTEP"); return e && atoi(e); }
