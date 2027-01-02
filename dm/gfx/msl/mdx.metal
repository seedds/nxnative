// Indirect-count multi-draws masked on the GPU (nvn_mtl.m mdx_run)
#include <metal_stdlib>
using namespace metal;
struct mjob { device const uint *rec; device uint *cnt; device uint *out; uint i, words; };   // i: the draw's index in its multi-draw; for an indirect mesh draw (words 0/3) the mesh grid's limit; for words 3 cnt points to c0 + DMSH_C0_MESH_DIM
// Pre-Apple10 LDTRAM mesh fallback (nvn_pv_mesh.inc): bits 4..7 of words = NVN primitive (4..7), bits 8..15 = P triangles per mesh threadgroup;
// write MTLDispatchThreadgroupsIndirectArguments {groups_x, instances, 1} at +32 (out[8..10]) so drawMeshThreadgroupsWithIndirectBuffer runs with zero CPU sync.
static inline void pvm_grid(device uint *out, uint words) {
  uint prim = (words >> 4) & 15u;
  if (!prim) return;
  uint P = (words >> 8) & 255u;
  uint c = out[0], inst = out[1];
  uint np = prim == 4u ? c / 3u : (prim == 5u || prim == 6u) ? (c >= 2u ? c - 2u : 0u) : (c / 4u) * 2u;
  uint gx = P ? (np + P - 1u) / P : 0u;
  out[8] = inst ? gx : 0u; out[9] = gx ? inst : 0u; out[10] = 1u;
}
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
  pvm_grid(m.out, m.words);
}
// Contiguous OP_MULTI_DRAW range: one job descriptor masks max_n strided records into 48-byte-spaced outputs.
struct mrjob { device const uchar *rec; device const uint *cnt; device uint *out; long stride; uint max_n, words; };
kernel void mdx_mask_range(device const mrjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  mrjob m = *j;
  if (t >= m.max_n) return;
  uint w = m.words & 7u;
  bool live = (m.words & 8u) != 0u || t < *m.cnt;
  device const uint *src = (device const uint *)(m.rec + (long)t * m.stride);
  device uint *dst = m.out + (ulong)t * 12ul;
  for (uint k = 0; k < w; k++) dst[k] = live ? src[k] : 0u;
  pvm_grid(dst, m.words);
}

// Sparse indirect index buffer compaction (nvn_mtl.m mdx_run_core / sib): when an indirect indexed draw's
// index buffer lies in a sparse virtual pool with mapped runs beyond its first contiguous Metal buffer,
// sib_plan / sib_plan_range allocate slices of a per-submission linear staging index buffer and rewrite
// firstIndex; sib_copy copies each live draw's indices through the sparse page table (unmapped pages read 0).
struct sib_curs { atomic_uint byte_cur; atomic_uint ovf_bytes; atomic_uint ovf_jobs; uint ib_cap; };
struct sib_disp { atomic_uint tg_x; uint tg_y; uint tg_z; uint jobs_cap; };
struct sib_job { device const ulong *pages; uint page_off; uint page_cnt; uint first_idx; uint count; uint dst_byte; uint isz; };

constant uint SIB_CHUNK = 8192u;   // max indices per sib_copy threadgroup (16 KB uint16 / 32 KB uint32; parallelizes huge sparse meshes across GPU cores)

