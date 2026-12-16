// Geometry shader output compaction (nvn_geometry.h, nvn_geometry.inc)
#include <metal_stdlib>
using namespace metal;
struct geo_pack { device const uint *src; device uint *dst; device uint *args; uint groups, stride, topology, capacity; device uint *cnt; };
static bool geo_room(constant geo_pack&j,uint o,uint k,uint n){return o<=j.capacity&&k<=j.capacity-o&&n<=j.capacity-o-k;}
static uint geo_group(constant geo_pack& j, uint g, bool w, uint o) {
 uint a=0,b=0,n=0,k=0;
 for(uint i=0;i<j.stride;i++) { uint v=j.src[g*j.stride+i];
  if(v==0xffffffffu) {n=0;continue;}
  if(j.topology==1) {if(w && geo_room(j,o,k,1)) j.dst[o+k]=v; k+=1;}
  else if(j.topology==6) {if(n) {if(w && geo_room(j,o,k,2)) {j.dst[o+k]=b;j.dst[o+k+1]=v;} k+=2;}}
  else if(n>=2) {if(w && geo_room(j,o,k,3)) {j.dst[o+k]=(n&1)?b:a;j.dst[o+k+1]=(n&1)?a:b;j.dst[o+k+2]=v;} k+=3;}
  a=b;b=v;n++;
 }
 return k;
}
kernel void geo_pack_count(constant geo_pack& j [[buffer(0)]], uint g [[thread_position_in_grid]], uint block [[threadgroup_position_in_grid]],
 uint li [[thread_index_in_threadgroup]], uint si [[simdgroup_index_in_threadgroup]], uint sl [[thread_index_in_simdgroup]], uint sw [[threads_per_simdgroup]]) {
 threadgroup uint sums[64]; uint c=g<j.groups?geo_group(j,g,false,0):0u;
 uint local=simd_prefix_exclusive_sum(c), total=simd_sum(c); if(sl==0) sums[si]=total;
 threadgroup_barrier(mem_flags::mem_threadgroup); uint before=0; for(uint s=0;s<si;s++) before+=sums[s];
 if(g<j.groups) j.cnt[g]=before+local;
 if(li==0) { uint n=0; for(uint s=0;s<(64u+sw-1u)/sw;s++) n+=sums[s]; j.cnt[j.groups+block]=n; }
}
kernel void geo_pack_scan_legacy(constant geo_pack& j [[buffer(0)]]) {
 uint blocks=j.groups/64u+uint(j.groups%64u!=0u);ulong s=0;
 for(uint b=0;b<blocks;b++){uint c=j.cnt[j.groups+b];j.cnt[j.groups+b]=uint(min(s,ulong(0xffffffffu)));s+=c;}
 uint w=j.topology==1?1u:j.topology==6?2u:3u,n=s<=j.capacity?uint(s):j.capacity-j.capacity%w;
 j.args[0]=n;j.args[1]=1;j.args[2]=0;j.args[3]=0;j.args[4]=0;
}
kernel void geo_pack_scan(constant geo_pack& j [[buffer(0)]], uint li [[thread_index_in_threadgroup]], uint3 nt [[threads_per_threadgroup]]) {
 threadgroup ulong sums[256];uint blocks=j.groups/64u+uint(j.groups%64u!=0u),chunk=(blocks+nt.x-1u)/nt.x,lo=li*chunk,hi=min(lo+chunk,blocks);ulong s=0;
 for(uint b=lo;b<hi;b++)s+=j.cnt[j.groups+b];sums[li]=s;threadgroup_barrier(mem_flags::mem_threadgroup);
 for(uint step=1;step<nt.x;step<<=1){ulong add=li>=step?sums[li-step]:0;threadgroup_barrier(mem_flags::mem_threadgroup);sums[li]+=add;threadgroup_barrier(mem_flags::mem_threadgroup);}
 s=li?sums[li-1]:0;for(uint b=lo;b<hi;b++){uint c=j.cnt[j.groups+b];j.cnt[j.groups+b]=uint(min(s,ulong(0xffffffffu)));s+=c;}
 if(li==0){ulong total=sums[nt.x-1];uint w=j.topology==1?1u:j.topology==6?2u:3u,n=total<=j.capacity?uint(total):j.capacity-j.capacity%w;
 j.args[0]=n;j.args[1]=1;j.args[2]=0;j.args[3]=0;j.args[4]=0;}
}
kernel void geo_pack_small(constant geo_pack& j [[buffer(0)]], uint li [[thread_index_in_threadgroup]],
 uint si [[simdgroup_index_in_threadgroup]], uint sl [[thread_index_in_simdgroup]], uint sw [[threads_per_simdgroup]], uint3 nt [[threads_per_threadgroup]]) {
 threadgroup uint sums[128];uint chunk=(j.groups+nt.x-1u)/nt.x,lo=li*chunk,hi=min(lo+chunk,j.groups),s=0;
 for(uint g=lo;g<hi;g++)s+=geo_group(j,g,false,0);uint before=simd_prefix_exclusive_sum(s),total=simd_sum(s);if(sl==0)sums[si]=total;
 threadgroup_barrier(mem_flags::mem_threadgroup);for(uint b=0;b<si;b++)before+=sums[b];
 for(uint g=lo;g<hi;g++)before+=geo_group(j,g,true,before);
 if(li==0){uint n=0;for(uint b=0;b<(nt.x+sw-1u)/sw;b++)n+=sums[b];uint w=j.topology==1?1u:j.topology==6?2u:3u;n=n<=j.capacity?n:j.capacity-j.capacity%w;
 j.args[0]=n;j.args[1]=1;j.args[2]=0;j.args[3]=0;j.args[4]=0;}
}
kernel void geo_pack_write(constant geo_pack& j [[buffer(0)]], uint g [[thread_position_in_grid]]) { if(g<j.groups){ulong o=ulong(j.cnt[g])+j.cnt[j.groups+g/64u];if(o<=0xffffffffu)geo_group(j,g,true,uint(o));} }
struct geo_lean { device uint *raw; device const uint *mask; device const uint *map; device uint *dst; device uint *args; uint groups, stride, first, first_instance, capacity, collapse; };
kernel void geo_lean_cull(constant geo_lean& j [[buffer(0)]], uint g [[thread_position_in_grid]]) {
 if(g>=j.groups) return;
 for(uint i=0;i<j.stride;i++){uint v=j.raw[g*j.stride+i]; if(v!=0xffffffffu && !(j.mask[v]&1u)) j.raw[g*j.stride+i]=0xffffffffu;}
}
kernel void geo_lean_tri(constant geo_lean& j [[buffer(0)]], uint g [[thread_position_in_grid]]) {
 if(g>=j.groups) return;
 uint v[3]={0,0,0},n=0; bool keep=true;
 for(uint i=0;i<j.stride;i++){uint x=j.raw[g*j.stride+i]; if(x==0xffffffffu){if(n) break; continue;} if(n<3) v[n]=x; n++;}
 keep=n==3; for(uint k=0;k<3&&keep;k++) keep=(j.mask[v[k]]&1u)!=0u;
 for(uint k=0;k<3;k++) j.dst[3*g+k]=keep?j.map[v[k]]+j.first:j.collapse;
}
kernel void geo_lean_index(constant geo_lean& j [[buffer(0)]], uint i [[thread_position_in_grid]]) {
 if(i==0) j.args[4]=j.first_instance;
 if(i<j.args[0] && i<j.capacity) j.dst[i]=j.map[j.dst[i]]+j.first;
}
struct geo_setup {
 device const uint *ind; device const uchar *ibuf; device uint *map;
 device uint *info; device uint *cap_info; device uint *cap_args;
 device uint *pack_job; device uint *disp; device atomic_uint *stat;
 ulong ib_elems;
 uint width, inv, prim_base, max_verts, max_groups, max_words;
 uint count, instances; int base_vertex; uint base_inst, itype, pad;
};
static void geo_setup_zero(constant geo_setup& s) {
 s.cap_info[0]=0u; s.cap_info[1]=0u; s.cap_info[2]=0u; s.cap_info[3]=0u;
 s.cap_args[0]=0u; s.cap_args[1]=0u; s.cap_args[2]=0u; s.cap_args[3]=0u;
 s.info[0]=0u; s.info[1]=0u; s.info[2]=0u; s.info[3]=0u; s.info[4]=0u; s.info[5]=s.prim_base; s.info[6]=0u; s.info[7]=0u;
 s.pack_job[6]=0u;
 s.disp[0]=0u; s.disp[1]=0u; s.disp[2]=0u; s.disp[3]=0u;
 s.disp[4]=0u; s.disp[5]=0u; s.disp[6]=0u; s.disp[7]=0u;
}
static uint geo_read_ix(device const uchar *ibuf, uint itype, ulong idx) {
 return itype==0u ? uint(ibuf[idx]) : itype==1u ? uint(reinterpret_cast<device const ushort*>(ibuf)[idx]) : reinterpret_cast<device const uint*>(ibuf)[idx];
}
kernel void geo_setup_ind(constant geo_setup& s [[buffer(0)]]) {
 uint vcnt=s.ind[0], icnt=s.ind[1], vstart=s.ind[2], binst=s.ind[3];
 uint np=vcnt/s.width, span=np*s.width;
 if(np==0u || icnt==0u) { geo_setup_zero(s); return; }
 if(span>s.max_words || icnt>s.max_verts || ulong(vstart)+ulong(span)>0x100000000ul || ulong(binst)+ulong(icnt)>0x100000000ul) {
  geo_setup_zero(s);
  atomic_fetch_add_explicit(&s.stat[0], 1u, memory_order_relaxed);
  atomic_fetch_max_explicit(&s.stat[2], span>s.max_words ? span : icnt, memory_order_relaxed);
  return;
 }
 ulong total_v=ulong(span)*ulong(icnt), groups=ulong(np)*ulong(icnt)*ulong(s.inv);
 if(total_v>ulong(s.max_verts) || groups>ulong(s.max_groups)) {
  geo_setup_zero(s);
  atomic_fetch_add_explicit(&s.stat[0], 1u, memory_order_relaxed);
  atomic_fetch_max_explicit(&s.stat[2], uint(min(total_v, 0xfffffffful)), memory_order_relaxed);
  atomic_fetch_max_explicit(&s.stat[3], uint(min(groups, 0xfffffffful)), memory_order_relaxed);
  return;
 }
 uint g=uint(groups);
 s.cap_info[0]=vstart; s.cap_info[1]=span; s.cap_info[2]=binst; s.cap_info[3]=icnt;
 s.cap_args[0]=span; s.cap_args[1]=icnt; s.cap_args[2]=vstart; s.cap_args[3]=binst;
 s.info[0]=span; s.info[1]=icnt; s.info[2]=0u; s.info[3]=0u; s.info[4]=np; s.info[5]=s.prim_base; s.info[6]=0u; s.info[7]=0u;
 s.pack_job[6]=g;
 s.disp[0]=(np+31u)/32u; s.disp[1]=icnt; s.disp[2]=s.inv; s.disp[3]=0u;
 s.disp[4]=(g+63u)/64u; s.disp[5]=1u; s.disp[6]=1u; s.disp[7]=0u;
 atomic_fetch_add_explicit(&s.stat[1], 1u, memory_order_relaxed);
}
kernel void geo_setup_idx(constant geo_setup& s [[buffer(0)]], uint t [[thread_index_in_threadgroup]], uint tn [[threads_per_threadgroup]]) {
 threadgroup uint hdr[5], tmin[256], tmax[256];
 if(t==0u) {
  uint cnt=s.ind ? s.ind[0] : s.count, icnt=s.ind ? s.ind[1] : s.instances;
  uint first_ix=s.ind ? s.ind[2] : 0u;
  uint bvert=s.ind ? s.ind[3] : as_type<uint>(s.base_vertex);
  uint binst=s.ind ? s.ind[4] : s.base_inst;
  uint np=cnt/s.width, words=np*s.width;
  uint ok=1u;
  if(np==0u || icnt==0u) { geo_setup_zero(s); ok=0u; }
  else if(words>s.max_words || icnt>s.max_verts || ulong(first_ix)+ulong(words)>s.ib_elems || ulong(binst)+ulong(icnt)>0x100000000ul) {
   geo_setup_zero(s);
   atomic_fetch_add_explicit(&s.stat[0], 1u, memory_order_relaxed);
   atomic_fetch_max_explicit(&s.stat[2], words>s.max_words ? words : icnt, memory_order_relaxed);
   ok=0u;
  } else {
   ulong groups=ulong(np)*ulong(icnt)*ulong(s.inv);
   if(groups>ulong(s.max_groups)) {
    geo_setup_zero(s);
    atomic_fetch_add_explicit(&s.stat[0], 1u, memory_order_relaxed);
    atomic_fetch_max_explicit(&s.stat[3], uint(min(groups, 0xfffffffful)), memory_order_relaxed);
    ok=0u;
   }
  }
  hdr[0]=ok ? words : 0u; hdr[1]=icnt; hdr[2]=first_ix; hdr[3]=bvert; hdr[4]=binst;
 }
 threadgroup_barrier(mem_flags::mem_threadgroup);
 uint words=hdr[0]; if(words==0u) return;
 uint icnt=hdr[1], first_ix=hdr[2], binst=hdr[4]; int bvert=as_type<int>(hdr[3]);
 uint lo=0xffffffffu, hi=0u;
 for(uint i=t; i<words; i+=tn) { uint v=geo_read_ix(s.ibuf, s.itype, ulong(first_ix)+ulong(i)); lo=min(lo, v); hi=max(hi, v); }
 tmin[t]=lo; tmax[t]=hi;
 threadgroup_barrier(mem_flags::mem_threadgroup);
 for(uint step=tn>>1; step>0u; step>>=1) {
  if(t<step) { tmin[t]=min(tmin[t], tmin[t+step]); tmax[t]=max(tmax[t], tmax[t+step]); }
  threadgroup_barrier(mem_flags::mem_threadgroup);
 }
 lo=tmin[0]; hi=tmax[0];
 ulong span64=hi>=lo ? (ulong(hi)-ulong(lo)+1ul) : 0ul;
 long blo=long(lo)+long(bvert), bhi=long(hi)+long(bvert);
 bool ok=span64>0ul && span64<=ulong(s.max_verts) && span64*ulong(icnt)<=ulong(s.max_verts) && blo>=0l && bhi<=0xffffffffl;
 if(t==0u) {
  if(ok) {
   uint span=uint(span64), np=words/s.width, g=uint(ulong(np)*ulong(icnt)*ulong(s.inv));
   s.cap_info[0]=uint(blo); s.cap_info[1]=span; s.cap_info[2]=binst; s.cap_info[3]=icnt;
   s.cap_args[0]=span; s.cap_args[1]=icnt; s.cap_args[2]=uint(blo); s.cap_args[3]=binst;
   s.info[0]=span; s.info[1]=icnt; s.info[2]=0u; s.info[3]=0u; s.info[4]=np; s.info[5]=s.prim_base; s.info[6]=0u; s.info[7]=0u;
   s.pack_job[6]=g;
   s.disp[0]=(np+31u)/32u; s.disp[1]=icnt; s.disp[2]=s.inv; s.disp[3]=0u;
   s.disp[4]=(g+63u)/64u; s.disp[5]=1u; s.disp[6]=1u; s.disp[7]=0u;
   atomic_fetch_add_explicit(&s.stat[1], 1u, memory_order_relaxed);
  } else {
   geo_setup_zero(s);
   atomic_fetch_add_explicit(&s.stat[0], 1u, memory_order_relaxed);
   ulong need=span64<=0xfffffffful ? span64*ulong(icnt) : 0xfffffffful;
   atomic_fetch_max_explicit(&s.stat[2], uint(min(need, 0xfffffffful)), memory_order_relaxed);
  }
 }
 if(!ok) return;
 for(uint i=t; i<words; i+=tn) s.map[i]=geo_read_ix(s.ibuf, s.itype, ulong(first_ix)+ulong(i))-lo;
}
