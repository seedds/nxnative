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
  bool live = m.i < *m.cnt;
  for (uint k = 0; k < m.words; k++) m.out[k] = live ? m.rec[k] : 0u; }