static inline bool sib_emit_jobs(uint first, uint cnt, uint isz,
                                 device const ulong *pages, uint page_off, uint page_cnt,
                                 device sib_curs *curs, device sib_disp *disp, device sib_job *jobs,
                                 thread uint &dst_byte_out) {
  ulong raw_bytes = ((ulong)cnt * (ulong)isz + 3ul) & ~3ul;
  uint cap = curs->ib_cap;
  if (raw_bytes > (ulong)cap) {
    atomic_fetch_or_explicit(&curs->ovf_bytes, 1u, memory_order_relaxed);
    return false;
  }
  uint bytes = (uint)raw_bytes;
  uint dst_byte = atomic_fetch_add_explicit(&curs->byte_cur, bytes, memory_order_relaxed);
  if (dst_byte > cap || bytes > cap - dst_byte) {
    atomic_fetch_or_explicit(&curs->ovf_bytes, 1u, memory_order_relaxed);
    return false;
  }
  uint nchunks = (cnt + SIB_CHUNK - 1u) / SIB_CHUNK;
  uint ji = atomic_fetch_add_explicit(&disp->tg_x, nchunks, memory_order_relaxed);
  if (ji > disp->jobs_cap || nchunks > disp->jobs_cap - ji) {
    atomic_fetch_or_explicit(&curs->ovf_jobs, 1u, memory_order_relaxed);
    for (uint c = 0u; c < nchunks && ji + c < disp->jobs_cap; c++) jobs[ji + c].count = 0u;
    return false;
  }
  for (uint c = 0u; c < nchunks; c++) {
    uint off = c * SIB_CHUNK;
    uint n = min(SIB_CHUNK, cnt - off);
    jobs[ji + c] = { pages, page_off, page_cnt, first + off, n, dst_byte + off * isz, isz };
  }
  dst_byte_out = dst_byte;
  return true;
}

static inline void sib_plan_one(device const uint *src, device uint *dst, bool live, uint isz,
                                device const ulong *pages, uint page_off, uint page_cnt,
                                device sib_curs *curs, device sib_disp *disp, device sib_job *jobs) {
  if (!live) { for (uint k = 0; k < 5u; k++) dst[k] = 0u; return; }
  uint cnt = src[0], inst = src[1];
  if (!cnt || !inst) { for (uint k = 0; k < 5u; k++) dst[k] = 0u; return; }
  uint dst_byte = 0u;
  if (!sib_emit_jobs(src[2], cnt, isz, pages, page_off, page_cnt, curs, disp, jobs, dst_byte)) {
    for (uint k = 0; k < 5u; k++) dst[k] = 0u;
    return;
  }
  dst[0] = cnt;
  dst[1] = inst;
  dst[2] = dst_byte / isz;
  dst[3] = src[3];
  dst[4] = src[4];
}

struct sib_pjob {
  device const uint *rec; device const uint *cnt; device uint *out;
  device const ulong *pages; device sib_curs *curs; device sib_disp *disp; device sib_job *jobs;
  uint i, words, isz, page_off, page_cnt;
};
kernel void sib_plan(device const sib_pjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  sib_pjob m = j[t];
  if (!m.out) return;
  bool live = (m.words & 8u) != 0u || m.i < *m.cnt;
  sib_plan_one(m.rec, m.out, live, m.isz, m.pages, m.page_off, m.page_cnt, m.curs, m.disp, m.jobs);
  pvm_grid(m.out, m.words);
}

struct sib_prjob {
  device const uchar *rec; device const uint *cnt; device uint *out;
  device const ulong *pages; device sib_curs *curs; device sib_disp *disp; device sib_job *jobs;
  long stride; uint max_n, words, isz, page_off, page_cnt;
};
kernel void sib_plan_range(device const sib_prjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  sib_prjob m = *j;
  if (t >= m.max_n) return;
  bool live = (m.words & 8u) != 0u || t < *m.cnt;
  device const uint *src = (device const uint *)(m.rec + (long)t * m.stride);
  device uint *dst = m.out + (ulong)t * 12ul;
  sib_plan_one(src, dst, live, m.isz, m.pages, m.page_off, m.page_cnt, m.curs, m.disp, m.jobs);
  pvm_grid(dst, m.words);
}

