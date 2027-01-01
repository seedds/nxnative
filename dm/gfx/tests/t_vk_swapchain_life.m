// Swap chain images outlive their swap chain only until the presents that showed them are done: vkDestroySwapchainKHR releases them (mtl_ext_tex_release: their serial,
// the residency set, the present path's references), and their presents' pins leave nothing on the deferred-release queue, which no NVN submission drains in a Vulkan game.
// Before, every recreation stranded its images, and every present left a queue entry holding its image for the rest of the session (140 recreations: 420 of 420 alive).
// The presents go to an offscreen layer, so they are committed to the GPU and complete there before their images go.
#include "../vk/hle_vk.m"
#import <QuartzCore/CAMetalLayer.h>
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
static CAMetalLayer *g_test_layer;
void *front_metal_layer(void) { return (__bridge void *)g_test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }
static int g_test_ounce;
int dm_sdk_ounce(void) { return g_test_ounce; }
static int g_test_opmode = 1;
int dm_opmode(void) { return g_test_opmode; }
static int g_test_tv_w, g_test_tv_h;
int dm_vi_docked_res(int *w, int *h) {
    if (!g_test_opmode || !g_test_tv_w) return 0;
    *w = g_test_tv_w; *h = g_test_tv_h;
    return 1;
}
static _Atomic int g_vk_frame_ticks;
void dm_guest_frame_tick(void) { atomic_fetch_add(&g_vk_frame_ticks, 1); }
static int checks, fails;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void test_surface_extent(void) {
    for (int ounce = 0; ounce <= 1; ounce++) {
        for (int docked = 0; docked <= 1; docked++) {
            g_test_ounce = ounce; g_test_opmode = docked;
            VkSurfaceCapabilitiesKHR caps;
            VkResult result = h_vkGetPhysicalDeviceSurfaceCapabilitiesKHR(NULL, NULL, &caps);
            uint32_t w = (ounce || docked) ? 1920 : 1280, h = (ounce || docked) ? 1080 : 720;
            CHECK(result == VK_SUCCESS && caps.currentExtent.width == w && caps.currentExtent.height == h,
                  "Switch %d %s surface is %ux%u, got %ux%u", ounce + 1, docked ? "docked" : "handheld",
                  w, h, caps.currentExtent.width, caps.currentExtent.height);
            CHECK(caps.maxImageExtent.width == 1920 && caps.maxImageExtent.height == 1080,
                  "Switch %d %s default maxImageExtent stays 1920x1080, got %ux%u", ounce + 1,
                  docked ? "docked" : "handheld", caps.maxImageExtent.width, caps.maxImageExtent.height);
        }
    }
    const uint32_t tiers[][2] = {{1280, 720}, {1920, 1080}, {2560, 1440}, {3840, 2160}};
    for (unsigned i = 0; i < sizeof tiers / sizeof *tiers; i++) {
        g_test_ounce = 1; g_test_opmode = 1; g_test_tv_w = tiers[i][0]; g_test_tv_h = tiers[i][1];
        VkSurfaceCapabilitiesKHR caps;
        VkResult result = h_vkGetPhysicalDeviceSurfaceCapabilitiesKHR(NULL, NULL, &caps);
        uint32_t want_max_w = tiers[i][0] > 1920 ? tiers[i][0] : 1920;
        uint32_t want_max_h = tiers[i][1] > 1080 ? tiers[i][1] : 1080;
        CHECK(result == VK_SUCCESS && caps.currentExtent.width == tiers[i][0] && caps.currentExtent.height == tiers[i][1],
              "Switch 2 docked surface matches VI tier %ux%u", tiers[i][0], tiers[i][1]);
        CHECK(caps.maxImageExtent.width == want_max_w && caps.maxImageExtent.height == want_max_h,
              "Switch 2 docked maximum is %ux%u for VI tier %ux%u, got %ux%u",
              want_max_w, want_max_h, tiers[i][0], tiers[i][1], caps.maxImageExtent.width, caps.maxImageExtent.height);
        VkPhysicalDeviceSurfaceInfo2KHR info2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SURFACE_INFO_2_KHR};
        VkSurfaceCapabilities2KHR caps2 = {.sType = VK_STRUCTURE_TYPE_SURFACE_CAPABILITIES_2_KHR};
        VkResult result2 = h_vkGetPhysicalDeviceSurfaceCapabilities2KHR(NULL, &info2, &caps2);
        CHECK(result2 == VK_SUCCESS && caps2.surfaceCapabilities.currentExtent.width == tiers[i][0] &&
              caps2.surfaceCapabilities.currentExtent.height == tiers[i][1] &&
              caps2.surfaceCapabilities.maxImageExtent.width == want_max_w &&
              caps2.surfaceCapabilities.maxImageExtent.height == want_max_h,
              "Capabilities2 matches VI tier %ux%u", tiers[i][0], tiers[i][1]);
    }
    // Switch 1 docked ignores Switch 2 TV tiers; Switch 2 handheld stays 1080p even when a docked tier is configured
    g_test_tv_w = 2560; g_test_tv_h = 1440;
    g_test_ounce = 0; g_test_opmode = 1;
    VkSurfaceCapabilitiesKHR caps;
    CHECK(h_vkGetPhysicalDeviceSurfaceCapabilitiesKHR(NULL, NULL, &caps) == VK_SUCCESS &&
          caps.currentExtent.width == 1920 && caps.currentExtent.height == 1080 &&
          caps.maxImageExtent.width == 1920 && caps.maxImageExtent.height == 1080,
          "Switch 1 docked ignores 1440p TV tier (got %ux%u, max %ux%u)",
          caps.currentExtent.width, caps.currentExtent.height, caps.maxImageExtent.width, caps.maxImageExtent.height);
    g_test_ounce = 1; g_test_opmode = 0;
    CHECK(h_vkGetPhysicalDeviceSurfaceCapabilitiesKHR(NULL, NULL, &caps) == VK_SUCCESS &&
          caps.currentExtent.width == 1920 && caps.currentExtent.height == 1080 &&
          caps.maxImageExtent.width == 1920 && caps.maxImageExtent.height == 1080,
          "Switch 2 handheld stays 1920x1080 with 1440p TV tier configured (got %ux%u, max %ux%u)",
          caps.currentExtent.width, caps.currentExtent.height, caps.maxImageExtent.width, caps.maxImageExtent.height);
    g_test_tv_w = g_test_tv_h = 0;
    g_test_ounce = 0;
    g_test_opmode = 1;
}

