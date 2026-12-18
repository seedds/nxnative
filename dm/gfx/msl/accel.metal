#include <metal_stdlib>
using namespace metal;
// NVN2's packed instance is a row-major 3x4 transform, two packed 24/8 words,
// and a guest child address. Metal indirect instances use separate 32-bit fields
// and a resource ID. Read on the GPU: earlier shaders may have written instances.
// Also populates the Ampere TLAS guest instance/inverse-transform table at
// guest_tlas + 0x180 so inline RayQuery shaders reading ObjectToWorld,
// WorldToObject, instanceCustomIndex, or child BLAS pointers see exact values.
kernel void instances(device const uint *src [[buffer(0)]], device uint *dst [[buffer(1)]],
                      device const ulong2 *map [[buffer(2)]], constant uint2 &n [[buffer(3)]],
                      device atomic_uint *error [[buffer(4)]],
                      device uint *sbt_offsets [[buffer(5)]],
                      device uint *guest_tlas [[buffer(6)]],
                      uint i [[thread_position_in_grid]]) {
    if (i >= n.x) return;
    src += i * 16; dst += i * 18;
    for (uint j=0;j<12;j++) dst[j]=src[j];
    uint flags=src[13]>>24;
    // Mapping inferred from the exact Vulkan/DXR packed instance ABI, including
    // both 24/8 words; not from a recovered native NVN enum decoder. Metal uses
    // the corresponding disable-cull, CCW, opaque and nonopaque option bits.
    dst[12]=((flags&1)?1u:0u)|((flags&2)?2u:0u)|((flags&4)?4u:0u)|((flags&8)?8u:0u);
    dst[13]=src[12]>>24;
    dst[14]=src[13]&0xffffff; dst[15]=src[12]&0xffffff;
    // The ordinary Metal hit result exposes IDs/transforms, not this word. Read
    // it at the same GPU execution point as the built instance, before reuse.
    sbt_offsets[i]=src[13]&0xffffff;
    ulong address=ulong(src[14])|(ulong(src[15])<<32), rid=0;
    uint lo=0,hi=n.y;
    while(lo<hi) { uint m=lo+(hi-lo)/2; if(map[m].x<address)lo=m+1;else hi=m; }
    bool found=lo<n.y && map[lo].x==address;
    uint code=!found?1:((flags&~15u) || (flags&12u)==12u)?2:0;
    if(code) {
        uint zero=0;
        while(!atomic_compare_exchange_weak_explicit(error,&zero,code,memory_order_relaxed,memory_order_relaxed) && !zero) {}
        if(!zero) {
            atomic_store_explicit(error+1,i,memory_order_relaxed);
            atomic_store_explicit(error+2,code==1?uint(address):flags,memory_order_relaxed);
            atomic_store_explicit(error+3,uint(address>>32),memory_order_relaxed);
        }
        // Keep invalid GPU descriptors safe until completion reports the error.
        // The CPU rejects an empty map before dispatch, so map[0] is valid.
        rid=map[0].y; dst[12]=0; dst[13]=0;
    } else rid=map[lo].y;
    dst[16]=uint(rid); dst[17]=uint(rid>>32);
    // Ampere TLAS guest instance table at +0x180 (96 u32 words):
    //   +0x00: BLAS address (u64), +0x08: instanceCustomIndex (u32), +0x0c: relative 64-byte delta to inverse record (n.x)
    //   +0x10..+0x3f: row-major 3x4 ObjectToWorld
    // Inverse record at +0x180 + (n.x + i) * 64:
    //   +0x10..+0x3f: row-major 3x4 WorldToObject
    device uint *fwd = guest_tlas + 96u + i * 16u;
    fwd[0] = src[14]; fwd[1] = src[15];
    fwd[2] = src[12] & 0xffffffu;
    fwd[3] = n.x;
    for (uint j = 0; j < 12; j++) fwd[4u + j] = src[j];
    device uint *inv = guest_tlas + 96u + (n.x + i) * 16u;
    inv[0] = 0u; inv[1] = 0u; inv[2] = 0u; inv[3] = 0u;
    float3 r0 = float3(as_type<float>(src[0]), as_type<float>(src[1]), as_type<float>(src[2]));
    float3 r1 = float3(as_type<float>(src[4]), as_type<float>(src[5]), as_type<float>(src[6]));
    float3 r2 = float3(as_type<float>(src[8]), as_type<float>(src[9]), as_type<float>(src[10]));
    float3 tr = float3(as_type<float>(src[3]), as_type<float>(src[7]), as_type<float>(src[11]));
    float3 c0 = cross(r1, r2), c1 = cross(r2, r0), c2 = cross(r0, r1);
    float det = dot(r0, c0);
    float invDet = (abs(det) > 1e-20f) ? (1.0f / det) : 0.0f;
    float3 ir0 = float3(c0.x, c1.x, c2.x) * invDet;
    float3 ir1 = float3(c0.y, c1.y, c2.y) * invDet;
    float3 ir2 = float3(c0.z, c1.z, c2.z) * invDet;
    float3 it = float3(-dot(ir0, tr), -dot(ir1, tr), -dot(ir2, tr));
    inv[4]  = as_type<uint>(ir0.x); inv[5]  = as_type<uint>(ir0.y); inv[6]  = as_type<uint>(ir0.z); inv[7]  = as_type<uint>(it.x);
    inv[8]  = as_type<uint>(ir1.x); inv[9]  = as_type<uint>(ir1.y); inv[10] = as_type<uint>(ir1.z); inv[11] = as_type<uint>(it.y);
    inv[12] = as_type<uint>(ir2.x); inv[13] = as_type<uint>(ir2.y); inv[14] = as_type<uint>(ir2.z); inv[15] = as_type<uint>(it.z);
}
kernel void indices8(device const uchar *src [[buffer(0)]], device ushort *dst [[buffer(1)]],
                     constant uint &n [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    if(i<n)dst[i]=src[i];
}
static inline float3 as_decode_vtx(device const uchar *p, uint fmt) {
    switch (fmt) {
        case 0: { device const float *f = (device const float *)p; return float3(f[0], f[1], 0.0f); }
        case 1: { device const float *f = (device const float *)p; return float3(f[0], f[1], f[2]); }
        case 2: { device const half *h = (device const half *)p; return float3(float(h[0]), float(h[1]), 0.0f); }
        case 3: { device const half *h = (device const half *)p; return float3(float(h[0]), float(h[1]), float(h[2])); }
        case 4: { device const ushort *u = (device const ushort *)p; return float3(u[0], u[1], 0u) / 65535.0f; }
        case 5: { device const ushort *u = (device const ushort *)p; return float3(u[0], u[1], u[2]) / 65535.0f; }
        case 6: { device const short *s = (device const short *)p; return max(float3(s[0], s[1], 0) / 32767.0f, -1.0f); }
        case 7: { device const short *s = (device const short *)p; return max(float3(s[0], s[1], s[2]) / 32767.0f, -1.0f); }
        case 8: { uint w = *(device const uint *)p; return float3(w & 1023u, (w >> 10) & 1023u, (w >> 20) & 1023u) / 1023.0f; }
        case 9: {
            int w = *(device const int *)p;
            int x = (w << 22) >> 22, y = (w << 12) >> 22, z = (w << 2) >> 22;
            return max(float3(x, y, z) / 511.0f, -1.0f);
        }
        default: return float3(0.0f);
    }
}
static inline float3 as_apply_xform(float3 v, device const float *m) {
    return float3(m[0]*v.x + m[1]*v.y + m[2]*v.z + m[3],
                  m[4]*v.x + m[5]*v.y + m[6]*v.z + m[7],
                  m[8]*v.x + m[9]*v.y + m[10]*v.z + m[11]);
}
// Bake decoded object-space triangle vertices into BLAS guest storage for TTU 0x280 (position fetch):
//   entry[k] = ((k / 3) << 4) | (k % 3) at triIdxOff + k * 4
//   float3 v0, v1, v2 (36 bytes) at triBlocksOff + (k / 3) * 128 + (k % 3) * 36
kernel void bake_triangles(device const uchar *verts [[buffer(0)]],
                           device const uchar *indices [[buffer(1)]],
                           device const float *xform [[buffer(2)]],
                           device uchar *guest_blas [[buffer(3)]],
                           constant uint *p [[buffer(4)]],
                           uint t [[thread_position_in_grid]]) {
    uint tris = p[0];
    if (t >= tris) return;
    uint primBase = p[1], vstride = p[2], vfmt = p[3], idxType = p[4], hasXform = p[5], triIdxOff = p[6], triBlocksOff = p[7];
    uint i0, i1, i2;
    if (idxType == 0u) { i0 = t * 3u; i1 = i0 + 1u; i2 = i0 + 2u; }
    else if (idxType == 1u) { device const ushort *ix = (device const ushort *)indices; i0 = ix[t * 3u]; i1 = ix[t * 3u + 1u]; i2 = ix[t * 3u + 2u]; }
    else if (idxType == 2u) { device const uint *ix = (device const uint *)indices; i0 = ix[t * 3u]; i1 = ix[t * 3u + 1u]; i2 = ix[t * 3u + 2u]; }
    else { i0 = indices[t * 3u]; i1 = indices[t * 3u + 1u]; i2 = indices[t * 3u + 2u]; }
    float3 v0 = as_decode_vtx(verts + ulong(i0) * vstride, vfmt);
    float3 v1 = as_decode_vtx(verts + ulong(i1) * vstride, vfmt);
    float3 v2 = as_decode_vtx(verts + ulong(i2) * vstride, vfmt);
    if (hasXform) { v0 = as_apply_xform(v0, xform); v1 = as_apply_xform(v1, xform); v2 = as_apply_xform(v2, xform); }
    uint k = primBase + t;
    uint blk = k / 3u, lane = k % 3u;
    *(device uint *)(guest_blas + ulong(triIdxOff) + ulong(k) * 4ul) = (blk << 4) | lane;
    device float *dst = (device float *)(guest_blas + ulong(triBlocksOff) + ulong(blk) * 128ul + ulong(lane) * 36ul);
    dst[0] = v0.x; dst[1] = v0.y; dst[2] = v0.z;
    dst[3] = v1.x; dst[4] = v1.y; dst[5] = v1.z;
    dst[6] = v2.x; dst[7] = v2.y; dst[8] = v2.z;
}
kernel void clamp_u64(device ulong *val [[buffer(0)]], constant ulong &lo [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    if (i == 0u && *val < lo) *val = lo;
}
