// DM_NVN_KEYSNAP=<fs key>[:<fmt>[:<count>]]:<dir>: snapshot bound fragment source textures and color attachments of matching draws
// on the replay stream before later draws overwrite the target or release transient sources.
#include "../nvn/nvn_mtl.m"
#include <dirent.h>
#include <unistd.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { uint8_t p[8192]; size_t n; } chain;
static void emit(chain *c, unsigned op, const void *a, size_t n) {
    size_t size = (8 + n + 7) & ~7ull; if (c->n + size > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)size}; memcpy(c->p + c->n, &h, 8);
    if (n) memcpy(c->p + c->n + 8, a, n); c->n += size;
}
static tex_t make_tex(uint64_t serial, uint32_t fmt) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = serial, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static NvShader *make_shader(id<MTLLibrary> lib, NSString *entry, const char *key, int stage, int has_tex, int dpf) {
    NvShader *sh = [NvShader new];
    sh->stage = stage; sh->fn = [lib newFunctionWithName:entry];
    snprintf(sh->key, sizeof sh->key, "%s", key);
    if (has_tex) {
        sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0]; sh->arg_len = sh->ae.encodedLength;
        sh->rf.nb = 1;
        sh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 2, .aid = 0, .dtt = MTLTextureType2D, .dpf = (uint8_t)dpf};
    }
    if (stage == 1) {
        sh->rf.color_known = 1; sh->rf.color_mask = 1;
        sh->rf.fcols_known = 1;
        if (dpf == NVN_DPF_UINT) sh->rf.ucols = 1; else sh->rf.fcols = 1;
    }
    return sh;
}
static int check_raw_u16(const char *path, uint16_t delta) {
    FILE *f = fopen(path, "rb"); if (!f) return 0;
    char header[128], end;
    unsigned long w = 0, h = 0, pf = 0; size_t row = 0;
    uint16_t data[16] = {0};
    int ok = fgets(header, sizeof header, f) && !feof(f) &&
             sscanf(header, "%lu %lu %lu %zu%c", &w, &h, &pf, &row, &end) == 5 && end == '\n' &&
             w == 4 && h == 4 && pf == (unsigned long)MTLPixelFormatR16Uint && row == 8 &&
             fread(data, 1, sizeof data, f) == sizeof data;
    fclose(f);
    if (!ok) return 0;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) {
        uint16_t want = (uint16_t)(0x1020u + (uint16_t)(y * 16 + x) + delta);
        if (data[y * 4 + x] != want) return 0;
    }
    return 1;
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "struct ABF { texture2d<float> t [[id(0)]]; };\n"
        "struct ABU { texture2d<uint> t [[id(0)]]; };\n"
        "vertex float4 vs(uint id [[vertex_id]]) { return float4(id == 1 ? 3.0 : -1.0, id == 2 ? 3.0 : -1.0, 0.0, 1.0); }\n"
        "fragment float4 fs_rgba(float4 p [[position]], constant ABF& ab [[buffer(0)]]) { return ab.t.read(uint2(p.xy), 0); }\n"
        "fragment uint4 fs_u16(float4 p [[position]], constant ABU& ab [[buffer(0)]]) { return ab.t.read(uint2(p.xy), 0) + uint4(1u, 0u, 0u, 0u); }\n"
        "fragment uint4 fs_over(float4 p [[position]]) { return uint4(0x9999u, 0u, 0u, 0u); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "compile test Metal library");
    if (!lib) { fprintf(stderr, "shader error: %s\n", err.localizedDescription.UTF8String); return 1; }

    NvShader *vs = make_shader(lib, @"vs", "ks_vs", 0, 0, NVN_DPF_FLOAT);
    NvProg *p_rgba = [NvProg new]; p_rgba->sh[0] = vs; p_rgba->sh[1] = make_shader(lib, @"fs_rgba", "ks_copy_rgba", 1, 1, NVN_DPF_FLOAT);
    NvProg *p_u16  = [NvProg new]; p_u16->sh[0]  = vs; p_u16->sh[1]  = make_shader(lib, @"fs_u16",  "ks_copy_u16",  1, 1, NVN_DPF_UINT);
    NvProg *p_over = [NvProg new]; p_over->sh[0] = vs; p_over->sh[1] = make_shader(lib, @"fs_over", "ks_overwrite", 1, 0, NVN_DPF_UINT);
    prog_t pg_rgba = {.serial = 991001}, pg_u16 = {.serial = 991002}, pg_over = {.serial = 991003};
    serial_put(pg_rgba.serial, p_rgba); serial_put(pg_u16.serial, p_u16); serial_put(pg_over.serial, p_over);

    tex_t rgba_src = make_tex(701, NVN_FORMAT_RGBA8), rgba_dst = make_tex(702, NVN_FORMAT_RGBA8);
    tex_t u16_src  = make_tex(703, NVN_FORMAT_R16UI), u16_dst  = make_tex(704, NVN_FORMAT_R16UI);
    id<MTLTexture> mt_u16 = tex_mtl(&u16_src);
    CHECK(mt_u16 != nil, "create R16Uint source texture");
    uint16_t src_data[16];
    // The first texel starts with a space byte, which must stay in the payload.
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) src_data[y * 4 + x] = (uint16_t)(0x1020u + (uint16_t)(y * 16 + x));
    id<MTLBuffer> up = [g_dev newBufferWithBytes:src_data length:sizeof src_data options:MTLResourceStorageModeShared];
    id<MTLCommandQueue> q = [g_dev newCommandQueue];
    id<MTLCommandBuffer> ucb = [q commandBuffer];
    id<MTLBlitCommandEncoder> ube = [ucb blitCommandEncoder];
    [ube copyFromBuffer:up sourceOffset:0 sourceBytesPerRow:8 sourceBytesPerImage:32 sourceSize:MTLSizeMake(4, 4, 1) toTexture:mt_u16 destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [ube endEncoding]; [ucb commit]; [ucb waitUntilCompleted];
    CHECK(ucb.status == MTLCommandBufferStatusCompleted, "upload R16Uint source texels");

    mtl_reg_tex(10, &rgba_src, NULL);
    mtl_reg_tex(11, &u16_src, NULL);

    char tmpl[] = "/tmp/dm_t_keysnap_XXXXXX";
    char *dir = mkdtemp(tmpl);
    CHECK(dir != NULL, "create temporary snapshot directory");
    if (!dir) return 1;
    char spec[512]; snprintf(spec, sizeof spec, "ks_copy_:23:1:%s", dir);
    setenv("DM_NVN_KEYSNAP", spec, 1);
    ks_reset();

    chain c = {0};
    p_draw tri = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    // Draw 1: matching key prefix, non-matching format (RGBA8Unorm = 70) -> skipped
    p_set_rt rt1 = {.n = 1}; rt1.color[0] = &rgba_dst;
    p_bind_program bp1 = {.prog = &pg_rgba, .stages = 3};
    p_bind_tex1 bt1 = {.stage = 1, .slot = 2, .h = 10};
    emit(&c, OP_SET_RT, &rt1, sizeof rt1); emit(&c, OP_BIND_PROGRAM, &bp1, sizeof bp1); emit(&c, OP_BIND_TEX1, &bt1, sizeof bt1); emit(&c, OP_DRAW, &tri, sizeof tri);
    // Draw 2: matching key prefix and R16Uint (23) -> captured (count 1)
    p_set_rt rt2 = {.n = 1}; rt2.color[0] = &u16_dst;
    p_bind_program bp2 = {.prog = &pg_u16, .stages = 3};
    p_bind_tex1 bt2 = {.stage = 1, .slot = 2, .h = 11};
    emit(&c, OP_SET_RT, &rt2, sizeof rt2); emit(&c, OP_BIND_PROGRAM, &bp2, sizeof bp2); emit(&c, OP_BIND_TEX1, &bt2, sizeof bt2); emit(&c, OP_DRAW, &tri, sizeof tri);
    // Draw 3: second R16Uint copy draw -> must not capture (count 1 exhausted)
    emit(&c, OP_DRAW, &tri, sizeof tri);
    // Draw 4: overwrites u16_dst in the same submission after the snapshot
    p_bind_program bp3 = {.prog = &pg_over, .stages = 3};
    emit(&c, OP_BIND_PROGRAM, &bp3, sizeof bp3); emit(&c, OP_DRAW, &tri, sizeof tri);
    emit(&c, OP_END, NULL, 0);

    state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_begin(); mtl_exec(c.p); mtl_sub_commit(); mtl_drain();
    CHECK(!mtl_last_commit_error(), "submission completes with no GPU error");

    // Verify Draw 3 really overwrote u16_dst in live memory (so the snapshot was taken before it)
    id<MTLTexture> mt_dst = tex_mtl(&u16_dst);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:32 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> rcb = [q commandBuffer]; id<MTLBlitCommandEncoder> rbe = [rcb blitCommandEncoder];
    [rbe copyFromTexture:mt_dst sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(4, 4, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:8 destinationBytesPerImage:32];
    [rbe endEncoding]; [rcb commit]; [rcb waitUntilCompleted];
    const uint16_t *live = (const uint16_t *)rb.contents;
    int over_ok = 1; for (int i = 0; i < 16; i++) over_ok &= live[i] == 0x9999u;
    CHECK(over_ok, "later draw overwrote live R16Uint attachment after snapshot");

    // Inspect written .raw files
    DIR *d = opendir(dir);
    CHECK(d != NULL, "open snapshot directory");
    int nfiles = 0, got_src = 0, got_att = 0, bad_file = 0;
    if (d) {
        struct dirent *de;
        while ((de = readdir(d))) {
            if (de->d_name[0] == '.') continue;
            nfiles++;
            char path[1024]; snprintf(path, sizeof path, "%s/%s", dir, de->d_name);
            if (strstr(de->d_name, "ks0_") && strstr(de->d_name, "_src_r2_ser703_fmt23.raw")) got_src += check_raw_u16(path, 0);
            else if (strstr(de->d_name, "ks0_") && strstr(de->d_name, "_att0_ser704_fmt23.raw")) got_att += check_raw_u16(path, 1);
            else bad_file++;
            unlink(path);
        }
        closedir(d);
    }
    rmdir(dir);
    CHECK(nfiles == 2, "exactly two raw files written (one source, one attachment)");
    CHECK(got_src == 1, "source raw file matches uploaded R16Uint texels");
    CHECK(got_att == 1, "attachment raw file matches Draw 2 output (before overwrite)");
    CHECK(bad_file == 0, "no files written for RGBA8 draw or exhausted count");
    printf("t_keysnap: %s (%d/%d checks, enc_thread=%s)\n", failed ? "FAILED" : "ok", checks - failed, checks, getenv("DM_NVN_ENC_THREAD") ?: "0");
    return failed != 0;
} }