enum { CYCLES = 140, FRAMES = 3, IMAGES = 3 };   // more cycles than the present path's window-texture list holds (128)

static void one_cycle(__weak id<MTLTexture> *weak) {
    @autoreleasepool {
        VkSwapchainCreateInfoKHR ci = {.sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR, .minImageCount = IMAGES, .imageFormat = VK_FORMAT_B8G8R8A8_UNORM,
                                       .imageExtent = {64, 32}, .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT, .preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
                                       .compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR, .presentMode = VK_PRESENT_MODE_FIFO_KHR};
        VkSwapchainKHR sc = NULL;
        VkResult result = h_vkCreateSwapchainKHR(&g_device, &ci, NULL, &sc);
        CHECK(result == VK_SUCCESS && sc, "swap chain creation failed: %d", result);
        if (result != VK_SUCCESS || !sc) return;
        for (uint32_t i = 0; i < sc->n; i++) weak[i] = sc->img[i]->tex;
        for (int f = 0; f < FRAMES; f++) {
            uint32_t k;
            result = h_vkAcquireNextImageKHR(&g_device, sc, UINT64_MAX, NULL, NULL, &k);
            CHECK(result == VK_SUCCESS, "acquire failed: %d", result);
            if (result != VK_SUCCESS) break;
            VkPresentInfoKHR pi = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .swapchainCount = 1, .pSwapchains = &sc, .pImageIndices = &k};
            h_vkQueuePresentKHR(NULL, &pi);
        }
        h_vkDestroySwapchainKHR(&g_device, sc, NULL);
    }
}

static int alive(__weak id<MTLTexture> *weak, int n) { int k = 0; @autoreleasepool { for (int i = 0; i < n; i++) k += weak[i] != nil; } return k; }

