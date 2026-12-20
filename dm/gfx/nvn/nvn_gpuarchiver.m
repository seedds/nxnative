#import "nvn_gpuarchiver.h"

#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

// gpuarchiver-* folders are Metal's private compiler state: one per pipeline data set serializer, so one per flush period (ep_new), up to about 127 MB each, never removed by
// Metal. Metal puts them in <user cache folder>/<main bundle ID>/com.apple.gpuarchiver, or <user cache folder>/com.apple.gpuarchiver for a process without a bundle ID
// (getCacheMainFolder in Metal; its exported MTLGetGPUArchiverCachePath returns the folder). A host without a bundle (dmhost from a build) shares that folder with every other
// such program: a directory appearing there during our capture or flush may belong to another compiler, so it removes none (scripts/clean_metal_cache.py does, from outside). A
// host with a bundle ID (the Mac app, the iOS app) has a folder of its own, shared only with other copies of the same game's app. Every such host holds a shared lock on
// gpuarchiver.lock beside the folder for its whole run, from before its first serializer; at start it tries an exclusive one first, and with it no other copy is running, so the
// folders there are earlier runs' and it removes them. Never infer ownership from a live directory delta or remove compiler state at flush or exit: serialization success does not
// end a folder's lifetime (docs/reference/shaders.md, "Metal's build folders left by pipeline archive flushes")
NSString *nvn_gpuarchiver_app_dir(void) {
    NSString *bundle = NSBundle.mainBundle.bundleIdentifier;
    if (!bundle.length) return nil;
    static NSString *dir; static dispatch_once_t once;
    dispatch_once(&once, ^{
        NSString *(*metal)(void) = (NSString *(*)(void))dlsym(RTLD_DEFAULT, "MTLGetGPUArchiverCachePath");
        NSString *d = metal ? metal() : nil;
        if (![d isKindOfClass:NSString.class] || !d.length) {   // a system without it: the same rule. confstr gives nothing in an iOS simulator app, where Metal takes Library/Caches
            char b[PATH_MAX]; NSString *base = confstr(_CS_DARWIN_USER_CACHE_DIR, b, sizeof b) > 1 ? @(b) : NSSearchPathForDirectoriesInDomains(NSCachesDirectory, NSUserDomainMask, YES).firstObject;
            d = [[base stringByAppendingPathComponent:bundle] stringByAppendingPathComponent:@"com.apple.gpuarchiver"];
        }
        dir = d.stringByStandardizingPath;
    });
    return dir;
}
// Each snapshotted gpuarchiver-* directory carries its (dev, ino) identity so background removal never deletes a file, symlink, or replacement directory with the same name.
@interface NVNGPUArchiverFolder : NSObject { @public NSString *name; dev_t dev; ino_t ino; } @end
@implementation NVNGPUArchiverFolder @end
static NSArray<NVNGPUArchiverFolder *> *ga_list(NSString *dir) {
    if (!dir) return @[];
    int dfd = open(dir.fileSystemRepresentation, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dfd < 0) return @[];
    DIR *dp = fdopendir(dfd);
    if (!dp) { close(dfd); return @[]; }
    int rfd = dirfd(dp);
    NSMutableArray<NVNGPUArchiverFolder *> *out = [NSMutableArray array];
    struct dirent *de;
    while ((de = readdir(dp))) {
        if (strncmp(de->d_name, "gpuarchiver-", 12)) continue;
        struct stat st;
        if (fstatat(rfd, de->d_name, &st, AT_SYMLINK_NOFOLLOW) || !S_ISDIR(st.st_mode)) continue;   // skip files and symlinks; Metal's state is a directory
        NSString *name = [NSFileManager.defaultManager stringWithFileSystemRepresentation:de->d_name length:strlen(de->d_name)];
        if (!name) continue;
        NVNGPUArchiverFolder *g = [NVNGPUArchiverFolder new]; g->name = name; g->dev = st.st_dev; g->ino = st.st_ino;
        [out addObject:g];
    }
    closedir(dp);
    return out;
}
// Recursively empty an already-opened directory fd without following symlinks; always consumes fd. Returns 1 when every entry was removed (or already gone).
static int ga_rmtree_fd(int fd, int depth) {
    if (depth > 64) { close(fd); return 0; }
    DIR *dp = fdopendir(fd);
    if (!dp) { close(fd); return 0; }
    int dfd = dirfd(dp), ok = 1;
    if (dfd < 0) { closedir(dp); return 0; }
    for (;;) {
        int saw = 0, unlinked = 0;
        struct dirent *de;
        while ((de = readdir(dp))) {
            if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
            saw = 1;
            struct stat st;
            if (fstatat(dfd, de->d_name, &st, AT_SYMLINK_NOFOLLOW)) {
                if (errno != ENOENT) ok = 0;
                continue;
            }
            if (S_ISDIR(st.st_mode)) {
                int sub = openat(dfd, de->d_name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
                if (sub < 0) {
                    if (errno != ENOENT) ok = 0;
                    continue;
                }
                if (!ga_rmtree_fd(sub, depth + 1)) ok = 0;
                if (!unlinkat(dfd, de->d_name, AT_REMOVEDIR)) unlinked = 1;
                else if (errno != ENOENT) ok = 0;
            } else {
                if (!unlinkat(dfd, de->d_name, 0)) unlinked = 1;
                else if (errno != ENOENT) ok = 0;
            }
        }
        if (!saw || !unlinked) break;
        rewinddir(dp);
    }
    closedir(dp);
    return ok;
}
int nvn_gpuarchiver_remove(NSString *dir, NSArray<NVNGPUArchiverFolder *> *old) {
    if (!dir || !old.count) return 0;
    int dfd = open(dir.fileSystemRepresentation, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dfd < 0) return 0;
    int removed = 0;
    for (NVNGPUArchiverFolder *g in old) {
        const char *name = g->name.fileSystemRepresentation;
        if (!name || strncmp(name, "gpuarchiver-", 12) || strchr(name, '/')) continue;
        int cfd = openat(dfd, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        if (cfd < 0) continue;   // gone, or replaced by a file or symlink
        struct stat st;
        if (fstat(cfd, &st) || !S_ISDIR(st.st_mode) || st.st_dev != g->dev || st.st_ino != g->ino) {
            close(cfd);   // replaced by a different directory with the same name
            continue;
        }
        if (!ga_rmtree_fd(cfd, 0)) continue;   // consumes cfd
        // Recheck (dev, ino) before removing the directory entry itself; AT_REMOVEDIR also refuses non-empty dirs, files, and symlinks.
        if (fstatat(dfd, name, &st, AT_SYMLINK_NOFOLLOW) || !S_ISDIR(st.st_mode) || st.st_dev != g->dev || st.st_ino != g->ino) continue;
        if (!unlinkat(dfd, name, AT_REMOVEDIR)) removed++;
    }
    close(dfd);
    return removed;
}
// The lock beside dir, held shared from here on: the library keeps the descriptor for the run (the lock ends with the process,
// a forked child sharing it), so nvn_gpuarchiver_suspend/resume can close and retake it around an iOS app suspension without
// any fd number outliving its close. → the folders of earlier runs to remove, when no other copy holds the lock; nil otherwise.
// Listed under the exclusive lock, before this process makes a serializer: a copy starting meanwhile waits for the listing at
// its shared lock, so no folder of a running copy is ever among them. A copy that cannot take the lock at all removes nothing and goes on unprotected
static int g_lock_fd = -1;        // -1: not held (before the claim, or closed for a suspension)
static char g_lock_path[PATH_MAX];   // claim runs once at startup, before any suspension: no lock needed on these
NSArray<NVNGPUArchiverFolder *> *nvn_gpuarchiver_claim(NSString *dir, int *fd) {
    *fd = -1;
    if (!dir || ![NSFileManager.defaultManager createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil]) return nil;
    NSString *lp = [dir.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"gpuarchiver.lock"];
    int f = open(lp.fileSystemRepresentation, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (f < 0) return nil;
    NSArray<NVNGPUArchiverFolder *> *old = flock(f, LOCK_EX | LOCK_NB) ? nil : ga_list(dir);
    int r; while ((r = flock(f, LOCK_SH)) && errno == EINTR) {}   // from the exclusive lock, or after a starting copy's listing
    if (r) { close(f); return nil; }
    snprintf(g_lock_path, sizeof g_lock_path, "%s", lp.fileSystemRepresentation);
    g_lock_fd = f;
    *fd = f;
    return old;
}
// iOS terminates an app suspended while it holds a file lock (RunningBoard 0xdead10cc): close the claim's descriptor for the
// suspension and take the shared lock again on becoming active. The fd from claim is the library's; it stops being valid here.
void nvn_gpuarchiver_suspend(void) {
    if (g_lock_fd >= 0) { close(g_lock_fd); g_lock_fd = -1; }
}
int nvn_gpuarchiver_resume(void) {   // 0: held again (or nothing to retake); -1: could not be retaken, kept for a later call
    if (g_lock_fd >= 0 || !g_lock_path[0]) return 0;
    int f = open(g_lock_path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (f < 0) return -1;
    if (flock(f, LOCK_SH | LOCK_NB)) { close(f); return -1; }
    g_lock_fd = f;
    return 0;
}
