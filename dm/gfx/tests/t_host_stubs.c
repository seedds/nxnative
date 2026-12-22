// What the tests that link (or #include) hle_nvn.c and hle_bigstack.c without the host need of it: weak definitions, so a test that defines its own keeps it. Every such test links this file, so a new host symbol is stubbed here once
#include <stdint.h>
#ifdef DM_TEST_NVN_SDK
int dm_test_sdk_ounce;
int dm_sdk_ounce(void) { return dm_test_sdk_ounce; }   // t_nvn switches SDK targets through the real TextureInitialize boundary
#endif
__attribute__((weak)) uint64_t g_t0_ns;   // process start time (host main.c), read by hle_nvn's per-frame timing
__attribute__((weak)) _Atomic uint64_t dm_present_ns;   // when the last present was made, for DM_HITCH_DUMP (hle_thread.c)
__attribute__((weak)) int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }   // no guest address space (hle_bigstack.c)
int g_shape_w, g_shape_h; void front_picture_shape(int w, int h) { g_shape_w = w; g_shape_h = h; }   // the shape the present reports to the front end (t_present_crop reads it)
int g_layer_hdr = -1, g_layer_hdr_calls; void front_layer_hdr(int mode) { g_layer_hdr = mode; g_layer_hdr_calls++; }   // the HDR layer the present asks for (t_present_crop reads it)
__attribute__((weak)) int dm_vi_docked_res(int *w, int *h) { (void)w; (void)h; return 0; }   // no vi docked resolution (hle_vi.c), read by hle_vk's surface capabilities
__attribute__((weak)) void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }   // no vi layer crop (hle_vi.c), read by hle_nvn's present
__attribute__((weak)) void dm_device_share(const void *p, uint64_t size, int share) { (void)p; (void)size; (void)share; }   // no SVC layer (hle_svc.c), told of each memory pool's storage by hle_nvn
__attribute__((weak)) int dm_guest_file_active(void) { return 1; }   // no SVC layer (hle_svc.c); standalone graphics tests may still map file-backed buffers (t_file_wire)
__attribute__((weak)) void dm_vi_frame_queued(uint64_t frame, uint64_t at, uint64_t grid, uint64_t tick) { (void)frame; (void)at; (void)grid; (void)tick; }   // no vi layer frame history (hle_vi.c), told of each present by hle_nvn
__attribute__((weak)) void dm_vi_frame_ticket(uint64_t frame, uint64_t ticket) { (void)frame; (void)ticket; }   // no vi layer frame history (hle_vi.c), told of each physical ticket by nvn_queue.inc
__attribute__((weak)) int dm_native_window_offscreen(const void *native) { (void)native; return 0; }   // no off-screen native window (hle_misc.c), read by hle_nvn WindowInitialize
__attribute__((weak)) int vk_spirv_translate(const void *code, unsigned long code_size, const char *key, void *out) { (void)code; (void)code_size; (void)key; (void)out; return 0; }   // no C++ SPIRV-Cross runtime fallback in standalone C tests
__attribute__((weak)) void vk_spirv_free(void *out) { (void)out; }
__attribute__((weak)) int dm_guest_heap_uma_claim(uint64_t *base, unsigned long *size) { if (base) *base = 0; if (size) *size = 0; return 0; }   // no SVC layer (hle_svc.c), read by nvn_mtl's Mode 1 g_heap wrap
__attribute__((weak)) void dm_guest_heap_uma_release(void) {}
