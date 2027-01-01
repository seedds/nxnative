#include "../vk/hle_vk.m"
#include <assert.h>

int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }
int dm_opmode(void) { return 1; }

static const uint32_t W = 16, H = 16;
static VkCommandPool g_pool;

static VkCommandBuffer begin_cb(void) {
    VkCommandBuffer cb;
    VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = g_pool, .commandBufferCount = 1};
    assert(h_vkAllocateCommandBuffers(&g_device, &ai, &cb) == VK_SUCCESS);
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    assert(h_vkBeginCommandBuffer(cb, &bi) == VK_SUCCESS);
    return cb;
}

static VkBuffer make_buf(const void *data, VkDeviceSize size, VkBufferUsageFlags usage) {
    VkBuffer b;
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = usage};
    assert(h_vkCreateBuffer(&g_device, &bi, NULL, &b) == VK_SUCCESS);
    VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = size < 256 ? 256 : size, .memoryTypeIndex = 1};
    VkDeviceMemory m;
    assert(h_vkAllocateMemory(&g_device, &ai, NULL, &m) == VK_SUCCESS);
    assert(h_vkBindBufferMemory(&g_device, b, m, 0) == VK_SUCCESS);
    if (data) {
        void *p = NULL;
        assert(h_vkMapMemory(&g_device, m, 0, size, 0, &p) == VK_SUCCESS);
        memcpy(p, data, size);
        h_vkUnmapMemory(&g_device, m);
    }
    return b;
}

static void free_buf(VkBuffer b) {
    VkDeviceMemory m = b->mem;
    h_vkDestroyBuffer(&g_device, b, NULL);
    h_vkFreeMemory(&g_device, m, NULL);
}

static void check_table_parse(void) {
    const char *tsv =
        "# test\n"
        "0000000000000001\tvert:g:32,20,0=4\t\t/v.spv\n"
        "0000000000000002\tgeom:1,3,4,2,1\tp:0.0=0\t/g.spv\n"
        "0000000000000003\tvert:32,0123456789abcdef;g:32,20,0=4\t\t/vt.spv\n"
        "0000000000000004\tgeom:4,3,4,2,1\t\t/bad_in.spv\n"
        "0000000000000005\tvert:g:18,20\t\t/bad_stride.spv\n";
    FILE *f = tmpfile();
    assert(f);
    fwrite(tsv, 1, strlen(tsv), f);
    assert(fseek(f, 0, SEEK_SET) == 0);
    sh_read_table(f);
    fclose(f);

    const shinfo *v = sh_find("0000000000000001");
    assert(v && v->geom_vtx.stride == 32 && v->geom_vtx.pos_desc == 20 && v->geom_vtx.loc_desc[0] == 4 && v->geom_vtx.loc_desc[1] == 0);
    const shinfo *g = sh_find("0000000000000002");
    assert(g && g->geom_in == 1 && g->geom_out_prim == 3 && g->geom_max_v == 4 && g->geom_max_p == 2 && g->geom_inv == 1 && g->nres == 1 && g->res[0].kind == 'p');
    const shinfo *vt = sh_find("0000000000000003");
    assert(vt && vt->tess_input.stride == 32 && vt->geom_vtx.stride == 32 && vt->geom_vtx.pos_desc == 20);
    assert(!sh_find("0000000000000004"));
    assert(!sh_find("0000000000000005"));
    free(g_sh); g_sh = NULL; g_nsh = 0;
}