struct sib_cargs { device const sib_job *jobs; device uchar *out_ib; uint jobs_cap; uint pad; };
kernel void sib_copy(device const sib_cargs *a [[buffer(0)]], uint g [[threadgroup_position_in_grid]], uint lid [[thread_position_in_threadgroup]], uint tpg [[threads_per_threadgroup]]) {
  sib_cargs c = *a;
  if (g >= c.jobs_cap) return;
  sib_job j = c.jobs[g];
  if (!j.count) return;
  device uchar *dst = c.out_ib + j.dst_byte;
  // Fast path: 4-byte aligned 16-bit index stream (never crosses a 4 KiB page boundary inside a uint pair).
  if (j.isz == 2u && ((j.first_idx & 1u) == 0u) && ((j.page_off & 3u) == 0u)) {
    uint pairs = j.count >> 1;
    device uint *dst32 = (device uint *)dst;
    ulong base_bo = (ulong)j.first_idx * 2ul + (ulong)j.page_off;
    for (uint p = lid; p < pairs; p += tpg) {
      ulong bo = base_bo + (ulong)p * 4ul;
      ulong pg = bo >> 12;
      uint po = (uint)(bo & 0xFFFu);
      ulong p_gpu = pg < (ulong)j.page_cnt ? j.pages[pg] : 0ul;
      dst32[p] = p_gpu ? *(device const uint *)((device const uchar *)p_gpu + po) : 0u;
    }
    if ((j.count & 1u) != 0u && lid == 0u) {
      uint k = j.count - 1u;
      ulong bo = base_bo + (ulong)k * 2ul;
      ulong pg = bo >> 12;
      uint po = (uint)(bo & 0xFFFu);
      ulong p_gpu = pg < (ulong)j.page_cnt ? j.pages[pg] : 0ul;
      ((device ushort *)dst)[k] = p_gpu ? *(device const ushort *)((device const uchar *)p_gpu + po) : (ushort)0;
    }
    return;
  }
  for (uint k = lid; k < j.count; k += tpg) {
    ulong bo = ((ulong)j.first_idx + (ulong)k) * (ulong)j.isz + (ulong)j.page_off;
    ulong pg = bo >> 12;
    uint po = (uint)(bo & 0xFFFu);
    if (j.isz == 2u) {
      ushort v = 0;
      if (po <= 4094u) {
        ulong p_gpu = pg < (ulong)j.page_cnt ? j.pages[pg] : 0ul;
        if (p_gpu) v = *(device const ushort *)((device const uchar *)p_gpu + po);
      } else {
        ulong p0 = pg < (ulong)j.page_cnt ? j.pages[pg] : 0ul;
        ulong p1 = (pg + 1ul) < (ulong)j.page_cnt ? j.pages[pg + 1ul] : 0ul;
        uchar b0 = p0 ? *((device const uchar *)p0 + 4095u) : 0;
        uchar b1 = p1 ? *((device const uchar *)p1) : 0;
        v = (ushort)b0 | ((ushort)b1 << 8);
      }
      ((device ushort *)dst)[k] = v;
    } else {
      uint v = 0u;
      if (po <= 4092u) {
        ulong p_gpu = pg < (ulong)j.page_cnt ? j.pages[pg] : 0ul;
        if (p_gpu) v = *(device const uint *)((device const uchar *)p_gpu + po);
      } else {
        for (uint b = 0u; b < 4u; b++) {
          ulong bbo = bo + (ulong)b;
          ulong bpg = bbo >> 12;
          ulong p_gpu = bpg < (ulong)j.page_cnt ? j.pages[bpg] : 0ul;
          uchar bv = p_gpu ? *((device const uchar *)p_gpu + (uint)(bbo & 0xFFFu)) : 0;
          v |= (uint)bv << (b * 8u);
        }
      }
      ((device uint *)dst)[k] = v;
    }
  }
}

