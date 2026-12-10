// Direct triangle lists with NVN primitive restart compacted on the GPU into 32-bit indices and indirect draw arguments (nvn_mtl.m trst_run).
#include <metal_stdlib>
using namespace metal;

struct rjob {
    device const uchar *src;
    device uint *dst;
    device uint *args;
    uint count, shift, isz, restart, inst;
    int base;
    uint binst, _pad;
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
                             uint tid [[thread_position_in_threadgroup]]) {
    rjob j = jobs[gid];
    if (!j.count) return;

    threadgroup uint vals[256];
    threadgroup int last_rst[256];
    threadgroup uint emit[256];
    threadgroup uint carry_have, carry_v0, carry_v1, out_total;

    if (tid == 0) { carry_have = 0; carry_v0 = 0; carry_v1 = 0; out_total = 0; }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    for (uint base = 0; base < j.count; base += 256) {
        uint n = min(256u, j.count - base);
        bool in_bounds = tid < n;
        uint v = in_bounds ? read_idx(j.src, base + tid, j.isz, j.shift) : 0u;
        bool is_rst = !in_bounds || v == j.restart;
        vals[tid] = v;
        last_rst[tid] = is_rst ? int(tid) : -1;
        threadgroup_barrier(mem_flags::mem_threadgroup);

        for (uint d = 1; d < 256; d <<= 1) {
            int other = tid >= d ? last_rst[tid - d] : -1;
            threadgroup_barrier(mem_flags::mem_threadgroup);
            if (other > last_rst[tid]) last_rst[tid] = other;
            threadgroup_barrier(mem_flags::mem_threadgroup);
        }

        int lr = last_rst[tid];
        uint run_pos = lr < 0 ? carry_have + tid : tid - uint(lr) - 1u;
        bool completes = !is_rst && (run_pos % 3u == 2u);
        emit[tid] = completes ? 1u : 0u;
        threadgroup_barrier(mem_flags::mem_threadgroup);

        for (uint d = 1; d < 256; d <<= 1) {
            uint add = tid >= d ? emit[tid - d] : 0u;
            threadgroup_barrier(mem_flags::mem_threadgroup);
            emit[tid] += add;
            threadgroup_barrier(mem_flags::mem_threadgroup);
        }

        if (completes) {
            uint v0 = tid >= 2 ? vals[tid - 2] : carry_v0;
            uint v1 = tid >= 1 ? vals[tid - 1] : carry_v1;
            uint o = out_total + (emit[tid] - 1u) * 3u;
            j.dst[o] = v0;
            j.dst[o + 1] = v1;
            j.dst[o + 2] = v;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (tid == n - 1u) {
            out_total += emit[255] * 3u;
            if (is_rst) {
                carry_have = 0;
            } else {
                uint rem = (run_pos + 1u) % 3u;
                carry_have = rem;
                if (rem == 1u) {
                    carry_v0 = v;
                } else if (rem == 2u) {
                    carry_v0 = tid >= 1 ? vals[tid - 1] : carry_v0;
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
