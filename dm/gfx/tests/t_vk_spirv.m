// Runtime SPIR-V -> Metal Shading Language fallback tests (dm/gfx/vk/vk_spirv.cpp + hle_vk.m).
// Exercises graphics (non-main entry points, UBO renumbering, push constants, flip-vert-y, precise::max NaN handling),
// dual-source blending, compute dispatch, multi-entry SPIR-V, fix_strides, cache reuse, and malformed-input rejection
// with no offline vk_shaders.metallib.
#include "../vk/hle_vk.m"
#include <math.h>
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void dm_vi_layer_crop(int c[4]) { c[0] = c[1] = c[2] = c[3] = 0; }
int dm_opmode(void) { return 1; }
static int checks, fails;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

// Full-screen triangle vertex shader, entry point "ShaderFunction1", UBO at set=0 binding=3.
static const uint32_t k_vs_tri[] = {
    0x07230203u, 0x00010000u, 0x0008000bu, 0x00000038u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x000a000fu, 0x00000000u, 0x00000004u, 0x64616853u, 0x75467265u, 0x6974636eu, 0x00316e6fu, 0x00000018u,
    0x0000001cu, 0x00000030u, 0x00030003u, 0x00000002u, 0x000001c2u, 0x00060005u, 0x00000004u, 0x64616853u,
    0x75467265u, 0x6974636eu, 0x00316e6fu, 0x00030005u, 0x0000000cu, 0x00736f70u, 0x00060005u, 0x00000016u,
    0x505f6c67u, 0x65567265u, 0x78657472u, 0x00000000u, 0x00060006u, 0x00000016u, 0x00000000u, 0x505f6c67u,
    0x7469736fu, 0x006e6f69u, 0x00070006u, 0x00000016u, 0x00000001u, 0x505f6c67u, 0x746e696fu, 0x657a6953u,
    0x00000000u, 0x00070006u, 0x00000016u, 0x00000002u, 0x435f6c67u, 0x4470696cu, 0x61747369u, 0x0065636eu,
    0x00070006u, 0x00000016u, 0x00000003u, 0x435f6c67u, 0x446c6c75u, 0x61747369u, 0x0065636eu, 0x00030005u,
    0x00000018u, 0x00000000u, 0x00060005u, 0x0000001cu, 0x565f6c67u, 0x65747265u, 0x646e4978u, 0x00007865u,
    0x00030005u, 0x00000021u, 0x004f4255u, 0x00050006u, 0x00000021u, 0x00000000u, 0x6c616373u, 0x00000065u,
    0x00030005u, 0x00000023u, 0x00000000u, 0x00040005u, 0x00000030u, 0x76755f76u, 0x00000000u, 0x00030047u,
    0x00000016u, 0x00000002u, 0x00050048u, 0x00000016u, 0x00000000u, 0x0000000bu, 0x00000000u, 0x00050048u,
    0x00000016u, 0x00000001u, 0x0000000bu, 0x00000001u, 0x00050048u, 0x00000016u, 0x00000002u, 0x0000000bu,
    0x00000003u, 0x00050048u, 0x00000016u, 0x00000003u, 0x0000000bu, 0x00000004u, 0x00040047u, 0x0000001cu,
    0x0000000bu, 0x0000002au, 0x00030047u, 0x00000021u, 0x00000002u, 0x00050048u, 0x00000021u, 0x00000000u,
    0x00000023u, 0x00000000u, 0x00040047u, 0x00000023u, 0x00000021u, 0x00000003u, 0x00040047u, 0x00000023u,
    0x00000022u, 0x00000000u, 0x00040047u, 0x00000030u, 0x0000001eu, 0x00000000u, 0x00020013u, 0x00000002u,
    0x00030021u, 0x00000003u, 0x00000002u, 0x00030016u, 0x00000006u, 0x00000020u, 0x00040017u, 0x00000007u,
    0x00000006u, 0x00000002u, 0x00040015u, 0x00000008u, 0x00000020u, 0x00000000u, 0x0004002bu, 0x00000008u,
    0x00000009u, 0x00000003u, 0x0004001cu, 0x0000000au, 0x00000007u, 0x00000009u, 0x00040020u, 0x0000000bu,
    0x00000007u, 0x0000000au, 0x0004002bu, 0x00000006u, 0x0000000du, 0xbf800000u, 0x0005002cu, 0x00000007u,
    0x0000000eu, 0x0000000du, 0x0000000du, 0x0004002bu, 0x00000006u, 0x0000000fu, 0x40400000u, 0x0005002cu,
    0x00000007u, 0x00000010u, 0x0000000fu, 0x0000000du, 0x0005002cu, 0x00000007u, 0x00000011u, 0x0000000du,
    0x0000000fu, 0x0006002cu, 0x0000000au, 0x00000012u, 0x0000000eu, 0x00000010u, 0x00000011u, 0x00040017u,
    0x00000013u, 0x00000006u, 0x00000004u, 0x0004002bu, 0x00000008u, 0x00000014u, 0x00000001u, 0x0004001cu,
    0x00000015u, 0x00000006u, 0x00000014u, 0x0006001eu, 0x00000016u, 0x00000013u, 0x00000006u, 0x00000015u,
    0x00000015u, 0x00040020u, 0x00000017u, 0x00000003u, 0x00000016u, 0x0004003bu, 0x00000017u, 0x00000018u,
    0x00000003u, 0x00040015u, 0x00000019u, 0x00000020u, 0x00000001u, 0x0004002bu, 0x00000019u, 0x0000001au,
    0x00000000u, 0x00040020u, 0x0000001bu, 0x00000001u, 0x00000019u, 0x0004003bu, 0x0000001bu, 0x0000001cu,
    0x00000001u, 0x00040020u, 0x0000001eu, 0x00000007u, 0x00000007u, 0x0003001eu, 0x00000021u, 0x00000006u,
    0x00040020u, 0x00000022u, 0x00000002u, 0x00000021u, 0x0004003bu, 0x00000022u, 0x00000023u, 0x00000002u,
    0x00040020u, 0x00000024u, 0x00000002u, 0x00000006u, 0x0004002bu, 0x00000006u, 0x00000028u, 0x00000000u,
    0x0004002bu, 0x00000006u, 0x00000029u, 0x3f800000u, 0x00040020u, 0x0000002du, 0x00000003u, 0x00000013u,
    0x00040020u, 0x0000002fu, 0x00000003u, 0x00000007u, 0x0004003bu, 0x0000002fu, 0x00000030u, 0x00000003u,
    0x0004002bu, 0x00000006u, 0x00000034u, 0x3f000000u, 0x00050036u, 0x00000002u, 0x00000004u, 0x00000000u,
    0x00000003u, 0x000200f8u, 0x00000005u, 0x0004003bu, 0x0000000bu, 0x0000000cu, 0x00000007u, 0x0003003eu,
    0x0000000cu, 0x00000012u, 0x0004003du, 0x00000019u, 0x0000001du, 0x0000001cu, 0x00050041u, 0x0000001eu,
    0x0000001fu, 0x0000000cu, 0x0000001du, 0x0004003du, 0x00000007u, 0x00000020u, 0x0000001fu, 0x00050041u,
    0x00000024u, 0x00000025u, 0x00000023u, 0x0000001au, 0x0004003du, 0x00000006u, 0x00000026u, 0x00000025u,
    0x0005008eu, 0x00000007u, 0x00000027u, 0x00000020u, 0x00000026u, 0x00050051u, 0x00000006u, 0x0000002au,
    0x00000027u, 0x00000000u, 0x00050051u, 0x00000006u, 0x0000002bu, 0x00000027u, 0x00000001u, 0x00070050u,
    0x00000013u, 0x0000002cu, 0x0000002au, 0x0000002bu, 0x00000028u, 0x00000029u, 0x00050041u, 0x0000002du,
    0x0000002eu, 0x00000018u, 0x0000001au, 0x0003003eu, 0x0000002eu, 0x0000002cu, 0x0004003du, 0x00000019u,
    0x00000031u, 0x0000001cu, 0x00050041u, 0x0000001eu, 0x00000032u, 0x0000000cu, 0x00000031u, 0x0004003du,
    0x00000007u, 0x00000033u, 0x00000032u, 0x0005008eu, 0x00000007u, 0x00000035u, 0x00000033u, 0x00000034u,
    0x00050050u, 0x00000007u, 0x00000036u, 0x00000034u, 0x00000034u, 0x00050081u, 0x00000007u, 0x00000037u,
    0x00000035u, 0x00000036u, 0x0003003eu, 0x00000030u, 0x00000037u, 0x000100fdu, 0x00010038u,
};