// GPU-encoded MTLIndirectCommandBuffer (ICB) for OP_MULTI_DRAW (nvn_mtl.m mdx_run_core / draw_multi):
// icb_plan runs 1 thread per OP_MULTI_DRAW range, reads the GPU-written count, atomically reserves
// [location, location + actual) slots in the per-submission private ICB, and writes both the
// MTLIndirectCommandBufferExecutionRange and the indirect dispatch arguments for icb_encode.
// icb_encode runs via dispatchThreadgroupsWithIndirectBuffer for ONLY the live draws (0 threads for
// masked-out slots), encoding render_command draw calls directly (and allocating sparse index slices
// into sib->ib when flags bit 1 is set, feeding the same sib_copy pass).
struct icb_curs { atomic_uint cmd_cur; atomic_uint req_total; uint icb_cap; uint pad; };
struct icb_rjob {
  command_buffer icb;
  device const uchar *rec;
  device const uint *cnt;
  ulong ib_gpu;
  ulong ib_len;
  device const ulong *pages;
  device sib_curs *scurs;
  device sib_disp *sdisp;
  device sib_job *sjobs;
  device uint *range_out;
  device uint *disp_out;
  device icb_curs *icurs;
  long stride;
  uint max_n;
  uint prim;
  uint itype;
  uint flags;   // bit 0 = indexed, bit 1 = sparse index buffer
  uint page_off;
  uint page_cnt;
};
struct icb_plan_args { device const icb_rjob *jobs; uint n; uint pad; };

kernel void icb_plan(device const icb_plan_args *a [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  if (t >= a->n) return;
  icb_rjob m = a->jobs[t];
  uint actual = min(*m.cnt, m.max_n);
  atomic_fetch_add_explicit(&m.icurs->req_total, actual, memory_order_relaxed);
  uint cap = m.icurs->icb_cap;
  uint loc = 0u, len = 0u;
  if (actual > 0u) {
    uint base = atomic_fetch_add_explicit(&m.icurs->cmd_cur, actual, memory_order_relaxed);
    if (base < cap) {
      loc = base;
      len = min(actual, cap - base);
    }
  }
  m.range_out[0] = loc;
  m.range_out[1] = len;
  m.disp_out[0] = (len + 63u) >> 6;
  m.disp_out[1] = 1u;
  m.disp_out[2] = 1u;
}

static inline primitive_type icb_prim(uint p) {
  if (p == 0u) return primitive_type::point;
  if (p == 1u) return primitive_type::line;
  if (p == 3u) return primitive_type::line_strip;
  if (p == 5u) return primitive_type::triangle_strip;
  return primitive_type::triangle;
}

kernel void icb_encode(device const icb_rjob *j [[buffer(0)]], uint t [[thread_position_in_grid]]) {
  icb_rjob m = *j;
  uint loc = m.range_out[0];
  uint len = m.range_out[1];
  if (t >= len) return;
  render_command cmd(m.icb, loc + t);
  device const uint *src = (device const uint *)(m.rec + (long)t * m.stride);
  primitive_type pt = icb_prim(m.prim);
  if ((m.flags & 1u) == 0u) {
    uint cnt = src[0], inst = src[1], first = src[2], binst = src[3];
    if (!cnt || !inst) { cmd.reset(); return; }
    cmd.draw_primitives(pt, first, cnt, inst, binst);
    return;
  }
  uint cnt = src[0], inst = src[1], first = src[2], bv = src[3], binst = src[4];
  if (!cnt || !inst) { cmd.reset(); return; }
  uint isz = m.itype == 1u ? 2u : 4u;
  ulong ib_addr = m.ib_gpu;
  if ((m.flags & 2u) != 0u) {
    uint dst_byte = 0u;
    if (!sib_emit_jobs(first, cnt, isz, m.pages, m.page_off, m.page_cnt, m.scurs, m.sdisp, m.sjobs, dst_byte)) {
      cmd.reset();
      return;
    }
    ib_addr = m.ib_gpu + (ulong)dst_byte;
  } else {
    ulong byte_off = (ulong)first * (ulong)isz;
    if (byte_off >= m.ib_len) { cmd.reset(); return; }
    ulong max_cnt = (m.ib_len - byte_off) / (ulong)isz;
    if ((ulong)cnt > max_cnt) cnt = (uint)max_cnt;
    if (!cnt) { cmd.reset(); return; }
    ib_addr = m.ib_gpu + byte_off;
  }
  if (m.itype == 1u) {
    cmd.draw_indexed_primitives(pt, cnt, (device const ushort *)ib_addr, inst, (int)bv, binst);
  } else {
    cmd.draw_indexed_primitives(pt, cnt, (device const uint *)ib_addr, inst, (int)bv, binst);
  }
}
