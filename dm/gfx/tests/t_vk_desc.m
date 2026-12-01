// Vulkan descriptors outlive the objects written into them (GitHub issue 68): a set names an image view, a sampler and a uniform buffer in element 1 of an 8-texture
// array and a buffer binding, as Super Mario Galaxy 2's shaders take them; the objects are destroyed and their host structs freed and overwritten, and the set bound
// for a draw still binds the texture, sampler state and buffer it was written with. Resetting the pool releases them
#include "../vk/hle_vk.m"
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }
int dm_opmode(void) { return 1; }
static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)

int main(void) {
    __weak id<MTLTexture> wtex; __weak id<MTLSamplerState> wsmp; __weak id<MTLBuffer> wbuf;
    VkDevice dev = &g_device; VkDescriptorPool pool; VkDescriptorSet ds; VkDescriptorSetLayout L;
    @autoreleasepool {
        dev_init();
        VkImageCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {4, 4, 1},
                                 .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = VK_IMAGE_USAGE_SAMPLED_BIT};
        VkImage im = NULL;
        VkResult result = h_vkCreateImage(dev, &ici, NULL, &im);
        CHECK(result == VK_SUCCESS && im, "image created");
        if (result != VK_SUCCESS || !im) return 1;
        VkImageViewCreateInfo vci = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM,
                                     .components = {VK_COMPONENT_SWIZZLE_B, VK_COMPONENT_SWIZZLE_G, VK_COMPONENT_SWIZZLE_R, VK_COMPONENT_SWIZZLE_A},   // a view texture of its own, not the image's
                                     .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        VkImageView view; CHECK(h_vkCreateImageView(dev, &vci, NULL, &view) == VK_SUCCESS && view->tex && view->tex != im->tex, "swizzled view has its own texture");
        VkSamplerCreateInfo sci = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_LINEAR, .minFilter = VK_FILTER_LINEAR};
        VkSampler smp; CHECK(h_vkCreateSampler(dev, &sci, NULL, &smp) == VK_SUCCESS && smp->s, "sampler created");
        VkBufferCreateInfo bci = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = 256, .usage = VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT};
        VkBuffer buf; h_vkCreateBuffer(dev, &bci, NULL, &buf);
        VkMemoryAllocateInfo mai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = 4096, .memoryTypeIndex = 1};
        VkDeviceMemory mem; h_vkAllocateMemory(dev, &mai, NULL, &mem);
        CHECK(h_vkBindBufferMemory(dev, buf, mem, 512) == VK_SUCCESS, "buffer bound");
        wtex = view->tex; wsmp = smp->s; wbuf = mem->buf;

        VkDescriptorSetLayoutBinding lb[2] = {{0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 8, VK_SHADER_STAGE_FRAGMENT_BIT, NULL},
                                              {1, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, NULL}};
        VkDescriptorSetLayoutCreateInfo lci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = lb};
        h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &L);
        VkDescriptorPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1};
        h_vkCreateDescriptorPool(dev, &pci, NULL, &pool);
        VkDescriptorSetAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = pool, .descriptorSetCount = 1, .pSetLayouts = &L};
        h_vkAllocateDescriptorSets(dev, &ai, &ds);
        VkDescriptorImageInfo ii = {smp, view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
        VkDescriptorBufferInfo bi = {buf, 64, 128};
        VkWriteDescriptorSet w[2] = {{.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds, .dstBinding = 0, .dstArrayElement = 1, .descriptorCount = 1,
                                      .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &ii},
                                     {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds, .dstBinding = 1, .descriptorCount = 1,
                                      .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi}};
        h_vkUpdateDescriptorSets(dev, 2, w, 0, NULL);

        // The game destroys everything the set names, then the freed host structs are reused (the allocator's free-list word, then other objects' data)
        h_vkDestroyImageView(dev, view, NULL); h_vkDestroyImage(dev, im, NULL); h_vkDestroySampler(dev, smp, NULL); h_vkDestroyBuffer(dev, buf, NULL); h_vkFreeMemory(dev, mem, NULL);
        void *junk[4096];
        for (int i = 0; i < 4096; i++) { size_t n = 8 + 8 * (i % 8); junk[i] = malloc(n); memset(junk[i], 0xa5, n); }
        CHECK(wtex && wsmp && wbuf, "the descriptors keep the texture, sampler state and buffer alive");
        const desc_t *e = &ds->d[L->b[L->idx[0]].base + 1], *u = &ds->d[L->b[L->idx[1]].base];
        CHECK(e->tex == wtex && e->smp && e->smp.state == wsmp, "element 1 holds the view's texture and its sampler wrapper's state");
        CHECK(u->buf == wbuf && u->off == 512 + 64, "the buffer descriptor holds the memory's buffer at the buffer's offset plus its own");

        // A fragment shader taking c:0.0=0*8 and u:0.1=0, bound for a draw as pre_draw does
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModePrivate;
        MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
        rpd.colorAttachments[0].texture = [g_dev newTextureWithDescriptor:td]; rpd.colorAttachments[0].loadAction = MTLLoadActionClear;
        static shres si_res[] = {{'c', 0, 0, 8, 0}, {'u', 0, 0, 1, 1}};
        shinfo si = {.key = "t_vk_desc", .frag = 1, .nres = 2, .res = si_res};
        rs_t s = {0}; s.cb = [g_q commandBuffer]; s.re = [s.cb renderCommandEncoderWithDescriptor:rpd]; s.set[0].s = ds;
        bind_res(&s, NULL, &si, ST_FRAG);
        [s.re endEncoding]; s.re = nil; [s.cb commit]; [s.cb waitUntilCompleted];
        CHECK(s.cb.status == MTLCommandBufferStatusCompleted, "the bound pass completed");
        s.cb = nil;
        for (int i = 0; i < 4096; i++) free(junk[i]);
    }
    @autoreleasepool { h_vkResetDescriptorPool(dev, pool, 0); }
    CHECK(!wtex && !wsmp && !wbuf, "resetting the pool releases what its sets held");
    // A stencil-aspect view of a depth-stencil image without the mutable-format flag (PR #106): an X32_Stencil8 view, which Metal's validation allows only with the format-view usage
    @autoreleasepool {
        VkFormat dsf[2] = {VK_FORMAT_D24_UNORM_S8_UINT, VK_FORMAT_D32_SFLOAT_S8_UINT};
        for (int i = 0; i < 2; i++) {
            VkImageCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = dsf[i], .extent = {4, 4, 1}, .mipLevels = 1, .arrayLayers = 1,
                                     .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT};
            VkImage im = NULL;
            VkResult result = h_vkCreateImage(dev, &ici, NULL, &im);
            CHECK(result == VK_SUCCESS && im && (im->tex.usage & MTLTextureUsagePixelFormatView), "a depth-stencil image has the format-view usage");
            if (result != VK_SUCCESS || !im) return 1;
            VkImageViewCreateInfo vci = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = dsf[i],
                                         .subresourceRange = {VK_IMAGE_ASPECT_STENCIL_BIT, 0, 1, 0, 1}};
            VkImageView sv; CHECK(h_vkCreateImageView(dev, &vci, NULL, &sv) == VK_SUCCESS && sv->tex.pixelFormat == MTLPixelFormatX32_Stencil8 && sv->tex.parentTexture == im->tex, "its stencil-aspect view is a stencil-only view of it");
            h_vkDestroyImageView(dev, sv, NULL); h_vkDestroyImage(dev, im, NULL);
        }
    }
    // A combined image sampler copied into a binding with an immutable sampler takes the source's image and keeps the destination's sampler, as a write does
    @autoreleasepool {
        VkSamplerCreateInfo sci = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO, .magFilter = VK_FILTER_LINEAR, .minFilter = VK_FILTER_LINEAR};
        VkSampler sa, sb; h_vkCreateSampler(dev, &sci, NULL, &sa);
        sci.magFilter = sci.minFilter = VK_FILTER_NEAREST; h_vkCreateSampler(dev, &sci, NULL, &sb);
        CHECK(sa->s && sb->s && sa->s != sb->s, "two distinct sampler states");
        VkImageCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {4, 4, 1},
                                 .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = VK_IMAGE_USAGE_SAMPLED_BIT};
        VkImage im = NULL;
        VkResult result = h_vkCreateImage(dev, &ici, NULL, &im);
        CHECK(result == VK_SUCCESS && im, "image created for immutable sampler copy");
        if (result != VK_SUCCESS || !im) return 1;
        VkImageViewCreateInfo vci = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM,
                                     .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        VkImageView view; h_vkCreateImageView(dev, &vci, NULL, &view);
        VkDescriptorSetLayoutBinding lsrc = {0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, NULL},
                                     ldst = {0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, &sb};
        VkDescriptorSetLayoutCreateInfo lci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &lsrc};
        VkDescriptorSetLayout Ls[2]; h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &Ls[0]);
        lci.pBindings = &ldst; h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &Ls[1]);
        VkDescriptorPool cp; VkDescriptorPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 2};
        h_vkCreateDescriptorPool(dev, &pci, NULL, &cp);
        VkDescriptorSetAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = cp, .descriptorSetCount = 2, .pSetLayouts = Ls};
        VkDescriptorSet sets[2]; h_vkAllocateDescriptorSets(dev, &ai, sets);
        CHECK(sets[1]->d[0].smp.state == sb->s, "the destination starts with its immutable sampler");
        VkDescriptorImageInfo ii = {sa, view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
        VkWriteDescriptorSet w = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = sets[0], .descriptorCount = 1,
                                  .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &ii};
        VkCopyDescriptorSet c = {.sType = VK_STRUCTURE_TYPE_COPY_DESCRIPTOR_SET, .srcSet = sets[0], .dstSet = sets[1], .descriptorCount = 1};
        h_vkUpdateDescriptorSets(dev, 1, &w, 1, &c);
        CHECK(sets[0]->d[0].tex == view->tex && sets[0]->d[0].smp.state == sa->s, "the source holds the view and its own sampler");
        CHECK(sets[1]->d[0].tex == view->tex, "the copy takes the source's image");
        CHECK(sets[1]->d[0].smp.state == sb->s, "the copy keeps the destination's immutable sampler");
        c.srcSet = sets[1]; c.dstSet = sets[0]; ii.sampler = NULL;
        w.dstSet = sets[0]; h_vkUpdateDescriptorSets(dev, 1, &w, 0, NULL);   // the source sampler cleared, then the immutable one copied back into the mutable binding
        h_vkUpdateDescriptorSets(dev, 0, NULL, 1, &c);
        CHECK(sets[0]->d[0].smp.state == sb->s, "a copy out of an immutable binding carries its sampler into a mutable one");
        // An array copy that runs on into the next binding (Vulkan's consecutive bindings): source elements 1-3 of one mutable binding of 4, each with its own image and
        // sampler, into the last element of an immutable binding of 2 and the 2 of the mutable binding after it: per element, the immutable one keeps its sampler
        VkImageView views[4]; VkSampler smp[4];
        for (int k = 0; k < 4; k++) { h_vkCreateImageView(dev, &vci, NULL, &views[k]); sci.magFilter = sci.minFilter = k & 1 ? VK_FILTER_NEAREST : VK_FILTER_LINEAR; sci.maxLod = (float)k; h_vkCreateSampler(dev, &sci, NULL, &smp[k]); }
        VkSampler imm2[2] = {sb, sb};
        VkDescriptorSetLayoutBinding asrc = {0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 4, VK_SHADER_STAGE_FRAGMENT_BIT, NULL},
                                     adst[2] = {{0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 2, VK_SHADER_STAGE_FRAGMENT_BIT, imm2}, {1, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 2, VK_SHADER_STAGE_FRAGMENT_BIT, NULL}};
        VkDescriptorSetLayout La[2]; lci.bindingCount = 1; lci.pBindings = &asrc; h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &La[0]);
        lci.bindingCount = 2; lci.pBindings = adst; h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &La[1]);
        VkDescriptorPool ap; h_vkCreateDescriptorPool(dev, &pci, NULL, &ap);
        ai.descriptorPool = ap; ai.pSetLayouts = La; VkDescriptorSet as[2]; h_vkAllocateDescriptorSets(dev, &ai, as);
        VkDescriptorImageInfo infos[4]; for (int k = 0; k < 4; k++) infos[k] = (VkDescriptorImageInfo){smp[k], views[k], VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
        VkWriteDescriptorSet aw = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = as[0], .descriptorCount = 4, .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = infos};
        VkCopyDescriptorSet ac = {.sType = VK_STRUCTURE_TYPE_COPY_DESCRIPTOR_SET, .srcSet = as[0], .srcArrayElement = 1, .dstSet = as[1], .dstBinding = 0, .dstArrayElement = 1, .descriptorCount = 3};
        h_vkUpdateDescriptorSets(dev, 1, &aw, 1, &ac);
        CHECK(as[1]->d[0].tex == nil && as[1]->d[0].smp.state == sb->s, "element 0 of the immutable binding, not copied into, is untouched");
        CHECK(as[1]->d[1].tex == views[1]->tex && as[1]->d[1].smp.state == sb->s, "element 1 of the immutable binding takes source element 1's image and keeps its sampler");
        CHECK(as[1]->d[2].tex == views[2]->tex && as[1]->d[2].smp.state == smp[2]->s, "the copy runs on into the next binding, which takes source element 2's image and sampler");
        CHECK(as[1]->d[3].tex == views[3]->tex && as[1]->d[3].smp.state == smp[3]->s, "and source element 3's");
        h_vkDestroyDescriptorPool(dev, ap, NULL);
        for (int k = 0; k < 4; k++) { h_vkDestroyImageView(dev, views[k], NULL); h_vkDestroySampler(dev, smp[k], NULL); }
        h_vkDestroyDescriptorPool(dev, cp, NULL); h_vkDestroyImageView(dev, view, NULL); h_vkDestroyImage(dev, im, NULL);
        h_vkDestroySampler(dev, sa, NULL); h_vkDestroySampler(dev, sb, NULL);
    }
    // Layouts destroyed while what was made from them lives on (Vulkan allows it): a set and a pipeline keep reading the set layout, the pipeline its push-constant size;
    // the last of them frees the set layout. A destroyed pipeline releases its dynamic depth-stencil state; a destroyed render pass and pipeline layout are freed (ASan build)
    __weak id wdss;
    @autoreleasepool {
        VkDescriptorSetLayoutBinding b = {3, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, NULL};
        VkDescriptorSetLayoutCreateInfo lci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &b};
        VkDescriptorSetLayout L3; h_vkCreateDescriptorSetLayout(dev, &lci, NULL, &L3);
        VkPushConstantRange pr = {VK_SHADER_STAGE_FRAGMENT_BIT, 32, 64};
        VkPipelineLayoutCreateInfo plci = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &L3, .pushConstantRangeCount = 1, .pPushConstantRanges = &pr};
        VkPipelineLayout pl; h_vkCreatePipelineLayout(dev, &plci, NULL, &pl);
        VkDescriptorPool lp; VkDescriptorPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1};
        h_vkCreateDescriptorPool(dev, &pci, NULL, &lp);
        VkDescriptorSetAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = lp, .descriptorSetCount = 1, .pSetLayouts = &L3};
        VkDescriptorSet s3; h_vkAllocateDescriptorSets(dev, &ai, &s3);
        VkGraphicsPipelineCreateInfo gci = {.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .layout = pl};   // no stages: made and handed out without a Metal state
        VkPipeline p; h_vkCreateGraphicsPipelines(dev, NULL, 1, &gci, NULL, &p);
        CHECK(L3->refs == 4, "the set layout is held by its handle, the set, the pipeline layout and the pipeline");
        h_vkDestroyPipelineLayout(dev, pl, NULL); h_vkDestroyDescriptorSetLayout(dev, L3, NULL);
        CHECK(L3->refs == 2, "destroying the layouts drops only the handle's hold");
        CHECK(p->pc_size == 96 && p->nset == 1 && p->set[0] == L3, "the pipeline keeps its push-constant size and set layout");
        CHECK(s3->L == L3 && L3->idx[3] >= 0 && L3->total == 1, "the set still reads its layout");
        // A plain object as the pipeline's dynamic state, held by nothing else: Metal keeps a real depth-stencil state alive in its device's cache after the last release
        // (macOS 27.2, M4 Pro), so a weak reference to one never goes nil whatever the pipeline does. Destroying the pipeline only drops its reference (vkDestroyPipeline)
        p->dss_dyn = (id<MTLDepthStencilState>)[NSObject new]; wdss = p->dss_dyn;
        h_vkFreeDescriptorSets(dev, lp, 1, &s3);
        CHECK(L3->refs == 1, "freeing the set drops its hold");
        h_vkDestroyPipeline(dev, p, NULL);   // the last hold: the set layout is freed
        h_vkDestroyDescriptorPool(dev, lp, NULL);
        VkAttachmentDescription at = {.format = VK_FORMAT_R8G8B8A8_UNORM, .samples = VK_SAMPLE_COUNT_1_BIT};
        VkAttachmentReference ar = {0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
        VkSubpassDescription sp = {.colorAttachmentCount = 1, .pColorAttachments = &ar};
        VkRenderPassCreateInfo rci = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 1, .pAttachments = &at, .subpassCount = 1, .pSubpasses = &sp};
        VkRenderPass rp; CHECK(h_vkCreateRenderPass(dev, &rci, NULL, &rp) == VK_SUCCESS, "render pass created");
        h_vkDestroyRenderPass(dev, rp, NULL);
    }
    CHECK(!wdss, "a destroyed pipeline releases its dynamic depth-stencil state");
    @autoreleasepool {
        VkPhysicalDevicePushDescriptorPropertiesKHR props = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PUSH_DESCRIPTOR_PROPERTIES_KHR};
        VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &props};
        h_vkGetPhysicalDeviceProperties2(&g_pdev, &p2);
        CHECK(props.maxPushDescriptors == MAX_PUSH_DESCRIPTORS, "the driver reports its push descriptor limit");

        VkDescriptorSetLayoutBinding binding = {0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 2, VK_SHADER_STAGE_VERTEX_BIT, NULL};
        VkDescriptorSetLayoutCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
            .flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR, .bindingCount = 1, .pBindings = &binding};
        VkDescriptorSetLayout layout; h_vkCreateDescriptorSetLayout(dev, &dci, NULL, &layout);
        VkPipelineLayoutCreateInfo lci = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &layout};
        VkPipelineLayout lp; h_vkCreatePipelineLayout(dev, &lci, NULL, &lp);
        VkPipelineLayout same; h_vkCreatePipelineLayout(dev, &lci, NULL, &same);
        VkPushConstantRange range = {VK_SHADER_STAGE_VERTEX_BIT, 0, 4};
        lci.pushConstantRangeCount = 1; lci.pPushConstantRanges = &range;
        VkPipelineLayout other; h_vkCreatePipelineLayout(dev, &lci, NULL, &other);
        h_vkDestroyDescriptorSetLayout(dev, layout, NULL);

        struct VkCommandBuffer_T cb = {0};
        struct VkBuffer_T buffer = {0};
        VkDescriptorBufferInfo bi = {&buffer, 64, 128};
        VkWriteDescriptorSet write = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi};
        h_vkCmdPushDescriptorSetKHR(&cb, VK_PIPELINE_BIND_POINT_GRAPHICS, lp, 0, 1, &write);
        VkDescriptorSet first = cb.sets[0][0].pushed;
        VkDescriptorUpdateTemplateEntry entry = {0, 1, 1, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 0, sizeof bi};
        VkDescriptorUpdateTemplateCreateInfo tci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO,
            .descriptorUpdateEntryCount = 1, .pDescriptorUpdateEntries = &entry,
            .templateType = VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS_KHR,
            .pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .pipelineLayout = same};
        VkDescriptorUpdateTemplate t; h_vkCreateDescriptorUpdateTemplate(dev, &tci, NULL, &t);
        bi.offset = 128;
        h_vkCmdPushDescriptorSetWithTemplateKHR(&cb, t, same, 0, &bi);
        VkDescriptorSet second = cb.sets[0][0].pushed;
        CHECK(first->d[0].off == 64 && first->d[1].off == 0, "the first push owns an immutable snapshot");
        CHECK(second->d[0].off == 64 && second->d[1].off == 128, "a compatible template push preserves untouched descriptors");

        write.dstArrayElement = 1; bi.offset = 192;
        h_vkCmdPushDescriptorSetKHR(&cb, VK_PIPELINE_BIND_POINT_GRAPHICS, other, 0, 1, &write);
        VkDescriptorSet third = cb.sets[0][0].pushed;
        CHECK(third->d[0].off == 0 && third->d[1].off == 192, "an incompatible layout discards the previous descriptors");
        h_vkCmdPushDescriptorSetKHR(&cb, VK_PIPELINE_BIND_POINT_COMPUTE, same, 0, 1, &write);
        CHECK(cb.sets[0][0].pushed == third && cb.sets[1][0].pushed != third, "graphics and compute pushes have independent state");
        rs_t state = {0}; replay_ops(&state, &cb);
        CHECK(state.set[0].s == third && state.cset[0].s == cb.sets[1][0].pushed, "replay binds each snapshot to its recorded bind point");
        h_vkDestroyDescriptorUpdateTemplate(dev, t, NULL);
        h_vkDestroyPipelineLayout(dev, other, NULL); h_vkDestroyPipelineLayout(dev, same, NULL); h_vkDestroyPipelineLayout(dev, lp, NULL);
        cb_reset(&cb);
        CHECK(!cb.pushes && !cb.n && !cb.sets[0][0].pushed && !cb.sets[1][0].pushed, "command-buffer reset releases its push snapshots");
        free(cb.buf);
    }
    // Pipeline depth bounds test (pipe_make, vkCmdSetDepthBounds, nvn_dbnd.h): static bounds resolved with the pipeline;
    // with VK_DYNAMIC_STATE_DEPTH_BOUNDS Vulkan ignores the static bounds and pre_draw resolves the dynamic command's bounds.
    @autoreleasepool {
        NSError *error = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nvertex float4 v(uint i [[vertex_id]]) { return float4(float(i & 1), float(i >> 1), 0.5, 1); }\n" options:nil error:&error];
        CHECK(lib != nil, "test vertex shader compiles");
        shinfo vsi = {.key = "t_vk_dbnd"}; struct VkShaderModule_T vm = {.si = &vsi, .fn = [lib newFunctionWithName:@"v"]}; strcpy(vm.key, "t_vk_dbnd");
        VkAttachmentDescription att = {.format = VK_FORMAT_D32_SFLOAT, .samples = VK_SAMPLE_COUNT_1_BIT, .loadOp = VK_ATTACHMENT_LOAD_OP_LOAD, .storeOp = VK_ATTACHMENT_STORE_OP_STORE};
        VkAttachmentReference dref = {0, VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL};
        VkSubpassDescription sp = {.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .pDepthStencilAttachment = &dref};
        VkRenderPassCreateInfo rci = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 1, .pAttachments = &att, .subpassCount = 1, .pSubpasses = &sp};
        VkRenderPass rp; CHECK(h_vkCreateRenderPass(dev, &rci, NULL, &rp) == VK_SUCCESS, "depth-only render pass created");
        VkPipelineShaderStageCreateInfo st = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = &vm, .pName = "main"};
        VkDynamicState dyn[3] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_DEPTH_BOUNDS, VK_DYNAMIC_STATE_SCISSOR};
        for (int dynamic = 0; dynamic < 2; dynamic++) {
            VkPipelineDepthStencilStateCreateInfo dsi = {.sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO, .depthTestEnable = 1, .depthWriteEnable = 1,
                                                         .depthCompareOp = VK_COMPARE_OP_LESS, .depthBoundsTestEnable = 1, .minDepthBounds = dynamic ? 0 : .25f, .maxDepthBounds = dynamic ? 0 : .75f};
            VkPipelineDynamicStateCreateInfo dy = {.sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO, .dynamicStateCount = dynamic ? 3 : 1, .pDynamicStates = dyn};
            VkGraphicsPipelineCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .stageCount = 1, .pStages = &st, .pDepthStencilState = &dsi,
                                                .pDynamicState = &dy, .renderPass = rp};
            VkPipeline p = pipe_make(&pci);
            CHECK(p->pso != nil, "depth-only pipeline built");
            if (!dynamic) CHECK(p->db_en && !p->dyn_db && p->dbk == DBND_TEST && p->db[0] == .25f && p->db[1] == .75f, "static depth bounds: the pipeline tests them");
            else CHECK(p->db_en && p->dyn_db && p->dbk == DBND_OFF && p->db[0] == 0 && p->db[1] == 1, "dynamic depth bounds: static (0, 0) ignored, resolved at draw");
            h_vkDestroyPipeline(dev, p, NULL);
        }
        VkCommandPoolCreateInfo cpci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
        VkCommandPool cp; CHECK(h_vkCreateCommandPool(dev, &cpci, NULL, &cp) == VK_SUCCESS, "command pool created");
        VkCommandBufferAllocateInfo cbai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
        VkCommandBuffer cb; CHECK(h_vkAllocateCommandBuffers(dev, &cbai, &cb) == VK_SUCCESS, "command buffer allocated");
        VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        CHECK(h_vkBeginCommandBuffer(cb, &bi) == VK_SUCCESS, "command buffer begun");
        h_vkCmdSetDepthBounds(cb, .2f, .8f);
        const chdr *hdr = (const chdr *)cb->buf; const c_dyn *cd = (const c_dyn *)(hdr + 1);
        CHECK(cb->n >= sizeof *hdr + sizeof *cd && hdr->op == C_DYN && cd->what == 2 && cd->v[0] == .2f && cd->v[1] == .8f, "vkCmdSetDepthBounds records dynamic bounds");
        h_vkDestroyCommandPool(dev, cp, NULL);
        h_vkDestroyRenderPass(dev, rp, NULL);
    }
    printf("Vulkan descriptors: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
