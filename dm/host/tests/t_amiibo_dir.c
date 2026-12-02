// amiibo_dir.h: the Amiibo menu's collection folder. Which files it lists (a dump the reader takes: size, NTAG215 header, model block; not hidden, ends in .bin
// in any case), in name order without regard to case, and where the folder is (DM_AMIIBO_DIR, else HOME's Application Support). Runs on a temporary folder.
#include "amiibo_dir.h"
#include <unistd.h>

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

static void dump(const char *dir, const char *name, size_t size, int good) {
    char p[1024]; snprintf(p, sizeof p, "%s/%s", dir, name);
    unsigned char b[600] = {0};
    if (good) { b[0x0C] = 0xF1; b[0x0D] = 0x10; b[0x0E] = 0xFF; b[0x0F] = 0xEE; b[0x5B] = 0x02; }
    FILE *f = fopen(p, "wb"); if (!f) { checks++; fails++; printf("FAIL cannot write %s\n", p); return; }
    fwrite(b, 1, size, f); fclose(f);
}

int main(void) {
    char tmpl[] = "/tmp/t_amiibo_dir.XXXXXX"; char *dir = mkdtemp(tmpl);
    if (!dir) { printf("FAIL mkdtemp\n"); return 1; }
    static char names[16][AMIIBO_DIR_MAX];
    CHECK(amiibo_dir_list("/nonexistent/amiibo", names, 16, NULL) == 0, "a missing folder lists nothing");
    CHECK(amiibo_dir_list(dir, names, 16, NULL) == 0, "an empty folder lists nothing");

    dump(dir, "mario.bin", 540, 1);
    dump(dir, "Link.BIN", 572, 1);
    dump(dir, "Zelda.bin", 520, 1);
    dump(dir, "short.bin", 100, 1);       // too small for a tag
    dump(dir, "notatag.bin", 540, 0);      // no amiibo header
    dump(dir, ".hidden.bin", 540, 1);      // Finder's and the system's own files
    dump(dir, "notes.txt", 540, 1);        // not .bin
    char sub[1024]; snprintf(sub, sizeof sub, "%s/folder.bin", dir); mkdir(sub, 0755);   // a folder named like a dump
    int n = amiibo_dir_list(dir, names, 16, NULL);
    CHECK(n == 3, "3 dumps listed, got %d", n);
    CHECK(n == 3 && !strcmp(names[0], "Link.BIN") && !strcmp(names[1], "mario.bin") && !strcmp(names[2], "Zelda.bin"), "sorted without case: %s %s %s", names[0], names[1], names[2]);
    int total = 0;
    CHECK(amiibo_dir_list(dir, names, 2, &total) == 2 && total == 3, "max caps the count, total counts the folder: %d", total);
    CHECK(!strcmp(names[0], "Link.BIN") && !strcmp(names[1], "mario.bin"), "the cut keeps the first by name: %s %s", names[0], names[1]);

    char p[1024]; snprintf(p, sizeof p, "%s/mario.bin", dir); CHECK(amiibo_dir_valid(p), "a good dump is valid");
    snprintf(p, sizeof p, "%s/notatag.bin", dir); CHECK(!amiibo_dir_valid(p), "a file without the header is not");

    // A collection bigger than max: the cut is taken after the sort, whatever order the volume lists the files in
    char big[1024]; snprintf(big, sizeof big, "%s/big", dir); mkdir(big, 0755);
    for (int i = 299; i >= 0; i--) { char nm[32]; snprintf(nm, sizeof nm, "d%03d.bin", i); dump(big, nm, 540, 1); }
    n = amiibo_dir_list(big, names, 16, &total);
    CHECK(n == 16 && total == 300 && !strcmp(names[0], "d000.bin") && !strcmp(names[15], "d015.bin"), "300 dumps, max 16: %d of %d, %s .. %s", n, total, names[0], names[15]);
    for (int i = 0; i < 300; i++) { char nm[1100]; snprintf(nm, sizeof nm, "%s/d%03d.bin", big, i); unlink(nm); }
    rmdir(big);

    char out[1024];
    setenv("DM_AMIIBO_DIR", "/Volumes/X/amiibo", 1);
    CHECK(amiibo_dir_path(out, sizeof out) && !strcmp(out, "/Volumes/X/amiibo"), "DM_AMIIBO_DIR wins: %s", out);
    char small[8];
    CHECK(!amiibo_dir_path(small, sizeof small) && small[0] == 0, "a path that does not fit is not cut: %s", small);
    unsetenv("DM_AMIIBO_DIR"); setenv("HOME", "/Users/p", 1);
    CHECK(amiibo_dir_path(out, sizeof out) && !strcmp(out, "/Users/p/Library/Application Support/nxnative/amiibo"), "HOME's Application Support: %s", out);
    unsetenv("HOME");
    CHECK(!amiibo_dir_path(out, sizeof out) && out[0] == 0, "nothing to name without either");

    const char *files[] = {"mario.bin", "Link.BIN", "Zelda.bin", "short.bin", "notatag.bin", ".hidden.bin", "notes.txt"};
    for (size_t i = 0; i < sizeof files / sizeof files[0]; i++) { snprintf(p, sizeof p, "%s/%s", dir, files[i]); unlink(p); }
    rmdir(sub); rmdir(dir);
    printf("t_amiibo_dir: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