static id<MTLBuffer> run_and_readback(VkCommandBuffer cb, VkImage im) {
    assert(h_vkEndCommandBuffer(cb) == VK_SUCCESS);
    subq_t sq = {0};
    rs_t rs = {.cb = [g_q commandBuffer], .sq = &sq};
    replay(&rs, cb);
    NSUInteger row = W * sizeof(uint32_t);
    id<MTLBuffer> out = [g_dev newBufferWithLength:row * H options:MTLResourceStorageModeShared];
    assert(out);
    id<MTLBlitCommandEncoder> be = [rs.cb blitCommandEncoder];
    [be copyFromTexture:im->tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
              sourceSize:MTLSizeMake(W, H, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:0];
    [be endEncoding]; [rs.cb commit]; [rs.cb waitUntilCompleted];
    assert(rs.cb.status == MTLCommandBufferStatusCompleted);
    h_vkFreeCommandBuffers(&g_device, g_pool, 1, &cb);
    return out;
}

// An occlusion query adds up the samples of all its draws. A geometry-shader or tessellated draw ends the render encoder for its compute step and resumes the pass in a new one, which takes
// a place of its own in the submit's visibility buffer, so vkQueueSubmit has to make that buffer large enough (count_ops): the samples of an encoder without a place are lost.
typedef struct {
    const char *what; VkPipeline pipe; const float *pc; uint32_t verts, first; int indexed;
    int draws, empty;      // the draws in the query, and how many of them, the first ones, cover no pixel
    int passes, secondary; // the draws are spread over so many render passes, and recorded in a secondary command buffer
    uint32_t each;         // the samples of a draw that is seen
} query_case;
static void query_draws(VkCommandBuffer cb, const query_case *q, VkPipelineLayout pl, VkBuffer vb, VkBuffer ib, int from, int to) {
    static const float none[4]; VkDeviceSize off = 0;
    h_vkCmdBindVertexBuffers(cb, 0, 1, &vb, &off); h_vkCmdBindIndexBuffer(cb, ib, 0, VK_INDEX_TYPE_UINT16);
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, q->pipe);
    for (int i = from; i < to; i++) {
        h_vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_GEOMETRY_BIT, 0, 16, i < q->empty ? none : q->pc);
        if (q->indexed) h_vkCmdDrawIndexed(cb, q->verts, 1, 0, (int32_t)q->first, 0); else h_vkCmdDraw(cb, q->verts, 1, q->first, 0);
    }
}
static int check_query(const query_case *q, const VkRenderPassBeginInfo *rbi, VkPipelineLayout pl, VkBuffer vb, VkBuffer ib) {
    VkQueryPool pool; VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 1};
    assert(h_vkCreateQueryPool(&g_device, &qi, NULL, &pool) == VK_SUCCESS);
    VkCommandBuffer cb = begin_cb(), sec = q->secondary ? begin_cb() : NULL;
    if (sec) {   // query and draws in the secondary: the query must not span vkCmdExecuteCommands (no inheritedQueries)
        h_vkCmdBeginQuery(sec, pool, 0, VK_QUERY_CONTROL_PRECISE_BIT); query_draws(sec, q, pl, vb, ib, 0, q->draws); h_vkCmdEndQuery(sec, pool, 0);
        assert(h_vkEndCommandBuffer(sec) == VK_SUCCESS);
    }
    h_vkCmdResetQueryPool(cb, pool, 0, 1);
    if (!sec) h_vkCmdBeginQuery(cb, pool, 0, VK_QUERY_CONTROL_PRECISE_BIT);
    for (int i = 0; i < q->passes; i++) {
        h_vkCmdBeginRenderPass(cb, rbi, sec ? VK_SUBPASS_CONTENTS_SECONDARY_COMMAND_BUFFERS : VK_SUBPASS_CONTENTS_INLINE);
        if (sec) h_vkCmdExecuteCommands(cb, 1, &sec);
        else query_draws(cb, q, pl, vb, ib, q->draws * i / q->passes, q->draws * (i + 1) / q->passes);
        h_vkCmdEndRenderPass(cb);
    }
    if (!sec) h_vkCmdEndQuery(cb, pool, 0);
    assert(h_vkEndCommandBuffer(cb) == VK_SUCCESS);
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    assert(h_vkQueueSubmit(&g_queue, 1, &si, VK_NULL_HANDLE) == VK_SUCCESS && h_vkQueueWaitIdle(&g_queue) == VK_SUCCESS);
    uint64_t got = ~0ull, want = (uint64_t)(q->draws - q->empty) * q->each;
    assert(h_vkGetQueryPoolResults(&g_device, pool, 0, 1, sizeof got, &got, sizeof got, VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT) == VK_SUCCESS);
    h_vkDestroyQueryPool(&g_device, pool, NULL); h_vkFreeCommandBuffers(&g_device, g_pool, 1, &cb); if (sec) h_vkFreeCommandBuffers(&g_device, g_pool, 1, &sec);
    fprintf(stderr, "%s  query over %d %s: %llu samples, want %llu\n", got == want ? "ok  " : "FAIL", q->draws, q->what, (unsigned long long)got, (unsigned long long)want);
    return got == want;
}

