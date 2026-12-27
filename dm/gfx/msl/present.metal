// The present: the frame drawn into the drawable, cropped (nvn_mtl.m present_pipeline). One fragment function per route (nvn_mtl.m present_route), chosen from the window's format and
// the drawable's:
//   fs           an 8-bit window into an 8-bit drawable: the stored colour bytes, alpha 1 (the SDR present)
//   fs_hdr_itm   an 8-bit window into the RGBA16Float EDR drawable: sRGB decode, then BT.2446 Method A, a target luminance never below SDR's, applied in ICtCp (1.0 = the screen's SDR white)
//   fs_pq_linear a PQ (BT.2100) window into the EDR drawable: PQ decode, divided by the paper white vi reports, so that white is EDR 1.0, BT.2020 to BT.709 (extended: no clip)
//   fs_pq_to_sdr a PQ window into an 8-bit drawable or capture: PQ decode, / paper white, BT.2020 to BT.709, clipped to 1, sRGB encode
// The inverse tone map and the PQ curves are ported from mtld3d (unix/unix/src/metal/present.msl); P_SDR follows BT.2446's formula for 100 nits (mtld3d's 5.4395 is 87 nits)
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; float2 uv; };
vertex V vs(uint id [[vertex_id]]) { float2 uv = float2((id << 1) & 2, id & 2); V o; o.p = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); o.uv = uv; return o; }
// 16 floats (nvn_mtl.m present_uniforms): the crop's rectangle and its clamped edges in texture coordinates; BT.2446's terms for the peak L_HDR in nits (mtld3d hdr_uniforms:
// L_HDR, p_hdr = 1 + 32 (L_HDR / 10000)^(1/2.4), log2 p_hdr, 1 / (p_hdr - 1)); pq.x: paper white W in nits, which both HDR routes divide by; pq.y: screen filter mode
// (0 off, 1 sharp, 2 cas, 3 crt, 4 crt_flat, 5 lcd, 6 dmg, 7 gba, 8 vhs, 9 vibrance, 10 warm, 11 mono); pq.zw: logical cropped source size before any MetalFX upscale
struct Crop { float4 rect; float4 edge; float4 itm; float4 pq; };
static int present_filter_mode(constant Crop& c) { return int(round(c.pq.y)); }
// Minification: texels per pixel the filter widens to at most (smaller pictures alias a little again). A radius-1 tent
// spans at most 2 * 3 = 6 texels an axis (3 bilinear fetches, 9 in 2D; at most 4 in 2D up to 2:1).
constant float MINIFY_SCALE_MAX = 3;
// Non-negative tent (radius 1, in pixels of the picture as shown): exact with hardware bilinear pairing (no negative lobes
// that cross zero within a pair), 4 fetches a pixel up to 2:1 and at most 9 up to 3:1.
static float tent(float x) { return max(1.0 - abs(x), 0.0); }
// One tap along an axis: texels a and a + 1 of the tent around centre p (texel units) for scale s, taken by one bilinear
// fetch at their weighted centroid, clamped to the crop's [lo, hi] texel centres and converted to normalized uv.
static float minify_pair(int a, int last, float p, float s, float lo, float hi, float inv_size, thread float &pos) {
    float wa = tent((float(a) + 0.5 - p) / s);
    float wb = a + 1 <= last ? tent((float(a) + 1.5 - p) / s) : 0.0;
    float w = wa + wb;
    pos = clamp(float(a) + 0.5 + (w > 1e-6 ? wb / w : 0.5), lo, hi) * inv_size;
    return w;
}
// Builds up to 3 bilinear taps (pos in normalized uv, normalized wgt) for one axis in registers (no dynamic array indexing,
// avoiding stack spills on Apple GPUs). A non-minified axis takes one bilinear tap.
static void minify_axis(float step, float p, float lo, float hi, float inv_size, thread float3 &pos, thread float3 &wgt) {
    if (step < 1.001) { pos = float3(clamp(p, lo, hi) * inv_size, 0.0, 0.0); wgt = float3(1.0, 0.0, 0.0); return; }
    float s = min(step, MINIFY_SCALE_MAX);
    int i0 = int(floor(p - 0.5 - s)) + 1, last = min(int(ceil(p - 0.5 + s)) - 1, i0 + 5);
    float p0 = 0.0, p1 = 0.0, p2 = 0.0;
    float w0 = minify_pair(i0, last, p, s, lo, hi, inv_size, p0);
    float w1 = i0 + 2 <= last ? minify_pair(i0 + 2, last, p, s, lo, hi, inv_size, p1) : 0.0;
    float w2 = i0 + 4 <= last ? minify_pair(i0 + 4, last, p, s, lo, hi, inv_size, p2) : 0.0;
    float wsum = w0 + w1 + w2;
    if (wsum <= 1e-6) { pos = float3(clamp(p, lo, hi) * inv_size, 0.0, 0.0); wgt = float3(1.0, 0.0, 0.0); return; }
    pos = float3(p0, p1, p2);
    wgt = float3(w0, w1, w2) / wsum;
}
static float4 sample_row(texture2d<float> t, sampler s, float3 px, float3 wx, float py) {
    float4 r = wx.x * t.sample(s, float2(px.x, py));
    if (wx.y > 0.0) r += wx.y * t.sample(s, float2(px.y, py));
    if (wx.z > 0.0) r += wx.z * t.sample(s, float2(px.z, py));
    return r;
}
// Core sample (bilinear when magnified, exact separable tent when minified), staying within the crop edges.
static float3 src_sample_raw(float2 uv, float2 size, float2 step, texture2d<float> t, sampler s, constant Crop& c) {
    if (step.x < 1.001f && step.y < 1.001f) return t.sample(s, clamp(uv, c.edge.xy, c.edge.zw)).rgb;
    float2 inv_size = 1.0f / size, p = uv * size;
    float2 lo = min(c.edge.xy, c.edge.zw) * size, hi = max(c.edge.xy, c.edge.zw) * size;   // first and last texel centres of the crop, texel units
    float3 px, wx, py, wy;
    minify_axis(step.x, p.x, lo.x, hi.x, inv_size.x, px, wx);
    minify_axis(step.y, p.y, lo.y, hi.y, inv_size.y, py, wy);
    float4 sum = wy.x * sample_row(t, s, px, wx, py.x);
    if (wy.y > 0.0f) sum += wy.y * sample_row(t, s, px, wx, py.y);
    if (wy.z > 0.0f) sum += wy.z * sample_row(t, s, px, wx, py.z);
    return sum.rgb;
}
// CRT barrel distortion (curved glass tube) and smooth rounded corner bezel mask.
static float2 crt_warp(float2 uv) {
    float2 c = uv * 2.0f - 1.0f;
    float2 o = c.yx / float2(5.2f, 4.2f);
    c = c + c * o * o;
    return c * 0.5f + 0.5f;
}
static float crt_bezel(float2 cuv) {
    float2 q = abs(cuv * 2.0f - 1.0f) - float2(0.955f, 0.945f);
    float d = length(max(q, 0.0f)) + min(max(q.x, q.y), 0.0f) - 0.045f;
    return 1.0f - smoothstep(-0.008f, 0.004f, d);
}
// RGB <-> YIQ conversion for analog VHS chroma bandwidth limiting and horizontal Y/C shift.
static float3 rgb_to_yiq(float3 c) {
    return float3(dot(c, float3(0.299f, 0.587f, 0.114f)),
                  dot(c, float3(0.596f, -0.274f, -0.322f)),
                  dot(c, float3(0.211f, -0.523f, 0.312f)));
}
static float3 yiq_to_rgb(float3 yiq) {
    return float3(yiq.x + 0.956f * yiq.y + 0.621f * yiq.z,
                  yiq.x - 0.272f * yiq.y - 0.647f * yiq.z,
                  yiq.x - 1.106f * yiq.y + 1.703f * yiq.z);
}
// Sampling filters (1=sharp, 2=cas, 3=crt, 4=crt_flat, 8=vhs) run here; flt == 0 is the exact original path.
static float4 src_sample(V in, texture2d<float> t, sampler s, constant Crop& c) {
    int flt = present_filter_mode(c);
    float2 base_uv = flt == 3 ? crt_warp(in.uv) : in.uv;
    if (flt == 8) base_uv.x += sin(in.uv.y * 42.0f) * 0.0007f;   // subtle analog VHS horizontal tape wobble
    float2 uv = base_uv * c.rect.zw + c.rect.xy;
    float2 size = float2(t.get_width(), t.get_height());
    float2 duv = abs(float2(dfdx(uv.x), dfdy(uv.y)));
    float2 step = duv * size;   // texels per pixel: uv is linear over the triangle (except CRT/VHS warp), so the derivatives are exact
    if (flt == 1) {   // Sharp Pixel: anti-aliased 1-output-pixel transition between texels (bit-exact nearest at integer scales, shimmer-free at fractional scales)
        float2 q = uv * size - 0.5f, qi = floor(q), qf = q - qi;
        float2 sharp_qf = clamp((qf - 0.5f) / max(step, float2(1e-4f)) + 0.5f, 0.0f, 1.0f);
        float2 sharp_uv = (qi + sharp_qf + 0.5f) / size;
        uv = select(uv, sharp_uv, step < float2(1.001f));
        return float4(src_sample_raw(uv, size, step, t, s, c), 1.0f);
    }
    if (flt == 3) {   // CRT Scanlines (curved): barrel-warped coordinates + edge RGB phosphor convergence + warm halation glow
        float2 radial = (base_uv - 0.5f) * 0.0032f * abs(c.rect.zw);
        float r_ch = t.sample(s, clamp(uv + radial, c.edge.xy, c.edge.zw)).r;
        float g_ch = src_sample_raw(uv, size, step, t, s, c).g;
        float b_ch = t.sample(s, clamp(uv - radial, c.edge.xy, c.edge.zw)).b;
        float3 col = float3(r_ch, g_ch, b_ch);
        float2 gd = max(1.5f / size, duv * 1.5f);
        float3 glow = 0.25f * (
            t.sample(s, clamp(uv + float2(-gd.x, -gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2( gd.x, -gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2(-gd.x,  gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2( gd.x,  gd.y), c.edge.xy, c.edge.zw)).rgb);
        return float4(saturate(col + glow * glow * 0.22f), 1.0f);
    }
    if (flt == 4) {   // CRT Flat (PVM): razor-sharp unwarped sampling + clean studio phosphor halation
        float3 col = src_sample_raw(uv, size, step, t, s, c);
        float2 gd = max(1.25f / size, duv * 1.25f);
        float3 glow = 0.25f * (
            t.sample(s, clamp(uv + float2(-gd.x, -gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2( gd.x, -gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2(-gd.x,  gd.y), c.edge.xy, c.edge.zw)).rgb +
            t.sample(s, clamp(uv + float2( gd.x,  gd.y), c.edge.xy, c.edge.zw)).rgb);
        return float4(saturate(col + glow * glow * 0.14f), 1.0f);
    }
    if (flt == 8) {   // VHS Retro: sharp luma Y + horizontally smeared & shifted analog Y/C chroma bleed
        float3 sharp = src_sample_raw(uv, size, step, t, s, c);
        float dx = max(2.2f / size.x, duv.x * 2.2f);
        float3 c1 = t.sample(s, clamp(uv + float2( dx * 1.4f, 0.0f), c.edge.xy, c.edge.zw)).rgb;
        float3 c2 = t.sample(s, clamp(uv + float2( dx * 3.0f, 0.0f), c.edge.xy, c.edge.zw)).rgb;
        float3 c3 = t.sample(s, clamp(uv - float2( dx * 1.0f, 0.0f), c.edge.xy, c.edge.zw)).rgb;
        float3 yiq_s = rgb_to_yiq(sharp);
        float3 yiq_c = rgb_to_yiq(0.25f * sharp + 0.35f * c1 + 0.25f * c2 + 0.15f * c3);
        return float4(saturate(yiq_to_rgb(float3(yiq_s.x, yiq_c.yz * 1.15f))), 1.0f);
    }
    float3 e = src_sample_raw(uv, size, step, t, s, c);
    if (flt == 2) {   // CAS Sharpen: 5-tap Contrast Adaptive Sharpening, identity on flat regions and halo-free on edges
        float2 d = max(1.0f / size, duv);
        float3 b = t.sample(s, clamp(uv + float2(0.0f, -d.y), c.edge.xy, c.edge.zw)).rgb;
        float3 l = t.sample(s, clamp(uv + float2(-d.x, 0.0f), c.edge.xy, c.edge.zw)).rgb;
        float3 r = t.sample(s, clamp(uv + float2( d.x, 0.0f), c.edge.xy, c.edge.zw)).rgb;
        float3 h = t.sample(s, clamp(uv + float2(0.0f,  d.y), c.edge.xy, c.edge.zw)).rgb;
        float3 mn = min(min(min(b, l), min(r, h)), e);
        float3 mx = max(max(max(b, l), max(r, h)), e);
        float3 amp = sqrt(saturate(min(mn, 1.0f - mx) / max(mx, float3(1e-5f))));
        float3 w = amp * -0.195f;
        e = saturate(((b + l + r + h) * w + e) / (1.0f + 4.0f * w));
    }
    return float4(e, 1.0f);
}
// Halve logical game lines until at least min_px output pixels cover each line (and at most max_lines for classic retro pitch, zero moire).
static float moire_free_lines(float src_n, float vp_n, float min_px, float max_lines) {
    float n = max(src_n, 1.0f), cap = min(max(vp_n / min_px, 1.0f), max_lines);
    for (int i = 0; i < 6 && n > cap; i++) n *= 0.5f;
    return max(n, 1.0f);
}
static float2 square_grid_n(float2 src_sz, float2 vp_size, float min_px, float2 max_cells) {
    float2 n = max(src_sz, float2(1.0f)), cap = min(max(vp_size / min_px, float2(1.0f)), max_cells);
    for (int i = 0; i < 6 && (n.x > cap.x || n.y > cap.y); i++) n *= 0.5f;
    return max(n, float2(1.0f));
}
// Spatial modulation factor for CRT curved (3), CRT flat PVM (4), and LCD subpixel grid (5), in perceptual units.
static float3 post_spatial_mod(int flt, V in, constant Crop& c, float2 vp_size, float luma) {
    float2 src_sz = float2(c.pq.z > 0.5f ? c.pq.z : vp_size.x, c.pq.w > 0.5f ? c.pq.w : vp_size.y);
    if (flt == 3) {   // CRT Scanlines: curved PVM scanlines with beam bloom + Trinitron RGB aperture grille + tube vignette + rounded bezel
        float2 cuv = crt_warp(in.uv);
        float lines = moire_free_lines(src_sz.y, vp_size.y, 3.5f, 360.0f);
        float wave = 0.5f - 0.5f * cos(6.2831853f * fract(cuv.y * lines));
        float scan = mix(mix(0.26f, 0.52f, saturate(luma)), 1.24f, wave);
        int mx = int(floor(in.p.x)) % 3;
        float3 mask = mx == 0 ? float3(1.16f, 0.88f, 0.88f) : mx == 1 ? float3(0.88f, 1.16f, 0.88f) : float3(0.88f, 0.88f, 1.16f);
        float2 vc = cuv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.22f * dot(vc, vc), 0.55f, 1.0f);
        return mask * (scan * vig * 1.18f * crt_bezel(cuv));
    }
    if (flt == 4) {   // CRT Flat (PVM): flat broadcast monitor scanlines + crisp aperture grille, no curvature or bezel
        float lines = moire_free_lines(src_sz.y, vp_size.y, 3.5f, 360.0f);
        float wave = 0.5f - 0.5f * cos(6.2831853f * fract(in.uv.y * lines));
        float scan = mix(mix(0.32f, 0.60f, saturate(luma)), 1.20f, wave);
        int mx = int(floor(in.p.x)) % 3;
        float3 mask = mx == 0 ? float3(1.12f, 0.90f, 0.90f) : mx == 1 ? float3(0.90f, 1.12f, 0.90f) : float3(0.90f, 0.90f, 1.12f);
        float2 vc = in.uv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.06f * dot(vc, vc), 0.88f, 1.0f);
        return mask * (scan * vig * 1.12f);
    }
    // LCD Grid (flt == 5): square handheld dot-matrix pixel grid with visible R/G/B subpixel columns
    float2 grid_n = square_grid_n(src_sz, vp_size, 4.0f, float2(640.0f, 360.0f));
    float2 gf = fract(in.uv * grid_n);
    float2 cell = sin(3.14159265f * gf);
    float gap = mix(0.38f, 1.16f, smoothstep(0.14f, 0.62f, cell.x * cell.y));
    float sub_r = smoothstep(0.0f, 0.12f, gf.x) * (1.0f - smoothstep(0.28f, 0.42f, gf.x));
    float sub_g = smoothstep(0.26f, 0.38f, gf.x) * (1.0f - smoothstep(0.62f, 0.74f, gf.x));
    float sub_b = smoothstep(0.58f, 0.72f, gf.x) * (1.0f - smoothstep(0.88f, 1.0f, gf.x));
    float3 sub = mix(float3(0.82f), float3(1.28f), float3(sub_r, sub_g, sub_b));
    float2 vc = in.uv * 2.0f - 1.0f;
    float vig = clamp(1.0f - 0.08f * dot(vc, vc), 0.86f, 1.0f);
    return sub * (gap * vig);
}
// Classic 4-shade olive-green Game Boy DMG dot-matrix palette with 2x2 Bayer dithering.
static float3 dmg_filter(float y, V in, constant Crop& c, float2 vp_size) {
    float2 src_sz = float2(c.pq.z > 0.5f ? c.pq.z : vp_size.x, c.pq.w > 0.5f ? c.pq.w : vp_size.y);
    float2 grid_n = square_grid_n(src_sz, vp_size, 4.0f, float2(480.0f, 270.0f));
    float2 gp = in.uv * grid_n;
    int2 ci = int2(floor(gp));
    float bayer = float(((ci.x & 1) * 2 + (ci.y & 1) * 3) & 3) * 0.25f - 0.375f;
    float q = clamp(floor(saturate(y) * 3.0f + 0.5f + bayer * 0.45f), 0.0f, 3.0f);
    float3 pal = q < 0.5f ? float3(0.059f, 0.220f, 0.059f)
               : q < 1.5f ? float3(0.188f, 0.384f, 0.188f)
               : q < 2.5f ? float3(0.545f, 0.675f, 0.059f)
                          : float3(0.608f, 0.737f, 0.059f);
    float2 cell = sin(3.14159265f * fract(gp));
    float dot_mask = smoothstep(0.10f, 0.55f, cell.x * cell.y);
    float3 bg = float3(0.576f, 0.706f, 0.059f);   // reflective olive DMG glass between LCD dots
    float2 vc = in.uv * 2.0f - 1.0f;
    float vig = clamp(1.0f - 0.10f * dot(vc, vc), 0.85f, 1.0f);
    return mix(bg, pal, mix(0.28f, 1.0f, dot_mask)) * vig;
}
// Post-sampling filters (3..11) in perceptual [0, 1] SDR space.
static float3 apply_post_filter(float3 rgb, V in, constant Crop& c) {
    int flt = present_filter_mode(c);
    if (flt < 3) return rgb;
    float2 vp_size = 1.0f / max(abs(float2(dfdx(in.uv.x), dfdy(in.uv.y))), float2(1e-6f));
    float y = dot(rgb, float3(0.2126f, 0.7152f, 0.0722f));
    if (flt == 3 || flt == 4 || flt == 5) return saturate(rgb * post_spatial_mod(flt, in, c, vp_size, y));
    if (flt == 6) return dmg_filter(y, in, c, vp_size);
    if (flt == 7) {   // GBA SP: authentic warm handheld color matrix + raised matte LCD floor + crisp fine pixel grid
        float3 g = pow(saturate(rgb), float3(1.08f));
        float3 col = float3(0.84f * g.r + 0.14f * g.g + 0.02f * g.b,
                            0.08f * g.r + 0.80f * g.g + 0.14f * g.b,
                            0.04f * g.r + 0.16f * g.g + 0.82f * g.b);
        col = pow(saturate(col), float3(0.92f)) * 0.95f + float3(0.028f, 0.032f, 0.022f);
        float2 src_sz = float2(c.pq.z > 0.5f ? c.pq.z : vp_size.x, c.pq.w > 0.5f ? c.pq.w : vp_size.y);
        float2 grid_n = square_grid_n(src_sz, vp_size, 3.0f, float2(640.0f, 360.0f));
        float2 cell = sin(3.14159265f * fract(in.uv * grid_n));
        float grid = mix(0.76f, 1.06f, smoothstep(0.12f, 0.55f, cell.x * cell.y));
        return saturate(col * grid);
    }
    if (flt == 8) {   // VHS Retro: warm analog shadow floor, NTSC tape scanlines, subtle static tape grain & soft vignette
        float2 src_sz = float2(c.pq.z > 0.5f ? c.pq.z : vp_size.x, c.pq.w > 0.5f ? c.pq.w : vp_size.y);
        float lines = moire_free_lines(src_sz.y, vp_size.y, 3.5f, 240.0f);
        float scan = mix(0.80f, 1.06f, 0.5f - 0.5f * cos(6.2831853f * fract(in.uv.y * lines)));
        float3 v = saturate(rgb) * 0.91f + float3(0.048f, 0.032f, 0.056f);
        v = mix(v, float3(dot(v, float3(0.2126f, 0.7152f, 0.0722f))), 0.08f);
        float noise = fract(sin(dot(floor(in.p.xy), float2(12.9898f, 78.233f))) * 43758.5453f) - 0.5f;
        float2 vc = in.uv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.24f * dot(vc, vc), 0.58f, 1.0f);
        return saturate((v * scan + noise * 0.055f) * vig);
    }
    if (flt == 9) {   // Vibrance: vivid OLED-style selective saturation + subtle S-curve contrast, keeping neutral greys neutral
        float sat = max(rgb.r, max(rgb.g, rgb.b)) - min(rgb.r, min(rgb.g, rgb.b));
        float3 v = saturate(mix(float3(y), rgb, 1.0f + 0.80f * (1.0f - sat)));
        return saturate(mix(v, v * v * (3.0f - 2.0f * v), 0.18f));
    }
    if (flt == 10) {   // Warm Cinema: 35mm golden highlights + cool teal shadows split-toning + filmic contrast & vignette
        float3 s = saturate(rgb);
        s = mix(s, s * s * (3.0f - 2.0f * s), 0.26f);
        float sy = dot(s, float3(0.2126f, 0.7152f, 0.0722f));
        float hi = smoothstep(0.35f, 0.95f, sy);
        float lo = 1.0f - smoothstep(0.05f, 0.55f, sy);
        s += hi * float3(0.075f, 0.032f, -0.055f) + lo * float3(-0.035f, 0.012f, 0.055f);
        s = mix(float3(sy), s, 1.15f);
        float2 vc = in.uv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.16f * dot(vc, vc), 0.70f, 1.0f);
        return saturate(s * vig);
    }
    if (flt == 11) {   // Noir (B&W): dramatic high-contrast cinema monochrome + vignette
        float sy = saturate(y);
        float c_y = mix(sy, sy * sy * (3.0f - 2.0f * sy), 0.55f);
        float2 vc = in.uv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.28f * dot(vc, vc), 0.48f, 1.0f);
        return float3(saturate(c_y * vig));
    }
    return rgb;
}
fragment float4 fs(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant Crop& c [[buffer(0)]]) {
    return float4(apply_post_filter(src_sample(in, t, s, c).rgb, in, c), 1.0f);
}