// Fragment shader, entry point "ShaderFunction2", UBO at set=0 binding=5, push constant vec4, precise::max(0.25, NaN).
static const uint32_t k_fs_color[] = {
    0x07230203u, 0x00010000u, 0x0008000bu, 0x00000036u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x0009000fu, 0x00000004u, 0x00000004u, 0x64616853u, 0x75467265u, 0x6974636eu, 0x00326e6fu, 0x0000001au,
    0x0000002au, 0x00030010u, 0x00000004u, 0x00000007u, 0x00030003u, 0x00000002u, 0x000001c2u, 0x00060005u,
    0x00000004u, 0x64616853u, 0x75467265u, 0x6974636eu, 0x00326e6fu, 0x00040005u, 0x00000008u, 0x766e616eu,
    0x00000000u, 0x00030005u, 0x0000000au, 0x004f4255u, 0x00050006u, 0x0000000au, 0x00000000u, 0x746e6974u,
    0x00000000u, 0x00060006u, 0x0000000au, 0x00000001u, 0x6f72657au, 0x6c61765fu, 0x00000000u, 0x00030005u,
    0x0000000cu, 0x00000000u, 0x00030005u, 0x00000015u, 0x0000006du, 0x00040005u, 0x0000001au, 0x5f74756fu,
    0x006c6f63u, 0x00030005u, 0x00000020u, 0x00004350u, 0x00050006u, 0x00000020u, 0x00000000u, 0x5f646461u,
    0x006c6f63u, 0x00030005u, 0x00000022u, 0x00000000u, 0x00040005u, 0x0000002au, 0x76755f76u, 0x00000000u,
    0x00030047u, 0x0000000au, 0x00000002u, 0x00050048u, 0x0000000au, 0x00000000u, 0x00000023u, 0x00000000u,
    0x00050048u, 0x0000000au, 0x00000001u, 0x00000023u, 0x00000010u, 0x00040047u, 0x0000000cu, 0x00000021u,
    0x00000005u, 0x00040047u, 0x0000000cu, 0x00000022u, 0x00000000u, 0x00040047u, 0x0000001au, 0x0000001eu,
    0x00000000u, 0x00030047u, 0x00000020u, 0x00000002u, 0x00050048u, 0x00000020u, 0x00000000u, 0x00000023u,
    0x00000000u, 0x00040047u, 0x0000002au, 0x0000001eu, 0x00000000u, 0x00020013u, 0x00000002u, 0x00030021u,
    0x00000003u, 0x00000002u, 0x00030016u, 0x00000006u, 0x00000020u, 0x00040020u, 0x00000007u, 0x00000007u,
    0x00000006u, 0x00040017u, 0x00000009u, 0x00000006u, 0x00000004u, 0x0004001eu, 0x0000000au, 0x00000009u,
    0x00000006u, 0x00040020u, 0x0000000bu, 0x00000002u, 0x0000000au, 0x0004003bu, 0x0000000bu, 0x0000000cu,
    0x00000002u, 0x00040015u, 0x0000000du, 0x00000020u, 0x00000001u, 0x0004002bu, 0x0000000du, 0x0000000eu,
    0x00000001u, 0x00040020u, 0x0000000fu, 0x00000002u, 0x00000006u, 0x0004002bu, 0x00000006u, 0x00000016u,
    0x3e800000u, 0x00040020u, 0x00000019u, 0x00000003u, 0x00000009u, 0x0004003bu, 0x00000019u, 0x0000001au,
    0x00000003u, 0x0004002bu, 0x0000000du, 0x0000001bu, 0x00000000u, 0x00040015u, 0x0000001cu, 0x00000020u,
    0x00000000u, 0x0004002bu, 0x0000001cu, 0x0000001du, 0x00000000u, 0x0003001eu, 0x00000020u, 0x00000009u,
    0x00040020u, 0x00000021u, 0x00000009u, 0x00000020u, 0x0004003bu, 0x00000021u, 0x00000022u, 0x00000009u,
    0x00040020u, 0x00000023u, 0x00000009u, 0x00000006u, 0x00040017u, 0x00000028u, 0x00000006u, 0x00000002u,
    0x00040020u, 0x00000029u, 0x00000001u, 0x00000028u, 0x0004003bu, 0x00000029u, 0x0000002au, 0x00000001u,
    0x0004002bu, 0x0000001cu, 0x0000002bu, 0x00000001u, 0x00040020u, 0x0000002cu, 0x00000001u, 0x00000006u,
    0x0004002bu, 0x00000006u, 0x0000002fu, 0x3f000000u, 0x00020014u, 0x00000030u, 0x0004002bu, 0x00000006u,
    0x00000032u, 0x3f800000u, 0x0004002bu, 0x00000006u, 0x00000033u, 0x00000000u, 0x00050036u, 0x00000002u,
    0x00000004u, 0x00000000u, 0x00000003u, 0x000200f8u, 0x00000005u, 0x0004003bu, 0x00000007u, 0x00000008u,
    0x00000007u, 0x0004003bu, 0x00000007u, 0x00000015u, 0x00000007u, 0x00050041u, 0x0000000fu, 0x00000010u,
    0x0000000cu, 0x0000000eu, 0x0004003du, 0x00000006u, 0x00000011u, 0x00000010u, 0x00050041u, 0x0000000fu,
    0x00000012u, 0x0000000cu, 0x0000000eu, 0x0004003du, 0x00000006u, 0x00000013u, 0x00000012u, 0x00050088u,
    0x00000006u, 0x00000014u, 0x00000011u, 0x00000013u, 0x0003003eu, 0x00000008u, 0x00000014u, 0x0004003du,
    0x00000006u, 0x00000017u, 0x00000008u, 0x0007000cu, 0x00000006u, 0x00000018u, 0x00000001u, 0x00000028u,
    0x00000016u, 0x00000017u, 0x0003003eu, 0x00000015u, 0x00000018u, 0x00060041u, 0x0000000fu, 0x0000001eu,
    0x0000000cu, 0x0000001bu, 0x0000001du, 0x0004003du, 0x00000006u, 0x0000001fu, 0x0000001eu, 0x00060041u,
    0x00000023u, 0x00000024u, 0x00000022u, 0x0000001bu, 0x0000001du, 0x0004003du, 0x00000006u, 0x00000025u,
    0x00000024u, 0x00050081u, 0x00000006u, 0x00000026u, 0x0000001fu, 0x00000025u, 0x0004003du, 0x00000006u,
    0x00000027u, 0x00000015u, 0x00050041u, 0x0000002cu, 0x0000002du, 0x0000002au, 0x0000002bu, 0x0004003du,
    0x00000006u, 0x0000002eu, 0x0000002du, 0x000500bau, 0x00000030u, 0x00000031u, 0x0000002eu, 0x0000002fu,
    0x000600a9u, 0x00000006u, 0x00000034u, 0x00000031u, 0x00000032u, 0x00000033u, 0x00070050u, 0x00000009u,
    0x00000035u, 0x00000026u, 0x00000027u, 0x00000034u, 0x00000032u, 0x0003003eu, 0x0000001au, 0x00000035u,
    0x000100fdu, 0x00010038u,
};

