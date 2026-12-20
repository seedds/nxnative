// Indirect-count multi-draws masked on the GPU (nvn_mtl.m mdx_run)
#include <metal_stdlib>
using namespace metal;
struct mjob { device const uint *rec; device uint *cnt; device uint *out; uint i, words; };   // i: the draw's index in its multi-draw; for an indirect mesh draw (words 0/3) the mesh grid's limit; for words 3 cnt points to c0 + DMSH_C0_MESH_DIM
kernel void mdx_mask(device const mjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  mjob m = j[t]; if (!m.out && !(m.words == 3u && m.cnt)) return;
  // An indirect mesh draw: NVN's {count, first} (words 0) or 3D {x, y, z} (words 3) as Metal's threadgroups {x, y, z}: {count, 1, 1} at +0 for a task shader's,
  // {ceil(count / limit), 1, 1} at +16 for the object function of a mesh shader with no task (dmsh_meshstage.py main0_o), and for 3D {count, 0} at +32 for dm_draw (nvn_geometry.inc mtk_encode) + {x, y, z} to c0 + 0x8e0
  if (!m.words) { uint c = m.rec[0]; m.out[0] = c; m.out[1] = 1u; m.out[2] = 1u; m.out[4] = c / m.i + (c % m.i != 0u); m.out[5] = 1u; m.out[6] = 1u; return; }
  if (m.words == 3u) {
    if (m.out) { uint c = m.rec[0] * m.rec[1] * m.rec[2]; m.out[0] = c; m.out[1] = 1u; m.out[2] = 1u; m.out[4] = c / m.i + (c % m.i != 0u); m.out[5] = 1u; m.out[6] = 1u; m.out[8] = c; m.out[9] = 0u; }
    if (m.cnt) { m.cnt[0] = m.rec[0]; m.cnt[1] = m.rec[1]; m.cnt[2] = m.rec[2]; }
    return;
  }
  uint w = m.words & 7u;
  bool live = (m.words & 8u) != 0u || m.i < *m.cnt;
  for (uint k = 0; k < w; k++) m.out[k] = live ? m.rec[k] : 0u;
  // Pre-Apple10 LDTRAM mesh fallback (nvn_pv_mesh.inc): bits 4..7 = NVN primitive (4..7), bits 8..15 = P triangles per mesh threadgroup;
  // write MTLDispatchThreadgroupsIndirectArguments {groups_x, instances, 1} at +32 (out[8..10]) so drawMeshThreadgroupsWithIndirectBuffer runs with zero CPU sync.
  uint prim = (m.words >> 4) & 15u;
  if (prim) {
    uint P = (m.words >> 8) & 255u;
    uint c = m.out[0], inst = m.out[1];
    uint np = prim == 4u ? c / 3u : (prim == 5u || prim == 6u) ? (c >= 2u ? c - 2u : 0u) : (c / 4u) * 2u;
    uint gx = P ? (np + P - 1u) / P : 0u;
    m.out[8] = inst ? gx : 0u; m.out[9] = gx ? inst : 0u; m.out[10] = 1u;
  }
}
// Contiguous OP_MULTI_DRAW range: one job descriptor masks max_n strided records into 48-byte-spaced outputs.
struct mrjob { device const uchar *rec; device const uint *cnt; device uint *out; uint stride, max_n, words, pad; };
kernel void mdx_mask_range(device const mrjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  mrjob m = *j;
  if (t >= m.max_n) return;
  uint w = m.words & 7u;
  bool live = (m.words & 8u) != 0u || t < *m.cnt;
  device const uint *src = (device const uint *)(m.rec + (ulong)t * (ulong)m.stride);
  device uint *dst = m.out + (ulong)t * 12ul;
  for (uint k = 0; k < w; k++) dst[k] = live ? src[k] : 0u;
  uint prim = (m.words >> 4) & 15u;
  if (prim) {
    uint P = (m.words >> 8) & 255u;
    uint c = dst[0], inst = dst[1];
    uint np = prim == 4u ? c / 3u : (prim == 5u || prim == 6u) ? (c >= 2u ? c - 2u : 0u) : (c / 4u) * 2u;
    uint gx = P ? (np + P - 1u) / P : 0u;
    dst[8] = inst ? gx : 0u; dst[9] = gx ? inst : 0u; dst[10] = 1u;
  }
}
