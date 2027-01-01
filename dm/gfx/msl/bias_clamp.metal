// Software polygon offset before depth clamp for depth-only / no-op-FS shadow passes (issue #4194, nvn_mtl.m DM_NVN_BIAS_CLAMP).
// Apple Silicon applies MTLDepthClipModeClamp before setDepthBias and drops slope-scale bias on clamped fragments; NVN/OpenGL/Vulkan
// apply polygon offset (factor * m + r * units) to unclamped window depth before clamping to [min(znear,zfar), max(znear,zfar)].
#include <metal_stdlib>
using namespace metal;

struct dm_bc_params {
    float z_near;
    float z_scale;   // z_far - z_near
    float z_lo;      // min(z_near, z_far)
    float z_hi;      // max(z_near, z_far)
    float units;
    float factor;
    float clamp_v;
    float r_fixed;   // > 0 for Depth16Unorm (1/65535) or Depth24 (1/16777215); 0 for Depth32Float
};

struct dm_bc_in {
    float4 pos [[position]];
    float2 dm_zw [[user(locn0)]];
};

static inline float dm_bc_depth(float2 zw, constant dm_bc_params& p) {
    float w = zw.y;
    float z_ndc = (w != 0.0f) ? (zw.x / w) : 0.0f;
    float z_win = fma(z_ndc, p.z_scale, p.z_near);
    float m = max(abs(dfdx(z_win)), abs(dfdy(z_win)));
    if (!isfinite(m)) m = 0.0f;
    float r = p.r_fixed;
    if (r == 0.0f) {
        int e = 0;
        frexp(max(abs(z_win), 1.17549435e-38f), e);
        r = ldexp(1.0f, max(e - 24, -126));
    }
    float o = fma(p.factor, m, p.units * r);
    if (p.clamp_v > 0.0f) o = min(o, p.clamp_v);
    else if (p.clamp_v < 0.0f) o = max(o, p.clamp_v);
    return clamp(z_win + o, p.z_lo, p.z_hi);
}

struct dm_bc_out_greater { float d [[depth(greater)]]; };
struct dm_bc_out_less    { float d [[depth(less)]]; };
struct dm_bc_out_any     { float d [[depth(any)]]; };

fragment dm_bc_out_greater bc_fs_greater(dm_bc_in in [[stage_in]], constant dm_bc_params& p [[buffer(27)]]) {
    return { max(dm_bc_depth(in.dm_zw, p), in.pos.z) };
}

fragment dm_bc_out_less bc_fs_less(dm_bc_in in [[stage_in]], constant dm_bc_params& p [[buffer(27)]]) {
    return { min(dm_bc_depth(in.dm_zw, p), in.pos.z) };
}

fragment dm_bc_out_any bc_fs_any(dm_bc_in in [[stage_in]], constant dm_bc_params& p [[buffer(27)]]) {
    return { dm_bc_depth(in.dm_zw, p) };
}