// Compute shader: reads vec4 in[0], computes n = normalize(in[0].xyz), s = max(0, dot(vec3(0.1, 0.1, 0.99), n)),
// a = dot(vec3(1, s, s*s), vec3(1, 0, 0)), writes vec4(n.x, n.y, s, a) to out[1].
// Exercises precise::normalize on near-FLT_MIN/subnormal inputs (e.g. uninitialized GX lightDir on Apple Silicon).
static const uint32_t k_cs_norm[] = {
    0x07230203u, 0x00010300u, 0x00070000u, 0x00000023u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x0005000fu, 0x00000005u, 0x00000002u, 0x6e69616du, 0x00000000u, 0x00060010u, 0x00000002u, 0x00000011u,
    0x00000001u, 0x00000001u, 0x00000001u, 0x00030047u, 0x00000003u, 0x00000002u, 0x00050048u, 0x00000003u,
    0x00000000u, 0x00000023u, 0x00000000u, 0x00050048u, 0x00000003u, 0x00000001u, 0x00000023u, 0x00000010u,
    0x00040047u, 0x00000004u, 0x00000022u, 0x00000000u, 0x00040047u, 0x00000004u, 0x00000021u, 0x00000000u,
    0x00020013u, 0x00000005u, 0x00030021u, 0x00000006u, 0x00000005u, 0x00030016u, 0x00000007u, 0x00000020u,
    0x00040017u, 0x00000008u, 0x00000007u, 0x00000003u, 0x00040017u, 0x00000009u, 0x00000007u, 0x00000004u,
    0x00040015u, 0x0000000au, 0x00000020u, 0x00000001u, 0x0004002bu, 0x0000000au, 0x0000000bu, 0x00000000u,
    0x0004002bu, 0x0000000au, 0x0000000cu, 0x00000001u, 0x0004002bu, 0x00000007u, 0x0000000du, 0x00000000u,
    0x0004002bu, 0x00000007u, 0x0000000eu, 0x3f800000u, 0x0004002bu, 0x00000007u, 0x0000000fu, 0x3dcccccdu,
    0x0004002bu, 0x00000007u, 0x00000010u, 0x3f7d70a4u, 0x0006002cu, 0x00000008u, 0x00000011u, 0x0000000fu,
    0x0000000fu, 0x00000010u, 0x0006002cu, 0x00000008u, 0x00000012u, 0x0000000eu, 0x0000000du, 0x0000000du,
    0x0004001eu, 0x00000003u, 0x00000009u, 0x00000009u, 0x00040020u, 0x00000013u, 0x0000000cu, 0x00000003u,
    0x00040020u, 0x00000014u, 0x0000000cu, 0x00000009u, 0x0004003bu, 0x00000013u, 0x00000004u, 0x0000000cu,
    0x00050036u, 0x00000005u, 0x00000002u, 0x00000000u, 0x00000006u, 0x000200f8u, 0x00000015u, 0x00050041u,
    0x00000014u, 0x00000016u, 0x00000004u, 0x0000000bu, 0x0004003du, 0x00000009u, 0x00000017u, 0x00000016u,
    0x0008004fu, 0x00000008u, 0x00000018u, 0x00000017u, 0x00000017u, 0x00000000u, 0x00000001u, 0x00000002u,
    0x0006000cu, 0x00000008u, 0x00000019u, 0x00000001u, 0x00000045u, 0x00000018u, 0x00050094u, 0x00000007u,
    0x0000001au, 0x00000011u, 0x00000019u, 0x0007000cu, 0x00000007u, 0x0000001bu, 0x00000001u, 0x00000028u,
    0x0000000du, 0x0000001au, 0x00050085u, 0x00000007u, 0x0000001cu, 0x0000001bu, 0x0000001bu, 0x00060050u,
    0x00000008u, 0x0000001du, 0x0000000eu, 0x0000001bu, 0x0000001cu, 0x00050094u, 0x00000007u, 0x0000001eu,
    0x0000001du, 0x00000012u, 0x00050051u, 0x00000007u, 0x0000001fu, 0x00000019u, 0x00000000u, 0x00050051u,
    0x00000007u, 0x00000020u, 0x00000019u, 0x00000001u, 0x00070050u, 0x00000009u, 0x00000021u, 0x0000001fu,
    0x00000020u, 0x0000001bu, 0x0000001eu, 0x00050041u, 0x00000014u, 0x00000022u, 0x00000004u, 0x0000000cu,
    0x0003003eu, 0x00000022u, 0x00000021u, 0x000100fdu, 0x00010038u,
};

// Dual-source fragment shader: color(0) = (0.2, 0.4, 0.6, 1.0), color(1) = (0.5, 0.5, 0.5, 1.0).
static const uint32_t k_fs_dual[] = {
    0x07230203u, 0x00010000u, 0x0008000bu, 0x00000012u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x0007000fu, 0x00000004u, 0x00000004u, 0x6e69616du, 0x00000000u, 0x00000009u, 0x0000000fu, 0x00030010u,
    0x00000004u, 0x00000007u, 0x00030003u, 0x00000002u, 0x000001c2u, 0x00040005u, 0x00000004u, 0x6e69616du,
    0x00000000u, 0x00030005u, 0x00000009u, 0x00003063u, 0x00030005u, 0x0000000fu, 0x00003163u, 0x00040047u,
    0x00000009u, 0x0000001eu, 0x00000000u, 0x00040047u, 0x0000000fu, 0x0000001eu, 0x00000001u, 0x00020013u,
    0x00000002u, 0x00030021u, 0x00000003u, 0x00000002u, 0x00030016u, 0x00000006u, 0x00000020u, 0x00040017u,
    0x00000007u, 0x00000006u, 0x00000004u, 0x00040020u, 0x00000008u, 0x00000003u, 0x00000007u, 0x0004003bu,
    0x00000008u, 0x00000009u, 0x00000003u, 0x0004002bu, 0x00000006u, 0x0000000au, 0x3e4ccccdu, 0x0004002bu,
    0x00000006u, 0x0000000bu, 0x3ecccccdu, 0x0004002bu, 0x00000006u, 0x0000000cu, 0x3f19999au, 0x0004002bu,
    0x00000006u, 0x0000000du, 0x3f800000u, 0x0007002cu, 0x00000007u, 0x0000000eu, 0x0000000au, 0x0000000bu,
    0x0000000cu, 0x0000000du, 0x0004003bu, 0x00000008u, 0x0000000fu, 0x00000003u, 0x0004002bu, 0x00000006u,
    0x00000010u, 0x3f000000u, 0x0007002cu, 0x00000007u, 0x00000011u, 0x00000010u, 0x00000010u, 0x00000010u,
    0x0000000du, 0x00050036u, 0x00000002u, 0x00000004u, 0x00000000u, 0x00000003u, 0x000200f8u, 0x00000005u,
    0x0003003eu, 0x00000009u, 0x0000000eu, 0x0003003eu, 0x0000000fu, 0x00000011u, 0x000100fdu, 0x00010038u,
};

