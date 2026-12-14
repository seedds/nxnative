// Cloud saves named by who plays (DM_SAVE_SYNC_USERS, save_sync.h), without cloud or game files: a plain folder stands in for iCloud Drive, and each start of the game on a
// device runs in a child process (the sync state is once per process), mounting its parts, writing their committed saves and flushing as the iPhone app does.
//   (1) the names: stems, '-', empty and missing entries, bad entries, "device", one stem on two slots, more than 8 entries; the slot names and ONE_USER without the variable;
//       save_sync_cloud_file, save_sync_part_dir and save_sync_device_part
//   (2) two people on swapped slots on two devices: each one's save follows them, user files carry no device save, the device save goes through device.dmsync
//   (3) a user the game mounts besides the player, both sides changed, with a front end that asks: replaced on neither, and the report says so for that part
//   (4) the device save changed on both devices: replaced on neither until DM_SAVE_SYNC_DEVICE_CHOICE picks one, the other kept; DM_SAVE_SYNC_CHOICE=offline turns it off
//   (5) '-' users do not sync: no file, sync=0 and cfile=- in the report
//   (6) a slot another person now plays: the base synced as the old person's file is not theirs, so the save is this person's first sync, not a cloud save gone missing
//   (7) a file that carries a device save under a person's name is not taken in part
//   (8) without the variable, user 1's save.dmsync still carries the device save, and the device part does not sync on its own
#include "../save_sync.c"
#include <sys/wait.h>

static int checks, failures;
static const char *name;
#define CHECK(c, label) do { checks++; if (!(c)) { failures++; fprintf(stderr, "FAIL: %s (%s)\n", name, label); } } while (0)
#define TITLE "0100a00000ab0000"
static char root[PATH_MAX], cloud[PATH_MAX], game[PATH_MAX];

static void put(const char *path, const char *text) {
    char dir[PATH_MAX]; snprintf(dir, sizeof dir, "%s", path); *strrchr(dir, '/') = 0; mkdirs(dir);
    FILE *f = fopen(path, "w"); if (f) { fputs(text, f); fclose(f); }
}
static int is(const char *path, const char *text) {
    char buf[256] = ""; FILE *f = fopen(path, "r"); if (!f) return !text;
    size_t n = fread(buf, 1, sizeof buf - 1, f); buf[n] = 0; fclose(f);
    return text && !strcmp(buf, text);
}
static int exists(const char *path) { return !access(path, F_OK); }
static void in_cloud(const char *file, char *out, size_t n) { snprintf(out, n, "%s/%s", game, file); }
static void folder(const char *device, int part, char *out, size_t n) {
    char base[PATH_MAX]; snprintf(base, sizeof base, "%s/%s/save", root, device);
    save_sync_part_dir(base, part, out, n);
}
static void users(const char *v) { if (v) setenv("DM_SAVE_SYNC_USERS", v, 1); else unsetenv("DM_SAVE_SYNC_USERS"); }
static void choice(const char *player, const char *device) {
    if (player) setenv("DM_SAVE_SYNC_CHOICE", player, 1); else unsetenv("DM_SAVE_SYNC_CHOICE");
    if (device) setenv("DM_SAVE_SYNC_DEVICE_CHOICE", device, 1); else unsetenv("DM_SAVE_SYNC_DEVICE_CHOICE");
}

// One start of the game on `device`: the parts listed mount (the first is the player's), then `writes` (part, text) go into their committed saves as commits, then a flush.
// The child's exit status: 0 when every mount was allowed and the flush left all in step, 1 when the flush did not, 2 when a mount refused
typedef struct { int part; const char *text; } write_t;
static int start(const char *device, const int *parts, int nparts, const write_t *writes, int nwrites) {
    pid_t pid = fork();
    if (!pid) {
        char save[PATH_MAX], file[PATH_MAX];
        for (int i = 0; i < nparts; i++) {
            folder(device, parts[i], save, sizeof save);
            if (save_sync_mount_user(save, TITLE, parts[i], i == 0 || parts[i] == SS_DEVICE)) _exit(2);
        }
        for (int i = 0; i < nwrites; i++) {
            folder(device, writes[i].part, save, sizeof save);
            snprintf(file, sizeof file, "%s/f", save); put(file, writes[i].text);
            save_sync_committed_user(writes[i].part);
        }
        _exit(save_sync_flush(20000) ? 0 : 1);
    }
    int st = -1; waitpid(pid, &st, 0);
    return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}
