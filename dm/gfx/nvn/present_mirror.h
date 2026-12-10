// Optional copy of a frame that has just been presented (nvn_mtl.m present_now). The visionOS curved window samples it onto a RealityKit mesh.
// Mac and iOS never call dm_present_mirror_set, so their present path does not call the hook. The pointer is an id<MTLTexture> and is valid only for the
// call unless the hook retains it. NULL clears the hook. The setter and the call live in nvn_mtl.m; this header is the contract.
#pragma once

typedef void (*dm_present_mirror_fn)(void *texture);
void dm_present_mirror_set(dm_present_mirror_fn fn);
