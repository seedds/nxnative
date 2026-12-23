// Block-linear textures deswizzled on the GPU (nvn_deswizzle_gpu.m)
#include <metal_stdlib>
using namespace metal;
struct P { ulong src_off, dst_off, base, pitch, layer_stride, dst_img_stride; uint row_bytes, rows, slices, th, td, gobs_x, gob2, layers; };   // gob2: the Switch 2's order inside a GOB (the texture's captured GOB order); layers > 1 batches 2D-array / cube faces into one dispatch (slices == 1)
template<bool Sparse>
static inline void deswz_block(device const uchar *src, device const ulong *pt, device uchar *dst, constant P& p, uint3 id) {
 uint bh = 1u << p.th, bd = 1u << p.td, gobs_x = p.gobs_x, blocks_y = (p.rows + (8u * bh) - 1u) >> (3u + p.th);
 uint tid = id.x & 31u, gob_x = id.x >> 5, gob_y = id.y;
 uint layer = p.layers > 1u ? id.z : 0u;
 uint z = p.layers > 1u ? 0u : id.z;
 uint xseg = p.gob2 ? ((tid >> 4) << 1) | ((tid >> 2) & 1u) : ((tid >> 4) << 1) | ((tid >> 1) & 1u), y = (gob_y << 3) | (p.gob2 ? (((tid >> 3) & 1u) << 2) | (tid & 3u) : (((tid >> 2) & 3u) << 1) | (tid & 1u)), x = (gob_x << 6) | (xseg << 4);
 if (x >= p.row_bytes || y >= p.rows || (p.layers > 1u ? layer >= p.layers : z >= p.slices)) return;
 uint n = min(16u, p.row_bytes - x); ulong block = 512ul * bh * bd; ulong gob_in_block = ((ulong)(z & (bd - 1u)) << p.th) + (gob_y & (bh - 1u));
 ulong so = p.src_off + p.base + (ulong)layer * p.layer_stride + ((ulong)(z >> p.td) * gobs_x * blocks_y + (gob_y >> p.th) * gobs_x + gob_x) * block + gob_in_block * 512ul + (ulong)tid * 16ul;
 ulong doff = p.dst_off + (ulong)layer * p.dst_img_stride + ((ulong)z * p.rows + y) * p.pitch + x;
 if (Sparse) {
  // The host keeps the storage base 16-byte aligned. Each segment is in
  // one guest page, and unmapped pages read as zero.
  ulong a = pt[(so >> 12) - (p.src_off >> 12)];
  if (!a) {
   if (n == 16u && (doff & 15ul) == 0ul) *(device uint4 *)(dst + doff) = uint4(0);
   else if ((n & 3u) == 0u && (doff & 3ul) == 0ul) { for (uint i = 0; i < n; i += 4u) *(device uint *)(dst + doff + i) = 0u; }
   else for (uint i = 0; i < n; i++) dst[doff + i] = 0;
   return;
  }
  src = reinterpret_cast<device const uchar *>(a + (so & 0xFFFul));
  so = 0;
 }
 if (n == 16u && ((so | doff) & 15ul) == 0ul) *(device uint4 *)(dst + doff) = *(device const uint4 *)(src + so);
 else if ((n & 3u) == 0u && ((so | doff) & 3ul) == 0ul) { for (uint i = 0; i < n; i += 4u) *(device uint *)(dst + doff + i) = *(device const uint *)(src + so + i); }
 else for (uint i = 0; i < n; i++) dst[doff + i] = src[so + i];
}
kernel void deswz(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]], constant P& p [[buffer(2)]], uint3 id [[thread_position_in_grid]]) {
 deswz_block<false>(src, nullptr, dst, p, id);
}
kernel void deswz_sparse(device const ulong *pt [[buffer(0)]], device uchar *dst [[buffer(1)]], constant P& p [[buffer(2)]], uint3 id [[thread_position_in_grid]]) {
 deswz_block<true>(nullptr, pt, dst, p, id);
}
// One 64 KB placement sparse tile (2D or 3D, nvn_deswizzle.c nvn_deswizzle_tile / nvn_deswizzle_tile_3d):
// a single block row and block slice of 128 / (bh * bd) GOB columns. Sparse reads through a 16-entry 4 KB page table (pt[0..15]).
struct T { ulong src_off, dst_off, pitch, img; uint w, h, nz, th, td, gob2; };
template<bool Sparse>
static inline void deswz_tile_block(device const uchar *src, device const ulong *pt, device uchar *dst, constant T& p, uint3 id) {
 uint bh = 1u << p.th, bd = 1u << p.td;
 uint tid = id.x & 31u, gob_x = id.x >> 5, gob_y = id.y, z = id.z;
 uint xseg = p.gob2 ? ((tid >> 4) << 1) | ((tid >> 2) & 1u) : ((tid >> 4) << 1) | ((tid >> 1) & 1u);
 uint y = (gob_y << 3) | (p.gob2 ? (((tid >> 3) & 1u) << 2) | (tid & 3u) : (((tid >> 2) & 3u) << 1) | (tid & 1u));
 uint x = (gob_x << 6) | (xseg << 4);
 if (x >= p.w || y >= p.h || z >= p.nz) return;
 uint n = min(16u, p.w - x);
 ulong toff = ((ulong)gob_x * bh * bd + (ulong)z * bh + gob_y) * 512ul + (ulong)tid * 16ul;
 ulong doff = p.dst_off + (ulong)z * p.img + (ulong)y * p.pitch + x;
 ulong so;
 if (Sparse) {
  ulong a = pt[toff >> 12];
  if (!a) {
   if (n == 16u && (doff & 15ul) == 0ul) *(device uint4 *)(dst + doff) = uint4(0);
   else if ((n & 3u) == 0u && (doff & 3ul) == 0ul) { for (uint i = 0; i < n; i += 4u) *(device uint *)(dst + doff + i) = 0u; }
   else for (uint i = 0; i < n; i++) dst[doff + i] = 0;
   return;
  }
  src = reinterpret_cast<device const uchar *>(a + (toff & 0xFFFul));
  so = 0;
 } else {
  so = p.src_off + toff;
 }
 if (n == 16u && ((so | doff) & 15ul) == 0ul) *(device uint4 *)(dst + doff) = *(device const uint4 *)(src + so);
 else if ((n & 3u) == 0u && ((so | doff) & 3ul) == 0ul) { for (uint i = 0; i < n; i += 4u) *(device uint *)(dst + doff + i) = *(device const uint *)(src + so + i); }
 else for (uint i = 0; i < n; i++) dst[doff + i] = src[so + i];
}
kernel void deswz_tile(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]], constant T& p [[buffer(2)]], uint3 id [[thread_position_in_grid]]) {
 deswz_tile_block<false>(src, nullptr, dst, p, id);
}
kernel void deswz_tile_sparse(device const ulong *pt [[buffer(0)]], device uchar *dst [[buffer(1)]], constant T& p [[buffer(2)]], uint3 id [[thread_position_in_grid]]) {
 deswz_tile_block<true>(nullptr, pt, dst, p, id);
}
struct D { ulong src_off, base, layer_stride; uint width,height,layers,level,th,gobs_x,gob2; };
kernel void deswz_direct(device const uchar *src [[buffer(0)]], constant D& p [[buffer(2)]], texture2d_array<uint, access::write> dst [[texture(0)]], uint3 id [[thread_position_in_grid]]) {
 if(id.x>=p.width||id.y>=p.height||id.z>=p.layers)return;
 uint x=id.x*8u,y=id.y,bh=1u<<p.th,gy=y>>3;
 ulong off=p.src_off+p.base+ulong(id.z)*p.layer_stride+((ulong)(gy>>p.th)*p.gobs_x+(x>>6))*(512ul*bh)+(ulong)(gy&(bh-1u))*512ul;
 off+=p.gob2?((x&63u)>>5)*256u+((y&7u)>>2)*128u+((x&31u)>>4)*64u+((y&3u)>>1)*32u+(y&1u)*16u+(x&15u):((x&63u)>>5)*256u+((y&7u)>>1)*64u+((x&31u)>>4)*32u+(y&1u)*16u+(x&15u);
 dst.write(uint4(*(device const ushort4*)(src+off)),id.xy,id.z,p.level);
}
// The other way: a region of one level of a texture, linear in src (pitch apart, images img apart, from column x0 & ~15), written into its storage in dst (nvn_mtl.m gsb_store, what
// the GPU wrote into a texture into the storage the game may read or upload from). One thread per 16 bytes of a row: within a GOB they are contiguous, so a whole segment is one 16-byte
// store. Only bytes in [x0, x1) of block rows [y0, y0 + rows) are written: the rest of the storage (other texels, GOB padding, a neighbour's bytes) keeps what it holds. Images are
// layers layer_stride apart, or (d3) a 3D level's depth planes from z0, interleaved by its block depth (td); lin != 0: linear storage, rows lin bytes apart. pt != 0: a texture of a
// sparse pool, whose storage is the physical memory mapped behind it (swz_at)
struct W { ulong src_off, dst_off, base, pitch, img, layer_stride, e0n, e1s, e1n, pt, va, pt_pg; uint x0, x1, y0, rows, th, gobs_x, gob2, td, z0, blocks_y, d3, lin; };
// Where the byte at o (dst_off + its offset in the storage) goes: into dst, or for a texture of a sparse pool through its page table, pt (a GPU address) holding the GPU address of each
// 4 KB page from page pt_pg of the address space on, 0 where nothing is mapped (nvn_mtl.m sp_pages_gpu), and va the storage's address there. nullptr where nothing is mapped: the write
// is dropped, as the hardware drops a write to an unmapped page of a sparse texture
static device uchar *swz_at(device uchar *dst, constant W& p, ulong o) {
 if (!p.pt) return dst + o;
 ulong va = p.va + o - p.dst_off, a = reinterpret_cast<device const ulong *>(p.pt)[(va >> 12) - p.pt_pg];
 return a ? reinterpret_cast<device uchar *>(a + (va & 0xFFFul)) : nullptr;
}
kernel void swz(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]], constant W& p [[buffer(2)]], device uchar *eb [[buffer(3)]], uint3 id [[thread_position_in_grid]]) {
 uint xs = (p.x0 & ~15u) + (id.x << 4), y = p.y0 + id.y;
 if (xs >= p.x1 || id.y >= p.rows) return;
 ulong o;
 if (p.lin) o = p.dst_off + p.base + (ulong)id.z * p.layer_stride + (ulong)y * p.lin + xs;
 else {
  uint bh = 1u << p.th, bd = 1u << p.td, gy = y >> 3, z = p.z0 + id.z;
  ulong block = 512ul * bh * bd;
  o = p.dst_off + p.base + (p.d3 ? (ulong)(z >> p.td) * p.gobs_x * p.blocks_y * block + (ulong)(z & (bd - 1u)) * bh * 512ul : (ulong)id.z * p.layer_stride)
    + ((ulong)(gy >> p.th) * p.gobs_x + (xs >> 6)) * block + (ulong)(gy & (bh - 1u)) * 512ul;
  o += p.gob2 ? ((xs & 63u) >> 5) * 256u + ((y & 7u) >> 2) * 128u + ((xs & 31u) >> 4) * 64u + ((y & 3u) >> 1) * 32u + (y & 1u) * 16u
              : ((xs & 63u) >> 5) * 256u + ((y & 7u) >> 1) * 64u + ((xs & 31u) >> 4) * 32u + (y & 1u) * 16u;
 }
 ulong s = p.src_off + (ulong)id.z * p.img + (ulong)id.y * p.pitch + (ulong)(id.x << 4);
 bool edge = o - p.dst_off < p.e0n || o - p.dst_off + 16ul > p.e1s;
 if (!edge && xs >= p.x0 && xs + 16u <= p.x1 && ((o | s) & 15ul) == 0ul) {   // 16 bytes in one 4 KB page (the host keeps va 16-byte aligned)
  device uchar *d = swz_at(dst, p, o); if (d) *(device uint4 *)d = *(device const uint4 *)(src + s); return; }
 for (uint i = 0; i < 16u; i++) if (xs + i >= p.x0 && xs + i < p.x1) {
  uchar v = src[s + i]; device uchar *d = swz_at(dst, p, o + i); if (d) *d = v;
  ulong q = o - p.dst_off + i;   // the byte's offset in the texture's storage: its edge pages' bytes go to eb too
  if (q < p.e0n) eb[q] = v; else if (q >= p.e1s && q - p.e1s < p.e1n) eb[p.e0n + q - p.e1s] = v;
 }
}
