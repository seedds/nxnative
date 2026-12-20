#pragma once
#import <Foundation/Foundation.h>

@class NVNGPUArchiverFolder;

// Only bundled hosts own a compiler cache directory. A bare host shares Metal's directory with other processes.
NSString *nvn_gpuarchiver_app_dir(void);

// Snapshot earlier runs before the first serializer. A second copy gets nil and a shared lock. *lock_fd is informational;
// the library keeps the descriptor (and its lock) until the process ends or nvn_gpuarchiver_suspend closes it.
NSArray<NVNGPUArchiverFolder *> *nvn_gpuarchiver_claim(NSString *dir, int *lock_fd);

// iOS terminates an app suspended while it holds a file lock (RunningBoard 0xdead10cc): the shared lock is closed for the
// suspension and retaken on becoming active (resume 0: held again or nothing to retake; -1: not retaken, a later call retries).
void nvn_gpuarchiver_suspend(void);
int nvn_gpuarchiver_resume(void);

// Remove only snapshotted directories whose filesystem identities still match. Safe to run in the background.
int nvn_gpuarchiver_remove(NSString *dir, NSArray<NVNGPUArchiverFolder *> *snapshot);