static int saved_is(const char *device, int part, const char *text) {
    char save[PATH_MAX], file[PATH_MAX]; folder(device, part, save, sizeof save);
    snprintf(file, sizeof file, "%s/f", save); return is(file, text);
}
// What a cloud file holds: its save/f, and whether it carries a device save
static int bundle_is(const char *file, const char *text, int *has_device) {
    char path[PATH_MAX], into[PATH_MAX], f[PATH_MAX]; ss_meta m;
    in_cloud(file, path, sizeof path); snprintf(into, sizeof into, "%s/unpacked", root);
    rm_tree(into); mkdirs(into);
    if (ss_read(path, into, &m) != SS_READ_OK) return 0;
    snprintf(f, sizeof f, "%s/save_device", into); if (has_device) *has_device = exists(f);
    snprintf(f, sizeof f, "%s/save/f", into); int r = is(f, text);
    rm_tree(into); return r;
}
static void report(const char *device, int part, char *line, size_t n) {
    char save[PATH_MAX]; folder(device, part, save, sizeof save); line[0] = 0;
    save_sync_report_user(save, TITLE, NULL, part, 2000, line, n);
}
static int has(const char *line, const char *pair) {
    size_t n = strlen(pair); const char *p = line;
    while ((p = strstr(p, pair))) { if ((p == line || p[-1] == ' ') && (!p[n] || p[n] == ' ')) return 1; p++; }
    return 0;
}
static void field(const char *line, const char *key, char *out, size_t n) {
    char k[32]; snprintf(k, sizeof k, "%s=", key); const char *p = strstr(line, k); out[0] = 0;
    if (p) snprintf(out, n, "%.*s", (int)strcspn(p + strlen(k), " "), p + strlen(k));
}
static void fresh(void) {
    char p[PATH_MAX];
    snprintf(p, sizeof p, "%s/A", root); rm_tree(p); mkdirs(p);
    snprintf(p, sizeof p, "%s/B", root); rm_tree(p); mkdirs(p);
    rm_tree(cloud); mkdirs(cloud);
}

