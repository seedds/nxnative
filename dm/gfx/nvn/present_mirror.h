// Optional copy of a frame that has just been presented (nvn_mtl.m present_now). The visionOS curved window samples it onto a RealityKit mesh.
// Mac and iOS never call dm_present_mirror_set, so their present path does not call the hook. texture is the presented id<MTLTexture>, valid only for
// the call unless the hook retains it. present_now draws the frame on a Metal 4 queue the hook's own queue does not follow: event is an
// id<MTLSharedEvent> that queue signals with value once the frame is drawn, and the hook's GPU work must wait for it before reading texture.
// NULL clears the hook. The setter and the call live in nvn_mtl.m; this header is the contract.
#pragma once
#include <stdint.h>

typedef void (*dm_present_mirror_fn)(void *texture, void *event, uint64_t value);
void dm_present_mirror_set(dm_present_mirror_fn fn);

// Optional observer of each present (nvn_mtl.m present_now, once per present, on the present thread). The visionOS front counts presents with it for its
// frame-rate counter, so the count needs no timer. NULL clears it. Mac and iOS never call dm_present_observer_set, so their present path only tests a NULL pointer.
typedef void (*dm_present_observer_fn)(void);
void dm_present_observer_set(dm_present_observer_fn fn);