// End-to-end GPU test of lowered point-to-quad and line-to-quad geometry mesh pipelines.
static void check_gpu_geometry_draws(void) {
    NSString *msl =
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct VIn { float4 pos [[attribute(0)]]; float4 col [[attribute(1)]]; };\n"
        "struct VOut { float4 col; float4 gl_Position; };\n"
        "struct PC { float2 half_ext; };\n"
        "struct Params { uint prim_count, verts_per_inst, prims_per_inst, topology, vtx_stride, pos_desc; uint loc_desc[32]; };\n"
        "struct MOut { float4 gl_Position [[position]]; float4 col [[user(locn0)]]; };\n"
        "using MeshT = mesh<MOut, void, 4, 2, topology::triangle>;\n"
        "vertex MOut vk_1111111111111111(VIn in [[stage_in]]) { return {float4(in.pos.x, -in.pos.y, in.pos.z, in.pos.w), in.col}; }\n"
        "kernel void vk_1111111111111111_tv(VIn in [[stage_in]], uint3 gid [[thread_position_in_grid]], uint3 gsz [[grid_size]], device VOut *out [[buffer(28)]]) {\n"
        "  device VOut &o = out[gid.y * gsz.x + gid.x]; o.col = in.col; o.gl_Position = in.pos;\n"
        "}\n"
        "static float4 load_v4(const device uint *words, uint base, uint desc) {\n"
        "  uint off = desc >> 4, nw = desc & 15;\n"
        "  float4 r(0.0);\n"
        "  if (0 < nw) r.x = as_type<float>(words[base + off + 0]);\n"
        "  if (1 < nw) r.y = as_type<float>(words[base + off + 1]);\n"
        "  if (2 < nw) r.z = as_type<float>(words[base + off + 2]);\n"
        "  if (3 < nw) r.w = as_type<float>(words[base + off + 3]);\n"
        "  return r;\n"
        "}\n"
        // Point -> 4-vertex quad with push-constant half extent; also reads missing loc 1 to verify zero-safe guard.
        "[[mesh]] void vk_2222222222222222(constant PC &pc [[buffer(0)]], const device uint *inw [[buffer(28)]], const device Params &gp [[buffer(29)]], uint3 wg [[threadgroup_position_in_grid]], MeshT m) {\n"
        "  if (wg.x >= gp.prim_count) { m.set_primitive_count(0); return; }\n"
        "  uint base = wg.x * gp.vtx_stride;\n"
        "  float4 p = load_v4(inw, base, gp.pos_desc);\n"
        "  float4 c = load_v4(inw, base, gp.loc_desc[0]) + load_v4(inw, base, gp.loc_desc[1]);\n"
        "  float2 h = pc.half_ext;\n"
        "  float4 v[4] = { p + float4(-h.x,-h.y,0,0), p + float4(-h.x,h.y,0,0), p + float4(h.x,-h.y,0,0), p + float4(h.x,h.y,0,0) };\n"
        "  m.set_primitive_count(2);\n"
        "  for (uint i = 0; i < 4; i++) { v[i].y = -v[i].y; m.set_vertex(i, {v[i], c}); }\n"
        "  m.set_index(0,0); m.set_index(1,1); m.set_index(2,2);\n"
        "  m.set_index(3,2); m.set_index(4,1); m.set_index(5,3);\n"
        "}\n"
        // Line -> 4-vertex horizontal/vertical band (handles both line list and line strip).
        "[[mesh]] void vk_3333333333333333(constant PC &pc [[buffer(0)]], const device uint *inw [[buffer(28)]], const device Params &gp [[buffer(29)]], uint3 wg [[threadgroup_position_in_grid]], MeshT m) {\n"
        "  if (wg.x >= gp.prim_count) { m.set_primitive_count(0); return; }\n"
        "  uint inst = wg.x / gp.prims_per_inst, pid = wg.x % gp.prims_per_inst;\n"
        "  uint vi0 = inst * gp.verts_per_inst + (gp.topology == 2 ? pid : pid * 2);\n"
        "  uint vi1 = vi0 + 1;\n"
        "  float4 p0 = load_v4(inw, vi0 * gp.vtx_stride, gp.pos_desc);\n"
        "  float4 p1 = load_v4(inw, vi1 * gp.vtx_stride, gp.pos_desc);\n"
        "  float4 c0 = load_v4(inw, vi0 * gp.vtx_stride, gp.loc_desc[0]);\n"
        "  float4 c1 = load_v4(inw, vi1 * gp.vtx_stride, gp.loc_desc[0]);\n"
        "  float2 h = pc.half_ext;\n"
        "  float4 v[4] = { p0 + float4(0,-h.y,0,0), p0 + float4(0,h.y,0,0), p1 + float4(0,-h.y,0,0), p1 + float4(0,h.y,0,0) };\n"
        "  float4 cs[4] = { c0, c0, c1, c1 };\n"
        "  m.set_primitive_count(2);\n"
        "  for (uint i = 0; i < 4; i++) { v[i].y = -v[i].y; m.set_vertex(i, {v[i], cs[i]}); }\n"
        "  m.set_index(0,0); m.set_index(1,1); m.set_index(2,2);\n"
        "  m.set_index(3,2); m.set_index(4,1); m.set_index(5,3);\n"
        "}\n"
        "fragment float4 vk_4444444444444444(MOut in [[stage_in]]) { return in.col; }\n"
        // Four control points passed through, one quad per patch.
        "kernel void vk_5555555555555555(const device VOut *in [[buffer(22)]], device VOut *out [[buffer(28)]], device MTLQuadTessellationFactorsHalf *f [[buffer(26)]],\n"
        "                                uint patch [[threadgroup_position_in_grid]], uint i [[thread_index_in_threadgroup]]) {\n"
        "  out[patch * 4 + i] = in[patch * 4 + i];\n"
        "  if (!i) { for (uint e = 0; e < 4; e++) f[patch].edgeTessellationFactor[e] = 1; f[patch].insideTessellationFactor[0] = f[patch].insideTessellationFactor[1] = 1; }\n"
        "}\n"
        "[[patch(quad, 4)]] vertex MOut vk_6666666666666666_te4(float2 uv [[position_in_patch]], uint patch [[patch_id]], const device VOut *cp [[buffer(22)]]) {\n"
        "  const device VOut *c = cp + patch * 4; float4 p = mix(mix(c[0].gl_Position, c[1].gl_Position, uv.x), mix(c[2].gl_Position, c[3].gl_Position, uv.x), uv.y);\n"
        "  return {float4(p.x, -p.y, p.z, p.w), c[0].col};\n"
        "}\n";

    NSError *err = nil;
    MTLCompileOptions *opts = [MTLCompileOptions new];
    opts.languageVersion = MTLLanguageVersion3_0;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:msl options:opts error:&err];
    assert(lib && !err);
    g_lib = lib;

    const char *tsv =
        "1111111111111111\tvert:32,0123456789abcdef;g:32,68,0=4\t\t/v.spv\n"
        "2222222222222222\tgeom:1,3,4,2,1\tp:0.0=0\t/gp.spv\n"
        "3333333333333333\tgeom:2,3,4,2,1\tp:0.0=0\t/gl.spv\n"
        "4444444444444444\tfrag\t\t/f.spv\n"
        "5555555555555555\ttesc:4,4,1,1,32,0123456789abcdef,32,0123456789abcdef,0,0000000000000000\t\t/tc.spv\n"
        "6666666666666666\ttese:4,32,0123456789abcdef,0,0000000000000000\t\t/te.spv\n";
    FILE *f = tmpfile();
    assert(f);
    fwrite(tsv, 1, strlen(tsv), f);
    assert(fseek(f, 0, SEEK_SET) == 0);
    sh_read_table(f);
    fclose(f);

    struct VkShaderModule_T vs = {.si = sh_find("1111111111111111"), .fn = [lib newFunctionWithName:@"vk_1111111111111111"]};
    struct VkShaderModule_T gp = {.si = sh_find("2222222222222222"), .fn = [lib newFunctionWithName:@"vk_2222222222222222"]};
    struct VkShaderModule_T gl = {.si = sh_find("3333333333333333"), .fn = [lib newFunctionWithName:@"vk_3333333333333333"]};
    struct VkShaderModule_T fs = {.si = sh_find("4444444444444444"), .fn = [lib newFunctionWithName:@"vk_4444444444444444"]};
    memcpy(vs.key, "1111111111111111", 17);
    memcpy(gp.key, "2222222222222222", 17);
    memcpy(gl.key, "3333333333333333", 17);
    memcpy(fs.key, "4444444444444444", 17);
    struct VkShaderModule_T tc = {.key = "5555555555555555", .si = sh_find("5555555555555555"), .fn = [lib newFunctionWithName:@"vk_5555555555555555"]};
    struct VkShaderModule_T te = {.key = "6666666666666666", .si = sh_find("6666666666666666")};

    VkImage im;
    VkImageCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {W, H, 1}, .mipLevels = 1, .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT, .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT};
    assert(h_vkCreateImage(&g_device, &ici, NULL, &im) == VK_SUCCESS);

    struct VkImageView_T iv = {.tex = im->tex};
    struct VkRenderPass_T rp = {.natt = 1, .ncol = 1, .depth = -1, .col = {0}, .res = {-1},
        .att = {{.fmt = VK_FORMAT_R8G8B8A8_UNORM, .load = VK_ATTACHMENT_LOAD_OP_CLEAR, .store = VK_ATTACHMENT_STORE_OP_STORE}}};
    struct VkFramebuffer_T fb = {.w = W, .h = H, .layers = 1, .n = 1, .v = {&iv}};
    struct VkPipelineLayout_T pl = {.pc_size = 16};

    VkVertexInputAttributeDescription attrs[2] = {
        {0, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 0},
        {1, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 16},
    };
    VkVertexInputBindingDescription bind = {0, 32, VK_VERTEX_INPUT_RATE_VERTEX};
    VkPipelineVertexInputStateCreateInfo vi = {.vertexBindingDescriptionCount = 1, .pVertexBindingDescriptions = &bind,
        .vertexAttributeDescriptionCount = 2, .pVertexAttributeDescriptions = attrs};
    VkViewport vp = {0, 0, (float)W, (float)H, 0, 1};
    VkRect2D sc = {{0, 0}, {W, H}};
    VkPipelineViewportStateCreateInfo vps = {.viewportCount = 1, .pViewports = &vp, .scissorCount = 1, .pScissors = &sc};
    VkPipelineRasterizationStateCreateInfo rs = {.cullMode = VK_CULL_MODE_NONE, .frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE};
    VkPipelineColorBlendAttachmentState ba = {.colorWriteMask = 0xF};
    VkPipelineColorBlendStateCreateInfo cb_st = {.attachmentCount = 1, .pAttachments = &ba};

    // 1. Point-to-quad pipeline (POINT_LIST, non-indexed)
    VkPipelineShaderStageCreateInfo pt_stages[3] = {
        {.stage = VK_SHADER_STAGE_VERTEX_BIT, .module = &vs},
        {.stage = VK_SHADER_STAGE_GEOMETRY_BIT, .module = &gp},
        {.stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = &fs},
    };
    VkPipelineInputAssemblyStateCreateInfo pt_ia = {.topology = VK_PRIMITIVE_TOPOLOGY_POINT_LIST};
    VkGraphicsPipelineCreateInfo pt_gi = {.stageCount = 3, .pStages = pt_stages, .pVertexInputState = &vi,
        .pInputAssemblyState = &pt_ia, .pViewportState = &vps, .pRasterizationState = &rs,
        .pColorBlendState = &cb_st, .layout = &pl, .renderPass = &rp};
    VkPipeline pt_pipe = pipe_make(&pt_gi);
    assert(pt_pipe && pt_pipe->pso && pt_pipe->geom);

    // 2. Line-to-quad pipeline (LINE_LIST, indexed with vertexOffset)
    VkPipelineShaderStageCreateInfo ln_stages[3] = {
        {.stage = VK_SHADER_STAGE_VERTEX_BIT, .module = &vs},
        {.stage = VK_SHADER_STAGE_GEOMETRY_BIT, .module = &gl},
        {.stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = &fs},
    };
    VkPipelineInputAssemblyStateCreateInfo ln_ia = {.topology = VK_PRIMITIVE_TOPOLOGY_LINE_LIST};
    VkGraphicsPipelineCreateInfo ln_gi = {.stageCount = 3, .pStages = ln_stages, .pVertexInputState = &vi,
        .pInputAssemblyState = &ln_ia, .pViewportState = &vps, .pRasterizationState = &rs,
        .pColorBlendState = &cb_st, .layout = &pl, .renderPass = &rp};
    VkPipeline ln_pipe = pipe_make(&ln_gi);
    assert(ln_pipe && ln_pipe->pso && ln_pipe->geom);

    // 3. Tessellated quad patches (PATCH_LIST of 4 control points, non-indexed)
    VkPipelineShaderStageCreateInfo ts_stages[4] = {
        {.stage = VK_SHADER_STAGE_VERTEX_BIT, .module = &vs},
        {.stage = VK_SHADER_STAGE_TESSELLATION_CONTROL_BIT, .module = &tc},
        {.stage = VK_SHADER_STAGE_TESSELLATION_EVALUATION_BIT, .module = &te},
        {.stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = &fs},
    };
    VkPipelineInputAssemblyStateCreateInfo ts_ia = {.topology = VK_PRIMITIVE_TOPOLOGY_PATCH_LIST};
    VkPipelineTessellationStateCreateInfo ts_st = {.patchControlPoints = 4};
    VkGraphicsPipelineCreateInfo ts_gi = {.stageCount = 4, .pStages = ts_stages, .pVertexInputState = &vi,
        .pInputAssemblyState = &ts_ia, .pTessellationState = &ts_st, .pViewportState = &vps, .pRasterizationState = &rs,
        .pColorBlendState = &cb_st, .layout = &pl, .renderPass = &rp};
    VkPipeline ts_pipe = pipe_make(&ts_gi);
    assert(ts_pipe && ts_pipe->pso && ts_pipe->input_points == 4);

    // Vertices: [0] = center point (red); [1] = dummy; [2..3] = horizontal line near bottom (green, y = -0.5)
    float verts[8][8] = {
        { 0.0f,  0.5f, 0.0f, 1.0f,  1.0f, 0.0f, 0.0f, 1.0f},  // top-center red point (NDC y=+0.5 -> Vulkan y=4)
        { 0.0f,  0.0f, 0.0f, 1.0f,  0.0f, 0.0f, 0.0f, 1.0f},  // padding for vertexOffset=1
        {-0.5f, -0.5f, 0.0f, 1.0f,  0.0f, 1.0f, 0.0f, 1.0f},  // line start (NDC y=-0.5 -> y=12)
        { 0.5f, -0.5f, 0.0f, 1.0f,  0.0f, 1.0f, 0.0f, 1.0f},  // line end
        {-0.5f, -0.5f, 0.0f, 1.0f,  0.0f, 0.0f, 1.0f, 1.0f},  // [4..7]: the patch, 8x8 pixels
        { 0.5f, -0.5f, 0.0f, 1.0f,  0.0f, 0.0f, 1.0f, 1.0f},
        {-0.5f,  0.5f, 0.0f, 1.0f,  0.0f, 0.0f, 1.0f, 1.0f},
        { 0.5f,  0.5f, 0.0f, 1.0f,  0.0f, 0.0f, 1.0f, 1.0f},
    };
    uint16_t indices[2] = {1, 2};  // + vertexOffset 1 => vertices 2 and 3
    VkDrawIndirectCommand pt_ind = {1, 1, 0, 0};
    VkDrawIndexedIndirectCommand ln_ind = {2, 1, 0, 1, 0};
    VkBuffer vb = make_buf(verts, sizeof verts, VK_BUFFER_USAGE_VERTEX_BUFFER_BIT);
    VkBuffer ib = make_buf(indices, sizeof indices, VK_BUFFER_USAGE_INDEX_BUFFER_BIT);
    VkBuffer pt_ind_buf = make_buf(&pt_ind, sizeof pt_ind, VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT);
    VkBuffer ln_ind_buf = make_buf(&ln_ind, sizeof ln_ind, VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT);

    // Unsupported indirect geometry draws must skip cleanly without binding the mesh pipeline for primitive draws.
    VkClearValue clear = {.color = {.float32 = {0, 0, 0, 1}}};
    VkRenderPassBeginInfo rbi = {.renderPass = &rp, .framebuffer = &fb, .renderArea = {{0, 0}, {W, H}}, .clearValueCount = 1, .pClearValues = &clear};
    VkDeviceSize off0 = 0;
    float pt_pc[4] = {0.25f, 0.25f, 0, 0};
    float ln_pc[4] = {0.0f, 0.25f, 0, 0};

    uint64_t draws_before = g_n_draw;
    VkCommandBuffer ind_cmd = begin_cb();
    h_vkCmdBeginRenderPass(ind_cmd, &rbi, VK_SUBPASS_CONTENTS_INLINE);
    h_vkCmdBindVertexBuffers(ind_cmd, 0, 1, &vb, &off0);
    h_vkCmdBindPipeline(ind_cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pt_pipe);
    h_vkCmdPushConstants(ind_cmd, &pl, VK_SHADER_STAGE_GEOMETRY_BIT, 0, 16, pt_pc);
    h_vkCmdDrawIndirect(ind_cmd, pt_ind_buf, 0, 0, sizeof pt_ind);
    h_vkCmdDrawIndirect(ind_cmd, pt_ind_buf, 0, 1, sizeof pt_ind);
    h_vkCmdBindPipeline(ind_cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, ln_pipe);
    h_vkCmdBindIndexBuffer(ind_cmd, ib, 0, VK_INDEX_TYPE_UINT16);
    h_vkCmdPushConstants(ind_cmd, &pl, VK_SHADER_STAGE_GEOMETRY_BIT, 0, 16, ln_pc);
    h_vkCmdDrawIndexedIndirect(ind_cmd, ln_ind_buf, 0, 1, sizeof ln_ind);
    h_vkCmdEndRenderPass(ind_cmd);
    id<MTLBuffer> ind_out = run_and_readback(ind_cmd, im);
    assert(g_n_draw == draws_before);
    const uint32_t *ind_px = ind_out.contents;
    for (uint32_t i = 0; i < W * H; i++) assert(ind_px[i] == 0xff000000);

    VkCommandBuffer cmd = begin_cb();
    h_vkCmdBeginRenderPass(cmd, &rbi, VK_SUBPASS_CONTENTS_INLINE);

    h_vkCmdBindVertexBuffers(cmd, 0, 1, &vb, &off0);
    // Point quad at (x=8, y=4): half_ext = (0.25, 0.25) -> covers 4x4 pixels x=[6..9], y=[2..5]
    h_vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pt_pipe);
    h_vkCmdPushConstants(cmd, &pl, VK_SHADER_STAGE_GEOMETRY_BIT, 0, 16, pt_pc);
    h_vkCmdDraw(cmd, 1, 1, 0, 0);
    h_vkCmdDrawIndirect(cmd, pt_ind_buf, 0, 1, sizeof pt_ind);

    // Horizontal line band at y=12, x=[4..11]: half_ext.y = 0.25 -> covers 4 rows y=[10..13], x=[4..11]
    h_vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, ln_pipe);
    h_vkCmdBindIndexBuffer(cmd, ib, 0, VK_INDEX_TYPE_UINT16);
    h_vkCmdPushConstants(cmd, &pl, VK_SHADER_STAGE_GEOMETRY_BIT, 0, 16, ln_pc);
    h_vkCmdDrawIndexed(cmd, 2, 1, 0, 1, 0);
    h_vkCmdDrawIndexedIndirect(cmd, ln_ind_buf, 0, 1, sizeof ln_ind);

    h_vkCmdEndRenderPass(cmd);
    id<MTLBuffer> out = run_and_readback(cmd, im);
    assert(g_n_draw == draws_before + 2);
    const uint32_t *px = out.contents;

    // Verify expanded point quad (red 0xff0000ff) spans multiple pixels around (8,4)
    int red_count = 0, green_count = 0;
    for (uint32_t y = 0; y < H; y++) for (uint32_t x = 0; x < W; x++) {
        uint32_t p = px[y * W + x];
        if (p == 0xff0000ff) red_count++;
        else if (p == 0xff00ff00) green_count++;
        else if (p != 0xff000000) {
            fprintf(stderr, "unexpected pixel (%u,%u) = %#010x\n", x, y, p);
            assert(p == 0xff000000);
        }
    }
    assert(px[0] == 0xff000000);                // corner untouched
    assert(px[11 * W + 7] == 0xff0000ff);       // inside 4x4 red point quad (Vulkan NDC y=+0.5 -> bottom half y=[10..13])
    assert(px[12 * W + 8] == 0xff0000ff);
    assert(red_count == 16);                    // exact 4x4 expanded point
    assert(px[3 * W + 6] == 0xff00ff00);        // inside 8x4 green line quad (Vulkan NDC y=-0.5 -> top half y=[2..5])
    assert(px[4 * W + 9] == 0xff00ff00);
    assert(green_count == 32);                  // exact 8x4 expanded line

    const query_case queries[] = {
        {"geometry draw", pt_pipe, pt_pc, 1, 0, 0, 1, 0, 1, 0, 16},
        {"geometry draws", pt_pipe, pt_pc, 1, 0, 0, 2, 0, 1, 0, 16},
        {"geometry draws", pt_pipe, pt_pc, 1, 0, 0, 64, 0, 1, 0, 16},
        {"geometry draws, only the last one seen", pt_pipe, pt_pc, 1, 0, 0, 8, 7, 1, 0, 16},
        {"indexed geometry draws", ln_pipe, ln_pc, 2, 1, 1, 8, 0, 1, 0, 32},
        {"geometry draws in two passes", pt_pipe, pt_pc, 1, 0, 0, 8, 0, 2, 0, 16},
        {"geometry draws in a secondary command buffer", pt_pipe, pt_pc, 1, 0, 0, 8, 0, 1, 1, 16},
        {"tessellated draws", ts_pipe, pt_pc, 4, 4, 0, 8, 0, 1, 0, 64},
    };
    int bad = 0;
    for (size_t i = 0; i < sizeof queries / sizeof *queries; i++) bad += !check_query(&queries[i], &rbi, &pl, vb, ib);
    assert(!bad);   // every query counts all its draws

    // A pre-query split inside the pass (copy before vkCmdBeginQuery) followed by geometry draws inside the query:
    // vkCmdBeginQuery resumes the pass before activating the query, so the pre-query copy consumes no visibility slot.
    {
        VkQueryPool qpool; VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 1};
        assert(h_vkCreateQueryPool(&g_device, &qi, NULL, &qpool) == VK_SUCCESS);
        VkCommandBuffer qcb = begin_cb();
        h_vkCmdResetQueryPool(qcb, qpool, 0, 1);
        h_vkCmdBeginRenderPass(qcb, &rbi, VK_SUBPASS_CONTENTS_INLINE);
        VkBufferCopy cpy = {0, 0, 16};
        h_vkCmdCopyBuffer(qcb, vb, pt_ind_buf, 1, &cpy);
        h_vkCmdBeginQuery(qcb, qpool, 0, VK_QUERY_CONTROL_PRECISE_BIT);
        query_draws(qcb, &queries[1], &pl, vb, ib, 0, 2);
        h_vkCmdEndQuery(qcb, qpool, 0);
        h_vkCmdEndRenderPass(qcb);
        assert(h_vkEndCommandBuffer(qcb) == VK_SUCCESS);
        VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &qcb};
        assert(h_vkQueueSubmit(&g_queue, 1, &si, VK_NULL_HANDLE) == VK_SUCCESS && h_vkQueueWaitIdle(&g_queue) == VK_SUCCESS);
        uint64_t got = ~0ull;
        assert(h_vkGetQueryPoolResults(&g_device, qpool, 0, 1, sizeof got, &got, sizeof got, VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT) == VK_SUCCESS);
        assert(got == 32);
        h_vkDestroyQueryPool(&g_device, qpool, NULL);
        h_vkFreeCommandBuffers(&g_device, g_pool, 1, &qcb);
    }

    h_vkDestroyPipeline(&g_device, pt_pipe, NULL);
    h_vkDestroyPipeline(&g_device, ln_pipe, NULL);
    h_vkDestroyPipeline(&g_device, ts_pipe, NULL);
    free_buf(vb); free_buf(ib); free_buf(pt_ind_buf); free_buf(ln_ind_buf);
    h_vkDestroyImage(&g_device, im, NULL);
    g_lib = nil;
    free(g_sh); g_sh = NULL; g_nsh = 0;
}

