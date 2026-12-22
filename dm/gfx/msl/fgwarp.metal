// Host-side frame synthesis (DM_FRAMEGEN, nvn_fg.inc):
//   fgw_luma0 / fgw_down2   5-level quarter-resolution anti-aliased luma pyramid per snapshot slot
//   fgw_search / fgw_median coarse-to-fine block matching (vectors from cur to prev in level pixels) + top/base 3x3 median
//   fgw_conf / fgw_pin      mean camera motion accumulation + still-overlay (HUD) pinning to zero motion
//   fgw_pick                per 2x2 pixels of the picture: pick best motion among {0, global mean, 3x3 block neighbours}
//   fgw_interp              per pixel: pick best of 4 nearest 2x2 tiles (5-tap plus), Catmull-Rom bidirectional warp,
//                           and newer-frame fine-detail preservation (so moving camera pans keep real-frame sharpness)
#include <metal_stdlib>
using namespace metal;

struct FgwParams {
    int R, coarse, patch, sub;
    float lambda, zbias;
    int gx, gy;
};

kernel void fgw_luma0(texture2d<float> src [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= dst.get_width() || g.y >= dst.get_height()) return;
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    float2 sz = float2(dst.get_width(), dst.get_height()), uv = (float2(g) + 0.5f) / sz, o = 0.25f / sz;
    float3 c = src.sample(s, uv + float2(-o.x, -o.y)).rgb + src.sample(s, uv + float2(o.x, -o.y)).rgb
             + src.sample(s, uv + float2(-o.x,  o.y)).rgb + src.sample(s, uv + float2(o.x,  o.y)).rgb;
    dst.write(float4(dot(c * 0.25f, float3(0.299f, 0.587f, 0.114f)), 0, 0, 0), g);
}

kernel void fgw_down2(texture2d<float> src [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= dst.get_width() || g.y >= dst.get_height()) return;
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    // Separable 6-tap binomial low-pass [1, 5, 10, 10, 5, 1] / 32 via 3x3 hardware bilinear taps centered on 2*g + 1:
    // suppresses Nyquist aliasing of periodic structures (stairs, tiles, fences) across pyramid levels.
    float2 inv = 1.0f / float2(src.get_width(), src.get_height());
    float2 uv = (float2(g) * 2.0f + 1.0f) * inv, o = (5.0f / 3.0f) * inv;
    const float w0 = 3.0f / 16.0f, w1 = 10.0f / 16.0f;
    float v = w0 * (w0 * src.sample(s, uv + float2(-o.x, -o.y)).r + w1 * src.sample(s, uv + float2(0.0f, -o.y)).r + w0 * src.sample(s, uv + float2(o.x, -o.y)).r)
            + w1 * (w0 * src.sample(s, uv + float2(-o.x,  0.0f)).r + w1 * src.sample(s, uv).r                       + w0 * src.sample(s, uv + float2(o.x,  0.0f)).r)
            + w0 * (w0 * src.sample(s, uv + float2(-o.x,  o.y)).r + w1 * src.sample(s, uv + float2(0.0f,  o.y)).r + w0 * src.sample(s, uv + float2(o.x,  o.y)).r);
    dst.write(float4(v, 0, 0, 0), g);
}

static inline float fgw_px(texture2d<float> t, int2 q, int2 lim) { return t.read(uint2(clamp(q, int2(0), lim))).r; }

static float fgw_sad(texture2d<float> cur, texture2d<float> prev, int2 q, int2 d, int r, int2 lim) {
    float c = 0;
    for (int y = -r; y <= r; y++) for (int x = -r; x <= r; x++)
        c += fabs(fgw_px(cur, q + int2(x, y), lim) - fgw_px(prev, q + d + int2(x, y), lim));
    return c;
}

