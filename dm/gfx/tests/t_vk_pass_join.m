// Consecutive Vulkan render passes on the same attachments, each loading what the one before stored, are drawn in one Metal render encoder (join_rp). Kingdom Hearts II draws
// each effect as a pass of its own: one draw on the full-screen multisampled colour and depth, 100 to 300 times a frame. With an encoder each, a tile GPU loads and stores both
// targets every time. The first case is that frame, with its GPU time; the others are passes that must read, or must not touch, what an earlier one drew.
// Every case checks its pixels and the number of render encoders. --off runs them with DM_VK_PASS_JOIN=0: an encoder per pass, and the same pixels
#include "../vk/hle_vk.m"
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }
int dm_opmode(void) { return 1; }
static int checks, fails, off;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)
enum { W = 64, H = 64, STEP = 16 };   // each fs_add pass adds STEP to red

static VkDevice dev; static VkCommandPool pool; static VkDescriptorPool dpool; static VkDeviceMemory memory; static VkDeviceSize mem_top;
static id<MTLLibrary> lib;
static VkImage new_img(VkFormat fmt, uint32_t w, uint32_t h, uint32_t layers, VkSampleCountFlagBits samples, VkImageUsageFlags usage) {
    VkImageCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = fmt, .extent = {w, h, 1}, .mipLevels = 1, .arrayLayers = layers,
                            .samples = samples, .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = usage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT};
    VkImage im = NULL; h_vkCreateImage(dev, &ci, NULL, &im); if (!im) { printf("image not created\n"); abort(); } return im;
}
static VkImage new_color(uint32_t layers) { return new_img(VK_FORMAT_R8G8B8A8_UNORM, W, H, layers, VK_SAMPLE_COUNT_1_BIT, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT); }
static VkImageView new_view(VkImage im, VkImageAspectFlags aspect, uint32_t layer) {
    VkImageViewCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = im->fmt, .subresourceRange = {aspect, 0, 1, layer, 1}};
    VkImageView v = NULL; h_vkCreateImageView(dev, &ci, NULL, &v); return v;
}
static VkRenderPass new_pass(VkAttachmentLoadOp load, VkFormat depth, VkSampleCountFlagBits samples) {
    const VkAttachmentDescription ad = {0, VK_FORMAT_R8G8B8A8_UNORM, samples, load, VK_ATTACHMENT_STORE_OP_STORE, load, VK_ATTACHMENT_STORE_OP_STORE, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL};
    VkAttachmentDescription at[2] = {ad, ad}; at[1].format = depth;
    VkAttachmentReference cr = {0, VK_IMAGE_LAYOUT_GENERAL}, dr = {1, VK_IMAGE_LAYOUT_GENERAL};
    VkSubpassDescription sp = {.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .colorAttachmentCount = 1, .pColorAttachments = &cr, .pDepthStencilAttachment = depth ? &dr : NULL};
    VkRenderPassCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = depth ? 2 : 1, .pAttachments = at, .subpassCount = 1, .pSubpasses = &sp};
    VkRenderPass rp = NULL; h_vkCreateRenderPass(dev, &ci, NULL, &rp); return rp;
}
static VkFramebuffer new_fb(VkRenderPass rp, VkImageView color, VkImageView depth, uint32_t w, uint32_t h) {
    VkImageView v[2] = {color, depth};
    VkFramebufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO, .renderPass = rp, .attachmentCount = depth ? 2 : 1, .pAttachments = v, .width = w, .height = h, .layers = 1};
    VkFramebuffer fb = NULL; h_vkCreateFramebuffer(dev, &ci, NULL, &fb); return fb;
}
static VkBuffer new_buf(VkDeviceSize size) {
    VkBufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VkBuffer b = NULL; h_vkCreateBuffer(dev, &ci, NULL, &b); h_vkBindBufferMemory(dev, b, memory, mem_top); mem_top += (size + 255) & ~(VkDeviceSize)255; return b;
}
static uint8_t *bytes(VkBuffer b) { return (uint8_t *)mem_buf(b->mem).contents + b->off; }
// A pipeline built here, not through the shader table: a full-screen triangle and the fragment function named; res: what it takes from set 0, whose layout is dsl
static VkPipeline new_pipe(NSString *fs, int blend, int samples, MTLPixelFormat depth, const shinfo *si, VkDescriptorSetLayout dsl, VkPipelineLayout *layout) {
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; NSError *err = nil;
    pd.vertexFunction = [lib newFunctionWithName:@"vs_tri"]; pd.fragmentFunction = [lib newFunctionWithName:fs]; pd.rasterSampleCount = (NSUInteger)samples;
    MTLRenderPipelineColorAttachmentDescriptor *ca = pd.colorAttachments[0]; ca.pixelFormat = MTLPixelFormatRGBA8Unorm; ca.blendingEnabled = blend != 0;
    ca.destinationRGBBlendFactor = ca.destinationAlphaBlendFactor = blend ? MTLBlendFactorOne : MTLBlendFactorZero;
    pd.depthAttachmentPixelFormat = pd.stencilAttachmentPixelFormat = depth;
    VkPipeline p = zalloc(sizeof *p); p->pso = [g_dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if (!p->pso) { printf("test pipeline: %s\n", err.localizedDescription.UTF8String); abort(); }
    p->prim = MTLPrimitiveTypeTriangle; p->nviewport = 1; p->cull = MTLCullModeNone; p->fill = MTLTriangleFillModeFill; p->clip = MTLDepthClipModeClip; p->fs = si;
    VkPipelineLayoutCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = dsl ? 1 : 0, .pSetLayouts = &dsl};
    VkPipelineLayout pl = NULL; h_vkCreatePipelineLayout(dev, &ci, NULL, &pl); pipe_layout_hold(p, pl);
    if (layout) *layout = pl; else h_vkDestroyPipelineLayout(dev, pl, NULL);
    return p;
}
static VkDescriptorSetLayout new_dsl(VkDescriptorType type) {
    VkDescriptorSetLayoutBinding b = {0, type, 1, VK_SHADER_STAGE_FRAGMENT_BIT, NULL};
    VkDescriptorSetLayoutCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &b};
    VkDescriptorSetLayout l = NULL; h_vkCreateDescriptorSetLayout(dev, &ci, NULL, &l); return l;
}
static VkDescriptorSet new_set(VkDescriptorSetLayout l, VkDescriptorType type, VkImageView v, VkBuffer b) {
    VkDescriptorSetAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = dpool, .descriptorSetCount = 1, .pSetLayouts = &l};
    VkDescriptorSet s = NULL; h_vkAllocateDescriptorSets(dev, &ai, &s);
    VkDescriptorImageInfo ii = {.imageView = v, .imageLayout = VK_IMAGE_LAYOUT_GENERAL}; VkDescriptorBufferInfo bi = {b, 0, b ? b->size : 0}; VkBufferView none = NULL;
    VkWriteDescriptorSet w = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = s, .descriptorCount = 1, .descriptorType = type, .pImageInfo = &ii, .pBufferInfo = &bi, .pTexelBufferView = &none};
    h_vkUpdateDescriptorSets(dev, 1, &w, 0, NULL); return s;
}
static VkCommandBuffer new_cb(void) {
    VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    VkCommandBuffer cb = NULL; h_vkAllocateCommandBuffers(dev, &ai, &cb);
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO}; h_vkBeginCommandBuffer(cb, &bi); return cb;
}
static uint64_t encoders(void) { return g_n_pass + g_n_resume; }
static int submit(VkCommandBuffer cb) {   // the render encoders its passes took
    uint64_t before = encoders(); h_vkEndCommandBuffer(cb);
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    CHECK(h_vkQueueSubmit(&g_queue, 1, &si, VK_NULL_HANDLE) == VK_SUCCESS && h_vkQueueWaitIdle(&g_queue) == VK_SUCCESS, "the submission completed");
    return (int)(encoders() - before);
}
static void clear(VkCommandBuffer cb, VkImage im) {
    VkClearColorValue black = {.float32 = {0, 0, 0, 1}}; VkImageSubresourceRange r = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, VK_REMAINING_ARRAY_LAYERS};
    h_vkCmdClearColorImage(cb, im, VK_IMAGE_LAYOUT_GENERAL, &black, 1, &r);
}
static void begin(VkCommandBuffer cb, VkRenderPass rp, VkFramebuffer fb) {
    VkClearValue v[2] = {{.color.float32 = {0, 0, 1, 1}}, {.depthStencil = {1, 0}}};
    VkRenderPassBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO, .renderPass = rp, .framebuffer = fb, .renderArea = {{0, 0}, {fb->w, fb->h}}, .clearValueCount = 2, .pClearValues = v};
    h_vkCmdBeginRenderPass(cb, &bi, VK_SUBPASS_CONTENTS_INLINE);
}
static void draw(VkCommandBuffer cb, VkPipeline p) { h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, p); h_vkCmdDraw(cb, 3, 1, 0, 0); }
static void pass(VkCommandBuffer cb, VkRenderPass rp, VkFramebuffer fb, VkPipeline p) { begin(cb, rp, fb); draw(cb, p); h_vkCmdEndRenderPass(cb); }
static void copy_out(VkCommandBuffer cb, VkImage im, uint32_t layer, VkBuffer b) {
    VkBufferImageCopy c = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, layer, 1}, .imageExtent = {W, H, 1}};
    h_vkCmdCopyImageToBuffer(cb, im, VK_IMAGE_LAYOUT_GENERAL, b, 1, &c);
}
static void expect(const char *what, VkBuffer b, uint32_t x0, uint32_t x1, uint8_t r, uint8_t g, uint8_t bl) {
    const uint8_t *px = bytes(b), want[4] = {r, g, bl, 255}; int bad = 0; const uint8_t *first = NULL;
    for (uint32_t y = 0; y < H; y++) for (uint32_t x = x0; x < x1; x++) { const uint8_t *q = px + 4 * (y * W + x); if (memcmp(q, want, 4)) { if (!bad++) first = q; } }
    CHECK(!bad, "%s: %d of %d pixels wrong, first %u %u %u %u, expected %u %u %u 255", what, bad, (int)(H * (x1 - x0)), first[0], first[1], first[2], first[3], r, g, bl);
}
static void count(const char *what, int got, int joined, int apart) {
    int want = off ? apart : joined;
    CHECK(got == want, "%s: %d render encoders, expected %d", what, got, want);
}