static void names(void) {
    char out[PATH_MAX], file[64];
    name = "names";
    users(NULL); unsetenv("DM_SAVE_SYNC_ONE_USER");
    CHECK(part_file(0, file, sizeof file) && !strcmp(file, "save.dmsync"), "user 1 without the variable: save.dmsync");
    CHECK(part_file(2, file, sizeof file) && !strcmp(file, "save_user3.dmsync"), "user 3 without the variable: save_user3.dmsync");
    CHECK(!part_file(SS_DEVICE, file, sizeof file) && save_sync_device_part() == 0, "without the variable the device save rides in user 1's file");
    setenv("DM_SAVE_SYNC_ONE_USER", "1", 1);
    CHECK(!part_file(1, file, sizeof file) && part_file(0, file, sizeof file), "ONE_USER: only user 1");
    users("p_aaa,-,,p_bbb");
    CHECK(part_file(1, file, sizeof file) == 0 && part_file(0, file, sizeof file) && !strcmp(file, "p_aaa.dmsync"), "'-' does not sync, a stem names the file");
    CHECK(!part_file(2, file, sizeof file) && part_file(3, file, sizeof file) && !strcmp(file, "p_bbb.dmsync"), "empty does not sync");
    CHECK(!part_file(4, file, sizeof file) && !part_file(7, file, sizeof file), "missing entries do not sync");
    users("p_aaa,p_bbb"); setenv("DM_SAVE_SYNC_ONE_USER", "1", 1);
    CHECK(part_file(1, file, sizeof file) && !strcmp(file, "p_bbb.dmsync"), "ONE_USER has no say over named files");
    unsetenv("DM_SAVE_SYNC_ONE_USER");
    CHECK(part_file(SS_DEVICE, file, sizeof file) && !strcmp(file, "device.dmsync") && save_sync_device_part() == SS_DEVICE, "the device save: device.dmsync");
    users("");
    CHECK(!part_file(0, file, sizeof file) && part_file(SS_DEVICE, file, sizeof file), "an empty value: nobody's file, the device save's");
    users("Device,p_x,DEVICE");
    CHECK(!part_file(0, file, sizeof file) && !part_file(2, file, sizeof file) && part_file(1, file, sizeof file), "\"device\" in any case is no stem");
    users("p_x,P_X,p_y");
    CHECK(!part_file(0, file, sizeof file) && !part_file(1, file, sizeof file) && part_file(2, file, sizeof file), "one stem on two users syncs neither");
    users("../e,p_z,a b,p.q,0123456789012345678901234567890123456789x,0123456789012345678901234567890123456789");
    CHECK(!part_file(0, file, sizeof file) && part_file(1, file, sizeof file) && !part_file(2, file, sizeof file) && !part_file(3, file, sizeof file), "only letters, digits, '_' and '-'");
    CHECK(!part_file(4, file, sizeof file) && part_file(5, file, sizeof file), "1..40 characters");
    users("a,b,c,d,e,f,g,h,i");
    CHECK(part_file(7, file, sizeof file) && !strcmp(file, "h.dmsync"), "more than 8 entries: the first 8 hold");
    CHECK(!part_file(8, file, sizeof file) && !part_file(-2, file, sizeof file), "no such part");
    users("p_aaa");
    CHECK(save_sync_cloud_file(TITLE, "/c/", 0, out, sizeof out) && !strcmp(out, "/c/0100A00000AB0000/p_aaa.dmsync"), "the cloud path, the title ID in upper case");
    CHECK(save_sync_cloud_file(TITLE, "/c/0100a00000ab0000", SS_DEVICE, out, sizeof out) && !strcmp(out, "/c/0100a00000ab0000/device.dmsync"), "the game's own folder chosen");
    CHECK(!save_sync_cloud_file(TITLE, "0", 0, out, sizeof out) && !save_sync_cloud_file(TITLE, "/c", 1, out, sizeof out), "sync off, a user that does not sync");
    CHECK(!save_sync_part_dir("/s/save/", 0, out, sizeof out) && !strcmp(out, "/s/save"), "user 1's folder");
    CHECK(!save_sync_part_dir("/s/save", 2, out, sizeof out) && !strcmp(out, "/s/save_user3"), "user 3's folder");
    CHECK(!save_sync_part_dir("/s/save", SS_DEVICE, out, sizeof out) && !strcmp(out, "/s/save_device"), "the device save's folder");
    CHECK(save_sync_part_dir("/s/save", 8, out, sizeof out) && save_sync_part_dir("/s/save", 0, out, 4), "no such part, too long");
}

static void swapped(void) {
    char line[1024], hash[64], path[PATH_MAX]; int dev = -1;
    name = "two people on swapped slots";
    fresh(); choice("ask", "ask");
    users("p_liv,p_sel");   // device A: Livia is user 1, Selina user 2
    const int a_parts[] = {0, 1, SS_DEVICE};
    const write_t a_writes[] = {{0, "liv-1"}, {1, "sel-1"}, {SS_DEVICE, "island-1"}};
    CHECK(start("A", a_parts, 3, a_writes, 3) == 0, "A's start sends all three");
    CHECK(bundle_is("p_liv.dmsync", "liv-1", &dev) && !dev, "Livia's file: her save only");
    CHECK(bundle_is("p_sel.dmsync", "sel-1", &dev) && !dev, "Selina's file: her save only");
    CHECK(bundle_is("device.dmsync", "island-1", &dev) && !dev, "the device file: the device save");
    in_cloud("save.dmsync", path, sizeof path); CHECK(!exists(path), "no slot-named file");
    users("p_sel,p_liv");   // device B: Selina is user 1, Livia user 2
    report("B", 0, line, sizeof line);
    CHECK(has(line, "cfile=p_sel.dmsync") && has(line, "cloud=1") && has(line, "conflict=0") && has(line, "files=0"), "B's report for user 1 names Selina's file");
    report("B", SS_DEVICE, line, sizeof line);
    CHECK(has(line, "cfile=device.dmsync") && has(line, "cfiles=1"), "B's report for the device save");
    const int b_parts[] = {0, 1, SS_DEVICE};
    const write_t b_writes[] = {{0, "sel-2"}};
    CHECK(start("B", b_parts, 3, b_writes, 1) == 0, "B's start");
    CHECK(saved_is("B", 1, "liv-1"), "Livia's save came to B's user 2");
    CHECK(saved_is("B", SS_DEVICE, "island-1"), "the island came to B");
    CHECK(bundle_is("p_sel.dmsync", "sel-2", NULL), "Selina's play on B went to her file");
    users("p_liv,p_sel");
    const int a2_parts[] = {0, 1};
    CHECK(start("A", a2_parts, 2, NULL, 0) == 0, "A again");
    CHECK(saved_is("A", 1, "sel-2") && saved_is("A", 0, "liv-1"), "Selina's save from B came to A's user 2, Livia's stays");
    report("A", 1, line, sizeof line); field(line, "chash", hash, sizeof hash);
    CHECK(has(line, "conflict=0") && strcmp(hash, "-"), "in step afterwards");
}