// Controllable virtual clock, sleep, display-link and ticket hooks for deterministic ownership/timeout tests
static uint64_t g_fake_now, g_fake_done_tk, g_fake_ready_at, g_fake_sleep_total, g_fake_wait_last_tmo;
static int g_fake_sleep_calls, g_fake_wait_calls, g_fake_link_on, g_fake_link_silent, g_fake_link_succeed;
static uint64_t fake_now(void) { return g_fake_now; }
static void fake_sleep(uint64_t ns) { g_fake_sleep_calls++; g_fake_sleep_total += ns; g_fake_now += ns; }
static int fake_ready(uint64_t tk) { return !tk || tk <= g_fake_done_tk || (g_fake_ready_at && g_fake_now >= g_fake_ready_at); }
static int fake_wait(uint64_t tk, uint64_t timeout_ns) {
    g_fake_wait_calls++;
    g_fake_wait_last_tmo = timeout_ns;
    if (fake_ready(tk)) return 1;
    if (g_fake_ready_at && g_fake_ready_at > g_fake_now) {
        uint64_t need = g_fake_ready_at - g_fake_now;
        if (timeout_ns == UINT64_MAX || need <= timeout_ns) { g_fake_now = g_fake_ready_at; g_fake_done_tk = tk; return 1; }
    }
    if (timeout_ns != UINT64_MAX) g_fake_now += timeout_ns;
    return 0;
}
static int fake_link_active(void) { return g_fake_link_on; }
static int fake_link_silent(void) { return g_fake_link_silent; }
static int fake_link_wait(int vsyncs, uint64_t timeout_ns) {
    (void)vsyncs;
    g_fake_now += timeout_ns;
    return g_fake_link_succeed;
}
static void hooks_install(void) {
    g_fake_now = 1000000000ull; g_fake_done_tk = 0; g_fake_ready_at = 0;
    g_fake_sleep_total = 0; g_fake_wait_last_tmo = 0; g_fake_sleep_calls = 0; g_fake_wait_calls = 0;
    g_fake_link_on = 0; g_fake_link_silent = 0; g_fake_link_succeed = 0; g_next_acq = 0;
    g_vk_now_ns = fake_now; g_vk_sleep_ns = fake_sleep; g_vk_ticket_ready = fake_ready; g_vk_ticket_wait = fake_wait;
    g_vk_link_active = fake_link_active; g_vk_link_silent = fake_link_silent; g_vk_link_wait_tick = fake_link_wait;
}
static void hooks_restore(void) {
    g_next_acq = 0;
    g_vk_now_ns = vk_now_default; g_vk_sleep_ns = vk_sleep_default; g_vk_ticket_ready = vk_ticket_ready_default;
    g_vk_ticket_wait = vk_ticket_wait_default; g_vk_link_active = mtl_link_active; g_vk_link_silent = mtl_link_silent; g_vk_link_wait_tick = mtl_link_wait_tick;
}

typedef struct { VkSwapchainKHR sc; uint32_t idx; } delayed_present_arg;
static void *delayed_present_thread(void *p) {
    delayed_present_arg *a = (delayed_present_arg *)p;
    usleep(5 * 1000);
    VkPresentInfoKHR pi = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .swapchainCount = 1, .pSwapchains = &a->sc, .pImageIndices = &a->idx};
    h_vkQueuePresentKHR(NULL, &pi);
    return NULL;
}

