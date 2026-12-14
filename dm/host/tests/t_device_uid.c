// The local users' UID: made once into HOME/Library/Application Support/nxnative/device-uid, the same for every later process, DM_DEVICE_UID overrides it.
// DM_USER_UIDS gives single users a UID of their own (one that follows the person across devices); a bad entry, a zero half or another user's UID is not used.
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

static void user_in_child(const char *uids, int user, uint64_t uid[2]) {
    int fd[2]; assert(!pipe(fd));
    pid_t pid = fork();
    if (!pid) { if (uids) setenv("DM_USER_UIDS", uids, 1); else unsetenv("DM_USER_UIDS"); uint64_t v[2]; dm_user_uid(user, v); (void)!write(fd[1], v, sizeof v); _exit(0); }
    assert(read(fd[0], uid, 2 * sizeof *uid) == 2 * sizeof *uid);
    waitpid(pid, NULL, 0); close(fd[0]); close(fd[1]);
}
static int own(const uint64_t uid[2], int user) { return uid[0] == DM_UID0 + (uint64_t)user && uid[1] == dm_uid_hi(); }
static int is(const uint64_t uid[2], uint64_t hi, uint64_t lo) { return uid[1] == hi && uid[0] == lo; }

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
    uint64_t u[2];
    const char *people = ",0123456789abcdef78626c0000000001,-";
    user_in_child(people, 1, u); assert(is(u, 0x0123456789abcdefULL, DM_UID0));
    user_in_child(people, 0, u); assert(own(u, 0));
    user_in_child(people, 2, u); assert(own(u, 2));
    user_in_child("0123456789ABCDEF0000000000000007", 0, u); assert(is(u, 0x0123456789abcdefULL, 7));
    user_in_child("0123456789abcdef0000000000000000", 0, u); assert(own(u, 0));
    user_in_child("0123456789abcdef00000000000000071", 0, u); assert(own(u, 0));
    user_in_child("0123456789abcdeg0000000000000007", 0, u); assert(own(u, 0));
    const char *twice = "0123456789abcdef0000000000000007,0123456789abcdef0000000000000007";
    user_in_child(twice, 0, u); assert(own(u, 0));
    user_in_child(twice, 1, u); assert(own(u, 1));
    char theirs[80]; snprintf(theirs, sizeof theirs, ",%016llx%016llx", (unsigned long long)dm_uid_hi(), (unsigned long long)DM_UID0);
    user_in_child(theirs, 1, u); assert(own(u, 1));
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