static float fgw_sad_f(texture2d<float> cur, texture2d<float> prev, int2 q, float2 d, int r, int2 lim, float2 inv_sz) {
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    float c = 0;
    for (int y = -r; y <= r; y++) for (int x = -r; x <= r; x++) {
        float2 puv = (float2(q + int2(x, y)) + d + 0.5f) * inv_sz;
        c += fabs(fgw_px(cur, q + int2(x, y), lim) - prev.sample(s, puv).r);
    }
    return c;
}

static inline float fgw_sad_cached(thread const float *cp, texture2d<float> prev, int2 q, int2 d, int r, int2 lim) {
    float c = 0;
    int k = 0;
    for (int y = -r; y <= r; y++) for (int x = -r; x <= r; x++)
        c += fabs(cp[k++] - fgw_px(prev, q + d + int2(x, y), lim));
    return c;
}

static inline float fgw_sad_f_cached(thread const float *cp, texture2d<float> prev, int2 q, float2 d, int r, float2 inv_sz) {
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    float c = 0;
    int k = 0;
    for (int y = -r; y <= r; y++) for (int x = -r; x <= r; x++) {
        float2 puv = (float2(q + int2(x, y)) + d + 0.5f) * inv_sz;
        c += fabs(cp[k++] - prev.sample(s, puv).r);
    }
    return c;
}

kernel void fgw_search(texture2d<float> cur [[texture(0)]], texture2d<float> prev [[texture(1)]], texture2d<float> coarse [[texture(2)]],
                       texture2d<float, access::write> mv [[texture(3)]], constant FgwParams &p [[buffer(0)]], uint2 g [[thread_position_in_grid]]) {
    int2 sz = int2(cur.get_width(), cur.get_height()), lim = sz - 1;
    if (g.x > uint(lim.x) || g.y > uint(lim.y)) return;
    int2 q = int2(g); int r = p.patch;
    float2 inv_sz = 1.0f / float2(sz);
    // Cache the reference (cur) patch once in registers instead of re-fetching it up to 100+ times per thread.
    bool cached = (r <= 2);
    float cp[25];
    if (cached) {
        int k = 0;
        for (int y = -r; y <= r; y++) for (int x = -r; x <= r; x++) cp[k++] = fgw_px(cur, q + int2(x, y), lim);
    }
    if (!p.coarse) {
        // Coarsest level: half-texel bilinear search so sub-texel perpendicular motion on sloped edges
        // resolves directly instead of sliding multiple texels along the edge aperture.
        float2 best = 0; float bestc = 1e30f;
        int R2 = p.R * 2;
        for (int y = -R2; y <= R2; y++) for (int x = -R2; x <= R2; x++) {
            float2 d = float2(x, y) * 0.5f;
            float sad = cached ? fgw_sad_f_cached(cp, prev, q, d, r, inv_sz) : fgw_sad_f(cur, prev, q, d, r, lim, inv_sz);
            float c = sad + p.zbias * length(d);
            if (c < bestc) { bestc = c; best = d; }
        }
        mv.write(float4(best, 0, 0), g);
        return;
    }
    float2 base = 0;
    float bc = cached ? fgw_sad_cached(cp, prev, q, int2(0), r, lim) : fgw_sad(cur, prev, q, int2(0), r, lim);
    int2 cl = int2(coarse.get_width(), coarse.get_height()) - 1, cq = q / 2;
    for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
        float2 v = coarse.read(uint2(clamp(cq + int2(x, y), int2(0), cl))).xy * 2.0f;
        float sad = cached ? fgw_sad_cached(cp, prev, q, int2(round(v)), r, lim) : fgw_sad(cur, prev, q, int2(round(v)), r, lim);
        float c = sad + p.zbias * length(v);
        if (c < bc) { bc = c; base = v; }
    }
    int2 b0 = int2(round(base)), best = b0; float bestc = 1e30f, best_sad = 0.0f;
    for (int y = -p.R; y <= p.R; y++) for (int x = -p.R; x <= p.R; x++) {
        int2 d = b0 + int2(x, y);
        float sad = cached ? fgw_sad_cached(cp, prev, q, d, r, lim) : fgw_sad(cur, prev, q, d, r, lim);
        float c = sad + p.lambda * length(float2(x, y)) + p.zbias * length(float2(d));
        if (c < bestc) { bestc = c; best = d; best_sad = sad; }
    }
    float2 v = float2(best);
    if (p.sub) {
        float c0 = best_sad;
        float cl_s = cached ? fgw_sad_cached(cp, prev, q, best + int2(-1, 0), r, lim) : fgw_sad(cur, prev, q, best + int2(-1, 0), r, lim);
        float cr_s = cached ? fgw_sad_cached(cp, prev, q, best + int2( 1, 0), r, lim) : fgw_sad(cur, prev, q, best + int2( 1, 0), r, lim);
        float cu_s = cached ? fgw_sad_cached(cp, prev, q, best + int2( 0,-1), r, lim) : fgw_sad(cur, prev, q, best + int2( 0,-1), r, lim);
        float cd_s = cached ? fgw_sad_cached(cp, prev, q, best + int2( 0, 1), r, lim) : fgw_sad(cur, prev, q, best + int2( 0, 1), r, lim);
        float dx = cl_s - 2.0f * c0 + cr_s, dy = cu_s - 2.0f * c0 + cd_s;
        if (dx > 1e-4f) v.x += clamp(0.5f * (cl_s - cr_s) / dx, -0.5f, 0.5f);
        if (dy > 1e-4f) v.y += clamp(0.5f * (cu_s - cd_s) / dy, -0.5f, 0.5f);
    }
    mv.write(float4(v, 0, 0), g);
}

