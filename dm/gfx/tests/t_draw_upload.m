// Successive indexed draws upload different vertices and indices to the same guest buffers. Small copies inside a pass reach the uniform buffers and the textures over them.
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static uint8_t commands[8192] __attribute__((aligned(8)));
static size_t used;
static void record(uint32_t op, const void *data, size_t n) {
    op_hdr header = {op, (uint32_t)((8 + n + 7) & ~(size_t)7)};
    assert(used + header.size <= sizeof commands);
    memcpy(commands + used, &header, 8);
    if (n) memcpy(commands + used + 8, data, n);
    used += header.size;
}
static void copy(uint64_t src, uint64_t dst, uint64_t n) {
    record(OP_COPY_B2B, (uint64_t[]){src, dst, n}, 24);
}

static tex_t texture(pool_t *pool, int off, int id, uint32_t texel) {   // 32x32 RGBA8, 4 KB of one color
    tex_t t = {.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = 730 + (uint64_t)id};
    t.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=32, .height=32, .depth=1, .levels=1, .samples=1};
    nvn_tex_layout(&t.d, &t.L); assert(t.L.size == 4096);
    t.pool = pool; t.off = off; t.mem = pool->mem + off;
    memset_pattern4(t.mem, &texel, 4096);
    mtl_reg_tex(id, &t, NULL);
    return t;
}
static void targets(const tex_t *t) { p_set_rt rt = {.n = 1, .color = {t}}; record(OP_SET_RT, &rt, sizeof rt); }
static void sample(const prog_t *prog, int id, int x) {   // draws texture id over two columns of the target
    record(OP_BIND_PROGRAM, &(p_bind_program){.prog=prog, .stages=3}, sizeof(p_bind_program));
    record(OP_BIND_TEX1, &(p_bind_tex1){.stage=1, .slot=2, .h=(uint64_t)id}, sizeof(p_bind_tex1));
    record(OP_SCISSOR, &(p_scissor){x,0,2,2}, sizeof(p_scissor));
    record(OP_DRAW, &(p_draw){.prim=4, .count=3}, sizeof(p_draw));
}
static void finish(void) {
    record(OP_END, NULL, 0); mtl_exec(commands); used = 0;
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
}
// A small copy inside a pass waits in the update ring until a segment cut (sub_cut) commits its command buffer,
// so any texture upload over its destination (same pass, later pass, or behind a cut) sees the new bytes.
// Unrelated texture uploads do not split the pass or land the ring, and ordinary inline uniform updates stay deferred across cuts.
static void copies_over_textures(const tex_t *target, id<MTLTexture> out, NvShader *vs) {
    enum { OLD = 0xff0000ffu, NEW = 0xff00ff00u, SIZE = 1 << 20 };
    uint8_t *mem = mmap(NULL, SIZE, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    assert(mem != MAP_FAILED); mtl_pool_add(mem, SIZE); nvn_dirty_add_range(mem, SIZE);
    static pool_t pool; pool = (pool_t){.magic = MAGIC('P','O','O','L'), .mem = mem, .size = SIZE, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct A { texture2d<float> t [[id(0)]]; };\n"
         "fragment float4 f(constant A &a [[buffer(0)]]) { return a.t.read(uint2(0)); }" options:nil error:nil];
    assert(lib);
    NvShader *fs = [NvShader new]; NvProg *pr = [NvProg new];
    fs->fn = [lib newFunctionWithName:@"f"]; fs->stage = 1; fs->rf.color_known = fs->rf.color_mask = 1;
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 2, .dtt = MTLTextureType2D};
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    pr->sh[0] = vs; pr->sh[1] = fs;
    prog_t prog = {.magic = MAGIC('P','R','O','G'), .serial = 724}; serial_put(prog.serial, pr);
    tex_t other = *target; other.serial = 725; other.off = 1 << 30;
    id<MTLTexture> made = [g_dev newTextureWithDescriptor:tex_desc(&other, 0)]; assert(made);
    res_add(made); mtl_tex_init(&other); serial_put(other.serial, made);
    uint64_t src = (uintptr_t)mem + 0xf0000, ubo = src + 8192; uint32_t color = NEW, px[8];
    memset_pattern4((void *)src, &color, 4096);
    tex_t t[7]; for (int i = 0; i < 7; i++) t[i] = texture(&pool, i << 16, 10 + i, OLD);

    enum { SAME_PASS, LATER_PASS, BEHIND_CUT, LANDED_BEHIND_CUT, CASES };
    static const char *const names[] = {"the same pass", "a later pass", "a later pass behind a cut", "a later pass, landed behind a cut"};
    int bad = 0; used = 0;
    for (int k = 0; k < CASES; k++) {
        uint64_t passes = g_stat_pass, landed = g_gp_ubd, cuts = g_b2b_cuts;
        mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
        targets(target); sample(&prog, 10 + k, 0);
        if (k >= BEHIND_CUT) {   // a buffer-to-texture copy cuts at the next target change
            p_copy_b2t b2t = {.src = src, .tex = &other, .r = {0,0,0,4,2,1}}; record(OP_COPY_B2T, &b2t, sizeof b2t);
            sample(&prog, 10 + k, 0);
        }
        copy(src, (uintptr_t)t[k].mem, 4096);
        if (k != SAME_PASS) { targets(&other); sample(&prog, 15, 0); targets(target); }
        if (k == LANDED_BEHIND_CUT) copy(src, ubo, 256);   // made outside a pass
        sample(&prog, 10 + k, 2);
        finish();
        [out getBytes:px bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
        uint32_t before = px[0], after = px[2];
        passes = g_stat_pass - passes; landed = g_gp_ubd - landed; cuts = g_b2b_cuts - cuts;
        mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
        targets(target); sample(&prog, 10 + k, 0); finish();
        [out getBytes:px bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
        printf("t_draw_upload texture, copy read in %s: %08x then %08x, next submission %08x, passes=%llu landed=%llu b2b_cuts=%llu\n",
               names[k], before, after, px[0], (unsigned long long)passes, (unsigned long long)landed, (unsigned long long)cuts);
        bad += before != OLD || after != NEW || px[0] != NEW || landed != 1 || (k >= BEHIND_CUT && cuts != 0);
    }
    assert(!bad);

    // A copy to other memory waits through the first upload of an unrelated texture (no pass ends),
    // and lands with the segment when a later cut commits it.
    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    copy(src, (uintptr_t)t[6].mem, 4096);
    targets(target); sample(&prog, 15, 0);
    copy(src, ubo, 256);
    uint64_t passes = g_stat_pass, cuts = g_b2b_cuts, landed = g_gp_ubd;
    sample(&prog, 14, 0);
    record(OP_END, NULL, 0); mtl_exec(commands); used = 0;
    assert(g_stat_pass - passes == 1 && g_b2b_cuts == cuts && g_nubd == 1 && g_ubd_has_copy == 1 && g_gp_ubd == landed);
    sample(&prog, 16, 2);
    record(OP_END, NULL, 0); mtl_exec(commands); used = 0;
    assert(g_stat_pass - passes == 2 && g_b2b_cuts == cuts + 1 && g_nubd == 0 && g_ubd_has_copy == 0 && g_gp_ubd == landed + 1);
    finish();
    [out getBytes:px bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
    assert(px[0] == OLD && px[2] == NEW && g_gp_ubd == landed + 1 && !memcmp((void *)ubo, (void *)src, 256));

    // Ordinary inline uniform updates (OP_UPDATE_UB, not sub_copy_defer_ub) stay deferred across sub_cut when lazy.
    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    targets(target); sample(&prog, 15, 0);
    p_copy_b2t b2t = {.src = src, .tex = &other, .r = {0,0,0,4,2,1}}; record(OP_COPY_B2T, &b2t, sizeof b2t);
    sample(&prog, 15, 0);
    struct { uint64_t dst, n; uint32_t v; } upd = {ubo, 4, 0x12345678u};
    record(OP_UPDATE_UB, &upd, 2 * sizeof(uint64_t) + 4);
    landed = g_gp_ubd;
    targets(&other); sample(&prog, 15, 0);
    record(OP_END, NULL, 0); mtl_exec(commands); used = 0;
    if (ubd_lazy()) assert(g_nubd == 1 && g_ubd_has_copy == 0 && g_gp_ubd == landed);
    else assert(g_nubd == 0 && g_ubd_has_copy == 0 && g_gp_ubd == landed + 1);
    finish();
    assert(*(uint32_t *)ubo == 0x12345678u && g_gp_ubd == landed + 1);
}

int main(void) { @autoreleasepool {
    mtl_init(); mtl_pc_claim();
    uint8_t *mem = mmap(NULL, 65536, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    assert(mem != MAP_FAILED); mtl_pool_add(mem, 65536);
    uint64_t base = (uintptr_t)mem, vb = base + 8192, ib = base + 16384;
    float first[] = {0, 0, 0, 0.5f, 0.5f, 0.5f}, second[] = {1, 1, 1, 0, 0, 0};
    uint16_t high[] = {3, 4, 5}, low[] = {0, 1, 2};
    memcpy(mem, first, sizeof first); memcpy(mem + 64, second, sizeof second);
    memcpy(mem + 128, high, sizeof high); memcpy(mem + 192, low, sizeof low);

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct In { float red [[attribute(0)]]; }; struct Out { float4 p [[position]]; float red; };\n"
         "vertex Out v(In in [[stage_in]], uint id [[vertex_id]]) { uint i=id%3; "
         "return {float4(float2((i<<1)&2, i&2)*2-1, 0, 1), in.red}; }\n"
         "fragment float4 f(Out in [[stage_in]]) { return float4(in.red,0,0,1); }" options:nil error:&err];
    assert(lib);
    NvShader *vs = [NvShader new], *fs = [NvShader new]; NvProg *pr = [NvProg new];
    vs->fn = [lib newFunctionWithName:@"v"]; fs->fn = [lib newFunctionWithName:@"f"]; fs->stage = 1;
    vs->rf.nv = 1; vs->rf.v[0].ct = NVN_CT_FLOAT; memset(vs->rf.v[0].sh, 0xff, sizeof vs->rf.v[0].sh);
    fs->rf.color_known = fs->rf.color_mask = 1;
    pr->sh[0] = vs; pr->sh[1] = fs;
    prog_t prog = {.magic = MAGIC('P','R','O','G'), .serial = 721}; serial_put(prog.serial, pr);
    tex_t target = {.magic = MAGIC('T','E','X',0), .serial = 722};
    target.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=4, .height=2, .depth=1, .levels=1, .samples=1};
    MTLTextureDescriptor *desc = tex_desc(&target, 0); desc.storageMode = MTLStorageModeShared;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:desc]; assert(tex);
    res_add(tex); mtl_tex_init(&target); serial_put(target.serial, tex);
    mtl_sub_begin(); state_reset();
    R.rt.n = R.has_rt = 1; R.rt.color[0] = &target; R.clear_c[0] = 1;
    state_bind_program(&(p_bind_program){.prog=&prog, .stages=3});
    state_bind_vattr(&(p_bind_vattr){.n=1, .st={0x0a}});
    state_bind_vstream(&(p_bind_vstream){.n=1, .st={{.stride=4}}});
    state_bind_vbuf1(&(p_bind_vbuf1){.addr=vb, .size=4096});
    p_draw_idx draw = {.prim=4, .itype=1, .count=3, .instances=1, .ibuf=ib};
    record(OP_DRAW_IDX, &draw, sizeof draw); // establish the pass and both guest bindings
    copy(base, vb, sizeof first); copy(base+128, ib, sizeof high);
    record(OP_SCISSOR, &(p_scissor){0,0,2,2}, sizeof(p_scissor));
    record(OP_DRAW_IDX, &draw, sizeof draw);
    copy(base+64, vb, sizeof second); copy(base+192, ib, sizeof low);
    record(OP_SCISSOR, &(p_scissor){2,0,2,2}, sizeof(p_scissor));
    record(OP_DRAW_IDX, &draw, sizeof draw);
    copy(vb, base+32768, sizeof second); // a dependent GPU read must see the final copy
    record(OP_END, NULL, 0);
    uint64_t before = g_stat_pass;
    mtl_exec(commands);
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
    uint8_t pixels[32]; [tex getBytes:pixels bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
    assert(pixels[0] == 128 && pixels[12] == 255);
    assert(!memcmp((void *)vb, mem + 64, sizeof second) && !memcmp((void *)ib, low, sizeof low));
    assert(!memcmp(mem + 32768, mem + 64, sizeof second) && S.vbuf[0].address == vb && S.vbuf[0].size == 4096);
    printf("t_draw_upload: pixels %u/%u, render passes %llu\n", pixels[0], pixels[12], (unsigned long long)(g_stat_pass-before));
    if (g_stat_pass - before != 1) return 1;

    // GPU-produced source bytes must land before a later copy feeds the vertex stage.
    used = 0; before = g_stat_pass;
    mtl_sub_begin();
    copy(base, base+1024, sizeof first);
    record(OP_DRAW_IDX, &draw, sizeof draw);
    copy(base+1024, vb, sizeof first);
    record(OP_DRAW_IDX, &draw, sizeof draw);
    record(OP_END, NULL, 0); mtl_exec(commands);
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
    [tex getBytes:pixels bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
    assert(g_stat_pass - before == 2 && pixels[12] == 0 && !memcmp((void *)vb, mem, sizeof first));

    // The older bytes outside a partial overwrite still participate in the draw.
    // An inline update of its source follows the copy in guest order.
    used = 0; before = g_stat_pass;
    mtl_sub_begin();
    record(OP_DRAW_IDX, &draw, sizeof draw);
    copy(base+64, vb, sizeof second);
    copy(base, vb, sizeof(float));
    record(OP_DRAW_IDX, &draw, sizeof draw);
    struct { uint64_t dst, n; float value; } update = {base, sizeof(float), 0.25f};
    copy(base, ib, sizeof(float));
    record(OP_UPDATE_UB, &update, 2*sizeof(uint64_t) + sizeof(float));
    record(OP_END, NULL, 0); mtl_exec(commands);
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
    assert(g_stat_pass - before == 2 && *(float *)vb == 0 && ((float *)vb)[1] == 1);
    assert(*(float *)ib == 0 && *(float *)mem == 0.25f);

    // Small CPU-clean CopyBufferToBuffer into a uniform buffer inside an open pass
    // defers through ubd without splitting the render pass, while a GPU-written source still splits.
    id<MTLLibrary> ulib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct A { constant float4 *u [[id(0)]]; };\n"
         "vertex float4 uv(uint id [[vertex_id]]) { uint i=id%3; return float4(float2((i<<1)&2, i&2)*2-1, 0, 1); }\n"
         "fragment float4 uf(constant A &a [[buffer(0)]]) { return *a.u; }" options:nil error:&err];
    assert(ulib);
    NvShader *uvs = [NvShader new], *ufs = [NvShader new]; NvProg *upr = [NvProg new];
    uvs->fn = [ulib newFunctionWithName:@"uv"]; ufs->fn = [ulib newFunctionWithName:@"uf"]; ufs->stage = 1;
    ufs->rf.nb = 1; ufs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 1, .aid = 0, .fixw = 4};
    ufs->rf.color_known = ufs->rf.color_mask = 1;
    ufs->ae = [ufs->fn newArgumentEncoderWithBufferIndex:0]; ufs->arg_len = ufs->ae.encodedLength;
    upr->sh[0] = uvs; upr->sh[1] = ufs;
    prog_t uprog = {.magic = MAGIC('P','R','O','G'), .serial = 723}; serial_put(uprog.serial, upr);
    uint64_t ubo = base + 24576, st1 = base + 25600, st2 = base + 26624;
    float c1[4] = {0.25f, 0.5f, 0.75f, 1.0f}, c2[4] = {1.0f, 0.25f, 0.0f, 1.0f};
    memcpy((void *)st1, c1, sizeof c1); memcpy((void *)st2, c2, sizeof c2);
    memset((void *)ubo, 0, 256);
    used = 0; before = g_stat_pass;
    mtl_sub_begin();
    R.rt.n = R.has_rt = 1; R.rt.color[0] = &target; R.clear_c[0] = 1;
    state_bind_program(&(p_bind_program){.prog=&uprog, .stages=3});
    p_bind_buf ubind = {.stage = 1, .index = 1, .addr = ubo, .size = 256};
    state_bind_ubo(&ubind);
    p_draw udraw = {.prim = 4, .first = 0, .count = 3};
    record(OP_SCISSOR, &(p_scissor){0,0,2,2}, sizeof(p_scissor));
    record(OP_DRAW, &udraw, sizeof udraw); // open pass with zeroed ubo
    copy(st1, ubo, 256);
    record(OP_DRAW, &udraw, sizeof udraw); // left half sees c1 via deferred copy
    copy(st2, ubo, 256);
    record(OP_SCISSOR, &(p_scissor){2,0,2,2}, sizeof(p_scissor));
    record(OP_DRAW, &udraw, sizeof udraw); // right half sees c2 via deferred copy
    record(OP_END, NULL, 0); mtl_exec(commands);
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
    [tex getBytes:pixels bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
    printf("t_draw_upload ubd: left=(%u,%u,%u) right=(%u,%u,%u) passes=%llu\n",
           pixels[0], pixels[1], pixels[2], pixels[8], pixels[9], pixels[10], (unsigned long long)(g_stat_pass - before));
    assert(g_stat_pass - before == 1);
    assert(pixels[0] == 64 && pixels[1] == 128 && pixels[2] == 191);
    assert(pixels[8] == 255 && pixels[9] == 64 && pixels[10] == 0);
    assert(!memcmp((const void *)ubo, (const void *)st2, sizeof c2));
    // GPU-written source (via earlier copy) must NOT defer as CPU-clean: pass splits.
    uint64_t gpu_src = base + 27648;
    used = 0; before = g_stat_pass;
    mtl_sub_begin();
    copy(st1, gpu_src, 256);
    record(OP_SCISSOR, &(p_scissor){0,0,4,2}, sizeof(p_scissor));
    record(OP_DRAW, &udraw, sizeof udraw);
    copy(gpu_src, ubo, 256);
    record(OP_DRAW, &udraw, sizeof udraw);
    record(OP_END, NULL, 0); mtl_exec(commands);
    assert(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error());
    [tex getBytes:pixels bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,2) mipmapLevel:0];
    assert(g_stat_pass - before == 2 && pixels[0] == 64 && pixels[1] == 128 && pixels[2] == 191);
    copies_over_textures(&target, tex, uvs);
    return 0;
} }
