// The local users' UID: made once into HOME/Library/Application Support/nxnative/device-uid, the same for every later process, DM_DEVICE_UID overrides it.
#include "account_users.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

static uint64_t in_child(void) {
    int fd[2]; assert(!pipe(fd));
    pid_t pid = fork();
    if (!pid) { uint64_t v = dm_uid_hi(); (void)!write(fd[1], &v, sizeof v); _exit(0); }
    uint64_t v = 0; assert(read(fd[0], &v, sizeof v) == sizeof v);
    waitpid(pid, NULL, 0); close(fd[0]); close(fd[1]);
    return v;
}

int main(void) {
    char home[] = "/tmp/t_device_uid.XXXXXX";
    assert(mkdtemp(home));
    setenv("HOME", home, 1);
    unsetenv("DM_DEVICE_UID");
    uint64_t first = in_child();
    assert(first && first != DM_UID1_DEFAULT);
    assert(in_child() == first);
    char path[256]; snprintf(path, sizeof path, "%s/Library/Application Support/nxnative/device-uid", home);
    assert(!access(path, R_OK));
    setenv("DM_DEVICE_UID", "00000000000000ab", 1);
    assert(in_child() == 0xab);
    setenv("DM_DEVICE_UID", "zz", 1);
    assert(in_child() == first);
    unsetenv("DM_DEVICE_UID");
    unlink(path);
    char other[] = "/tmp/t_device_uid.XXXXXX";
    assert(mkdtemp(other));
    setenv("HOME", other, 1);
    assert(in_child() != first);
    uint64_t player[2], local[2];
    dm_user_uid(0, player);
    dm_user_uid(1, local);
    assert(player[0] == DM_UID0 && player[1] == dm_uid_hi() && dm_uid_user(player) == 0);
    assert(local[0] == DM_UID0 + 1 && local[1] == dm_uid_hi() && dm_uid_user(local) == 1);
    setenv("DM_NSA_ID", "0000000000000012", 1);
    assert(dm_account_identity() == 0x12);
    printf("device uid: ok\n");
    return 0;
}