static void test_ownership_and_timeouts(void) {
    @autoreleasepool {
        VkSwapchainCreateInfoKHR ci = {.sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR, .minImageCount = IMAGES, .imageFormat = VK_FORMAT_B8G8R8A8_UNORM,
                                       .imageExtent = {64, 32}, .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT, .preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
                                       .compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR, .presentMode = VK_PRESENT_MODE_FIFO_KHR};
        VkSwapchainKHR sc = NULL;
        VkResult result = h_vkCreateSwapchainKHR(&g_device, &ci, NULL, &sc);
        CHECK(result == VK_SUCCESS && sc && sc->n == 3, "create 3-image swapchain");
        if (result != VK_SUCCESS || !sc) return;
        if (sc->n != 3) { h_vkDestroySwapchainKHR(&g_device, sc, NULL); return; }
        VkFence f = NULL;
        VkFenceCreateInfo fci = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        CHECK(h_vkCreateFence(&g_device, &fci, NULL, &f) == VK_SUCCESS && f, "create unsignaled fence");
        if (!f) { h_vkDestroySwapchainKHR(&g_device, sc, NULL); return; }

        hooks_install();
        // 1. Hold image 0 while repeatedly acquiring and presenting the other two: held index 0 is never returned
        uint32_t held0 = 99;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 0, NULL, f, &held0) == VK_SUCCESS && held0 == 0, "zero-timeout acquires ready image 0 without sleeping");
        CHECK(g_fake_sleep_calls == 0 && g_fake_wait_calls == 0 && atomic_load(&f->val) == 0, "zero-timeout ready acquire did not sleep and signaled fence");
        int seen_held = 0, seen1 = 0, seen2 = 0;
        for (int iter = 0; iter < 12; iter++) {
            uint32_t k = 99;
            VkResult r = h_vkAcquireNextImageKHR(&g_device, sc, UINT64_MAX, NULL, NULL, &k);
            CHECK(r == VK_SUCCESS && k < sc->n, "blocking acquire succeeds while image 0 is held");
            if (r != VK_SUCCESS || k >= sc->n) break;
            if (k == held0) seen_held++;
            if (k == 1) seen1++;
            if (k == 2) seen2++;
            VkPresentInfoKHR pi = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .swapchainCount = 1, .pSwapchains = &sc, .pImageIndices = &k};
            h_vkQueuePresentKHR(NULL, &pi);
            g_fake_done_tk = sc->ticket[k];
        }
        CHECK(seen_held == 0 && seen1 > 0 && seen2 > 0, "held image 0 was never returned while acquiring/presenting the other two (%d, %d, %d)", seen_held, seen1, seen2);
        for (uint32_t j = 0; j < sc->n; j++) if (sc->ticket[j]) mtl_present_wait(sc->ticket[j]);

        // 2. Zero-timeout with pending tickets on all unheld images: returns VK_NOT_READY without sleeping, leaving fence and *idx untouched
        sc->ticket[1] = g_fake_done_tk + 10;
        sc->ticket[2] = g_fake_done_tk + 11;
        g_fake_sleep_calls = 0; g_fake_wait_calls = 0;
        atomic_store(&f->val, FENCE_NONE);
        uint32_t sentinel = 0xdeadbeefu;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 0, NULL, f, &sentinel) == VK_NOT_READY, "zero-timeout with pending tickets returns VK_NOT_READY");
        CHECK(g_fake_sleep_calls == 0 && g_fake_wait_calls == 0 && sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE,
              "failed zero-timeout acquire never sleeps and leaves fence and output index untouched");

        // 3. Zero-timeout when all images are held: returns VK_NOT_READY immediately
        sc->held[1] = 1; sc->held[2] = 1;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 0, NULL, f, &sentinel) == VK_NOT_READY, "zero-timeout when all images held returns VK_NOT_READY");
        CHECK(g_fake_sleep_calls == 0 && sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE, "all-held zero-timeout leaves fence and index untouched");
        sc->held[1] = 0; sc->held[2] = 0;

        // 4. Finite timeout expiring during pacing: respects single timeout budget and does not touch fence or *idx
        uint64_t t0 = g_fake_now;
        g_next_acq = t0 + 16000000ull;   // 16 ms until next frame
        g_fake_sleep_calls = 0; g_fake_sleep_total = 0; g_fake_wait_calls = 0;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 5000000ull, NULL, f, &sentinel) == VK_TIMEOUT, "finite timeout expires during pacing");
        CHECK(g_fake_now - t0 == 5000000ull && g_fake_wait_calls == 0 && sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE,
              "pacing-bounded timeout consumed exactly one budget and left fence/index untouched");
        CHECK(g_next_acq == t0 + 16000000ull, "timed-out acquire did not advance g_next_acq");

        // 5. Display-link timeout at finite deadline does NOT fall through to nanosleep while link is alive,
        //    but a link already silent for STALL_NS falls through to ticket wait so short finite acquires can recover
        g_fake_link_on = 1; g_fake_link_silent = 0; g_fake_link_succeed = 0; g_fake_sleep_calls = 0; g_fake_wait_calls = 0;
        t0 = g_fake_now;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 4000000ull, NULL, f, &sentinel) == VK_TIMEOUT, "display-link finite timeout returns VK_TIMEOUT");
        CHECK(g_fake_now - t0 == 4000000ull && g_fake_sleep_calls == 0 && g_fake_wait_calls == 0 && sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE,
              "display-link timeout did not fall through to nanosleep");
        g_fake_link_silent = 1; g_next_acq = g_fake_now; g_fake_wait_calls = 0; g_fake_wait_last_tmo = 0;
        t0 = g_fake_now;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 4000000ull, NULL, f, &sentinel) == VK_TIMEOUT, "silent display link reaches ticket wait on short finite timeout");
        CHECK(g_fake_wait_calls == 1 && g_fake_wait_last_tmo == 4000000ull && g_fake_now - t0 == 4000000ull && g_fake_sleep_calls == 0,
              "silent display link passed full 4 ms budget to ticket wait without extra sleep");
        g_fake_link_on = 0; g_fake_link_silent = 0;

        // 6. Single monotonic deadline shared across pacing (3 ms) + pending ticket wait (remaining 7 ms -> expires at 10 ms total)
        t0 = g_fake_now;
        g_next_acq = t0 + 3000000ull;
        g_fake_ready_at = t0 + 20000000ull;
        g_fake_sleep_calls = 0; g_fake_wait_calls = 0; g_fake_wait_last_tmo = 0;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 10000000ull, NULL, f, &sentinel) == VK_TIMEOUT, "shared budget expires during pending ticket wait");
        CHECK(g_fake_wait_calls == 1 && g_fake_wait_last_tmo == 7000000ull && g_fake_now - t0 == 10000000ull,
              "ticket wait received only remaining 7 ms of 10 ms budget (got %llu, elapsed %llu)",
              (unsigned long long)g_fake_wait_last_tmo, (unsigned long long)(g_fake_now - t0));
        CHECK(sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE, "ticket timeout left fence and index untouched");

        // 7. Pending ticket becomes ready before deadline: picks earliest ticket (index 1) and succeeds
        t0 = g_fake_now;
        g_next_acq = t0 + 2000000ull;
        g_fake_ready_at = t0 + 6000000ull;
        uint32_t got = 99;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 10000000ull, NULL, f, &got) == VK_SUCCESS && got == 1,
              "pending ticket becoming ready within budget returns earliest unheld image (got %u)", got);
        CHECK(g_fake_now - t0 == 6000000ull && sc->held[1] == 1 && atomic_load(&f->val) == 0, "eventual success marked image held and signaled fence");

        // 8. Real clock: all images held -> finite timeout expires cleanly, then concurrent present wakes waiting acquire
        hooks_restore();
        sc->ticket[0] = sc->ticket[1] = sc->ticket[2] = 0;
        sc->held[0] = sc->held[1] = sc->held[2] = 1;
        atomic_store(&f->val, FENCE_NONE);
        sentinel = 0xdeadbeefu;
        uint64_t w0 = now_ns();
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 5000000ull, NULL, f, &sentinel) == VK_TIMEOUT, "all-held real-clock finite wait returns VK_TIMEOUT");
        uint64_t elapsed = now_ns() - w0;
        CHECK(elapsed >= 4000000ull && elapsed < 200000000ull && sentinel == 0xdeadbeefu && atomic_load(&f->val) == FENCE_NONE,
              "all-held real-clock wait respected finite bound (%llu ns) and left fence/index untouched", (unsigned long long)elapsed);

        delayed_present_arg arg = {.sc = sc, .idx = 0};
        pthread_t pt;
        CHECK(!pthread_create(&pt, NULL, delayed_present_thread, &arg), "spawn delayed present thread");
        uint32_t woken = 99;
        CHECK(h_vkAcquireNextImageKHR(&g_device, sc, 500000000ull, NULL, f, &woken) == VK_SUCCESS && woken == 0,
              "concurrent present wakes waiting acquire and returns released index 0 (got %u)", woken);
        pthread_join(pt, NULL);
        CHECK(sc->held[0] == 1 && atomic_load(&f->val) == 0, "woken acquire holds image 0 and signals fence");

        h_vkDestroyFence(&g_device, f, NULL);
        h_vkDestroySwapchainKHR(&g_device, sc, NULL);
    }
}

