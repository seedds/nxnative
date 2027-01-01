// Translation chain version of the B shader library (dm/gfx/tools/dmsh_chain.py --header):
// kept in its own translation unit so a chain bump does not invalidate nvn_mtl.m or the gfx tests that include it.
#include "dmsh_chain.h"

const char *dm_sh_chain(void) { return DMSH_CHAIN; }