static void check_count_ops(void) {
    VkQueryPool pool; VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 2};
    assert(h_vkCreateQueryPool(&g_device, &qi, NULL, &pool) == VK_SUCCESS);

    // Draws outside C_QBEGIN..C_QEND must not inflate nsplit; only commands inside an active query count.
    VkCommandBuffer sec = begin_cb();
    for (int i = 0; i < 10; i++) h_vkCmdDraw(sec, 3, 1, 0, 0);
    h_vkCmdBeginQuery(sec, pool, 1, 0);
    h_vkCmdDrawIndexed(sec, 3, 1, 0, 0, 0);
    h_vkCmdDraw(sec, 3, 1, 0, 0);
    h_vkCmdEndQuery(sec, pool, 1);
    for (int i = 0; i < 10; i++) h_vkCmdDraw(sec, 3, 1, 0, 0);
    assert(h_vkEndCommandBuffer(sec) == VK_SUCCESS);

    VkCommandBuffer cb = begin_cb();
    for (int i = 0; i < 50; i++) h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdBeginQuery(cb, pool, 0, 0);
    h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdDrawIndexed(cb, 3, 1, 0, 0, 0);
    h_vkCmdEndQuery(cb, pool, 0);
    for (int i = 0; i < 50; i++) h_vkCmdDrawIndexed(cb, 3, 1, 0, 0, 0);
    h_vkCmdExecuteCommands(cb, 1, &sec);
    assert(h_vkEndCommandBuffer(cb) == VK_SUCCESS);

    uint32_t cap = 0, nsplit = 0, nts = 0; int in_q = 0;
    count_ops(cb, &cap, &nsplit, &nts, &in_q, 0);
    assert(cap == 2 && nsplit == 4 && nts == 0 && in_q == 0);

    // A query spanning vkCmdExecuteCommands keeps in_q active across the secondary buffer.
    VkCommandBuffer sec2 = begin_cb();
    h_vkCmdDraw(sec2, 3, 1, 0, 0);
    h_vkCmdDrawIndexed(sec2, 3, 1, 0, 0, 0);
    assert(h_vkEndCommandBuffer(sec2) == VK_SUCCESS);
    VkCommandBuffer cb2 = begin_cb();
    h_vkCmdBeginQuery(cb2, pool, 0, 0);
    h_vkCmdExecuteCommands(cb2, 1, &sec2);
    h_vkCmdEndQuery(cb2, pool, 0);
    assert(h_vkEndCommandBuffer(cb2) == VK_SUCCESS);
    cap = nsplit = nts = 0; in_q = 0;
    count_ops(cb2, &cap, &nsplit, &nts, &in_q, 0);
    assert(cap == 1 && nsplit == 3 && in_q == 0);   // C_EXEC + 2 draws inside secondary

    h_vkFreeCommandBuffers(&g_device, g_pool, 1, &cb);
    h_vkFreeCommandBuffers(&g_device, g_pool, 1, &sec);
    h_vkFreeCommandBuffers(&g_device, g_pool, 1, &cb2);
    h_vkFreeCommandBuffers(&g_device, g_pool, 1, &sec2);
    h_vkDestroyQueryPool(&g_device, pool, NULL);
}

int main(void) {
    dev_init();
    VkCommandPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    assert(h_vkCreateCommandPool(&g_device, &pci, NULL, &g_pool) == VK_SUCCESS);
    check_table_parse();
    check_count_ops();
    check_gpu_geometry_draws();
    h_vkDestroyCommandPool(&g_device, g_pool, NULL);
    printf("t_vk_geom: PASS\n");
    return 0;
}