// Guest pthreads have no enclosing @autoreleasepool; vkMapMemory calls MTLBuffer.contents (NS_RETURNS_INNER_POINTER -> objc_retainAutorelease),
// which without an internal @autoreleasepool in h_vkMapMemory keeps every mapped transient VkDeviceMemory buffer alive until thread exit.
static int g_map_still_alive;
static void *map_memory_lifetime_thread(void *arg) {
    (void)arg;
    for (int i = 0; i < 16; i++) {
        VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = 65536, .memoryTypeIndex = 1};
        VkDeviceMemory m = NULL;
        VkResult r = h_vkAllocateMemory(&g_device, &ai, NULL, &m);
        CHECK(r == VK_SUCCESS && m, "vkAllocateMemory failed: %d", r);
        if (r != VK_SUCCESS || !m) break;
        void *p = NULL;
        r = h_vkMapMemory(&g_device, m, 0, VK_WHOLE_SIZE, 0, &p);
        CHECK(r == VK_SUCCESS && p, "vkMapMemory failed: %d", r);
        __weak id<MTLBuffer> weak_buf = m->buf;
        h_vkUnmapMemory(&g_device, m);
        h_vkFreeMemory(&g_device, m, NULL);
        if (weak_buf != nil) g_map_still_alive++;
    }
    return NULL;
}

