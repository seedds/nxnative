// A storage buffer bound for shaders translated with the profile key shader_sb_unaligned (dmsh_xlate QueryHasUnalignedStorageBuffer): they count each offset from the binding's
// address rounded down to 16 bytes, an address the shader reads from c0 as the game set it, so nvn_mtl.m encode_args_ binds the buffer at that rounded address. DOOM (2016)'s culling
// geometry shader appends 16-bit indices with 32-bit compare-and-swaps to lists bound at 2-byte boundaries. Through the host's dispatch path, with the key on in this test's copy of
// the profile header whatever the game given to make (the Makefile): a list bound at 2 mod 16 and one at 6 mod 16 come out as at an aligned address, the shader reads the word before
// the list through the rounded binding, and the bytes outside the bound range stay as they were. The kernel is written as the translation is (GlobalToStorage's offset from the
// rounded address, the word and the half from it), with the entry's address handed to it through a second binding where the host's c0 hands it to a translated shader. With the
// binding as it was (the exact address) the same kernel writes the entries of a list that is not aligned 2 or 6 bytes late, and the checks fail
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static const char *SRC =
    "#include <metal_stdlib>\nusing namespace metal;\n#include <metal_atomic>\n"
    "struct Args { device uchar *list [[id(0)]]; constant uint2 *entry [[id(1)]]; };\n"
    // A 16-bit value into the 32-bit word at byte index i of the list, by compare-and-swap
    "static inline void put16(device uchar *base, uint i, uint value) {\n"
    "    device atomic_uint *w = (device atomic_uint *)(base + (i & ~3u)); uint shift = (i & 3u) << 3; uint old;\n"
    "    do { old = atomic_load_explicit(w, memory_order_relaxed); uint assumed = old, neu = insert_bits(old, value, shift, 16u);\n"
    "         if (atomic_compare_exchange_weak_explicit(w, &assumed, neu, memory_order_relaxed, memory_order_relaxed)) break; } while (true);\n"
    "}\n"
    // 64 threads append one index each, as the translation of a 16-bit store at the binding's address + 2 * tid is: the offset from the entry's address rounded down to 16, the
    // word and the half from it. The last thread stores the 16-bit word before the list instead, as it reads it through the rounded binding (which starts at the list when
    // the list is aligned: there the thread stores its index like the others)
    "kernel void cas_list(constant Args &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
    "    if (tid >= 64) return;\n"
    "    uint base = a.entry->x, lo = base & 15u, off = lo + 2u * tid;\n"
    "    int before = int(lo) - 2;   // the 16-bit word before the list\n"
    "    uint pre = tid == 63u && lo != 0u ? (uint(a.list[before]) | uint(a.list[before + 1]) << 8) : 1000u + tid;\n"
    "    put16(a.list, off, pre);\n"
    "}\n";

typedef struct { int kind, rw, reg, aid; } bspec;   // a binding: its kind, whether the shader writes it, its storage slot, its slot in the argument block
static NvShader *shader(__strong id<MTLFunction> function, const char *key, int n, const bspec *b) {
    NvShader *cs = [NvShader new];
    snprintf(cs->key, sizeof cs->key, "%s", key);
    cs->stage = 5;
    cs->fn = function;
    cs->ae = [function newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = 32; cs->rf.tg[1] = cs->rf.tg[2] = 1;
    cs->rf.nb = n;
    for (int i = 0; i < n; i++) cs->rf.b[i] = (nvn_rbind){.kind = (uint8_t)b[i].kind, .rw = (uint8_t)b[i].rw, .reg = (uint16_t)b[i].reg, .aid = (uint16_t)b[i].aid};
    return cs;
}
static void begin(void) { mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R); }
static void finish(void) { CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "submission completes"); mtl_drain(); CHECK(!mtl_last_commit_error(), "GPU has no error"); }
static void bind(int reg, uint64_t addr, uint64_t size) { S.ssbo[5][reg] = (p_bind_buf){.addr = addr, .size = size}; }
static int right(const uint16_t *list, int first, int n) { int k = 0; for (int i = 0; i < n; i++) k += list[i] == first + i; return k; }   // entries equal to first + their index

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(SRC) options:nil error:&error];
    id<MTLFunction> f_cas = [lib newFunctionWithName:@"cas_list"];
    if (!f_cas) { fprintf(stderr, "Cannot set up compute test: %s\n", error.localizedDescription.UTF8String); return 1; }
    size_t page = (size_t)getpagesize();
    void *mem = NULL;
    if (posix_memalign(&mem, page, 2 * page)) return 1;
    memset(mem, 0, 2 * page);
    mtl_pool_add(mem, 2 * page);
    uint8_t *m = (uint8_t *)mem;
    const uint64_t ENT = 0x40, N = 128, SLACK = 16;   // the entry: the binding's address, as the game set it. A list: 64 indices; the game's binding reaches 16 bytes past it
    uint32_t *entry = (uint32_t *)(m + ENT);
    bspec spec[2] = {{NVN_RB_SBUFP, 1, 0, 0}, {NVN_RB_SBUFP, 0, 1, 1}};
    NvProg *program = [NvProg new];
    prog_t pg = {.serial=970021};
    serial_put(pg.serial, program);
    NvShader *a = shader(f_cas, "0a00000000000011", 2, spec);
    p_dispatch two = {.x=2, .y=1, .z=1};
    // Each list: its address, and the 16-bit word before it
    const uint64_t LISTS[3] = {0x100, 0x102, 0x206};
    const char *at[3] = {"at an aligned address", "at 2 mod 16", "at 6 mod 16"};

    for (int k = 0; k < 3; k++) {
        memset(m, 0, 2 * page);
        uint64_t addr = (uint64_t)m + LISTS[k];
        entry[0] = (uint32_t)addr; entry[1] = (uint32_t)(addr >> 32);
        const uint16_t *list = (const uint16_t *)(m + LISTS[k]);
        m[LISTS[k] - 2] = 0xEF; m[LISTS[k] - 1] = 0xBE;   // the 16-bit word before the list
        begin(); S.cprog = &pg; program->sh[5] = a; bind(0, addr, N + SLACK); bind(1, (uint64_t)m + ENT, 8); dispatch(&two); finish();
        char label[160];
        snprintf(label, sizeof label, "a list bound %s gives the list the kernel wrote", at[k]);
        CHECK(right(list, 1000, k ? 63 : 64) == (k ? 63 : 64), label);   // the last entry is the word before the list, for a list that is not aligned
        if (k) {
            snprintf(label, sizeof label, "bound %s: the shader reads the 16-bit word before the list through the rounded binding", at[k]);
            CHECK(list[63] == 0xBEEF, label);
        }
        int outside = 0;
        for (uint64_t i = 0; i < 2 * (uint64_t)page; i++) if (m[i] && !(i >= LISTS[k] - 2 && i < LISTS[k] + N) && !(i >= ENT && i < ENT + 8)) outside++;   // outside the list and its word before, and the entry: the bytes below the rounded address, and the binding's slack
        snprintf(label, sizeof label, "bound %s: the bytes before the rounded address and after the bound range are as they were", at[k]);
        CHECK(outside == 0, label);
        snprintf(label, sizeof label, "bound %s: the word before the list keeps its bytes", at[k]);
        CHECK(m[LISTS[k] - 2] == 0xEF && m[LISTS[k] - 1] == 0xBE, label);
        printf("bound %s: %d of %d indices where they belong\n", at[k], right(list, 1000, k ? 63 : 64), k ? 63 : 64);
    }

    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
    printf("t_sbuf_rounded: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