// Compute shader (1x1x1), SSBO at set=0 binding=4, push constant uint delta: data[i] += delta.
static const uint32_t k_cs_add[] = {
    0x07230203u, 0x00010000u, 0x0008000bu, 0x00000025u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x0006000fu, 0x00000005u, 0x00000004u, 0x6e69616du, 0x00000000u, 0x0000000bu, 0x00060010u, 0x00000004u,
    0x00000011u, 0x00000001u, 0x00000001u, 0x00000001u, 0x00030003u, 0x00000002u, 0x000001c2u, 0x00040005u,
    0x00000004u, 0x6e69616du, 0x00000000u, 0x00030005u, 0x00000008u, 0x00000069u, 0x00080005u, 0x0000000bu,
    0x475f6c67u, 0x61626f6cu, 0x766e496cu, 0x7461636fu, 0x496e6f69u, 0x00000044u, 0x00040005u, 0x00000011u,
    0x4274754fu, 0x00006675u, 0x00050006u, 0x00000011u, 0x00000000u, 0x61746164u, 0x00000000u, 0x00030005u,
    0x00000013u, 0x00000000u, 0x00030005u, 0x0000001bu, 0x00004350u, 0x00050006u, 0x0000001bu, 0x00000000u,
    0x746c6564u, 0x00000061u, 0x00030005u, 0x0000001du, 0x00000000u, 0x00040047u, 0x0000000bu, 0x0000000bu,
    0x0000001cu, 0x00040047u, 0x00000010u, 0x00000006u, 0x00000004u, 0x00030047u, 0x00000011u, 0x00000003u,
    0x00050048u, 0x00000011u, 0x00000000u, 0x00000023u, 0x00000000u, 0x00040047u, 0x00000013u, 0x00000021u,
    0x00000004u, 0x00040047u, 0x00000013u, 0x00000022u, 0x00000000u, 0x00030047u, 0x0000001bu, 0x00000002u,
    0x00050048u, 0x0000001bu, 0x00000000u, 0x00000023u, 0x00000000u, 0x00040047u, 0x00000024u, 0x0000000bu,
    0x00000019u, 0x00020013u, 0x00000002u, 0x00030021u, 0x00000003u, 0x00000002u, 0x00040015u, 0x00000006u,
    0x00000020u, 0x00000000u, 0x00040020u, 0x00000007u, 0x00000007u, 0x00000006u, 0x00040017u, 0x00000009u,
    0x00000006u, 0x00000003u, 0x00040020u, 0x0000000au, 0x00000001u, 0x00000009u, 0x0004003bu, 0x0000000au,
    0x0000000bu, 0x00000001u, 0x0004002bu, 0x00000006u, 0x0000000cu, 0x00000000u, 0x00040020u, 0x0000000du,
    0x00000001u, 0x00000006u, 0x0003001du, 0x00000010u, 0x00000006u, 0x0003001eu, 0x00000011u, 0x00000010u,
    0x00040020u, 0x00000012u, 0x00000002u, 0x00000011u, 0x0004003bu, 0x00000012u, 0x00000013u, 0x00000002u,
    0x00040015u, 0x00000014u, 0x00000020u, 0x00000001u, 0x0004002bu, 0x00000014u, 0x00000015u, 0x00000000u,
    0x00040020u, 0x00000018u, 0x00000002u, 0x00000006u, 0x0003001eu, 0x0000001bu, 0x00000006u, 0x00040020u,
    0x0000001cu, 0x00000009u, 0x0000001bu, 0x0004003bu, 0x0000001cu, 0x0000001du, 0x00000009u, 0x00040020u,
    0x0000001eu, 0x00000009u, 0x00000006u, 0x0004002bu, 0x00000006u, 0x00000023u, 0x00000001u, 0x0006002cu,
    0x00000009u, 0x00000024u, 0x00000023u, 0x00000023u, 0x00000023u, 0x00050036u, 0x00000002u, 0x00000004u,
    0x00000000u, 0x00000003u, 0x000200f8u, 0x00000005u, 0x0004003bu, 0x00000007u, 0x00000008u, 0x00000007u,
    0x00050041u, 0x0000000du, 0x0000000eu, 0x0000000bu, 0x0000000cu, 0x0004003du, 0x00000006u, 0x0000000fu,
    0x0000000eu, 0x0003003eu, 0x00000008u, 0x0000000fu, 0x0004003du, 0x00000006u, 0x00000016u, 0x00000008u,
    0x0004003du, 0x00000006u, 0x00000017u, 0x00000008u, 0x00060041u, 0x00000018u, 0x00000019u, 0x00000013u,
    0x00000015u, 0x00000017u, 0x0004003du, 0x00000006u, 0x0000001au, 0x00000019u, 0x00050041u, 0x0000001eu,
    0x0000001fu, 0x0000001du, 0x00000015u, 0x0004003du, 0x00000006u, 0x00000020u, 0x0000001fu, 0x00050080u,
    0x00000006u, 0x00000021u, 0x0000001au, 0x00000020u, 0x00060041u, 0x00000018u, 0x00000022u, 0x00000013u,
    0x00000015u, 0x00000016u, 0x0003003eu, 0x00000022u, 0x00000021u, 0x000100fdu, 0x00010038u,
};

// Multi-entry SPIR-V module: vertex "vs_entry" + fragment "fs_entry" (solid green).
static const uint32_t k_multi[] = {
    0x07230203u, 0x00010600u, 0x00070000u, 0x0000001fu, 0x00000000u, 0x00020011u, 0x00000001u, 0x0003000eu,
    0x00000000u, 0x00000001u, 0x0008000fu, 0x00000000u, 0x00000001u, 0x655f7376u, 0x7972746eu, 0x00000000u,
    0x00000002u, 0x00000003u, 0x0007000fu, 0x00000004u, 0x00000004u, 0x655f7366u, 0x7972746eu, 0x00000000u,
    0x00000005u, 0x00030010u, 0x00000004u, 0x00000007u, 0x00040047u, 0x00000002u, 0x0000000bu, 0x00000000u,
    0x00040047u, 0x00000003u, 0x0000000bu, 0x0000002au, 0x00040047u, 0x00000005u, 0x0000001eu, 0x00000000u,
    0x00020013u, 0x00000006u, 0x00020014u, 0x00000007u, 0x00030021u, 0x00000008u, 0x00000006u, 0x00030016u,
    0x00000009u, 0x00000020u, 0x00040015u, 0x0000000au, 0x00000020u, 0x00000001u, 0x00040017u, 0x0000000bu,
    0x00000009u, 0x00000004u, 0x00040020u, 0x0000000cu, 0x00000003u, 0x0000000bu, 0x00040020u, 0x0000000du,
    0x00000001u, 0x0000000au, 0x0004003bu, 0x0000000cu, 0x00000002u, 0x00000003u, 0x0004003bu, 0x0000000du,
    0x00000003u, 0x00000001u, 0x0004003bu, 0x0000000cu, 0x00000005u, 0x00000003u, 0x0004002bu, 0x00000009u,
    0x0000000eu, 0x00000000u, 0x0004002bu, 0x00000009u, 0x0000000fu, 0x3f800000u, 0x0004002bu, 0x00000009u,
    0x00000010u, 0xbf800000u, 0x0004002bu, 0x00000009u, 0x00000011u, 0x40400000u, 0x0004002bu, 0x0000000au,
    0x00000012u, 0x00000000u, 0x0004002bu, 0x0000000au, 0x00000013u, 0x00000001u, 0x0007002cu, 0x0000000bu,
    0x00000014u, 0x0000000eu, 0x0000000fu, 0x0000000eu, 0x0000000fu, 0x0007002cu, 0x0000000bu, 0x00000015u,
    0x00000010u, 0x00000010u, 0x0000000eu, 0x0000000fu, 0x0007002cu, 0x0000000bu, 0x00000016u, 0x00000011u,
    0x00000010u, 0x0000000eu, 0x0000000fu, 0x0007002cu, 0x0000000bu, 0x00000017u, 0x00000010u, 0x00000011u,
    0x0000000eu, 0x0000000fu, 0x00050036u, 0x00000006u, 0x00000001u, 0x00000000u, 0x00000008u, 0x000200f8u,
    0x00000018u, 0x0004003du, 0x0000000au, 0x00000019u, 0x00000003u, 0x000500aau, 0x00000007u, 0x0000001au,
    0x00000019u, 0x00000012u, 0x000500aau, 0x00000007u, 0x0000001bu, 0x00000019u, 0x00000013u, 0x000600a9u,
    0x0000000bu, 0x0000001cu, 0x0000001bu, 0x00000016u, 0x00000017u, 0x000600a9u, 0x0000000bu, 0x0000001du,
    0x0000001au, 0x00000015u, 0x0000001cu, 0x0003003eu, 0x00000002u, 0x0000001du, 0x000100fdu, 0x00010038u,
    0x00050036u, 0x00000006u, 0x00000004u, 0x00000000u, 0x00000008u, 0x000200f8u, 0x0000001eu, 0x0003003eu,
    0x00000005u, 0x00000014u, 0x000100fdu, 0x00010038u,
};

