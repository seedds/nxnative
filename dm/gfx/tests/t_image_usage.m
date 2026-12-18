// RegisterImage on a COMPRESSIBLE-only render texture: first use adds image usage, keeps the open pass's clear and every mip, and updates sampled aliases.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
// The count texels of a square R16F level into out: zero first, so a level of another size or a failed readback fails the caller's pixel checks rather than leaving words unset
static void read_level(id<MTLTexture> texture, unsigned level, uint16_t *out, size_t count) {
    memset(out, 0, count * 2);
    NSUInteger n = texture.width >> level;
    if (n * n != count) { CHECK(0, "readback level has the expected size"); return; }
    id<MTLBuffer> readback = [g_dev newBufferWithLength:n * n * 2 options:MTLResourceStorageModeShared];
    if (!readback) { CHECK(0, "readback buffer allocated"); return; }
    id<MTLCommandBuffer> command = q_cb(); id<MTLBlitCommandEncoder> copy = [command blitCommandEncoder];
    [copy copyFromTexture:texture sourceSlice:0 sourceLevel:level sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(n,n,1)
                toBuffer:readback destinationOffset:0 destinationBytesPerRow:n * 2 destinationBytesPerImage:n * n * 2];
    [copy endEncoding]; [command commit]; [command waitUntilCompleted];
    CHECK(command.status == MTLCommandBufferStatusCompleted, "readback completed");
    memcpy(out, readback.contents, count * 2);
}
static void image_case(int explicit_image) { @autoreleasepool {
    tex_t texture = {.magic=MAGIC('T','E','X',0), .serial=99501 + 10 * explicit_image, .off=(uint64_t)explicit_image << 20};
    texture.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_R16F, .flags=NVN_TEXTURE_FLAGS_COMPRESSIBLE,
                            .width=8, .height=8, .depth=1, .levels=2, .samples=1};
    nvn_tex_layout(&texture.d, &texture.L); mtl_tex_init(&texture);
    tex_t alias = texture; alias.serial++; mtl_tex_init(&alias);
    id<MTLTexture> old = tex_mtl(&texture);
    CHECK(old && !(old.usage & MTLTextureUsageShaderWrite), "ordinary render target keeps its original usage");
    CHECK(tex_mtl(&alias) == old, "another serial shares the original backing");
    // Seed the smaller mip before the production render pass clears level 0.
    id<MTLCommandBuffer> seed = q_cb(); MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = old; rp.colorAttachments[0].level = 1; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore; rp.colorAttachments[0].clearColor = MTLClearColorMake(0.75,0,0,1);
    [[seed renderCommandEncoderWithDescriptor:rp] endEncoding]; [seed commit]; [seed waitUntilCompleted];
    CHECK(seed.status == MTLCommandBufferStatusCompleted, "smaller mip seeded");
    mtl_reg_tex(601, &alias, NULL);
    os_unfair_lock_lock(&g_rmu); CHECK(tex_by_id(601) == old, "sampled descriptor caches the old backing"); os_unfair_lock_unlock(&g_rmu);
    mtl_sub_begin(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &texture;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.5,0,0,1);
    CHECK(rp_begin() != nil && g_enc != nil, "production render pass is open before image registration");
    view_t mip = {.set_levels=1, .base_level=1, .nlevels=1};
    if (explicit_image) mtl_reg_image(602, &texture, &mip); else mtl_reg_tex(602, &texture, &mip);
    CHECK(texture.d.flags == NVN_TEXTURE_FLAGS_COMPRESSIBLE, "image registration leaves the guest texture flags alone");
    NvProg *program = [NvProg new]; NvShader *shader = [NvShader new]; program->sh[5] = shader;
    shader->rf.nb = 1; shader->rf.b[0] = (nvn_rbind){.kind=NVN_RB_IMG, .dtt=MTLTextureType2D, .dpf=NVN_DPF_FLOAT, .reg=0};
    S.img[5][0] = 602; image_prepare(program, 0x20);
    os_unfair_lock_lock(&g_rmu); uint64_t read_rid; int read_real;
    id<MTLTexture> read_only = img_binding(602, &shader->rf.b[0], &read_rid, &read_real);
    CHECK(read_real && read_only && !(read_only.usage & MTLTextureUsageShaderWrite), "load-only image accepts a read-only texture");
    CHECK(tex_mtl(&texture) == old && g_enc != nil, "load-only image does not upgrade storage or end the render pass");
    os_unfair_lock_unlock(&g_rmu);
    shader->rf.b[0].rw = 1; program->c_img = 0; image_prepare(program, 0x20);   // c_img: image_prepare caches the program's written image slots; a real program's shaders never change
    CHECK(!g_enc, "image preparation ends the previous render pass before copying it");
    id<MTLTexture> upgraded = tex_mtl(&texture);
    CHECK(upgraded != old && (upgraded.usage & MTLTextureUsageShaderWrite), "explicit image use upgrades only its backing");
    CHECK(tex_mtl(&alias) == upgraded, "sampled alias follows the upgraded backing");
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> sampled = tex_by_id(601); uint64_t rid; int real;
    id<MTLTexture> image = img_binding(602, &shader->rf.b[0], &rid, &real);
    CHECK(sampled == upgraded, "cached sampled descriptor follows the replacement");
    CHECK(real && image.width == 4 && image.parentRelativeLevel == 1 && (image.usage & MTLTextureUsageShaderWrite), "image descriptor keeps its mip range and writable backing");
    CHECK(rid == image.gpuResourceID._impl, "image argument names the real view");
    os_unfair_lock_unlock(&g_rmu);
    mtl_sub_commit(); mtl_drain();
    uint16_t pixels[64]; read_level(upgraded, 0, pixels, 64);
    int same = 1; for (int i = 0; i < 64; i++) same &= pixels[i] == 0x3800; CHECK(same, "upgrade preserves the clear from the pass it ended");
    read_level(upgraded, 1, pixels, 16); same = 1; for (int i = 0; i < 16; i++) same &= pixels[i] == 0x3a00; CHECK(same, "upgrade preserves the other mip");
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nkernel void put(texture2d<float, access::write> t [[texture(0)]]) { t.write(float4(0.25),uint2(1,1)); }\n" options:nil error:&error];
    id<MTLComputePipelineState> pipeline = [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"put"] error:&error];
    CHECK(pipeline != nil, "image writer compiled");
    id<MTLCommandBuffer> write = q_cb(); id<MTLComputeCommandEncoder> encoder = [write computeCommandEncoder];
    [encoder setComputePipelineState:pipeline]; [encoder setTexture:image atIndex:0];
    [encoder dispatchThreads:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)]; [encoder endEncoding]; [write commit]; [write waitUntilCompleted];
    CHECK(write.status == MTLCommandBufferStatusCompleted, "image write completed");
    read_level(tex_mtl(&alias), 1, pixels, 16); same = 1; for (int i = 0; i < 16; i++) same &= pixels[i] == (i == 5 ? 0x3400 : 0x3a00);
    CHECK(same, "sampled alias sees the image write and untouched pixels");
} }
static void push_image_case(void) { @autoreleasepool {
    // NVN2 push-constant image handle (NVN_RB_IMGQ, c[24] + 0x110): image_prepare upgrades a compressible target,
    // dispatch encodes the handle from S.push[1], and a second OP_PUSH_CONST redirects writes to another image.
    tex_t t0 = {.magic=MAGIC('T','E','X',0), .serial=99601, .off=2ull << 20};
    t0.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_R16F, .flags=NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    nvn_tex_layout(&t0.d, &t0.L); mtl_tex_init(&t0);
    tex_t t1 = t0; t1.serial = 99602; t1.off = 3ull << 20; mtl_tex_init(&t1);
    id<MTLTexture> old0 = tex_mtl(&t0), old1 = tex_mtl(&t1);
    CHECK(old0 && !(old0.usage & MTLTextureUsageShaderWrite), "push image target 0 starts read-only");
    mtl_reg_image(701, &t0, NULL); mtl_reg_image(702, &t1, NULL);
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct Args { texture2d<float, access::write> img [[id(0)]]; };\n"
         "kernel void put_push(constant Args& a [[buffer(0)]]) { a.img.write(float4(0.5), uint2(2, 1)); }\n" options:nil error:&error];
    CHECK(lib != nil, "push image kernel compiled");
    NvShader *cs = [NvShader new]; cs->stage = 5; strcpy(cs->key, "imgq_test");
    cs->fn = [lib newFunctionWithName:@"put_push"];
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = 1; cs->rf.tg[1] = 1; cs->rf.tg[2] = 1;
    cs->rf.nb = 1; cs->rf.bindless = 1;
    cs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_IMGQ, .dtt=MTLTextureType2D, .dpf=NVN_DPF_FLOAT, .off=0x110, .rw=1, .aid=0};
    prog_t pg = {.serial = 99610};
    NvProg *pr = [NvProg new]; pr->sh[5] = cs; serial_put(pg.serial, pr);
    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    S.cprog = &pg;
    _Alignas(p_push_const) uint8_t pc_raw[sizeof(p_push_const) + 8];
    p_push_const *pc = (p_push_const *)pc_raw;
    *pc = (p_push_const){.compute = 1, .offset = 0x110, .size = 8};
    uint64_t h = 701ull; memcpy(pc->data, &h, 8);
    state_op(OP_PUSH_CONST, pc);
    p_dispatch dp = {.x = 1, .y = 1, .z = 1};
    dispatch(&dp);
    CHECK(tex_mtl(&t0) != old0 && (tex_mtl(&t0).usage & MTLTextureUsageShaderWrite), "NVN_RB_IMGQ dispatch upgraded target 0");
    CHECK(tex_mtl(&t1) == old1, "untouched target 1 stayed read-only");
    h = 702ull; memcpy(pc->data, &h, 8); state_op(OP_PUSH_CONST, pc);
    dispatch(&dp);
    CHECK(tex_mtl(&t1) != old1 && (tex_mtl(&t1).usage & MTLTextureUsageShaderWrite), "second OP_PUSH_CONST upgraded target 1");
    mtl_sub_commit(); mtl_drain();
    uint16_t pixels[16];
    read_level(tex_mtl(&t0), 0, pixels, 16);
    CHECK(pixels[1 * 4 + 2] == 0x3800 && pixels[0] == 0, "first NVN_RB_IMGQ dispatch wrote target 0");
    read_level(tex_mtl(&t1), 0, pixels, 16);
    CHECK(pixels[1 * 4 + 2] == 0x3800 && pixels[0] == 0, "second NVN_RB_IMGQ dispatch wrote target 1");
    // Buffer image in NVN_RB_IMGQ must trigger ubd_conflict_textures when its pool overlaps a deferred OP_UPDATE_UB.
    void *bmem = NULL; posix_memalign(&bmem, 16384, 65536); memset(bmem, 0, 65536);
    mtl_pool_add(bmem, 65536);
    tex_t bt = {.magic=MAGIC('T','E','X',0), .serial=99603, .mem=bmem, .off=0};
    bt.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_BUFFER, .format=NVN_FORMAT_R32UI, .width=64, .height=1, .depth=1, .levels=1, .samples=1};
    nvn_tex_layout(&bt.d, &bt.L); mtl_tex_init(&bt);
    mtl_reg_image(703, &bt, NULL);
    mtl_sub_begin(); uint32_t patch_word = 0x12345678u;
    mtl_sub_update(&patch_word, (uint64_t)(uintptr_t)bmem, sizeof patch_word);
    CHECK(g_nubd > 0, "deferred buffer update queued for NVN_RB_IMGQ check");
    h = 702ull; memcpy(pc->data, &h, 8); state_op(OP_PUSH_CONST, pc);
    CHECK(ubd_conflict_textures(cs, 5) == 0, "2D NVN_RB_IMGQ does not conflict with deferred buffer update");
    h = 703ull; memcpy(pc->data, &h, 8); state_op(OP_PUSH_CONST, pc);
    CHECK(ubd_conflict_textures(cs, 5) == 1, "buffer image in NVN_RB_IMGQ conflicts with overlapping deferred update");
    mtl_sub_commit(); mtl_drain();
    mtl_reg_tex(701, NULL, NULL); mtl_reg_tex(702, NULL, NULL); mtl_reg_tex(703, NULL, NULL);
    mtl_tex_release(&bt); mtl_pool_del(bmem); free(bmem);
} }
int main(void) { @autoreleasepool {
    mtl_init(); image_case(0); image_case(1); push_image_case();
    printf("explicit image usage: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