static void test_map_memory_lifetime(void) {
    g_map_still_alive = 0;
    pthread_t th;
    CHECK(!pthread_create(&th, NULL, map_memory_lifetime_thread, NULL), "spawn map memory lifetime thread");
    pthread_join(th, NULL);
    CHECK(g_map_still_alive == 0, "%d of 16 mapped VkDeviceMemory buffers stayed alive after vkFreeMemory on a guest pthread", g_map_still_alive);
}

static void test_present_modes_and_mailbox(void) {
    uint32_t n = 0;
    CHECK(h_vkGetPhysicalDeviceSurfacePresentModesKHR(NULL, NULL, &n, NULL) == VK_SUCCESS && n == 2,
          "present modes count query returns 2 modes (got %u)", n);
    VkPresentModeKHR one = VK_PRESENT_MODE_IMMEDIATE_KHR;
    uint32_t k = 1;
    CHECK(h_vkGetPhysicalDeviceSurfacePresentModesKHR(NULL, NULL, &k, &one) == VK_INCOMPLETE && k == 1 && one == VK_PRESENT_MODE_FIFO_KHR,
          "partial present mode query returns VK_INCOMPLETE with FIFO first");
    VkPresentModeKHR modes[4] = {0};
    k = 4;
    CHECK(h_vkGetPhysicalDeviceSurfacePresentModesKHR(NULL, NULL, &k, modes) == VK_SUCCESS && k == 2 &&
          modes[0] == VK_PRESENT_MODE_FIFO_KHR && modes[1] == VK_PRESENT_MODE_MAILBOX_KHR,
          "full present mode query returns FIFO and MAILBOX");
    @autoreleasepool {
        VkSwapchainCreateInfoKHR ci = {.sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR, .minImageCount = 3, .imageFormat = VK_FORMAT_B8G8R8A8_UNORM,
                                       .imageExtent = {64, 32}, .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT, .preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
                                       .compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR, .presentMode = VK_PRESENT_MODE_MAILBOX_KHR};
        VkSwapchainKHR sc = NULL;
        CHECK(h_vkCreateSwapchainKHR(&g_device, &ci, NULL, &sc) == VK_SUCCESS && sc && sc->n == 3, "create 3-image MAILBOX swapchain");
        if (sc) {
            uint32_t idx = 99;
            CHECK(h_vkAcquireNextImageKHR(&g_device, sc, UINT64_MAX, NULL, NULL, &idx) == VK_SUCCESS && idx < sc->n, "acquire on MAILBOX swapchain");
            VkPresentInfoKHR pi = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .swapchainCount = 1, .pSwapchains = &sc, .pImageIndices = &idx};
            CHECK(h_vkQueuePresentKHR(NULL, &pi) == VK_SUCCESS, "present on MAILBOX swapchain");
            h_vkDestroySwapchainKHR(&g_device, sc, NULL);
        }
    }
}

int main(void) {
    static __weak id<MTLTexture> weak[CYCLES][4];
    @autoreleasepool {
        dev_init();
        g_test_layer = [CAMetalLayer layer]; g_test_layer.device = (__bridge id<MTLDevice>)mtl_device(); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        g_test_layer.framebufferOnly = NO; g_test_layer.drawableSize = CGSizeMake(64, 32);
    }
    test_present_modes_and_mailbox();
    test_surface_extent();
    test_ownership_and_timeouts();
    test_map_memory_lifetime();
    int ticks_before = atomic_load(&g_vk_frame_ticks);
    for (int c = 0; c < CYCLES; c++) one_cycle(weak[c]);
    CHECK(atomic_load(&g_vk_frame_ticks) == ticks_before + CYCLES * FRAMES,
          "each Vulkan vkQueuePresentKHR drives dm_guest_frame_tick once");
    int left = 0;
    for (int tries = 0; tries < 200; tries++) {   // up to 2 s for the presents' completions and the releases behind them
        left = 0; for (int c = 0; c < CYCLES; c++) left += alive(weak[c], IMAGES);
        if (!left) break;
        usleep(10 * 1000);
    }
    CHECK(left == 0, "%d of %d swap chain images are still alive after their swap chains were destroyed", left, CYCLES * IMAGES);
    printf("t_vk_swapchain_life: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
