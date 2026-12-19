// The save store's locks at a session's end (save_sync.h, save_store_release_all), without game files. A front end that starts the next game in the same process (the iPhone app)
// loads a new image with its own lock table, so the previous session's persistent lock, still open in the dormant image, made the next game's mount fail as "in use by another
// process". The test stands in for that image with a second open file description of the same lock file, which is what flock sees as another owner.
//   (1) a mount's lock is held, and the session's end is registered for it, once
//   (2) another open file description cannot take the lock while the session runs
//   (3) the registered end gives the lock back: another description takes it, then lets go, and this process takes it again
//   (4) a temporary token released after the end is harmless
#include "save_sync.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

static int checks, failures;
#define CHECK(c, label) do { checks++; if (!(c)) { failures++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static int registered, registered_stage = -1;
static void (*registered_fn)(void);
void dm_end_on(int stage, const char *what, void (*fn)(void)) {
    (void)what;
    registered++;
    registered_stage = stage;
    registered_fn = fn;
}

enum { DM_END_RELEASE = 2 };

static int other_owner_can_take(const char *lock) {
    int fd = open(lock, O_RDWR | O_CLOEXEC);
    if (fd < 0) return -1;
    int ok = flock(fd, LOCK_EX | LOCK_NB) == 0;
    close(fd);
    return ok;
}

int main(void) {
    char root[PATH_MAX], save[PATH_MAX], lock[PATH_MAX];
    snprintf(root, sizeof root, "%s/dm-save-store-locks-XXXXXX", getenv("TMPDIR") && *getenv("TMPDIR") ? getenv("TMPDIR") : "/tmp");
    if (!mkdtemp(root)) return 1;
    snprintf(save, sizeof save, "%s/save", root);
    snprintf(lock, sizeof lock, "%s.lock", save);

    CHECK(save_store_acquire(save) == SS_LOCK_OK, "the mount takes the lock");
    CHECK(save_store_acquire(save) == SS_LOCK_OK, "a second mount in the same image reuses it");
    CHECK(registered == 1 && registered_stage == DM_END_RELEASE && registered_fn == save_store_release_all, "the end is registered once, at the release stage");
    CHECK(other_owner_can_take(lock) == 0, "another owner is refused while the session runs");

    uint64_t token = 0;
    CHECK(save_store_acquire_temp(save, &token) == SS_LOCK_OK && token, "a temporary hold on the same store");
    registered_fn();
    CHECK(other_owner_can_take(lock) == 1, "after the end another owner takes the lock");
    save_store_release(token);
    CHECK(other_owner_can_take(lock) == 1, "a token released after the end changes nothing");

    CHECK(save_store_acquire(save) == SS_LOCK_OK, "this process takes the store again");
    CHECK(other_owner_can_take(lock) == 0, "and holds it");
    save_store_release_all();
    CHECK(other_owner_can_take(lock) == 1, "released by hand as well");

    unlink(lock);
    rmdir(root);
    printf("save store locks: %d checks, %d failed\n", checks, failures);
    return failures != 0;
}