static inline float fgw_med9(thread float *a) {
    for (int i = 0; i < 5; i++) for (int j = i + 1; j < 9; j++) if (a[j] < a[i]) { float t = a[i]; a[i] = a[j]; a[j] = t; }
    return a[4];
}

kernel void fgw_median(texture2d<float> src [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]], uint2 g [[thread_position_in_grid]]) {
    int2 lim = int2(src.get_width(), src.get_height()) - 1;
    if (g.x > uint(lim.x) || g.y > uint(lim.y)) return;
    float ax[9], ay[9]; int n = 0;
    for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
        float2 v = src.read(uint2(clamp(int2(g) + int2(x, y), int2(0), lim))).xy;
        ax[n] = v.x; ay[n] = v.y; n++;
    }
    dst.write(float4(fgw_med9(ax), fgw_med9(ay), 0, 0), g);
}

kernel void fgw_conf(texture2d<float> cur [[texture(0)]], texture2d<float> prev [[texture(1)]], texture2d<float> mv [[texture(2)]],
                     texture2d<float, access::write> dst [[texture(3)]], device FgwParams &p [[buffer(0)]],
                     uint2 g [[thread_position_in_grid]],
                     uint lane [[thread_index_in_simdgroup]],
                     uint sg [[simdgroup_index_in_threadgroup]],
                     uint sgn [[simdgroups_per_threadgroup]]) {
    int2 lim = int2(cur.get_width(), cur.get_height()) - 1;
    bool active = (g.x <= uint(lim.x) && g.y <= uint(lim.y));
    float2 vf = active ? mv.read(g).xy : float2(0.0f);
    int gx_i = active ? int(clamp(vf.x, -512.0f, 512.0f) * 16.0f) : 0;
    int gy_i = active ? int(clamp(vf.y, -512.0f, 512.0f) * 16.0f) : 0;
    // Reduce mean camera motion across the SIMDgroup and threadgroup so each TG issues 1 global atomic instead of 256.
    int sgx = simd_sum(gx_i), sgy = simd_sum(gy_i);
    threadgroup int tg_gx[32], tg_gy[32];
    if (lane == 0u) { tg_gx[sg] = sgx; tg_gy[sg] = sgy; }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (sg == 0u) {
        int tx = simd_sum(lane < sgn ? tg_gx[lane] : 0);
        int ty = simd_sum(lane < sgn ? tg_gy[lane] : 0);
        if (lane == 0u) {
            if (tx) atomic_fetch_add_explicit((device atomic_int *)&p.gx, tx, memory_order_relaxed);
            if (ty) atomic_fetch_add_explicit((device atomic_int *)&p.gy, ty, memory_order_relaxed);
        }
    }
    if (!active) return;
    int2 d = int2(round(vf));
    float cp[25];
    float m = 0.0f;
    int k = 0;
    for (int y = -2; y <= 2; y++) for (int x = -2; x <= 2; x++) {
        float v = fgw_px(cur, int2(g) + int2(x, y), lim);
        cp[k++] = v;
        m += v;
    }
    m /= 25.0f;
    float a = 0.0f, r_sum = 0.0f;
    k = 0;
    for (int y = -2; y <= 2; y++) for (int x = -2; x <= 2; x++) {
        float v = cp[k++];
        a += fabs(v - m);
        r_sum += fabs(v - fgw_px(prev, int2(g) + d + int2(x, y), lim));
    }
    float r = r_sum / 25.0f;
    a /= 25.0f;
    float rel = r / (a + 0.004f + 0.02f * m), u = smoothstep(p.lambda, p.zbias, rel);
    if (p.sub > 0 && length(vf) >= 1.0f && a > 0.01f) {
        float r0 = fgw_sad_cached(cp, prev, int2(g), int2(0), 2, lim) / 25.0f;
        if (r0 / (a + 0.004f + 0.02f * m) < float(p.sub) * 0.01f && r0 < 0.5f * r) u = 2.0f;
    }
    dst.write(float4(u), g);
}