static void bystander(void) {
    char line[1024], path[PATH_MAX], save[PATH_MAX];
    name = "a user the game mounts besides the player";
    users("p_liv,p_sel"); choice("ask", "ask");   // continues from swapped(): A and B in step for Selina
    folder("A", 1, save, sizeof save); snprintf(path, sizeof path, "%s/f", save); put(path, "sel-on-A");   // Selina played on A without the cloud
    users("p_sel,p_liv");
    const int b_parts[] = {0};
    const write_t b_writes[] = {{0, "sel-on-B"}};
    CHECK(start("B", b_parts, 1, b_writes, 1) == 0, "Selina on B sends hers");
    users("p_liv,p_sel");
    report("A", 1, line, sizeof line);
    CHECK(has(line, "conflict=1") && has(line, "cfile=p_sel.dmsync"), "A's report for Selina: both changed");
    const int a_parts[] = {0, 1};   // Livia plays and picks Selina in the game
    CHECK(start("A", a_parts, 2, NULL, 0) == 1, "not in step");
    CHECK(saved_is("A", 1, "sel-on-A") && bundle_is("p_sel.dmsync", "sel-on-B", NULL), "replaced on neither");
}

static void device_conflict(void) {
    char line[1024], hash[64], arg[80], save[PATH_MAX], path[PATH_MAX];
    name = "the device save changed on both";
    users("p_liv,p_sel"); choice("ask", "ask");
    folder("A", SS_DEVICE, save, sizeof save); snprintf(path, sizeof path, "%s/f", save); put(path, "island-A");   // played on A without the cloud
    users("p_sel,p_liv");
    const int b_parts[] = {0, SS_DEVICE};
    const write_t b_writes[] = {{SS_DEVICE, "island-B"}};
    CHECK(start("B", b_parts, 2, b_writes, 1) == 0, "B sends its island");
    users("p_liv,p_sel");
    report("A", SS_DEVICE, line, sizeof line); field(line, "chash", hash, sizeof hash);
    CHECK(has(line, "conflict=1") && has(line, "cfile=device.dmsync"), "A's report: both changed");
    report("A", 0, line, sizeof line);
    CHECK(has(line, "conflict=0"), "Livia's own save has nothing to choose");
    const int a_parts[] = {0, SS_DEVICE};
    CHECK(start("A", a_parts, 2, NULL, 0) == 1 && saved_is("A", SS_DEVICE, "island-A") && bundle_is("device.dmsync", "island-B", NULL), "no device choice: replaced on neither");
    snprintf(arg, sizeof arg, "cloud:%s", hash);
    choice("offline", arg);
    CHECK(start("A", a_parts, 2, NULL, 0) == 1 && saved_is("A", SS_DEVICE, "island-A"), "DM_SAVE_SYNC_CHOICE=offline: the device save stays too");
    choice("ask", arg);
    CHECK(start("A", a_parts, 2, NULL, 0) == 0 && saved_is("A", SS_DEVICE, "island-B"), "the device choice brings B's island in");
    snprintf(path, sizeof path, "%s-backups", save);
    CHECK(has_entries(path) > 0, "A's island is kept in its backups");
    CHECK(saved_is("A", 0, "liv-1"), "Livia's save untouched by the device choice");
}

