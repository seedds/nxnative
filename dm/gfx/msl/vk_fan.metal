// Vulkan fans: preserve rim-first provoking vertices and compact restart-separated runs after GPU index writes.
#include <metal_stdlib>
using namespace metal;
struct Fan { ulong offset; uint count, isz, restart, inst; int base; uint first_inst; };
static uint index_at(device const uchar *src, uint i, uint isz) {
    return isz == 2 ? ((device const ushort *)src)[i] : ((device const uint *)src)[i];
}
kernel void vk_fan(device const uchar *input [[buffer(0)]], device uint *out [[buffer(1)]], device uint *args [[buffer(2)]],
                   constant Fan &p [[buffer(3)]], uint i [[thread_position_in_grid]]) {
    device const uchar *src = input + p.offset;
    if (!p.restart) {
        if (i < p.count - 2) {
            out[3*i] = index_at(src, i+1, p.isz); out[3*i+1] = index_at(src, i+2, p.isz); out[3*i+2] = index_at(src, 0, p.isz);
        }
        if (i) return;
        args[0] = (p.count - 2) * 3;
    } else {
        if (i) return;
        uint n = 0, have = 0, anchor = 0, previous = 0, stop = p.isz == 2 ? 0xffffu : 0xffffffffu;
        for (uint j = 0; j < p.count; j++) {
            uint v = index_at(src, j, p.isz);
            if (v == stop) { have = 0; continue; }   // compare before applying baseVertex
            if (!have) anchor = v;
            else if (have >= 2) { out[n++] = previous; out[n++] = v; out[n++] = anchor; }
            previous = v; if (have < 2) have++;
        }
        args[0] = n;
    }
    // MTLDrawIndexedPrimitivesIndirectArguments; baseVertex stays signed in its own word.
    args[1] = p.inst; args[2] = 0; args[3] = as_type<uint>(p.base); args[4] = p.first_inst;
}

// 256-thread SIMD-parallel restart-aware triangle fan compaction (replaces single-thread loop for larger fans).
kernel void vk_fan_restart(device const uchar *input [[buffer(0)]], device uint *out [[buffer(1)]], device uint *args [[buffer(2)]],
                           constant Fan &p [[buffer(3)]],
                           uint tid [[thread_position_in_threadgroup]],
                           uint lane [[thread_index_in_simdgroup]],
                           uint sg [[simdgroup_index_in_threadgroup]],
                           uint ssz [[threads_per_simdgroup]],
                           uint sgn [[simdgroups_per_threadgroup]]) {
    device const uchar *src = input + p.offset;
    uint stop = p.isz == 2 ? 0xffffu : 0xffffffffu;

    threadgroup uint vals[256];
    threadgroup int sg_max[32];
    threadgroup uint sg_sum[32];
    threadgroup uint sg_off[32];
    threadgroup uint carry_have, carry_anchor, carry_prev, out_total, chunk_emit;

    if (tid == 0u) { carry_have = 0u; carry_anchor = 0u; carry_prev = 0u; out_total = 0u; }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    for (uint base = 0u; base < p.count; base += 256u) {
        uint c_have = carry_have, c_anchor = carry_anchor, c_prev = carry_prev, c_out = out_total;
        uint n = min(256u, p.count - base);
        bool in_bounds = tid < n;
        uint v = in_bounds ? index_at(src, base + tid, p.isz) : stop;
        bool is_rst = !in_bounds || v == stop;
        vals[tid] = v;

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
        bool emits = !is_rst && run_pos >= 2u;

        uint s = simd_prefix_inclusive_sum(emits ? 1u : 0u);
        if (lane == ssz - 1u) sg_sum[sg] = s;
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (sg == 0u) {
            uint sv = (lane < sgn) ? sg_sum[lane] : 0u;
            uint sp = simd_prefix_exclusive_sum(sv);
            if (lane < sgn) sg_off[lane] = sp;
            if (lane == sgn - 1u) chunk_emit = sp + sv;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);

        if (emits) {
            uint anchor = lr < 0 ? (c_have > 0u ? c_anchor : vals[0]) : vals[uint(lr) + 1u];
            uint previous = tid >= 1u ? vals[tid - 1u] : c_prev;
            uint o = c_out + (sg_off[sg] + s - 1u) * 3u;
            out[o] = previous;
            out[o + 1u] = v;
            out[o + 2u] = anchor;
        }

        if (tid == n - 1u) {
            out_total = c_out + chunk_emit * 3u;
            if (is_rst) {
                carry_have = 0u;
            } else {
                carry_have = min(run_pos + 1u, 2u);
                carry_anchor = lr < 0 ? (c_have > 0u ? c_anchor : vals[0]) : vals[uint(lr) + 1u];
                carry_prev = v;
            }
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
    }

    if (tid == 0u) {
        args[0] = out_total;
        args[1] = p.inst;
        args[2] = 0u;
        args[3] = as_type<uint>(p.base);
        args[4] = p.first_inst;
    }
}