kernel void fgw_pin(texture2d<float> mv [[texture(0)]], texture2d<float> cf [[texture(1)]], texture2d<float, access::write> dst [[texture(2)]], uint2 g [[thread_position_in_grid]]) {
    int2 lim = int2(mv.get_width(), mv.get_height()) - 1;
    if (g.x > uint(lim.x) || g.y > uint(lim.y)) return;
    float s = 0;
    for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) s = max(s, cf.read(uint2(clamp(int2(g) + int2(x, y), int2(0), lim))).r);
    dst.write(s > 1.5f ? float4(0) : mv.read(g), g);
}

static inline float fgw_lum(float4 c) { return dot(c.rgb, float3(0.299f, 0.587f, 0.114f)); }

static float4 fgw_cr(texture2d<float> t, float2 uv) {
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    float2 sz = float2(t.get_width(), t.get_height()), p = uv * sz - 0.5f, tc = floor(p) + 0.5f, f = p - floor(p);
    float2 w0 = f * (-0.5f + f * (1.0f - 0.5f * f)), w1 = 1.0f + f * f * (-2.5f + 1.5f * f), w2 = f * (0.5f + f * (2.0f - 1.5f * f)), w3 = f * f * (-0.5f + 0.5f * f);
    float2 w12 = w1 + w2, o12 = w2 / w12, t0 = (tc - 1.0f) / sz, t3 = (tc + 2.0f) / sz, t12 = (tc + o12) / sz;
    float4 r = 0;
    r += t.sample(s, float2(t0.x,  t0.y))  * w0.x  * w0.y  + t.sample(s, float2(t12.x, t0.y))  * w12.x * w0.y  + t.sample(s, float2(t3.x,  t0.y))  * w3.x * w0.y;
    r += t.sample(s, float2(t0.x,  t12.y)) * w0.x  * w12.y + t.sample(s, float2(t12.x, t12.y)) * w12.x * w12.y + t.sample(s, float2(t3.x,  t12.y)) * w3.x * w12.y;
    r += t.sample(s, float2(t0.x,  t3.y))  * w0.x  * w3.y  + t.sample(s, float2(t12.x, t3.y))  * w12.x * w3.y  + t.sample(s, float2(t3.x,  t3.y))  * w3.x * w3.y;
    return max(r, 0.0f);
}