static void unsynced(void) {
    char line[1024], path[PATH_MAX];
    name = "'-' users";
    fresh(); choice("ask", "ask"); users("p_liv,-");
    const int parts[] = {0, 1};
    const write_t writes[] = {{0, "liv"}, {1, "guest"}};
    CHECK(start("A", parts, 2, writes, 2) == 0, "the start");
    report("A", 1, line, sizeof line);
    CHECK(has(line, "sync=0") && has(line, "cfile=-"), "the report: no sync");
    DIR *d = opendir(game); int n = 0; struct dirent *e;
    while (d && (e = readdir(d))) if (e->d_name[0] != '.') n++;
    if (d) closedir(d);
    in_cloud("p_liv.dmsync", path, sizeof path);
    CHECK(n == 1 && exists(path), "only Livia's file in the cloud");
}

static void new_person(void) {
    char line[1024], save[PATH_MAX], path[PATH_MAX];
    name = "a slot another person now plays";
    fresh(); choice("ask", "ask"); users("p_liv,p_old");
    const int parts[] = {1};
    const write_t writes[] = {{1, "old"}};
    CHECK(start("A", parts, 1, writes, 1) == 0, "the old person syncs");
    in_cloud("p_old.dmsync", path, sizeof path); unlink(path);
    folder("A", 1, save, sizeof save); snprintf(path, sizeof path, "%s/f", save); put(path, "new");
    users("p_liv,p_new");
    report("A", 1, line, sizeof line);
    CHECK(has(line, "conflict=0") && has(line, "cloud=0") && has(line, "cfile=p_new.dmsync"), "a first sync, not a cloud save gone");
    CHECK(start("A", parts, 1, NULL, 0) == 0 && bundle_is("p_new.dmsync", "new", NULL), "the new person's save goes to their file");
}

static void legacy_under_a_name(void) {
    char save[PATH_MAX], from[PATH_MAX], to[PATH_MAX], path[PATH_MAX];
    name = "a slot-named file under a person's name";
    fresh(); choice(NULL, NULL); users(NULL);
    folder("A", 0, save, sizeof save); snprintf(path, sizeof path, "%s/f", save); put(path, "one");
    snprintf(path, sizeof path, "%s_device/f", save); put(path, "dev");
    const int parts[] = {0};
    CHECK(start("A", parts, 1, NULL, 0) == 0, "A sends save.dmsync");
    in_cloud("save.dmsync", from, sizeof from); in_cloud("p_liv.dmsync", to, sizeof to);
    int dev = 0; CHECK(bundle_is("save.dmsync", "one", &dev) && dev, "save.dmsync carries the device save");
    CHECK(!rename(from, to), "renamed");
    users("p_liv");
    CHECK(start("B", parts, 1, NULL, 0) == 0 && saved_is("B", 0, NULL), "not taken: half of it would be lost");
    dev = 0; CHECK(bundle_is("p_liv.dmsync", "one", &dev) && dev, "the file stays as it was");
}

static void slots_unnamed(void) {
    char line[1024];
    name = "without DM_SAVE_SYNC_USERS";
    fresh(); choice("ask", NULL); users(NULL);
    report("A", SS_DEVICE, line, sizeof line);
    CHECK(has(line, "sync=0") && has(line, "cfile=-"), "the device part does not sync on its own");
    report("A", 0, line, sizeof line);
    CHECK(has(line, "cfile=save.dmsync"), "user 1: save.dmsync");
}

int main(void) {
    snprintf(root, sizeof root, "%s/dm-save-sync-users-XXXXXX", getenv("TMPDIR") && *getenv("TMPDIR") ? getenv("TMPDIR") : "/tmp");
    if (!mkdtemp(root)) return 1;
    snprintf(cloud, sizeof cloud, "%s/cloud", root);
    snprintf(game, sizeof game, "%s/0100A00000AB0000", cloud);
    setenv("DM_SAVE_SYNC", cloud, 1);
    unsetenv("DM_USER"); unsetenv("DM_SAVE_FIRST_FRAME"); unsetenv("DM_SAVE_BACKUPS");
    names();
    unsetenv("DM_SAVE_SYNC_ONE_USER");
    swapped();
    bystander();
    device_conflict();
    unsynced();
    new_person();
    legacy_under_a_name();
    slots_unnamed();
    rm_tree(root);
    printf("save-sync users: %d checks, %d failed\n", checks, failures);
    return failures != 0;
}