// Fragment shader with ArrayStride on OpMemberDecorate instead of OpTypeArray (fix_strides).
static const uint32_t k_stride[] = {
    0x07230203u, 0x00010000u, 0x00070000u, 0x00000014u, 0x00000000u, 0x00020011u, 0x00000001u, 0x0003000eu,
    0x00000000u, 0x00000001u, 0x0006000fu, 0x00000004u, 0x00000001u, 0x6e69616du, 0x00000000u, 0x00000002u,
    0x00030010u, 0x00000001u, 0x00000007u, 0x00040047u, 0x00000002u, 0x0000001eu, 0x00000000u, 0x00030047u,
    0x00000003u, 0x00000002u, 0x00050048u, 0x00000003u, 0x00000000u, 0x00000023u, 0x00000000u, 0x00050048u,
    0x00000003u, 0x00000000u, 0x00000006u, 0x00000010u, 0x00040047u, 0x00000004u, 0x00000022u, 0x00000000u,
    0x00040047u, 0x00000004u, 0x00000021u, 0x00000000u, 0x00020013u, 0x00000005u, 0x00030021u, 0x00000006u,
    0x00000005u, 0x00030016u, 0x00000007u, 0x00000020u, 0x00040015u, 0x00000008u, 0x00000020u, 0x00000000u,
    0x00040017u, 0x00000009u, 0x00000007u, 0x00000004u, 0x0004002bu, 0x00000008u, 0x0000000au, 0x00000002u,
    0x0004001cu, 0x0000000bu, 0x00000009u, 0x0000000au, 0x0003001eu, 0x00000003u, 0x0000000bu, 0x00040020u,
    0x0000000cu, 0x00000002u, 0x00000003u, 0x00040020u, 0x0000000du, 0x00000002u, 0x00000009u, 0x00040020u,
    0x0000000eu, 0x00000003u, 0x00000009u, 0x0004003bu, 0x0000000cu, 0x00000004u, 0x00000002u, 0x0004003bu,
    0x0000000eu, 0x00000002u, 0x00000003u, 0x0004002bu, 0x00000008u, 0x0000000fu, 0x00000000u, 0x0004002bu,
    0x00000008u, 0x00000010u, 0x00000001u, 0x00050036u, 0x00000005u, 0x00000001u, 0x00000000u, 0x00000006u,
    0x000200f8u, 0x00000011u, 0x00060041u, 0x0000000du, 0x00000012u, 0x00000004u, 0x0000000fu, 0x00000010u,
    0x0004003du, 0x00000009u, 0x00000013u, 0x00000012u, 0x0003003eu, 0x00000002u, 0x00000013u, 0x000100fdu,
    0x00010038u,
};

// Fragment shader with a helper OpFunction named "length_squared(vf3;" (collides with metal::length_squared unless stripped).
static const uint32_t k_fs_length_squared[] = {
    0x07230203u, 0x00010000u, 0x0008000bu, 0x0000001cu, 0x00000000u, 0x00020011u, 0x00000001u, 0x0006000bu,
    0x00000001u, 0x4c534c47u, 0x6474732eu, 0x3035342eu, 0x00000000u, 0x0003000eu, 0x00000000u, 0x00000001u,
    0x0006000fu, 0x00000004u, 0x00000004u, 0x6e69616du, 0x00000000u, 0x00000014u, 0x00030010u, 0x00000004u,
    0x00000007u, 0x00030003u, 0x00000002u, 0x000001c2u, 0x00040005u, 0x00000004u, 0x6e69616du, 0x00000000u,
    0x00070005u, 0x0000000bu, 0x676e656cu, 0x735f6874u, 0x72617571u, 0x76286465u, 0x003b3366u, 0x00030005u,
    0x0000000au, 0x00000076u, 0x00030005u, 0x00000014u, 0x0000006fu, 0x00040005u, 0x00000018u, 0x61726170u,
    0x0000006du, 0x00040047u, 0x00000014u, 0x0000001eu, 0x00000000u, 0x00020013u, 0x00000002u, 0x00030021u,
    0x00000003u, 0x00000002u, 0x00030016u, 0x00000006u, 0x00000020u, 0x00040017u, 0x00000007u, 0x00000006u,
    0x00000003u, 0x00040020u, 0x00000008u, 0x00000007u, 0x00000007u, 0x00040021u, 0x00000009u, 0x00000006u,
    0x00000008u, 0x00040017u, 0x00000012u, 0x00000006u, 0x00000004u, 0x00040020u, 0x00000013u, 0x00000003u,
    0x00000012u, 0x0004003bu, 0x00000013u, 0x00000014u, 0x00000003u, 0x0004002bu, 0x00000006u, 0x00000015u,
    0x3f000000u, 0x0004002bu, 0x00000006u, 0x00000016u, 0x00000000u, 0x0006002cu, 0x00000007u, 0x00000017u,
    0x00000015u, 0x00000015u, 0x00000016u, 0x0004002bu, 0x00000006u, 0x0000001au, 0x3f800000u, 0x00050036u,
    0x00000002u, 0x00000004u, 0x00000000u, 0x00000003u, 0x000200f8u, 0x00000005u, 0x0004003bu, 0x00000008u,
    0x00000018u, 0x00000007u, 0x0003003eu, 0x00000018u, 0x00000017u, 0x00050039u, 0x00000006u, 0x00000019u,
    0x0000000bu, 0x00000018u, 0x00070050u, 0x00000012u, 0x0000001bu, 0x00000019u, 0x00000016u, 0x00000016u,
    0x0000001au, 0x0003003eu, 0x00000014u, 0x0000001bu, 0x000100fdu, 0x00010038u, 0x00050036u, 0x00000006u,
    0x0000000bu, 0x00000000u, 0x00000009u, 0x00030037u, 0x00000008u, 0x0000000au, 0x000200f8u, 0x0000000cu,
    0x0004003du, 0x00000007u, 0x0000000du, 0x0000000au, 0x0004003du, 0x00000007u, 0x0000000eu, 0x0000000au,
    0x00050094u, 0x00000006u, 0x0000000fu, 0x0000000du, 0x0000000eu, 0x000200feu, 0x0000000fu, 0x00010038u,
};

static VkDevice dev; static VkQueue queue; static VkCommandPool cmd_pool; static VkDescriptorPool desc_pool;
static VkDeviceMemory memory; static VkDeviceSize mem_top;

