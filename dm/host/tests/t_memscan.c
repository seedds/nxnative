// The value search and the command line over it (hle_memscan.c, hle_control.c), through dm_control as a front end
// calls it: a synthetic main (text, data, key page) and a heap in host memory, values planted by hand. What is checked:
// a first search finds a value in main's data and in the heap and never in the code or the key page, at aligned offsets
// only; narrowing by a new value and by increased / decreased / unchanged / changed against each place's last value;
// signed, unsigned and float comparisons with a tolerance; pages the game never touched are skipped, not read; a search
// that finds more than is kept keeps none, searches all memory again for the next value and refuses a relative
// comparison; write and hold reach only the two regions' extents, a hold is written back each frame and released; a
// heap that shrank drops its places; the game's end refuses everything. An amiibo scan reaches the reader with its whole
// path, spaces kept, and each answer of the reader comes back as its own line. Expectations are written by hand.
#define MEMSCAN_KEEP_TEST 1
#include "../hle_memscan.c"
#include "../hle_control.c"

static module_t mods[1]; module_t *g_mod = mods; int g_nmod = 1;
void dm_guest_write_prepare(void *addr, size_t len) { (void)addr; (void)len; }
static uint8_t *heap; static size_t heap_open;
void dm_guest_heap_range(uint64_t *base, size_t *open_len) { *base = (uint64_t)(uintptr_t)heap; *open_len = heap_open; }
static int in_heap(uint64_t a, size_t n) { uint64_t b = (uint64_t)(uintptr_t)heap; return a >= b && n <= heap_open && a - b <= heap_open - n; }
int dm_guest_heap_read(uint64_t a, void *out, size_t n) { if (!in_heap(a, n)) return 1; memcpy(out, (void *)(uintptr_t)a, n); return 0; }
int dm_guest_heap_write(uint64_t a, const void *src, size_t n) { if (!in_heap(a, n)) return 1; memcpy((void *)(uintptr_t)a, src, n); return 0; }
static void (*end_fn)(void);
void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; end_fn = fn; }
int dm_dormant(void) { return 0; }
static char scanned[512]; static int reader_answer;
int dm_amiibo_scan(const char *path) { snprintf(scanned, sizeof scanned, "%s", path); return reader_answer; }

static int checks, fails;
#define CHECK(c, s) do { checks++; int ok_ = !!(c); fails += !ok_; printf("%s %s\n", ok_ ? "✓" : "✗", s); } while (0)

#define IMG 0x20000      // main: text 0x0000-0x3FFF, data 0x4000-0x17FFF, the host's key page 0x18000-0x1BFFF, a patch area after it
#define HEAP 0x400000    // 4 MB reserved, 3 MB opened; only the pages written below were ever touched
static uint8_t *img;
static char reply[1 << 16];

static const char *ask(const char *request) { dm_control(request, reply, sizeof reply); return reply; }
static int says(const char *request, const char *want) {
    if (!strcmp(ask(request), want)) return 1;
    printf("  \"%s\" answered \"%s\"\n", request, reply);
    return 0;
}
static void put32(uint8_t *base, uint64_t off, uint32_t v) { memcpy(base + off, &v, 4); }
static uint32_t get32(uint8_t *base, uint64_t off) { uint32_t v; memcpy(&v, base + off, 4); return v; }
static void putf(uint8_t *base, uint64_t off, float f) { memcpy(base + off, &f, 4); }

