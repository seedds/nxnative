// A storage buffer bound at an address that is not a multiple of 4 (nvn_mtl.m: storage buffers bound at an unaligned address). On this GPU a 32-bit access there acts on the aligned
// word below it: DOOM (2016)'s culling geometry shaders append 16-bit indices with a 32-bit compare-and-swap to lists carved out of one buffer back to back, so every list at 2 mod 4
// kept each index one entry early. A compute dispatch's such binding gets an aligned copy, made before the dispatch and written back after it. Through the host's dispatch path: the
// list comes out as it does at an aligned address, the bytes outside the bound range stay as they were, a later kernel of the same encoder sees what the first wrote through the
// range (it appends to it, and it reads it through another address), and the bytes before the address read as they are. Without the copy the GPU's own result is printed, not checked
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
    "struct Args { device uchar *list [[id(0)]]; device uchar *dst [[id(1)]]; };\n"
    // A 16-bit value into the 32-bit word at byte index i of the list, by compare-and-swap
    "static inline void put16(device uchar *base, uint i, uint value) {\n"
    "    device atomic_uint *w = (device atomic_uint *)(base + (i & ~3u)); uint shift = (i & 3u) << 3; uint old;\n"
    "    do { old = atomic_load_explicit(w, memory_order_relaxed); uint assumed = old, neu = insert_bits(old, value, shift, 16u);\n"
    "         if (atomic_compare_exchange_weak_explicit(w, &assumed, neu, memory_order_relaxed, memory_order_relaxed)) break; } while (true);\n"
    "}\n"
    // 64 threads append one index each; the last stores the 16-bit word before the list instead, as it reads it
    "kernel void cas_list(constant Args &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
    "    if (tid >= 64) return;\n"
    "    uint pre = uint(a.list[-2]) | uint(a.list[-1]) << 8;\n"
    "    put16(a.list, 2u * tid, tid == 63 ? pre : 1000u + tid);\n"
    "}\n"
    // 32 threads add 1 to their own index's entry: to what stands there
    "kernel void cas_bump(constant Args &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
    "    if (tid >= 32) return;\n"
    "    device atomic_uint *w = (device atomic_uint *)(a.list + (2u * tid & ~3u)); uint shift = (2u * tid & 3u) << 3; bool done = false;\n"
    "    while (!done) { uint old = atomic_load_explicit(w, memory_order_relaxed); uint v = extract_bits(old, shift, 16u), assumed = old;\n"
    "        done = atomic_compare_exchange_weak_explicit(w, &assumed, insert_bits(old, v + 1u, shift, 16u), memory_order_relaxed, memory_order_relaxed); }\n"
    "}\n"
    // 132 bytes from the list to dst, a byte each
    "kernel void copy_bytes(constant Args &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) { if (tid < 132) a.dst[tid] = a.list[tid]; }\n";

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
    id<MTLFunction> f_bump = [lib newFunctionWithName:@"cas_bump"];
    id<MTLFunction> f_copy = [lib newFunctionWithName:@"copy_bytes"];
    if (!f_cas || !f_bump || !f_copy) { fprintf(stderr, "Cannot set up compute test: %s\n", error.localizedDescription.UTF8String); return 1; }
    size_t page = (size_t)getpagesize();
    void *mem = NULL;
    if (posix_memalign(&mem, page, 2 * page)) return 1;
    memset(mem, 0, 2 * page);
    mtl_pool_add(mem, 2 * page);
    uint8_t *m = (uint8_t *)mem;
    const uint64_t LIST = 0x102, END = 0x800, N = 128;   // the list: 64 indices at 2 mod 4; the copy's destination
    const uint16_t *list = (const uint16_t *)(m + LIST);
    bspec rw1[1] = {{NVN_RB_SBUFP, 1, 0, 0}}, cp[2] = {{NVN_RB_SBUFP, 0, 0, 0}, {NVN_RB_SBUFP, 1, 1, 1}};
    NvProg *program = [NvProg new];
    prog_t pg = {.serial=970011};
    serial_put(pg.serial, program);
    NvShader *a = shader(f_cas, "0a00000000000001", 1, rw1), *b = shader(f_bump, "0a00000000000002", 1, rw1), *c = shader(f_copy, "0a00000000000003", 2, cp);
    p_dispatch two = {.x=2, .y=1, .z=1}, one = {.x=1, .y=1, .z=1}, five = {.x=5, .y=1, .z=1};

    // 1. an aligned address: no copy, and the list is as the kernel wrote it
    begin(); S.cprog = &pg; program->sh[5] = a; bind(0, (uint64_t)mem + 0x100, N); dispatch(&two); finish();
    CHECK(right(list - 1, 1000, 63) == 63, "at an aligned address the list is as the kernel wrote it");
    CHECK(g_sh_in_n == 0 && g_sh_out_n == 0, "an aligned binding gets no copy");

    // 2. 2 mod 4 with the copies off: the GPU's own result, printed (it is the GPU's to have, not checked)
    memset(m, 0, 2 * page);
    begin(); S.cprog = &pg; bind(0, (uint64_t)mem + LIST, N); g_sh_mode = 0; dispatch(&two); finish(); g_sh_mode = 1;
    printf("bound at 2 mod 4 without the copy: %d of 64 indices where they belong; the first eight entries:", right(list, 1000, 64));
    for (int i = 0; i < 8; i++) printf(" %u", list[i]);
    printf("\n");

    // 3. with the copy: as at an aligned address, and only the bound range is written
    memset(m, 0, 2 * page);
    m[LIST - 2] = 0xEF; m[LIST - 1] = 0xBE;   // the 16-bit word before the list
    uint64_t in0 = g_sh_in_n, out0 = g_sh_out_n;
    begin(); S.cprog = &pg; bind(0, (uint64_t)mem + LIST, N); dispatch(&two); finish();
    CHECK(right(list, 1000, 63) == 63, "a binding at 2 mod 4 gives the list the kernel wrote");
    CHECK(list[63] == 0xBEEF, "the 16-bit word before the address is read as it is");
    int outside = 0;
    for (uint64_t i = 0; i < LIST; i++) if (m[i] != (i == LIST - 2 ? 0xEF : i == LIST - 1 ? 0xBE : 0)) outside++;
    for (uint64_t i = LIST + N; i < LIST + N + 512; i++) if (m[i]) outside++;
    CHECK(outside == 0, "the bytes before the address and after its range are as they were");
    CHECK(g_sh_in_n == in0 + 1 && g_sh_out_n == out0 + 1, "one copy before the dispatch, one back after it");

    // 4. a second kernel of the same encoder appends through the same binding: to what the first wrote
    begin(); S.cprog = &pg; bind(0, (uint64_t)mem + LIST, N); dispatch(&two); program->sh[5] = b; dispatch(&one); finish();
    CHECK(right(list, 1001, 32) == 32, "the second kernel read the first one's entries through its own copy");
    CHECK(right(list + 32, 1032, 31) == 31 && list[63] == 0xBEEF, "and the entries it left alone are the first kernel's");

    // 5. a later kernel reads the range through an aligned address that contains it (132 threads: one byte each)
    begin(); S.cprog = &pg; program->sh[5] = a; bind(0, (uint64_t)mem + LIST, N); dispatch(&two);
    bind(0, (uint64_t)mem + 0x100, 132); bind(1, (uint64_t)mem + END, 132); program->sh[5] = c; dispatch(&five); finish();
    const uint16_t *copied = (const uint16_t *)(m + END + 2);
    CHECK(right(copied, 1000, 63) == 63 && copied[63] == 0xBEEF, "a kernel reading the range through another address sees the first kernel's list");

    // 6. while the copy waits, encoders that are not its own end: a render encoder's on another thread (the present pass's, ended on the display link's) and another command buffer's
    //    on the submit thread (an upload batch's). Neither writes the copy back nor clears the state; its own encoder's end does. Before the gate in m4_end, the first of these wrote the
    //    copy into the render encoder, where a buffer copy is not a method: the exception ended this test, as it ended DOOM (2016) at 60 fps in half of the runs
    memset(m, 0, 2 * page);
    m[LIST - 2] = 0xEF; m[LIST - 1] = 0xBE;
    in0 = g_sh_in_n; out0 = g_sh_out_n;
    begin(); S.cprog = &pg; program->sh[5] = a; bind(0, (uint64_t)mem + LIST, N); dispatch(&two);
    id own = g_sh_e;
    CHECK(g_sh_n == 1 && g_sh_out_n == out0 && own != nil, "after the dispatch its copy waits for its encoder's end");
    __block int ended = 0;
    dispatch_sync(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        @autoreleasepool {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
            td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModePrivate;
            MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
            rp.colorAttachments[0].texture = [g_dev newTextureWithDescriptor:td];
            rp.colorAttachments[0].loadAction = MTLLoadActionDontCare; rp.colorAttachments[0].storeAction = MTLStoreActionDontCare;
            id<MTL4CommandBuffer> cb = [g_dev newCommandBuffer];
            [cb beginCommandBufferWithAllocator:[g_dev newCommandAllocator]];
            id<MTL4RenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
            fprintf(stderr, "the other thread's render encoder: %s; a buffer copy is %sa method of it\n", class_getName([en class]),
                    [en respondsToSelector:@selector(copyFromBuffer:sourceOffset:toBuffer:destinationOffset:size:)] ? "" : "not ");
            m4_end(en);
            ended = 1;
        }
    });
    CHECK(ended == 1, "a render encoder of another thread ends while the copy waits");
    CHECK(g_sh_n == 1 && g_sh_out_n == out0 && g_sh_e == own, "and has not written the copy back or cleared the state");
    id<MTL4CommandBuffer> other = [g_dev newCommandBuffer];
    [other beginCommandBufferWithAllocator:[g_dev newCommandAllocator]];
    m4_end([other computeCommandEncoder]);
    CHECK(g_sh_n == 1 && g_sh_out_n == out0 && g_sh_e == own, "an encoder of another command buffer ends on the submit thread: the copy still waits");
    finish();
    CHECK(right(list, 1000, 63) == 63 && list[63] == 0xBEEF, "the copy goes back at its own encoder's end: the list is as the kernel wrote it");
    CHECK(g_sh_in_n == in0 + 1 && g_sh_out_n == out0 + 1 && g_sh_n == 0 && g_sh_e == nil, "one copy before the dispatch, one back after it");

    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
    printf("t_sbuf_unaligned: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