static uint8_t *bytes(VkBuffer b) { return (uint8_t *)mem_buf(b->mem).contents + b->off; }
static VkBuffer new_buf(VkDeviceSize size, VkBufferUsageFlags usage) {
    VkBufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
        .usage = usage | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VkBuffer b = NULL; CHECK(h_vkCreateBuffer(dev, &ci, NULL, &b) == VK_SUCCESS && b, "buffer created");
    CHECK(h_vkBindBufferMemory(dev, b, memory, mem_top) == VK_SUCCESS, "buffer bound");
    mem_top += (size + 255) & ~(VkDeviceSize)255;
    memset(bytes(b), 0, size);
    return b;
}
static VkCommandBuffer new_cb(void) {
    VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = cmd_pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    VkCommandBuffer cb = NULL; h_vkAllocateCommandBuffers(dev, &ai, &cb);
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    h_vkBeginCommandBuffer(cb, &bi); return cb;
}
static void run(VkCommandBuffer cb) {
    CHECK(h_vkEndCommandBuffer(cb) == VK_SUCCESS, "command buffer ended");
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    CHECK(h_vkQueueSubmit(queue, 1, &si, VK_NULL_HANDLE) == VK_SUCCESS, "submitted");
    CHECK(h_vkQueueWaitIdle(queue) == VK_SUCCESS, "waited");
}
static VkShaderModule make_mod(const uint32_t *words, size_t nbytes) {
    VkShaderModuleCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = nbytes, .pCode = words};
    VkShaderModule m = NULL;
    CHECK(h_vkCreateShaderModule(dev, &ci, NULL, &m) == VK_SUCCESS && m, "shader module created");
    return m;
}
static VkImage new_rt(uint32_t w, uint32_t h) {
    VkImageCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM,
        .extent = {w, h, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT};
    VkImage im = NULL; CHECK(h_vkCreateImage(dev, &ci, NULL, &im) == VK_SUCCESS && im && im->tex, "rt image created");
    return im;
}
static VkImageView new_view(VkImage im) {
    VkImageViewCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = im, .viewType = VK_IMAGE_VIEW_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    VkImageView v = NULL; h_vkCreateImageView(dev, &ci, NULL, &v); return v;
}
static VkRenderPass color_pass(void) {
    VkAttachmentDescription at = {.format = VK_FORMAT_R8G8B8A8_UNORM, .samples = VK_SAMPLE_COUNT_1_BIT, .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR,
        .storeOp = VK_ATTACHMENT_STORE_OP_STORE, .finalLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL};
    VkAttachmentReference ref = {0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
    VkSubpassDescription sp = {.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .colorAttachmentCount = 1, .pColorAttachments = &ref};
    VkRenderPassCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 1, .pAttachments = &at,
        .subpassCount = 1, .pSubpasses = &sp};
    VkRenderPass rp = NULL; h_vkCreateRenderPass(dev, &ci, NULL, &rp); return rp;
}
static VkFramebuffer new_fb(VkRenderPass rp, VkImageView v, uint32_t w, uint32_t h) {
    VkFramebufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO, .renderPass = rp, .attachmentCount = 1,
        .pAttachments = &v, .width = w, .height = h, .layers = 1};
    VkFramebuffer fb = NULL; h_vkCreateFramebuffer(dev, &ci, NULL, &fb); return fb;
}
static void read_rt(VkImage im, uint32_t w, uint32_t h, uint8_t *out) {
    VkBuffer b = new_buf((VkDeviceSize)w * h * 4, 0);
    VkBufferImageCopy cp = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {w, h, 1}};
    VkCommandBuffer cb = new_cb(); h_vkCmdCopyImageToBuffer(cb, im, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, b, 1, &cp); run(cb);
    memcpy(out, bytes(b), (size_t)w * h * 4);
    h_vkDestroyBuffer(dev, b, NULL);
}
static VkPipeline make_gfx_pipe(VkRenderPass rp, VkPipelineLayout layout, VkShaderModule vs, const char *vname,
                                VkShaderModule fs, const char *fname, int dual) {
    VkPipelineShaderStageCreateInfo stages[2] = {
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vs, .pName = vname},
        {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fs, .pName = fname},
    };
    VkPipelineVertexInputStateCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    VkPipelineInputAssemblyStateCreateInfo ia = {.sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST};
    VkViewport vp = {0, 0, 4, 4, 0, 1}; VkRect2D sc = {{0, 0}, {4, 4}};
    VkPipelineViewportStateCreateInfo vps = {.sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO,
        .viewportCount = 1, .pViewports = &vp, .scissorCount = 1, .pScissors = &sc};
    VkPipelineRasterizationStateCreateInfo rs = {.sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .polygonMode = VK_POLYGON_MODE_FILL, .cullMode = VK_CULL_MODE_NONE, .frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE};
    VkPipelineColorBlendAttachmentState ba = {.colorWriteMask = 0xF};
    if (dual) {
        ba.blendEnable = VK_TRUE;
        ba.srcColorBlendFactor = VK_BLEND_FACTOR_SRC1_COLOR; ba.dstColorBlendFactor = VK_BLEND_FACTOR_ZERO; ba.colorBlendOp = VK_BLEND_OP_ADD;
        ba.srcAlphaBlendFactor = VK_BLEND_FACTOR_ONE; ba.dstAlphaBlendFactor = VK_BLEND_FACTOR_ZERO; ba.alphaBlendOp = VK_BLEND_OP_ADD;
    }
    VkPipelineColorBlendStateCreateInfo cb = {.sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
        .attachmentCount = 1, .pAttachments = &ba};
    VkGraphicsPipelineCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .stageCount = 2, .pStages = stages,
        .pVertexInputState = &vi, .pInputAssemblyState = &ia, .pViewportState = &vps, .pRasterizationState = &rs,
        .pColorBlendState = &cb, .layout = layout, .renderPass = rp};
    VkPipeline p = NULL;
    CHECK(h_vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &pci, NULL, &p) == VK_SUCCESS && p && p->pso, "graphics pipeline built");
    return p;
}