int main(void) {
    img = mmap(NULL, IMG, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    heap = mmap(NULL, HEAP, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (img == MAP_FAILED || heap == MAP_FAILED) { perror("mmap"); return 1; }
    heap_open = 0x300000;
    module_t *m = &g_mod[0];
    snprintf(m->name, sizeof m->name, "main"); m->base = img; m->size = IMG; m->text_end = 0x4000; m->data_off = 0x4000;
    m->key_page_off = 0x18000; m->key_page_size = 0x4000; m->patch_off = 0x1C000;
    snprintf(m->build_id, sizeof m->build_id, "2222222222222222bbbbbbbbbbbbbbbb");

    CHECK(says("scan state", "err no-game\n") && says("write u32 main 4000 1", "err no-game\n"), "before the modules are loaded every command is refused");
    dm_control_init();
    CHECK(says("hello", "ok 1 2222222222222222\n"), "hello names the interface and the build");
    CHECK(says("frobnicate", "err unknown\n") && says("", "err usage\n") && says("scan", "err usage\n"), "an unknown or empty request is refused");

    reader_answer = 1;
    CHECK(says("amiibo scan /Shared Files/Amiibo/Made Up (0123000000450702).bin\r\n", "ok\n") && !strcmp(scanned, "/Shared Files/Amiibo/Made Up (0123000000450702).bin"),
          "an amiibo scan takes the rest of the line as its path, spaces kept");
    reader_answer = -1;
    CHECK(says("amiibo scan /a.bin", "err busy\n"), "an amiibo still active on the reader is busy");
    reader_answer = 0;
    CHECK(says("amiibo scan /notes.txt", "err not-amiibo\n"), "a file that is no amiibo dump is refused by the reader");
    scanned[0] = 0;
    CHECK(says("amiibo scan", "err usage\n") && says("amiibo scan ", "err usage\n") && says("amiibo scanner /a.bin", "err unknown\n") && !scanned[0],
          "an amiibo scan without a path never reaches the reader");

    put32(img, 0x100, 777);        // code: never found
    put32(img, 0x4010, 777);       // main data
    put32(img, 0x4022, 777);       // main data at an odd offset: not a place a 4-byte value is looked for
    put32(img, 0x18010, 777);      // the host's key page: never found
    put32(img, 0x1C010, 777);      // the patch area: never found
    put32(heap, 0x200, 777);
    put32(heap, 0x250000, 777);
    put32(heap, 0x300010, 777);    // past what the game opened: never found
    CHECK(says("scan next eq 1", "err no-search\n") && says("scan list 0 5", "err no-search\n"), "no narrowing before a search");
    CHECK(says("scan first u32 increased", "err usage\n") && says("scan first u32 eq", "err usage\n") && says("scan first u9 eq 1", "err usage\n"), "a first search needs a type and a value");
    CHECK(says("scan first u8 eq 256", "err value\n") && says("scan first u32 eq -1", "err value\n") && says("scan first i8 eq 128", "err value\n") && says("scan first u32 eq 7x", "err value\n"), "a value that is not of the type is refused");
    ask("scan first u32 eq 777");
    unsigned long long found, read_, skipped; size_t kept;
    sscanf(reply, "ok %llu %zu %llu %llu", &found, &kept, &read_, &skipped);
    CHECK(found == 3 && kept == 3, "a first search finds the value in main's data and the opened heap only, at aligned offsets");
    unsigned long long pg = (unsigned long long)getpagesize();   // touched so far: one page of main's data, two of the heap
    CHECK(read_ == 3 * pg && skipped == 0x14000 - pg + 0x300000 - 2 * pg, "pages the game never touched are skipped, not read");
    CHECK(says("scan list 0 10", "ok 3\nmain 4010 777 777\nheap 200 777 777\nheap 250000 777 777\n"), "the places are listed by region and offset with their values");
    CHECK(says("scan list 1 1", "ok 1\nheap 200 777 777\n") && says("scan list 9 5", "ok 0\n"), "a part of the list, and nothing past its end");
    CHECK(says("scan state", "ok u32 3 3\n"), "the search's state");

    put32(img, 0x4010, 800); put32(heap, 0x200, 760);
    CHECK(says("scan list 0 1", "ok 1\nmain 4010 777 800\n"), "a listed place shows its value at the last match and now");
    CHECK(says("scan next changed", "ok 2 2 12 0\n"), "changed keeps the places whose value differs from the last match");
    CHECK(says("scan next increased", "ok 0 0 8 0\n"), "a relative comparison is against the value at the last match, which changed has just updated");
    put32(img, 0x4020, 0); put32(img, 0x4024, 0);
    CHECK(says("scan first u32 gt 700", "ok 3 3 49152 3178496\n") || pg != 0x4000, "greater than a value: 800, 760 and 777");
    put32(img, 0x4010, 801); put32(heap, 0x200, 700);
    CHECK(says("scan next unchanged", "ok 1 1 12 0\n") && says("scan list 0 1", "ok 1\nheap 250000 777 777\n"), "unchanged keeps what stayed");
    ask("scan first u32 gt 699");
    put32(img, 0x4010, 900); put32(heap, 0x200, 650);
    CHECK(says("scan next decreased", "ok 1 1 12 0\n") && says("scan list 0 1", "ok 1\nheap 200 650 650\n"), "decreased keeps what went down");
    ask("scan first u32 gt 600");
    CHECK(says("scan next eq 900", "ok 1 1 12 0\n") && says("scan list 0 1", "ok 1\nmain 4010 900 900\n"), "narrowing by a new value");
    CHECK(says("scan next lt 900", "ok 0 0 4 0\n") && says("scan next eq 900", "ok 0 0 0 0\n"), "a search narrowed to nothing stays empty until a new one");
    CHECK(says("scan reset", "ok\n") && says("scan state", "ok none 0 0\n"), "reset forgets the search");

    memset(img + 0x4000, 0, 0x14000); memset(heap, 0, 0x4000); memset(heap + 0x250000, 0, 0x4000);
    img[0x4100] = 200; img[0x4101] = 0x9C;
    ask("scan first u8 eq 200");
    CHECK(says("scan list 0 5", "ok 1\nmain 4100 200 200\n"), "an unsigned byte above 127");
    ask("scan first i8 lt -50");
    CHECK(says("scan list 0 5", "ok 2\nmain 4100 -56 -56\nmain 4101 -100 -100\n"), "the same bytes as signed values");
    uint64_t big = 0x1122334455667788ull; memcpy(heap + 0x208, &big, 8);
    ask("scan first u64 eq 0x1122334455667788");
    CHECK(says("scan list 0 5", "ok 1\nheap 208 1234605616436508552 1234605616436508552\n"), "an 8-byte value, typed in hex");
    memset(heap + 0x208, 0, 8);
    putf(img, 0x4200, 12.4999f); putf(img, 0x4204, 12.6f); putf(heap, 0x300, NAN);
    ask("scan first f32 eq 12.5 0.05");
    CHECK(says("scan list 0 5", "ok 1\nmain 4200 12.4998999 12.4998999\n"), "a float within the tolerance of the typed value");
    ask("scan first f32 gt 12.55");
    CHECK(says("scan state", "ok f32 1 1\n"), "a float comparison; a NaN matches nothing");
    putf(img, 0x4204, 13.0f);
    CHECK(says("scan next increased", "ok 1 1 4 0\n"), "a float that went up");
    double d = -2.5; memcpy(img + 0x4300, &d, 8);
    ask("scan first f64 lt -2");
    CHECK(says("scan list 0 5", "ok 1\nmain 4300 -2.5 -2.5\n"), "a double");

    // more places than are kept (MEMSCAN_KEEP is 8 in this test)
    memset(img + 0x4000, 0, 0x14000);
    for (int i = 0; i < 20; i++) put32(img, 0x5000 + 4 * (uint64_t)i, 5);
    ask("scan first u32 eq 5");
    CHECK(!strncmp(reply, "ok 20 0 ", 8), "a search that finds more than it can keep keeps none and says how many");
    CHECK(says("scan next changed", "err too-many\n") && says("scan list 0 5", "ok 0\n"), "then a relative comparison is refused");
    for (int i = 0; i < 20; i++) put32(img, 0x5000 + 4 * (uint64_t)i, i < 3 ? 6 : 7);
    ask("scan next eq 6");
    CHECK(!strncmp(reply, "ok 3 3 ", 7) && says("scan list 2 1", "ok 1\nmain 5008 6 6\n"), "and the next value is searched in all memory again, so the right place cannot be lost");
    put32(img, 0x5008, 9);
    CHECK(says("scan next changed", "ok 1 1 12 0\n"), "after which the places are kept and compared as usual");

    // write and hold
    CHECK(says("write u32 main 100 1", "err place\n") && says("write u32 main 3ffc 1", "err place\n") && says("write u32 main 17ffe 1", "err place\n") &&
          says("write u32 main 18000 1", "err place\n") && says("write u32 main 1c010 1", "err place\n") && get32(img, 0x100) == 777,
          "a write to main's code, its key page, its patch area or across the end of its data is refused");
    CHECK(says("write u32 heap 300000 1", "err place\n") && says("write u32 heap 2ffffe 1", "err place\n") && says("write u32 stack 0 1", "err usage\n"), "a write past the opened heap or to no region is refused");
    CHECK(says("write u16 main 5000 999", "ok\n") && get32(img, 0x5000) == 999 && says("write u32 main 17ffc 4", "ok\n") && get32(img, 0x17FFC) == 4, "a write to main's data, its last bytes included");
    CHECK(says("write i32 heap 204 -2", "ok\n") && get32(heap, 0x204) == 0xFFFFFFFEu && says("read i32 heap 204", "ok -2\n") && says("read u32 main 18000", "err place\n"), "a write to the heap, and reading one place");
    CHECK(says("hold u32 main 6000 50", "ok\n") && get32(img, 0x6000) == 50 && says("hold f32 heap 20c 1.5", "ok\n") && says("holds", "ok 2\nu32 main 6000 50\nf32 heap 20c 1.5\n"), "a hold writes at once and is listed");
    put32(img, 0x6000, 3); putf(heap, 0x20C, 0);
    dm_memscan_present();
    float f; memcpy(&f, heap + 0x20C, 4);
    CHECK(get32(img, 0x6000) == 50 && f == 1.5f, "each presented frame writes the held values back");
    CHECK(says("hold u32 main 6000 60", "ok\n") && says("holds", "ok 2\nu32 main 6000 60\nf32 heap 20c 1.5\n"), "holding a held place changes its value");
    CHECK(says("hold u32 main 100 1", "err place\n") && says("holds", "ok 2\nu32 main 6000 60\nf32 heap 20c 1.5\n"), "a hold outside the game's data is refused");
    CHECK(says("release main 6000", "ok\n") && says("holds", "ok 1\nf32 heap 20c 1.5\n"), "release");
    put32(img, 0x6000, 3); dm_memscan_present();
    CHECK(get32(img, 0x6000) == 3, "a released place is left alone");
    for (int i = 0; i < 63; i++) { char r[64]; snprintf(r, sizeof r, "hold u8 main %x 1", 0x7000 + i); ask(r); }
    CHECK(says("hold u8 main 7100 1", "err full\n") && says("hold f32 heap 20c 2.5", "ok\n"), "at most 64 holds; a held place can still change");
    CHECK(says("release all", "ok\n") && says("holds", "ok 0\n"), "release all");

    // the heap shrinks under a search and a hold
    put32(heap, 0x200, 31); put32(heap, 0x250000, 31);
    ask("scan first u32 eq 31");
    CHECK(says("scan state", "ok u32 2 2\n") && says("hold u32 heap 250000 31", "ok\n"), "two places in the heap, one held");
    heap_open = 0x100000;
    put32(heap, 0x250000, 0);
    dm_memscan_present();
    CHECK(get32(heap, 0x250000) == 0, "a hold past the heap the game has open now writes nothing");
    CHECK(says("scan list 0 5", "ok 2\nheap 200 31 31\nheap 250000 31 ?\n"), "a place whose page is gone lists without a value");
    CHECK(says("scan next eq 31", "ok 1 1 4 0\n"), "and narrowing drops it");
    heap_open = 0;
    CHECK(says("scan first u32 eq 31", "ok 0 0 81920 0\n"), "with no heap opened only main is searched");

    char small[8];
    ask("release all");
    CHECK(dm_control("holds", small, sizeof small) > 0 && dm_control("scan state", small, sizeof small) < 0, "an answer that does not fit its buffer is reported");
    end_fn();
    CHECK(says("scan first u32 eq 1", "err no-game\n") && says("holds", "err no-game\n") && says("hello", "ok 1 2222222222222222\n"), "after the game's end the value search refuses everything");
    printf("%d checks, %d failed\n", checks, fails);
    return fails != 0;
}