// BT.2446-A's SDR white is L_SDR = 100 nits (input 1.0)
constant float P_SDR = 5.6969577f;   // 1 + 32 * (L_SDR / 10000)^(1/2.4)
constant float LOG_P_SDR = 1.7399323f;   // log(P_SDR)
static float3 srgb_eotf(float3 e) { return select(pow((e + 0.055f) / 1.055f, float3(2.4f)), e / 12.92f, e <= float3(0.04045f)); }
static float3 srgb_oetf(float3 l) { return select(1.055f * pow(l, float3(1.0f / 2.4f)) - 0.055f, l * 12.92f, l <= float3(0.0031308f)); }
// BT.709 linear -> LMS (through BT.2020) and LMS-PQ -> ICtCp (BT.2100-2), column-major (each spec row is a column here), and their exact inverses (mtld3d's LMS -> BT.709
// is off by 7e-4, which leaves a pixel kept at its SDR luminance 0.03 % darker)
constant float3x3 M_BT709_TO_LMS = float3x3(float3(0.2958197875977f, 0.1562652587891f, 0.0351760864258f), float3(0.6230921020508f, 0.7272338867188f, 0.1564789062500f),
                                            float3(0.0810847778320f, 0.1164960937500f, 0.8083459472656f));
constant float3x3 M_LMS_TO_BT709 = float3x3(float3(6.1740117436f, -1.3246879448f, -0.0122371492f), float3(-5.3216416751f, 2.5608829838f, -0.2641562583f),
                                            float3(0.1476250327f, -0.2361870399f, 1.2763909094f));