int main(void) {
    unsetenv("DM_MSL_DIR");   // force runtime SPIR-V fallback with no offline library
    unsetenv("DM_VK_CAPTURE");
    VkDeviceCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    CHECK(h_vkCreateDevice(NULL, &dci, NULL, &dev) == VK_SUCCESS, "device created");
    h_vkGetDeviceQueue(dev, 0, 0, &queue);
    VkCommandPoolCreateInfo cpci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    h_vkCreateCommandPool(dev, &cpci, NULL, &cmd_pool);
    VkDescriptorPoolCreateInfo dpci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 32};
    h_vkCreateDescriptorPool(dev, &dpci, NULL, &desc_pool);
    VkMemoryAllocateInfo mai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = 1 << 20};
    h_vkAllocateMemory(dev, &mai, NULL, &memory);

    VkRenderPass rp = color_pass();
    VkImage rt = new_rt(4, 4); VkImageView rtv = new_view(rt); VkFramebuffer fb = new_fb(rp, rtv, 4, 4);

    // 1. Graphics draw: non-main entry points, UBO binding renumbering (3 & 5), push constants, flip-vert-y, precise::max(NaN).
    VkShaderModule vs = make_mod(k_vs_tri, sizeof k_vs_tri);
    VkShaderModule fs = make_mod(k_fs_color, sizeof k_fs_color);
    CHECK(vs->rt != NULL && vs->fn != nil, "vs translated at runtime");
    CHECK(fs->rt != NULL && fs->fn != nil, "fs translated at runtime");

    // 2. Cache hit on duplicate module creation.
    VkShaderModule fs2 = make_mod(k_fs_color, sizeof k_fs_color);
    CHECK(fs2->rt == fs->rt && fs2->fn != nil, "duplicate SPIR-V reused runtime cache");
    h_vkDestroyShaderModule(dev, fs2, NULL);

    VkDescriptorSetLayoutBinding b1[2] = {
        {.binding = 3, .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_VERTEX_BIT},
        {.binding = 5, .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT},
    };
    VkDescriptorSetLayout dsl1 = NULL;
    VkDescriptorSetLayoutCreateInfo dslci1 = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = b1};
    h_vkCreateDescriptorSetLayout(dev, &dslci1, NULL, &dsl1);
    VkPushConstantRange pcr1 = {.stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT, .offset = 0, .size = 16};
    VkPipelineLayout pl1 = NULL;
    VkPipelineLayoutCreateInfo plci1 = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &dsl1,
        .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr1};
    h_vkCreatePipelineLayout(dev, &plci1, NULL, &pl1);
    VkPipeline p1 = make_gfx_pipe(rp, pl1, vs, "ShaderFunction1", fs, "ShaderFunction2", 0);

    VkBuffer u_vs = new_buf(16, VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT);
    float scale = 1.0f; memcpy(bytes(u_vs), &scale, sizeof scale);
    VkBuffer u_fs = new_buf(32, VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT);
    float fs_ubo[5] = {0.25f, 0.0f, 0.0f, 1.0f, 0.0f}; memcpy(bytes(u_fs), fs_ubo, sizeof fs_ubo);

    VkDescriptorSet ds1 = NULL;
    VkDescriptorSetAllocateInfo dsai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = desc_pool,
        .descriptorSetCount = 1, .pSetLayouts = &dsl1};
    h_vkAllocateDescriptorSets(dev, &dsai, &ds1);
    VkDescriptorBufferInfo bi_vs = {u_vs, 0, 16}, bi_fs = {u_fs, 0, 32};
    VkWriteDescriptorSet wds[2] = {
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds1, .dstBinding = 3, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi_vs},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds1, .dstBinding = 5, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi_fs},
    };
    h_vkUpdateDescriptorSets(dev, 2, wds, 0, NULL);

    float pc_col[4] = {0.5f, 0.0f, 0.0f, 0.0f};
    VkCommandBuffer cb = new_cb();
    VkClearValue clr = {.color = {{0, 0, 0, 0}}};
    VkRenderPassBeginInfo rpbi = {.sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO, .renderPass = rp, .framebuffer = fb,
        .renderArea = {{0, 0}, {4, 4}}, .clearValueCount = 1, .pClearValues = &clr};
    h_vkCmdBeginRenderPass(cb, &rpbi, VK_SUBPASS_CONTENTS_INLINE);
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, p1);
    h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pl1, 0, 1, &ds1, 0, NULL);
    h_vkCmdPushConstants(cb, pl1, VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof pc_col, pc_col);
    h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdEndRenderPass(cb);
    run(cb);

    uint8_t px[4 * 4 * 4] = {0};
    read_rt(rt, 4, 4, px);
    // Row 0 (top): r = 0.75 (191), g = max(0.25, NaN) = 0.25 (64), b = 0 (v_uv.y < 0.5 with flip-vert-y)
    // Row 3 (bottom): r = 191, g = 64, b = 255 (v_uv.y > 0.5 with flip-vert-y)
    CHECK(abs((int)px[0] - 191) <= 2 && abs((int)px[1] - 64) <= 2 && px[2] == 0 && px[3] == 255,
          "top pixel expected ~(191,64,0,255), got (%u,%u,%u,%u)", px[0], px[1], px[2], px[3]);
    int bot = 3 * 4 * 4;
    CHECK(abs((int)px[bot] - 191) <= 2 && abs((int)px[bot + 1] - 64) <= 2 && px[bot + 2] == 255 && px[bot + 3] == 255,
          "bottom pixel expected ~(191,64,255,255), got (%u,%u,%u,%u)", px[bot], px[bot + 1], px[bot + 2], px[bot + 3]);

    // 3. Dual-source blending via runtime _d variant.
    VkShaderModule fsd = make_mod(k_fs_dual, sizeof k_fs_dual);
    CHECK(fsd->rt != NULL && fsd->rt->entries[0].msl_dual != NULL, "dual-source variant generated");
    VkPipeline p_dual = make_gfx_pipe(rp, pl1, vs, "ShaderFunction1", fsd, "main", 1);
    cb = new_cb();
    h_vkCmdBeginRenderPass(cb, &rpbi, VK_SUBPASS_CONTENTS_INLINE);
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, p_dual);
    h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pl1, 0, 1, &ds1, 0, NULL);
    h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdEndRenderPass(cb);
    run(cb);
    read_rt(rt, 4, 4, px);
    CHECK(abs((int)px[0] - 26) <= 2 && abs((int)px[1] - 51) <= 2 && abs((int)px[2] - 77) <= 2 && px[3] == 255,
          "dual-source pixel expected ~(26,51,77,255), got (%u,%u,%u,%u)", px[0], px[1], px[2], px[3]);

    // 4. Runtime compute shader (SSBO binding 4 + push constant).
    VkShaderModule cs = make_mod(k_cs_add, sizeof k_cs_add);
    CHECK(cs->rt != NULL && cs->si && cs->si->comp && cs->si->wg[0] == 1, "compute shader translated at runtime");
    VkDescriptorSetLayoutBinding bc = {.binding = 4, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1,
        .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayout dslc = NULL;
    VkDescriptorSetLayoutCreateInfo dslcic = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &bc};
    h_vkCreateDescriptorSetLayout(dev, &dslcic, NULL, &dslc);
    VkPushConstantRange pcrc = {.stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = 4};
    VkPipelineLayout plc = NULL;
    VkPipelineLayoutCreateInfo plcic = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &dslc,
        .pushConstantRangeCount = 1, .pPushConstantRanges = &pcrc};
    h_vkCreatePipelineLayout(dev, &plcic, NULL, &plc);
    VkComputePipelineCreateInfo cpci_p = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = cs, .pName = "main"},
        .layout = plc};
    VkPipeline pc_pipe = NULL;
    CHECK(h_vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci_p, NULL, &pc_pipe) == VK_SUCCESS && pc_pipe && pc_pipe->cpso, "compute pipeline built");

    VkBuffer ssbo = new_buf(16, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT);
    uint32_t init_vals[4] = {10, 20, 30, 40}; memcpy(bytes(ssbo), init_vals, sizeof init_vals);
    VkDescriptorSet dsc = NULL;
    VkDescriptorSetAllocateInfo dsaic = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = desc_pool,
        .descriptorSetCount = 1, .pSetLayouts = &dslc};
    h_vkAllocateDescriptorSets(dev, &dsaic, &dsc);
    VkDescriptorBufferInfo bi_c = {ssbo, 0, 16};
    VkWriteDescriptorSet wdsc = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = dsc, .dstBinding = 4, .descriptorCount = 1,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi_c};
    h_vkUpdateDescriptorSets(dev, 1, &wdsc, 0, NULL);
    uint32_t delta = 7;
    cb = new_cb();
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pc_pipe);
    h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, plc, 0, 1, &dsc, 0, NULL);
    h_vkCmdPushConstants(cb, plc, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof delta, &delta);
    h_vkCmdDispatch(cb, 4, 1, 1);
    run(cb);
    uint32_t *got_c = (uint32_t *)bytes(ssbo);
    CHECK(got_c[0] == 17 && got_c[1] == 27 && got_c[2] == 37 && got_c[3] == 47,
          "compute results expected 17,27,37,47, got %u,%u,%u,%u", got_c[0], got_c[1], got_c[2], got_c[3]);

    // 5. Multi-entry SPIR-V module (vertex vs_entry + fragment fs_entry).
    VkShaderModule mm = make_mod(k_multi, sizeof k_multi);
    CHECK(mm->rt != NULL && mm->rt->nentries == 2, "multi-entry module translated both entries (%d)", mm->rt ? mm->rt->nentries : 0);
    VkPipelineLayout pl_empty = NULL;
    VkPipelineLayoutCreateInfo pleci = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    h_vkCreatePipelineLayout(dev, &pleci, NULL, &pl_empty);
    VkPipeline p_multi = make_gfx_pipe(rp, pl_empty, mm, "vs_entry", mm, "fs_entry", 0);
    cb = new_cb();
    h_vkCmdBeginRenderPass(cb, &rpbi, VK_SUBPASS_CONTENTS_INLINE);
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, p_multi);
    h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdEndRenderPass(cb);
    run(cb);
    read_rt(rt, 4, 4, px);
    CHECK(px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255,
          "multi-entry pixel expected (0,255,0,255), got (%u,%u,%u,%u)", px[0], px[1], px[2], px[3]);

    // 6. fix_strides: member ArrayStride copied onto OpTypeArray.
    VkShaderModule ms = make_mod(k_stride, sizeof k_stride);
    CHECK(ms->rt != NULL && ms->fn != nil, "fix_strides shader translated at runtime");
    VkDescriptorSetLayoutBinding bs[2] = {
        {.binding = 3, .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_VERTEX_BIT},
        {.binding = 0, .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT},
    };
    VkDescriptorSetLayout dsls = NULL;
    VkDescriptorSetLayoutCreateInfo dslcis = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = bs};
    h_vkCreateDescriptorSetLayout(dev, &dslcis, NULL, &dsls);
    VkPipelineLayout pls = NULL;
    VkPipelineLayoutCreateInfo plcis = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &dsls};
    h_vkCreatePipelineLayout(dev, &plcis, NULL, &pls);
    VkPipeline p_stride = make_gfx_pipe(rp, pls, vs, "ShaderFunction1", ms, "main", 0);
    VkBuffer u_st = new_buf(32, VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT);
    float st_vals[8] = {0, 0, 0, 0, 1.0f, 0.5f, 0.25f, 1.0f}; memcpy(bytes(u_st), st_vals, sizeof st_vals);
    VkDescriptorSet dss = NULL;
    VkDescriptorSetAllocateInfo dsais = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = desc_pool,
        .descriptorSetCount = 1, .pSetLayouts = &dsls};
    h_vkAllocateDescriptorSets(dev, &dsais, &dss);
    VkDescriptorBufferInfo bi_st = {u_st, 0, 32};
    VkWriteDescriptorSet wdss[2] = {
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = dss, .dstBinding = 3, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi_vs},
        {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = dss, .dstBinding = 0, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, .pBufferInfo = &bi_st},
    };
    h_vkUpdateDescriptorSets(dev, 2, wdss, 0, NULL);
    cb = new_cb();
    h_vkCmdBeginRenderPass(cb, &rpbi, VK_SUBPASS_CONTENTS_INLINE);
    h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, p_stride);
    h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pls, 0, 1, &dss, 0, NULL);
    h_vkCmdDraw(cb, 3, 1, 0, 0);
    h_vkCmdEndRenderPass(cb);
    run(cb);
    read_rt(rt, 4, 4, px);
    CHECK(px[0] == 255 && abs((int)px[1] - 128) <= 2 && abs((int)px[2] - 64) <= 2 && px[3] == 255,
          "fix_strides pixel expected ~(255,128,64,255), got (%u,%u,%u,%u)", px[0], px[1], px[2], px[3]);

    // 7. Malformed SPIR-V rejected cleanly without crashing.
    uint32_t bad[4] = {0xdeadbeefu, 1, 2, 3};
    VkShaderModule mbad = make_mod(bad, sizeof bad);
    CHECK(mbad->rt == NULL && mbad->fn == nil, "malformed SPIR-V rejected cleanly");

    // 8. precise::normalize keeps subnormal / near-FLT_MIN / zero vectors finite (no +inf -> NaN attenuation).
    VkShaderModule csn = make_mod(k_cs_norm, sizeof k_cs_norm);
    CHECK(csn->rt != NULL && csn->si && csn->si->comp, "precise::normalize compute shader translated at runtime");
    VkDescriptorSetLayoutBinding bn = {.binding = 0, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1,
        .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayout dsln = NULL;
    VkDescriptorSetLayoutCreateInfo dslcin = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &bn};
    h_vkCreateDescriptorSetLayout(dev, &dslcin, NULL, &dsln);
    VkPipelineLayout pln = NULL;
    VkPipelineLayoutCreateInfo plcin = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &dsln};
    h_vkCreatePipelineLayout(dev, &plcin, NULL, &pln);
    VkComputePipelineCreateInfo cpci_n = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = csn, .pName = "main"},
        .layout = pln};
    VkPipeline pn_pipe = NULL;
    CHECK(h_vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci_n, NULL, &pn_pipe) == VK_SUCCESS && pn_pipe && pn_pipe->cpso, "normalize compute pipeline built");
    VkBuffer nbuf = new_buf(32, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT);
    VkDescriptorSet dsn = NULL;
    VkDescriptorSetAllocateInfo dsain = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = desc_pool,
        .descriptorSetCount = 1, .pSetLayouts = &dsln};
    h_vkAllocateDescriptorSets(dev, &dsain, &dsn);
    VkDescriptorBufferInfo bi_n = {nbuf, 0, 32};
    VkWriteDescriptorSet wdsn = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = dsn, .dstBinding = 0, .descriptorCount = 1,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi_n};
    h_vkUpdateDescriptorSets(dev, 1, &wdsn, 0, NULL);
    const uint32_t cases[3][4] = {
        {0x00000070u, 0x0209f4ecu, 0x00000070u, 0},   // SMG2 Switch 2 L2 uninitialized lightDir (denormal + near-FLT_MIN)
        {0x00000000u, 0x00000000u, 0x00000000u, 0},   // exact zero
        {0x7f800000u, 0x7f800000u, 0x7f800000u, 0},   // +inf
    };
    for (int ci = 0; ci < 3; ci++) {
        uint32_t *in_u = (uint32_t *)bytes(nbuf);
        memcpy(in_u, cases[ci], 16);
        memset(in_u + 4, 0, 16);
        cb = new_cb();
        h_vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pn_pipe);
        h_vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pln, 0, 1, &dsn, 0, NULL);
        h_vkCmdDispatch(cb, 1, 1, 1);
        run(cb);
        float *out_f = (float *)bytes(nbuf) + 4;
        CHECK(isfinite(out_f[2]) && fabsf(out_f[3] - 1.0f) < 1e-4f,
              "normalize case %d expected finite spot and atten=1.0, got n=(%g,%g) spot=%g atten=%g",
              ci, out_f[0], out_f[1], out_f[2], out_f[3]);
    }
    h_vkDestroyBuffer(dev, nbuf, NULL);

    // 9. Helper OpFunction named length_squared compiles cleanly at runtime (OpName stripped before SPIRV-Cross).
    VkShaderModule fsls = make_mod(k_fs_length_squared, sizeof k_fs_length_squared);
    CHECK(fsls->rt != NULL && fsls->fn != nil, "runtime shader with length_squared helper compiles cleanly");
    h_vkDestroyShaderModule(dev, fsls, NULL);

    h_vkDestroyBuffer(dev, u_vs, NULL);
    h_vkDestroyBuffer(dev, u_fs, NULL);
    h_vkDestroyBuffer(dev, ssbo, NULL);
    h_vkDestroyBuffer(dev, u_st, NULL);

    printf("t_vk_spirv: %d checks, %d failed\n", checks, fails);
    return fails ? 1 : 0;
}