int main(int argc, char **argv) {
    off = argc > 1 && !strcmp(argv[1], "--off"); if (off) setenv("DM_VK_PASS_JOIN", "0", 1);
    @autoreleasepool {
        dev = &g_device; dev_init();
        NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
                        "vertex float4 vs_tri(uint v [[vertex_id]]) { float2 p = float2((v << 1) & 2, v & 2); return float4(p * 2 - 1, 0, 1); }\n"
                        "fragment float4 fs_add() { return float4(16.0 / 255, 0, 0, 0); }\n"
                        "fragment float4 fs_one() { return float4(1.0 / 255, 0, 0, 0); }\n"
                        "fragment float4 fs_sample(float4 p [[position]], texture2d<float> t [[texture(0)]]) { return float4(t.read(uint2(p.xy)).r, t.read(uint2(p.xy)).r, 0, 1); }\n"
                        "fragment float4 fs_store(float4 p [[position]], device uint *b [[buffer(0)]]) { b[uint(p.y) * 64 + uint(p.x)] = 77; return float4(16.0 / 255, 0, 0, 0); }\n"
                        "fragment float4 fs_load(float4 p [[position]], device const uint *b [[buffer(0)]]) { return float4(0, b[uint(p.y) * 64 + uint(p.x)] / 255.0, 0, 0); }\n"
                        "fragment float4 fs_ubo(constant uint *b [[buffer(0)]]) { return float4(0, 0, b[0] / 255.0, 0); }\n";
        NSError *err = nil; lib = [g_dev newLibraryWithSource:src options:nil error:&err]; if (!lib) { printf("%s\n", err.localizedDescription.UTF8String); abort(); }
        VkCommandPoolCreateInfo cpi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO}; h_vkCreateCommandPool(dev, &cpi, NULL, &pool);
        VkDescriptorPoolCreateInfo dpi = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 16}; h_vkCreateDescriptorPool(dev, &dpi, NULL, &dpool);
        VkMemoryAllocateInfo mai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = 4 << 20}; h_vkAllocateMemory(dev, &mai, NULL, &memory);
        const VkSampleCountFlagBits one = VK_SAMPLE_COUNT_1_BIT;
        VkPipeline add = new_pipe(@"fs_add", 1, 1, MTLPixelFormatInvalid, NULL, NULL, NULL);
        VkRenderPass load = new_pass(VK_ATTACHMENT_LOAD_OP_LOAD, 0, one);

        {   // Kingdom Hearts II's frame: 200 passes of one draw on the 1920x1080 colour and depth, four samples each. Replayed here, for the GPU time of the command buffer
            enum { N = 200, FW = 1920, FH = 1080 };
            VkImage c = new_img(VK_FORMAT_R8G8B8A8_UNORM, FW, FH, 1, VK_SAMPLE_COUNT_4_BIT, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT);
            VkImage z = new_img(VK_FORMAT_D32_SFLOAT_S8_UINT, FW, FH, 1, VK_SAMPLE_COUNT_4_BIT, VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT);
            VkImage flat = new_img(VK_FORMAT_R8G8B8A8_UNORM, FW, FH, 1, one, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT);
            VkRenderPass rp = new_pass(VK_ATTACHMENT_LOAD_OP_LOAD, VK_FORMAT_D32_SFLOAT_S8_UINT, VK_SAMPLE_COUNT_4_BIT);
            VkFramebuffer fb = new_fb(rp, new_view(c, VK_IMAGE_ASPECT_COLOR_BIT, 0), new_view(z, VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT, 0), FW, FH);
            VkPipeline p = new_pipe(@"fs_one", 1, 4, MTLPixelFormatDepth32Float_Stencil8, NULL, NULL, NULL);
            VkClearDepthStencilValue far = {1, 0}; VkImageSubresourceRange zr = {VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT, 0, 1, 0, 1};
            VkRect2D small = {{0, 0}, {W, H}};
            double best = 1e9; int enc = 0;
            for (int round = 0; round < 5; round++) {
                VkCommandBuffer init = new_cb(), cb = new_cb(); clear(init, c); h_vkCmdClearDepthStencilImage(init, z, VK_IMAGE_LAYOUT_GENERAL, &far, 1, &zr); submit(init);
                h_vkCmdSetScissor(cb, 0, 1, &small);   // an effect covers a small part of the screen
                for (int i = 0; i < N; i++) pass(cb, rp, fb, p);
                h_vkEndCommandBuffer(cb);
                uint64_t before = encoders(); rs_t rs = {0}; subq_t sq = {0}; rs.cb = [g_q commandBuffer]; rs.sq = &sq; replay(&rs, cb);
                enc = (int)(encoders() - before); [rs.cb commit]; [rs.cb waitUntilCompleted];
                CHECK(rs.cb.status == MTLCommandBufferStatusCompleted, "200 effect passes completed");
                double ms = (rs.cb.GPUEndTime - rs.cb.GPUStartTime) * 1e3; if (ms < best) best = ms;
            }
            printf("200 one-draw passes on 1920x1080, 4 samples, colour and depth: %d render encoders, GPU time %.2f ms (best of 5)\n", enc, best);
            count("200 effect passes", enc, 1, N);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4);
            VkImageResolve r = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .extent = {FW, FH, 1}};
            h_vkCmdResolveImage(cb, c, VK_IMAGE_LAYOUT_GENERAL, flat, VK_IMAGE_LAYOUT_GENERAL, 1, &r); copy_out(cb, flat, 0, out); submit(cb);
            expect("200 effect passes", out, 0, W, N, 0, 0);
        }
        {   // Passes on one layer of an image through different views of it, then a pass on another layer
            VkImage im = new_color(2); VkCommandBuffer cb = new_cb(); VkBuffer a = new_buf(W * H * 4), b = new_buf(W * H * 4); clear(cb, im);
            for (int i = 0; i < 4; i++) pass(cb, load, new_fb(load, new_view(im, VK_IMAGE_ASPECT_COLOR_BIT, 1), NULL, W, H), add);
            pass(cb, load, new_fb(load, new_view(im, VK_IMAGE_ASPECT_COLOR_BIT, 0), NULL, W, H), add);
            copy_out(cb, im, 0, a); copy_out(cb, im, 1, b);
            count("four passes on one layer, then one on another", submit(cb), 2, 5);
            expect("the layer of one pass", a, 0, W, STEP, 0, 0); expect("the layer of four passes", b, 0, W, 4 * STEP, 0, 0);
        }
        VkImage im = new_color(1); VkImageView view = new_view(im, VK_IMAGE_ASPECT_COLOR_BIT, 0); VkFramebuffer fb = new_fb(load, view, NULL, W, H);
        {   // The target sampled by a later pass on it: the draw must read what the passes before drew. The pass after it goes on in the encoder that draw began
            shres res[] = {{'t', 0, 0, 1, 0}}; shinfo si = {.key = "sample", .frag = 1, .nres = 1, .res = res};
            VkDescriptorSetLayout dsl = new_dsl(VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE); VkPipelineLayout pl; VkDescriptorSet set = new_set(dsl, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, view, NULL);
            VkPipeline sample = new_pipe(@"fs_sample", 0, 1, MTLPixelFormatInvalid, &si, dsl, &pl);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); clear(cb, im);
            for (int i = 0; i < 3; i++) pass(cb, load, fb, add);
            h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pl, 0, 1, &set, 0, NULL);
            pass(cb, load, fb, sample); pass(cb, load, fb, add); copy_out(cb, im, 0, out);
            count("a pass that samples its target", submit(cb), 2, 5);
            expect("a pass that samples its target", out, 0, W, 4 * STEP, 3 * STEP, 0);
        }
        {   // A pass that clears, and a copy between two passes
            VkRenderPass clr = new_pass(VK_ATTACHMENT_LOAD_OP_CLEAR, 0, one); VkCommandBuffer cb = new_cb(); VkBuffer mid = new_buf(W * H * 4), out = new_buf(W * H * 4); clear(cb, im);
            pass(cb, load, fb, add); pass(cb, load, fb, add); copy_out(cb, im, 0, mid);
            pass(cb, load, fb, add); pass(cb, clr, fb, add); pass(cb, load, fb, add); copy_out(cb, im, 0, out);
            count("a copy and a clear between passes", submit(cb), 3, 5);
            expect("the copy after two passes", mid, 0, W, 2 * STEP, 0, 0); expect("a pass that clears and one after it", out, 0, W, 2 * STEP, 0, 255);
        }
        {   // A buffer written by one pass's fragment shader and read by the next: Metal orders that between encoders only
            shres res[] = {{'b', 0, 0, 1, 0}}; shinfo si = {.key = "buffer", .frag = 1, .nres = 1, .res = res}; const VkDescriptorType t = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
            VkDescriptorSetLayout dsl = new_dsl(t); VkPipelineLayout pl; VkBuffer b = new_buf(W * H * 4); VkDescriptorSet set = new_set(dsl, t, NULL, b); memset(bytes(b), 0, W * H * 4);
            VkPipeline st = new_pipe(@"fs_store", 1, 1, MTLPixelFormatInvalid, &si, dsl, &pl), ld = new_pipe(@"fs_load", 1, 1, MTLPixelFormatInvalid, &si, dsl, NULL);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); clear(cb, im);
            h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pl, 0, 1, &set, 0, NULL);
            pass(cb, load, fb, st);
            VkMemoryBarrier mb = {VK_STRUCTURE_TYPE_MEMORY_BARRIER, NULL, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT};
            h_vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);
            pass(cb, load, fb, ld); copy_out(cb, im, 0, out);
            count("a buffer from one pass to the next", submit(cb), 2, 2);
            expect("a buffer from one pass to the next", out, 0, W, STEP, 77, 0);
        }
        {   // Write-after-read: pass 1 reads a buffer as a UBO (held), pass 2 writes it as a storage buffer (must split before drawing), pass 3 reads the written value
            shres ures[] = {{'u', 0, 0, 1, 0}}, sres[] = {{'b', 0, 0, 1, 0}};
            shinfo usi = {.key = "ubo", .frag = 1, .nres = 1, .res = ures}, ssi = {.key = "ssbo", .frag = 1, .nres = 1, .res = sres};
            VkDescriptorSetLayout udsl = new_dsl(VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER), sdsl = new_dsl(VK_DESCRIPTOR_TYPE_STORAGE_BUFFER);
            VkPipelineLayout upl, spl; VkBuffer b = new_buf(W * H * 4);
            uint32_t *w = (uint32_t *)bytes(b); for (uint32_t i = 0; i < W * H; i++) w[i] = 33;
            VkDescriptorSet uset = new_set(udsl, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, NULL, b), sset = new_set(sdsl, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, NULL, b);
            VkPipeline rd = new_pipe(@"fs_ubo", 1, 1, MTLPixelFormatInvalid, &usi, udsl, &upl);
            VkPipeline st = new_pipe(@"fs_store", 1, 1, MTLPixelFormatInvalid, &ssi, sdsl, &spl), ld = new_pipe(@"fs_load", 1, 1, MTLPixelFormatInvalid, &ssi, sdsl, NULL);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); clear(cb, im);
            h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, upl, 0, 1, &uset, 0, NULL); pass(cb, load, fb, rd);
            VkMemoryBarrier mb = {VK_STRUCTURE_TYPE_MEMORY_BARRIER, NULL, VK_ACCESS_UNIFORM_READ_BIT, VK_ACCESS_SHADER_WRITE_BIT};
            h_vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);
            h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, spl, 0, 1, &sset, 0, NULL); pass(cb, load, fb, st);
            pass(cb, load, fb, ld); copy_out(cb, im, 0, out);
            count("a buffer read then written across passes", submit(cb), 3, 3);
            expect("a buffer read then written across passes", out, 0, W, STEP, 77, 33);
        }
        {   // A skipped draw (cull_both) at the start of a joined pass must not clear join_chk before the next draw reuses the previous pass's pipeline to sample the target
            shres res[] = {{'t', 0, 0, 1, 0}}; shinfo si = {.key = "sample_skip", .frag = 1, .nres = 1, .res = res};
            VkDescriptorSetLayout dsl = new_dsl(VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE); VkPipelineLayout pl; VkDescriptorSet set = new_set(dsl, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, view, NULL);
            VkPipeline sample_add = new_pipe(@"fs_sample", 1, 1, MTLPixelFormatInvalid, &si, dsl, &pl);
            VkPipeline culled = new_pipe(@"fs_add", 1, 1, MTLPixelFormatInvalid, NULL, NULL, NULL); culled->cull_both = 1;
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); clear(cb, im);
            h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pl, 0, 1, &set, 0, NULL);
            begin(cb, load, fb); draw(cb, add); draw(cb, sample_add); h_vkCmdEndRenderPass(cb);   // ends with applied == sample_add
            begin(cb, load, fb); draw(cb, culled); draw(cb, sample_add); h_vkCmdEndRenderPass(cb);
            copy_out(cb, im, 0, out);
            count("a skipped draw before sampling the target", submit(cb), 2, 2);
            expect("a skipped draw before sampling the target", out, 0, W, 2 * STEP, STEP, 0);
        }
        {   // State set between two passes applies to the second only; an occlusion query in each counts its own pass
            VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 2}; VkQueryPool q; h_vkCreateQueryPool(dev, &qi, NULL, &q);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); VkRect2D all = {{0, 0}, {W, H}}, left = {{0, 0}, {W / 2, H}}; clear(cb, im); h_vkCmdResetQueryPool(cb, q, 0, 2);
            h_vkCmdSetScissor(cb, 0, 1, &all); begin(cb, load, fb); h_vkCmdBeginQuery(cb, q, 0, VK_QUERY_CONTROL_PRECISE_BIT); draw(cb, add); h_vkCmdEndQuery(cb, q, 0); h_vkCmdEndRenderPass(cb);
            h_vkCmdSetScissor(cb, 0, 1, &left); begin(cb, load, fb); h_vkCmdBeginQuery(cb, q, 1, VK_QUERY_CONTROL_PRECISE_BIT); draw(cb, add); h_vkCmdEndQuery(cb, q, 1); h_vkCmdEndRenderPass(cb);
            copy_out(cb, im, 0, out);
            count("two passes with a query each", submit(cb), 1, 2);
            uint64_t n[2] = {0}; h_vkGetQueryPoolResults(dev, q, 0, 2, sizeof n, n, sizeof *n, VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT);
            CHECK(n[0] == W * H && n[1] == W * H / 2, "queries of two passes: %llu and %llu samples, expected %d and %d", (unsigned long long)n[0], (unsigned long long)n[1], W * H, W * H / 2);
            expect("both passes", out, 0, W / 2, 2 * STEP, 0, 0); expect("the first pass only", out, W / 2, W, STEP, 0, 0);
        }
        {   // One occlusion query open over three passes counts them all, and a pass after it joins none of them; a timestamp between two passes
            VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_OCCLUSION, .queryCount = 1}; VkQueryPool q, ts; h_vkCreateQueryPool(dev, &qi, NULL, &q);
            qi.queryType = VK_QUERY_TYPE_TIMESTAMP; qi.queryCount = 2; h_vkCreateQueryPool(dev, &qi, NULL, &ts);
            VkCommandBuffer cb = new_cb(); VkBuffer out = new_buf(W * H * 4); clear(cb, im); h_vkCmdResetQueryPool(cb, q, 0, 1); h_vkCmdResetQueryPool(cb, ts, 0, 2);
            h_vkCmdBeginQuery(cb, q, 0, VK_QUERY_CONTROL_PRECISE_BIT);
            for (int i = 0; i < 3; i++) pass(cb, load, fb, add);
            h_vkCmdEndQuery(cb, q, 0);
            pass(cb, load, fb, add); h_vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, ts, 0);
            pass(cb, load, fb, add); h_vkCmdWriteTimestamp(cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, ts, 1); copy_out(cb, im, 0, out);
            count("a query over three passes, a timestamp between two", submit(cb), 5, 5);
            uint64_t n = 0, t[2] = {0}; h_vkGetQueryPoolResults(dev, q, 0, 1, sizeof n, &n, sizeof n, VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT);
            h_vkGetQueryPoolResults(dev, ts, 0, 2, sizeof t, t, sizeof *t, VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT);
            CHECK(n == 3 * W * H, "a query over three passes: %llu samples, expected %d", (unsigned long long)n, 3 * W * H);
            CHECK(t[0] && t[0] <= t[1], "timestamps in order: %llu, %llu", (unsigned long long)t[0], (unsigned long long)t[1]);
            expect("five passes", out, 0, W, 5 * STEP, 0, 0);
        }
        {   // Two passes that resolve nothing go on together. Two on the same image that each resolve into one of their own do not: the first must not get the second's draw
            VkImage ms = new_img(VK_FORMAT_R8G8B8A8_UNORM, W, H, 1, VK_SAMPLE_COUNT_4_BIT, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT); VkImage r[2] = {new_color(1), new_color(1)};
            const VkAttachmentDescription ad = {0, VK_FORMAT_R8G8B8A8_UNORM, VK_SAMPLE_COUNT_4_BIT, VK_ATTACHMENT_LOAD_OP_LOAD, VK_ATTACHMENT_STORE_OP_STORE, 0, 0, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL};
            VkAttachmentDescription at[2] = {ad, ad}; at[1].samples = one;
            VkAttachmentReference cr = {0, VK_IMAGE_LAYOUT_GENERAL}, rr = {1, VK_IMAGE_LAYOUT_GENERAL};
            VkSubpassDescription sp = {.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .colorAttachmentCount = 1, .pColorAttachments = &cr, .pResolveAttachments = &rr};
            VkRenderPassCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 2, .pAttachments = at, .subpassCount = 1, .pSubpasses = &sp};
            VkRenderPass res = NULL, plain = new_pass(VK_ATTACHMENT_LOAD_OP_LOAD, 0, VK_SAMPLE_COUNT_4_BIT); h_vkCreateRenderPass(dev, &ci, NULL, &res);
            VkPipeline add4 = new_pipe(@"fs_add", 1, 4, MTLPixelFormatInvalid, NULL, NULL, NULL); VkImageView mv = new_view(ms, VK_IMAGE_ASPECT_COLOR_BIT, 0); VkFramebuffer pf = new_fb(plain, mv, NULL, W, H);
            VkCommandBuffer cb = new_cb(); VkBuffer a = new_buf(W * H * 4), b = new_buf(W * H * 4), c = new_buf(W * H * 4); clear(cb, ms);
            pass(cb, plain, pf, add4); pass(cb, plain, pf, add4);
            for (int i = 0; i < 2; i++) pass(cb, res, new_fb(res, mv, new_view(r[i], VK_IMAGE_ASPECT_COLOR_BIT, 0), W, H), add4);
            copy_out(cb, r[0], 0, a); copy_out(cb, r[1], 0, b);
            pass(cb, plain, pf, add4);
            VkImageResolve rg = {.srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .extent = {W, H, 1}};
            h_vkCmdResolveImage(cb, ms, VK_IMAGE_LAYOUT_GENERAL, r[0], VK_IMAGE_LAYOUT_GENERAL, 1, &rg);
            pass(cb, plain, pf, add4); copy_out(cb, r[0], 0, c);
            count("passes that resolve", submit(cb), 5, 6);
            expect("the resolve of the first pass", a, 0, W, 3 * STEP, 0, 0); expect("the resolve of the second", b, 0, W, 4 * STEP, 0, 0); expect("a resolve between two passes", c, 0, W, 5 * STEP, 0, 0);
        }
    }
    printf("Vulkan passes in one encoder%s: %d checks, %d failed\n", off ? " (DM_VK_PASS_JOIN=0)" : "", checks, fails);
    return fails != 0;
}