constant float3x3 M_LMS_PQ_TO_ICTCP = float3x3(float3(0.5f, 1.61370003f, 4.37806224f), float3(0.5f, -3.32339620f, -4.24553966f), float3(0.0f, 1.70969617f, -0.13252264f));
constant float3x3 M_ICTCP_TO_LMS_PQ = float3x3(float3(1.0000000067f, 0.9999999933f, 0.9999999808f), float3(0.0086064749f, -0.0086064749f, 0.5600462947f),
                                               float3(0.1110335352f, -0.1110335352f, -0.3206319682f));
// BT.2020 linear -> BT.709 linear (BT.2087), column-major
constant float3x3 M_BT2020_TO_BT709 = float3x3(float3(1.6604910f, -0.1245505f, -0.0181508f), float3(-0.5876411f, 1.1328999f, -0.1005789f), float3(-0.0728499f, -0.0083494f, 1.1187297f));
// SMPTE ST 2084: nits (0..10000) <-> PQ code (0..1)
constant float PQ_M1 = 2610.0f / 16384.0f, PQ_M2 = 2523.0f / 4096.0f * 128.0f, PQ_C1 = 3424.0f / 4096.0f, PQ_C2 = 2413.0f / 4096.0f * 32.0f, PQ_C3 = 2392.0f / 4096.0f * 32.0f;
static float3 pq_oetf(float3 nits) { float3 y = pow(max(nits, 0.0f) / 10000.0f, float3(PQ_M1)); return pow((PQ_C1 + PQ_C2 * y) / (1.0f + PQ_C3 * y), float3(PQ_M2)); }
static float3 pq_eotf(float3 pq) {
    float3 e = pow(max(pq, 0.0f), float3(1.0f / PQ_M2));
    return 10000.0f * pow(max(e - PQ_C1, 0.0f) / max(PQ_C2 - PQ_C3 * e, 1e-20f), float3(1.0f / PQ_M1));
}
// BT.2446 Method A: the luminance of an SDR pixel (1.0 = L_SDR) to HDR nits for the peak u.x = L_HDR (u: L_HDR, p_hdr, log2 p_hdr, 1 / (p_hdr - 1))
static float bt2446_a(float y_sdr, float4 u) {
    float yp_c = log(pow(y_sdr, 1.0f / 2.4f) * (P_SDR - 1.0f) + 1.0f) / LOG_P_SDR;
    float yp_0 = yp_c / 1.0770f, yp_1 = (-2.7811f + sqrt(max(4.83307641f - 4.604f * yp_c, 0.0f))) / -2.302f, yp_2 = (yp_c - 0.5f) / 0.5f;
    float yp_p = yp_0 <= 0.7399f ? yp_0 : yp_2 >= 0.9909f ? yp_2 : yp_1;
    return pow((exp2(yp_p * u.z) - 1.0f) * u.w, 2.4f) * u.x;
}
// The inverse tone map of an 8-bit window: Method A takes the SDR picture as L_SDR = 100 nits, and its output in nits is divided by the paper white W (c.pq.x), so EDR 1.0 is
// the screen's SDR white on both HDR routes. L_HDR (c.itm.x, nvn_mtl.m hdr_itm_lhdr) is the headroom x W within PQ's range (10000 nits), so white shows at the headroom.
// Where Method A is darker than SDR (L_HDR below about 1000), each pixel takes a smooth maximum of both luminances in ln luminance, max(a, b) + k h^2 / 4 with
// h = max(k - |a - b|, 0) / k and width k = min(ITM_SMOOTH, L_HDR / W - 1): never below either curve, its slope continuous where they cross, and the SDR picture itself at a
// headroom of 1. The new luminance scales the pixel's I, Ct and Cp (taken at W nits a unit) by one ratio, PQ(Y_out) / PQ(Y x W), which keeps its ICtCp hue angle; a strong
// primary can leave the gamut and is clipped at 0. The matrices assume BT.709 primaries, which the HDR layer (kCGColorSpaceExtendedLinearSRGB) shows as the SDR layer (kCGColorSpaceSRGB) shows its bytes. Alpha is 1:
// the Switch's scan-out ignores the window's alpha. The numbers behind ITM_SMOOTH and the ranges: docs/reference/rendering.md, HDR output
constant float ITM_SMOOTH = 0.12f;   // ln luminance: under the smallest gap of Method A over SDR at L_HDR 1000 for an 8-bit grey code (0.134 at code 1; wider above 1000)
fragment float4 fs_hdr_itm(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant Crop& c [[buffer(0)]]) {
    float3 lin = srgb_eotf(apply_post_filter(saturate(src_sample(in, t, s, c).rgb), in, c));
    float w = c.pq.x, y = max(dot(lin, float3(0.2126f, 0.7152f, 0.0722f)), 1e-20f), ys = y * w, ya = max(bt2446_a(y, c.itm), 1e-30f);
    float k = clamp(c.itm.x / w - 1.0f, 0.0f, ITM_SMOOTH), a = log(ys), b = log(ya);
    if (b <= a - k) return float4(lin, 1);
    float h = k > 0.0f ? max(k - abs(a - b), 0.0f) / k : 0.0f, yo = exp(max(a, b) + k * h * h * 0.25f);
    float r = pq_oetf(float3(yo)).x / max(pq_oetf(float3(ys)).x, 1e-9f);
    float3 ictcp = M_LMS_PQ_TO_ICTCP * pq_oetf(M_BT709_TO_LMS * (lin * w));
    return float4(max(M_LMS_TO_BT709 * pq_eotf(M_ICTCP_TO_LMS_PQ * (ictcp * r)), 0.0f) / w, 1);
}
// Post-sampling filters in extended linear BT.709 space (fs_pq_linear), preserving EDR highlights above 1.0.
static float3 apply_post_filter_linear(float3 lin, V in, constant Crop& c) {
    int flt = present_filter_mode(c);
    if (flt < 3) return lin;
    float2 vp_size = 1.0f / max(abs(float2(dfdx(in.uv.x), dfdy(in.uv.y))), float2(1e-6f));
    float y = dot(lin, float3(0.2126f, 0.7152f, 0.0722f));
    if (flt == 3 || flt == 4 || flt == 5) {
        float3 m = post_spatial_mod(flt, in, c, vp_size, saturate(y));
        return lin * (m * m);
    }
    if (flt == 6) return srgb_eotf(dmg_filter(srgb_oetf(float3(saturate(y))).x, in, c, vp_size)) * max(1.0f, y);
    if (flt == 7 || flt == 8 || flt == 10) {   // apply perceptual grade in SDR range while scaling EDR highlights smoothly
        float peak = max(max(lin.r, max(lin.g, lin.b)), 1.0f);
        float3 graded = srgb_eotf(apply_post_filter(srgb_oetf(saturate(lin / peak)), in, c));
        return graded * peak;
    }
    if (flt == 9) {
        float peak = max(max(lin.r, max(lin.g, lin.b)), 1e-5f);
        float sat = saturate((peak - min(lin.r, min(lin.g, lin.b))) / peak);
        return mix(float3(y), lin, 1.0f + 0.65f * (1.0f - sat));
    }
    if (flt == 11) {
        float2 vc = in.uv * 2.0f - 1.0f;
        float vig = clamp(1.0f - 0.28f * dot(vc, vc), 0.48f, 1.0f);
        return float3(max(y, 0.0f) * vig);
    }
    return lin;
}
// The PQ window in linear BT.709 values, which the HDR layer (kCGColorSpaceExtendedLinearSRGB, as for fs_hdr_itm) shows as the SDR present shows its bytes. A colour
// outside BT.709 keeps its negative values, which the extended colour space shows as the colour the game drew
fragment float4 fs_pq_linear(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant Crop& c [[buffer(0)]]) {
    float3 lin = M_BT2020_TO_BT709 * (pq_eotf(src_sample(in, t, s, c).rgb) / c.pq.x);
    return float4(apply_post_filter_linear(lin, in, c), 1);
}
fragment float4 fs_pq_to_sdr(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant Crop& c [[buffer(0)]]) {
    float3 sdr = srgb_oetf(saturate(M_BT2020_TO_BT709 * (pq_eotf(src_sample(in, t, s, c).rgb) / c.pq.x)));
    return float4(apply_post_filter(sdr, in, c), 1);
}
