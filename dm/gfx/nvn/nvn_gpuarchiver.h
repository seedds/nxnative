#pragma once
#import <Foundation/Foundation.h>

@class NVNGPUArchiverFolder;

// Only bundled hosts own a compiler cache directory. A bare host shares Metal's directory with other processes.
NSString *nvn_gpuarchiver_app_dir(void);

// Snapshot earlier runs before the first serializer. On macOS, a second copy gets nil and a shared lock;
// keep *lock_fd open for the process lifetime. On iOS, only one process runs per container and RunningBoard
// terminates a suspended app holding a file lock (0xdead10cc), so *lock_fd stays -1 and earlier runs are
// snapshotted directly. Returning nil with *lock_fd < 0 means the claim failed.
NSArray<NVNGPUArchiverFolder *> *nvn_gpuarchiver_claim(NSString *dir, int *lock_fd);

// Remove only snapshotted directories whose filesystem identities still match. Safe to run in the background.
int nvn_gpuarchiver_remove(NSString *dir, NSArray<NVNGPUArchiverFolder *> *snapshot);