kernel void fgw_pick(texture2d<float> a [[texture(0)]], texture2d<float> b [[texture(1)]], texture2d<float> mv [[texture(2)]],
                     texture2d<float, access::write> dst [[texture(3)]], constant FgwParams &q [[buffer(0)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= dst.get_width() || g.y >= dst.get_height()) return;
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    constexpr sampler sn(filter::nearest, address::clamp_to_edge, coord::normalized);
    float2 msz = float2(mv.get_width(), mv.get_height()), uv = (float2(g) + 0.5f) / float2(dst.get_width(), dst.get_height());
    float2 px1 = 1.0f / float2(a.get_width(), a.get_height());
    float n = msz.x * msz.y;
    float2 best_v = 0; float best = 1e9f;
    for (int i = 0; i < 11; i++) {
        float2 v = i == 0 ? float2(0) : i == 1 ? float2(q.gx, q.gy) / 16.0f / n / msz
                 : mv.sample(sn, uv + float2((i - 2) % 3 - 1, (i - 2) / 3 - 1) / msz).xy / msz;
        float2 h = 0.5f * v; float e = 0;
        for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
            float2 o = float2(x, y) * px1 * 1.5f;
            e += fabs(fgw_lum(a.sample(s, uv + h + o)) - fgw_lum(b.sample(s, uv - h + o)));
        }
        e *= i == 0 ? 0.98f : i == 6 ? 0.95f : 1.0f;
        if (e < best) { best = e; best_v = v; }
    }
    dst.write(float4(best_v, best / 9.0f, 0), g);
}

kernel void fgw_interp(texture2d<float> a [[texture(0)]], texture2d<float> b [[texture(1)]], texture2d<float> ms [[texture(2)]],
                       texture2d<float, access::write> dst [[texture(3)]], texture2d<float> p2 [[texture(4)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= dst.get_width() || g.y >= dst.get_height()) return;
    float4 cb0 = b.read(g);
    float3 da = fabs(cb0.rgb - a.read(g).rgb), db = fabs(a.read(g).rgb - p2.read(g).rgb);
    float3 dm = max(da, db);
    if (max(dm.x, max(dm.y, dm.z)) <= 2.5f / 255.0f) { dst.write(cb0, g); return; }
    constexpr sampler s(filter::linear, address::clamp_to_edge, coord::normalized);
    constexpr sampler sn(filter::nearest, address::clamp_to_edge, coord::normalized);
    float2 dsz = float2(dst.get_width(), dst.get_height()), uv = (float2(g) + 0.5f) / dsz, px1 = 1.0f / dsz;
    float2 msz = float2(ms.get_width(), ms.get_height()), p = uv * msz - 0.5f, b0 = (floor(p) + 0.5f) / msz;
    float best = 1e9f; float2 h = 0;
    for (int i = 0; i < 4; i++) {
        float2 hh = 0.5f * ms.sample(sn, b0 + float2(i & 1, i >> 1) / msz).xy; float e = 0;
        for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
            if (x != 0 && y != 0) continue;   // 5-tap plus
            float2 o = float2(x, y) * px1;
            e += fabs(fgw_lum(a.sample(s, uv + hh + o)) - fgw_lum(b.sample(s, uv - hh + o)));
        }
        if (e < best) { best = e; h = hh; }
    }
    float4 cb = fgw_cr(b, uv - h);
    float2 d1 = px1 * 0.75f, d2 = float2(d1.x, -d1.y);
    float4 la = 0.25f * (a.sample(s, uv + h + d1) + a.sample(s, uv + h - d1) + a.sample(s, uv + h + d2) + a.sample(s, uv + h - d2));
    float4 lb = 0.25f * (b.sample(s, uv - h + d1) + b.sample(s, uv - h - d1) + b.sample(s, uv - h + d2) + b.sample(s, uv - h - d2));
    dst.write(max(0.5f * (la + lb) + (cb - lb), 0.0f), g);
}
