// Delivery cache: refused offline as the SDK refuses it, done and empty in a room with a room server, and the player's copy (DM_BCAT) served
// in both layouts, offline too, with nothing outside it reachable.
#define DM_ONLINE_IMPL
#include "../hle_bcat.c"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

static int online;
int dm_online_enabled(void) { return online; }

int main(void) {
    uint8_t progress[0x260] = {0}, other[0x260] = {0}, dir[64] = {0}, file[64] = {0};
    int count = -1;
    uint64_t got = 7;
    online = 0;
    assert(h_bcat_Sync(progress) == RES_BCAT_REQUEST_NOT_ACCEPTED);
    assert(h_bcat_SyncApp(progress, 0x0100A3D008C5C000ull, 0) == RES_BCAT_REQUEST_NOT_ACCEPTED);
    assert(h_bcat_ProgressStatus(progress) == 0 && h_bcat_ProgressResult(progress) == RES_BCAT_REQUEST_NOT_ACCEPTED);
    assert(h_bcat_Mount() == RES_FAIL);
    assert(h_bcat_Enumerate(&count, NULL, 8) == RES_BCAT_NOT_MOUNTED && count == 0);
    assert(h_bcat_DirOpen(dir, "event") == RES_BCAT_NOT_MOUNTED);
    online = 1;
    assert(h_bcat_Sync(progress) == RES_OK);
    h_bcat_ProgressUpdate(progress);
    assert(h_bcat_ProgressStatus(progress) == BCAT_PROGRESS_DONE && h_bcat_ProgressResult(progress) == RES_OK);
    assert(h_bcat_ProgressStatus(other) == 0);
    assert(h_bcat_SyncDir(other, "event") == RES_OK && h_bcat_ProgressStatus(other) == BCAT_PROGRESS_DONE);
    assert(h_bcat_Mount() == RES_OK);
    count = -1;
    assert(h_bcat_Enumerate(&count, NULL, 8) == RES_OK && count == 0);
    assert(h_bcat_DirOpen(dir, "event") == RES_BCAT_NOT_FOUND && h_bcat_DirOpenName(dir, "event") == RES_BCAT_NOT_FOUND);
    count = -1;
    assert(h_bcat_DirRead(dir, &count, NULL, 4) == RES_BCAT_NOT_OPENED && count == 0);
    assert(h_bcat_FileOpen(file, "event/raid.bin") == RES_BCAT_NOT_FOUND);
    assert(h_bcat_FileRead(file, &got, 0, NULL, 16) == RES_BCAT_NOT_OPENED && got == 0 && h_bcat_FileSize(file) == 0);
    h_bcat_FileClose(file); h_bcat_FileDtor(file); h_bcat_DirClose(dir); h_bcat_DirDtor(dir);
    h_bcat_Unmount();
    assert(h_bcat_FileOpen(file, "event/raid.bin") == RES_BCAT_NOT_MOUNTED);
    dm_bcat_teardown();
    assert(h_bcat_ProgressStatus(progress) == 0);
    for (int i = 0; i < BCAT_SYNCED + 4; i++) assert(h_bcat_Sync(progress + 1 + i) == RES_OK);
    assert(h_bcat_ProgressStatus(progress + BCAT_SYNCED + 4) == BCAT_PROGRESS_DONE);
    char root[] = "/tmp/t_bcat.XXXXXX", path[512];
    assert(mkdtemp(root));
    snprintf(path, sizeof path, "%s/stadium", root); assert(mkdir(path, 0700) == 0);
    snprintf(path, sizeof path, "%s/stadium/terms_version", root);
    FILE *f = fopen(path, "wb"); assert(f); fwrite("\x02\0\0\0", 1, 4, f); fclose(f);
    snprintf(path, sizeof path, "%s/stadium/text", root);
    f = fopen(path, "wb"); assert(f); fwrite("hello stadium", 1, 13, f); fclose(f);
    snprintf(path, sizeof path, "%s/raid", root); assert(mkdir(path, 0700) == 0);
    snprintf(path, sizeof path, "%s/raid/files", root); assert(mkdir(path, 0700) == 0);
    snprintf(path, sizeof path, "%s/raid/files.meta", root);
    f = fopen(path, "wb"); assert(f); fwrite("meta", 1, 4, f); fclose(f);
    snprintf(path, sizeof path, "%s/raid/files/raid_enemy_array_3_0_0", root);
    f = fopen(path, "wb"); assert(f); fwrite("enemy", 1, 5, f); fclose(f);
    snprintf(path, sizeof path, "%s/secret", root);
    f = fopen(path, "wb"); assert(f); fwrite("x", 1, 1, f); fclose(f);
    setenv("DM_BCAT", root, 1);
    online = 0;
    assert(h_bcat_Sync(progress) == RES_BCAT_REQUEST_NOT_ACCEPTED);
    assert(h_bcat_Mount() == RES_OK);
    char names[8][BCAT_NAME];
    count = -1;
    assert(h_bcat_Enumerate(&count, names, 8) == RES_OK && count == 2);
    assert((!strcmp(names[0], "stadium") && !strcmp(names[1], "raid")) || (!strcmp(names[0], "raid") && !strcmp(names[1], "stadium")));
    char want[BCAT_NAME] = "stadium";
    assert(h_bcat_DirOpenName(dir, want) == RES_OK);
    BcatEntry entries[4];
    count = -1;
    assert(h_bcat_DirRead(dir, &count, entries, 4) == RES_OK && count == 2);
    assert(!strcmp(entries[0].name, "terms_version") && entries[0].size == 4 && !strcmp(entries[1].name, "text") && entries[1].size == 13);
    count = -1;
    assert(h_bcat_DirRead(dir, &count, entries, 1) == RES_OK && count == 1);
    h_bcat_DirClose(dir);
    assert(h_bcat_DirRead(dir, &count, entries, 4) == RES_BCAT_NOT_OPENED && count == 0);
    assert(h_bcat_DirOpen(dir, "raid") == RES_OK);
    count = -1;
    assert(h_bcat_DirRead(dir, &count, entries, 4) == RES_OK && count == 1 && !strcmp(entries[0].name, "raid_enemy_array_3_0_0") && entries[0].size == 5);
    h_bcat_DirDtor(dir);
    assert(h_bcat_DirOpen(dir, "event") == RES_BCAT_NOT_FOUND && h_bcat_DirOpen(dir, "..") == RES_BCAT_NOT_FOUND && h_bcat_DirOpen(dir, "a/b") == RES_BCAT_NOT_FOUND);
    char buf[32] = {0};
    assert(h_bcat_FileOpen(file, "stadium/text") == RES_OK && h_bcat_FileSize(file) == 13);
    assert(h_bcat_FileRead(file, &got, 6, buf, sizeof buf) == RES_OK && got == 7 && !memcmp(buf, "stadium", 7));
    h_bcat_FileClose(file);
    assert(h_bcat_FileSize(file) == 0 && h_bcat_FileRead(file, &got, 0, buf, 4) == RES_BCAT_NOT_OPENED && got == 0);
    assert(h_bcat_FileOpen(file, "raid/raid_enemy_array_3_0_0") == RES_OK && h_bcat_FileSize(file) == 5);
    h_bcat_FileDtor(file);
    assert(h_bcat_FileOpen(file, "stadium/../secret") == RES_BCAT_NOT_FOUND && h_bcat_FileOpen(file, "../secret") == RES_BCAT_NOT_FOUND);
    assert(h_bcat_FileOpen(file, "secret") == RES_BCAT_NOT_FOUND && h_bcat_FileOpen(file, "stadium/missing") == RES_BCAT_NOT_FOUND);
    h_bcat_Unmount();
    dm_bcat_teardown();
    snprintf(path, sizeof path, "rm -rf '%s'", root); assert(system(path) == 0);
    unsetenv("DM_BCAT");
    assert(h_bcat_Mount() == RES_FAIL);
    puts("t_bcat: refused offline, done and empty in a room, the player's copy served in both layouts");
    return 0;
}
