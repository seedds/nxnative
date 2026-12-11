// Pack explicit Metal depth and stencil planes into little-endian NVN D24S8.
#include <metal_stdlib>
using namespace metal;

struct Params {
    device const float *depth;
    device const uchar *stencil;
    device uchar *dst;
    uint width, height, depth_pitch, stencil_pitch;
    uint dst_row, dst_slice;
};

kernel void pack_d24s8(constant Params &p [[buffer(0)]], uint3 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.width || gid.y >= p.height) return;
    uint line = gid.z * p.height + gid.y;
    float z = saturate(p.depth[line * p.depth_pitch + gid.x]);
    // Convert the exact binary32 input to UNORM24, rounding ties to even.
    uint bits = as_type<uint>(z);
    uint exponent = (bits >> 23) & 255u;
    uint depth = 0;
    if (exponent >= 102u) {
        uint shift = 150u - exponent;
        ulong product = ulong((bits & 0x7fffffu) | 0x800000u) * 0xfffffful;
        depth = uint(product >> shift);
        ulong halfway = 1ul << (shift - 1u);
        ulong remainder = product & ((halfway << 1u) - 1ul);
        if (remainder > halfway || (remainder == halfway && (depth & 1u))) depth++;
    }
    uint packed = (depth << 8) | uint(p.stencil[line * p.stencil_pitch + gid.x]);
    device uchar *out = p.dst + ulong(gid.z) * p.dst_slice + ulong(gid.y) * p.dst_row + gid.x * 4u;
    if ((ulong(out) & 3u) == 0) {
        *(device uint *)out = packed;
    } else {
        out[0] = uchar(packed);
        out[1] = uchar(packed >> 8);
        out[2] = uchar(packed >> 16);
        out[3] = uchar(packed >> 24);
    }
}
