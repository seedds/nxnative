// A 32-bit integer texture in a slot a shader declares float gets the float view of the same size (tex_float_fit, tbuf_view_format), and the shader takes the bits back with as_type<int>.
// (Metal hands the stored bits over unchanged through such a view, denormals and NaN patterns too: checked on the GPU when this was written)
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

int main(void) { @autoreleasepool {
    int failed = 0;
    failed += tbuf_view_format(MTLPixelFormatR32Uint, NVN_DPF_FLOAT) != MTLPixelFormatR32Float;
    failed += tbuf_view_format(MTLPixelFormatR32Sint, NVN_DPF_FLOAT) != MTLPixelFormatR32Float;
    failed += tbuf_view_format(MTLPixelFormatRG16Uint, NVN_DPF_FLOAT) != MTLPixelFormatRG16Uint;   // no float format of that size keeps its bits
    failed += tbuf_view_format(MTLPixelFormatR32Uint, NVN_DPF_UINT) != MTLPixelFormatR32Uint;
    printf("t_int_float_view: %s\n", failed ? "FAILED" : "ok");
    return failed != 0;
} }
