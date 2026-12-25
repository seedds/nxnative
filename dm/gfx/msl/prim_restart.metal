// Triangle lists with restart and quad strips compacted into 32-bit indices and indirect draw arguments (nvn_mtl.m trst_run).
#include <metal_stdlib>
using namespace metal;

struct rjob {
    device const uchar *src;
    device uint *dst;
    device uint *args;
    uint count, shift, isz, restart, inst;
    int base;
    uint binst, flags; // bit 0: quad strip, bit 1: restart disabled
};

static inline uint read_idx(device const uchar *p, uint i, uint isz, uint shift) {
    if (isz == 1) return uint(p[shift + i]);
    if (isz == 2 && (shift & 1u) == 0u) return uint(((device const ushort *)(p + shift))[i]);
    if (isz == 4 && (shift & 3u) == 0u) return ((device const uint *)(p + shift))[i];
    device const uchar *q = p + shift + ulong(i) * isz;
    if (isz == 2) return uint(q[0]) | (uint(q[1]) << 8);
    return uint(q[0]) | (uint(q[1]) << 8) | (uint(q[2]) << 16) | (uint(q[3]) << 24);
}

kernel void prim_restart_tri(device const rjob *jobs [[buffer(0)]],
                             uint gid [[threadgroup_position_in_grid]],
                             uint tid [[thread_position_in_threadgroup]],
                             uint lane [[thread_index_in_simdgroup]],
                             uint sg [[simdgroup_index_in_threadgroup]],
                             uint ssz [[threads_per_simdgroup]],
                             uint sgn [[simdgroups_per_threadgroup]]) {
    rjob j = jobs[gid];
    if (!j.count) return;
    bool strip = (j.flags & 1u) != 0;
    uint width = strip ? 6u : 3u;

    threadgroup uint vals[256];
    threadgroup int sg_max[32];
    threadgroup uint sg_sum[32];
    threadgroup uint sg_off[32];
    threadgroup uint carry_have, carry_v0, carry_v1, out_total, chunk_emit;

    if (tid == 0) { carry_have = 0; carry_v0 = 0; carry_v1 = 0; out_total = 0; }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    for (uint base = 0; base < j.count; base += 256) {
        uint c_have = carry_have, c_v0 = carry_v0, c_v1 = carry_v1, c_out = out_total;
        uint n = min(256u, j.count - base);
        bool in_bounds = tid < n;
        uint v = in_bounds ? read_idx(j.src, base + tid, j.isz, j.shift) : 0u;
        bool is_rst = !in_bounds || (!(j.flags & 2u) && v == j.restart);
        vals[tid] = v;

        // Inclusive prefix-max of last restart position using SIMDgroup shuffles (2 barriers instead of 16).
        int lr = is_rst ? int(tid) : -1;
        for (ushort d = 1; d < ushort(ssz); d <<= 1) {
            int up = simd_shuffle_up(lr, d);
            if (lane >= uint(d) && up > lr) lr = up;
        }
        if (lane == ssz - 1u) sg_max[sg] = lr;
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (sg == 0u) {
            int m = (lane < sgn) ? sg_max[lane] : -1;
            for (ushort d = 1; d < ushort(ssz); d <<= 1) {
                int up = simd_shuffle_up(m, d);
                if (lane >= uint(d) && up > m) m = up;
            }
            if (lane < sgn) sg_max[lane] = m;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (sg > 0u) {
            int prev_sg = sg_max[sg - 1u];
            if (prev_sg > lr) lr = prev_sg;
        }

        uint run_pos = lr < 0 ? c_have + tid : tid - uint(lr) - 1u;
        bool completes = !is_rst && (strip ? (run_pos >= 3u && (run_pos & 1u)) : run_pos % 3u == 2u);

        // Inclusive prefix-sum of emitted primitives using hardware simd_prefix_* (2 barriers instead of 16).
        uint s = simd_prefix_inclusive_sum(completes ? 1u : 0u);
        if (lane == ssz - 1u) sg_sum[sg] = s;
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (sg == 0u) {
            uint sv = (lane < sgn) ? sg_sum[lane] : 0u;
            uint sp = simd_prefix_exclusive_sum(sv);
            if (lane < sgn) sg_off[lane] = sp;
            if (lane == sgn - 1u) chunk_emit = sp + sv;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (completes && strip) {
            // A complete pair after the first closes one quad. At a chunk
            // boundary the preceding vertices still live in the source.
            uint i = base + tid, o = c_out + (sg_off[sg] + s - 1u) * width;
            uint a = tid >= 3 ? vals[tid - 3] : read_idx(j.src, i - 3, j.isz, j.shift);
            uint b = tid >= 2 ? vals[tid - 2] : read_idx(j.src, i - 2, j.isz, j.shift);
            uint c = tid >= 1 ? vals[tid - 1] : read_idx(j.src, i - 1, j.isz, j.shift);
            j.dst[o] = a; j.dst[o + 1] = b; j.dst[o + 2] = v;
            j.dst[o + 3] = a; j.dst[o + 4] = v; j.dst[o + 5] = c;
        } else if (completes) {
            uint v0 = tid >= 2 ? vals[tid - 2] : c_v0;
            uint v1 = tid >= 1 ? vals[tid - 1] : c_v1;
            uint o = c_out + (sg_off[sg] + s - 1u) * 3u;
            j.dst[o] = v0;
            j.dst[o + 1] = v1;
            j.dst[o + 2] = v;
        }

        if (tid == n - 1u) {
            out_total = c_out + chunk_emit * width;
            if (is_rst) {
                carry_have = 0;
            } else if (strip) {
                carry_have = run_pos + 1u;
            } else {
                uint rem = (run_pos + 1u) % 3u;
                carry_have = rem;
                if (rem == 1u) {
                    carry_v0 = v;
                } else if (rem == 2u) {
                    carry_v0 = tid >= 1 ? vals[tid - 1] : c_v0;
                    carry_v1 = v;
                }
            }
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
    }

    if (tid == 0) {
        j.args[0] = out_total;
        j.args[1] = j.inst;
        j.args[2] = 0;
        j.args[3] = as_type<uint>(j.base);
        j.args[4] = j.binst;
    }
}
