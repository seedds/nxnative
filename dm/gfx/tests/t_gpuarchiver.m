// Metal compiler-cache directory ownership, locking and removal. Uses only a temporary directory.
#import "../nvn/nvn_gpuarchiver.h"
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

static int checks, failed;
#define EXPECT(name, want, got) do { uint64_t w = (want), g = (got); checks++; if (w != g) { fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w, (unsigned long long)g); failed++; } } while (0)

static void app_folder_claim(NSString *root) {
    EXPECT("app folder: a host without a bundle shares Metal's folder", 1, nvn_gpuarchiver_app_dir() == nil);
    NSFileManager *fm = NSFileManager.defaultManager;
    NSString *app_dir = [root stringByAppendingPathComponent:@"org.nxnative.test"];
    NSString *dir = [app_dir stringByAppendingPathComponent:@"com.apple.gpuarchiver"];
    NSString *d_a = [dir stringByAppendingPathComponent:@"gpuarchiver-aaaaaa"];
    NSString *d_a_nested = [d_a stringByAppendingPathComponent:@"nested"];
    NSString *d_b = [dir stringByAppendingPathComponent:@"gpuarchiver-bbbbbb"];
    NSString *d_rep = [dir stringByAppendingPathComponent:@"gpuarchiver-replaced"];
    NSString *d_sfile = [dir stringByAppendingPathComponent:@"gpuarchiver-swapfile"];
    NSString *d_slink = [dir stringByAppendingPathComponent:@"gpuarchiver-swaplink"];
    for (NSString *p in @[d_a_nested, d_b, d_rep, d_sfile, d_slink])
        [fm createDirectoryAtPath:p withIntermediateDirectories:YES attributes:nil error:nil];
    [@"old" writeToFile:[d_a_nested stringByAppendingPathComponent:@"state"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
    [@"old" writeToFile:[d_b stringByAppendingPathComponent:@"state"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
    [@"old" writeToFile:[d_rep stringByAppendingPathComponent:@"old"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
    [@"old" writeToFile:[d_sfile stringByAppendingPathComponent:@"old"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
    [@"old" writeToFile:[d_slink stringByAppendingPathComponent:@"old"] atomically:NO encoding:NSUTF8StringEncoding error:nil];

    NSString *other = [dir stringByAppendingPathComponent:@"unrelated"];
    NSString *other_file = [other stringByAppendingPathComponent:@"state"];
    [fm createDirectoryAtPath:other withIntermediateDirectories:NO attributes:nil error:nil];
    [@"keep" writeToFile:other_file atomically:NO encoding:NSUTF8StringEncoding error:nil];
    EXPECT("app folder: nested symlink fixture created", 0, symlink(other.fileSystemRepresentation, [d_a_nested stringByAppendingPathComponent:@"out"].fileSystemRepresentation));

    NSString *file = [dir stringByAppendingPathComponent:@"gpuarchiver-file"];
    [@"keep" writeToFile:file atomically:NO encoding:NSUTF8StringEncoding error:nil];
    NSString *link = [dir stringByAppendingPathComponent:@"gpuarchiver-link"];
    EXPECT("app folder: matching symlink fixture created", 0, symlink(other.fileSystemRepresentation, link.fileSystemRepresentation));

    int a, b, c, d;
    NSArray<NVNGPUArchiverFolder *> *got = nvn_gpuarchiver_claim(dir, &a);
    EXPECT("app folder: the first copy lists only earlier run directories", 1, a >= 0 && got.count == 5);
    NSString *late = [dir stringByAppendingPathComponent:@"gpuarchiver-late"], *late_file = [late stringByAppendingPathComponent:@"live"];
    EXPECT("app folder: post-snapshot directory created", 1, [fm createDirectoryAtPath:late withIntermediateDirectories:NO attributes:nil error:nil]);
    EXPECT("app folder: post-snapshot file written", 1, [@"live" writeToFile:late_file atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    EXPECT("app folder: a second copy lists none", 1, nvn_gpuarchiver_claim(dir, &b) == nil && b >= 0);
    close(a);   // the first copy quits
    EXPECT("app folder: a third copy lists none while the second runs", 1, nvn_gpuarchiver_claim(dir, &c) == nil && c >= 0);
    close(b); close(c);
    NSArray<NVNGPUArchiverFolder *> *again = nvn_gpuarchiver_claim(dir, &d);
    EXPECT("app folder: with no copy running, a start lists old and late directories", 6, again.count);
    close(d);

    // Concurrent-writer mutations after snapshot: keep the old directory's inode allocated across replacement creation so the new directory gets a distinct st_ino.
    NSString *moved_rep = [app_dir stringByAppendingPathComponent:@"moved-replaced"];
    NSString *rep_live = [d_rep stringByAppendingPathComponent:@"live"];
    EXPECT("app folder: move replaced fixture aside", 1, [fm moveItemAtPath:d_rep toPath:moved_rep error:nil]);
    EXPECT("app folder: create replacement directory", 1, [fm createDirectoryAtPath:d_rep withIntermediateDirectories:NO attributes:nil error:nil]);
    EXPECT("app folder: write file in replacement directory", 1, [@"live" writeToFile:rep_live atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    EXPECT("app folder: remove moved old fixture", 1, [fm removeItemAtPath:moved_rep error:nil]);

    EXPECT("app folder: remove swapfile fixture dir", 1, [fm removeItemAtPath:d_sfile error:nil]);
    EXPECT("app folder: replace with regular file", 1, [@"file" writeToFile:d_sfile atomically:NO encoding:NSUTF8StringEncoding error:nil]);

    EXPECT("app folder: remove swaplink fixture dir", 1, [fm removeItemAtPath:d_slink error:nil]);
    EXPECT("app folder: replace with symlink", 0, symlink(other.fileSystemRepresentation, d_slink.fileSystemRepresentation));

    EXPECT("app folder: removes only unchanged snapshotted directories", 2, nvn_gpuarchiver_remove(dir, got));
    struct stat st;
    EXPECT("app folder: old matching directory a gone", 0, lstat(d_a.fileSystemRepresentation, &st) == 0);
    EXPECT("app folder: old matching directory b gone", 0, lstat(d_b.fileSystemRepresentation, &st) == 0);
    EXPECT("app folder: unrelated directory retained", 1, [fm fileExistsAtPath:other_file]);
    EXPECT("app folder: matching regular file retained", 1, lstat(file.fileSystemRepresentation, &st) == 0 && S_ISREG(st.st_mode));
    EXPECT("app folder: matching symlink retained without following it", 1, lstat(link.fileSystemRepresentation, &st) == 0 && S_ISLNK(st.st_mode));
    EXPECT("app folder: directory created after snapshot retained", 1, [fm fileExistsAtPath:late_file]);
    EXPECT("app folder: replacement directory with same name retained", 1, [fm fileExistsAtPath:rep_live]);
    EXPECT("app folder: directory swapped for regular file retained", 1, lstat(d_sfile.fileSystemRepresentation, &st) == 0 && S_ISREG(st.st_mode));
    EXPECT("app folder: directory swapped for symlink retained", 1, lstat(d_slink.fileSystemRepresentation, &st) == 0 && S_ISLNK(st.st_mode));
    EXPECT("app folder: no folder, no lock", 1, nvn_gpuarchiver_claim(nil, &d) == nil && d < 0);
    EXPECT("app folder: no folder, nothing removed", 0, nvn_gpuarchiver_remove(nil, got));

    // Suspension for iOS (RunningBoard 0xdead10cc): the shared lock is closed for the suspension and retaken when the app is active
    NSString *lp = [dir.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"gpuarchiver.lock"];
    int f = -1, p;
    (void)nvn_gpuarchiver_claim(dir, &f);
    p = open(lp.fileSystemRepresentation, O_RDWR | O_CREAT, 0644);
    EXPECT("suspend: the claim holds the lock shared while the app runs", 1, f >= 0 && p >= 0 && flock(p, LOCK_EX | LOCK_NB) < 0);
    close(p);
    nvn_gpuarchiver_suspend();
    EXPECT("suspend: the suspension closes the claim's descriptor", 1, fcntl(f, F_GETFD) == -1);
    p = open(lp.fileSystemRepresentation, O_RDWR | O_CREAT, 0644);
    EXPECT("suspend: the suspension drops the lock for another copy", 1, p >= 0 && flock(p, LOCK_EX | LOCK_NB) == 0);
    close(p);
    EXPECT("suspend: becoming active takes the lock again", 0, nvn_gpuarchiver_resume());
    p = open(lp.fileSystemRepresentation, O_RDWR | O_CREAT, 0644);
    EXPECT("suspend: the lock is held again after resume", 1, p >= 0 && flock(p, LOCK_EX | LOCK_NB) < 0);
    close(p);
    nvn_gpuarchiver_suspend();   // closes the retaken descriptor: the library holds the only copy
}

int main(void) { @autoreleasepool {
    char root[] = "/tmp/t_gpuarchiver.XXXXXX";
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    app_folder_claim(@(root));
    [NSFileManager.defaultManager removeItemAtPath:@(root) error:nil];
    printf("t_gpuarchiver: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
