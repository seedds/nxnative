// Adapted from nxkit-ndsr (v0lumehi/nxkit 967d6854), common.metal, ndsr.metal, ndsr_light.metal and pack.rs.
/*
MIT License

Copyright (c) 2026 v0lumehi

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/
// Safe math keeps the additions of the epilogue in the game's order; the fused multiply-adds the game uses are written
// as fma() and no others are made.
#pragma METAL fp math_mode(safe)
#pragma METAL fp contract(off)
#include <metal_stdlib>
using namespace metal;

typedef simdgroup_half8x8 hmat;
typedef simdgroup_float8x8 fmat;

static inline fmat zero_acc() { return make_filled_simdgroup_matrix<float, 8, 8>(0.0f); }

// The two elements a lane holds of a matrix, as a vector (the same two positions in every matrix of a type).
static inline float2 elems(fmat m) { return float2(m.thread_elements()[0], m.thread_elements()[1]); }
static inline void set_elems(thread fmat &m, float2 v) { m.thread_elements()[0] = v.x; m.thread_elements()[1] = v.y; }
static inline void set_elems(thread hmat &m, half2 v) { m.thread_elements()[0] = v.x; m.thread_elements()[1] = v.y; }

// One HMMA of K = 16: acc = f16(acc + a0 * b0 + a1 * b1), with a0 / a1 the inputs 0-7 / 8-15 of the block and b0 / b1
// the weight rows 0-7 / 8-15. The accumulator holds f16 values between steps, as the hardware's D does.
static inline void hstep(thread fmat &acc, hmat a0, hmat a1, hmat b0, hmat b1) {
    simdgroup_multiply_accumulate(acc, a0, b0, acc);
    simdgroup_multiply_accumulate(acc, a1, b1, acc);
    set_elems(acc, float2(half2(elems(acc))));
}

// The accumulator (already f16 valued) as an f16 matrix.
static inline hmat to_half(fmat a) {
    hmat h;
    set_elems(h, half2(elems(a)));
    return h;
}
// relu(D) of the network's layers 0 to 4.
static inline hmat relu_half(fmat a) {
    hmat h;
    set_elems(h, max(half2(elems(a)), half2(0.0h)));
    return h;
}

static inline float bits(uint u) { return as_type<float>(u); }

// One layer of the network on NB patches Z (rows = picture rows, columns = picture columns, 2 x 2 tiles each), then
// Z = relu(Y) (RELU) or Z = Y (the last layer). Two orders of the same sum, which differ in the f16 roundings:
//   ndsr_layer      H_g = f16(W1_g Z), Y = f16(H_1 W2_1 + f16(H_0 W2_0))   the layers 1, 3, 5, and every layer of
//                   agl_ndsr and of nxkit-ndve's rs_block (one block);
//   ndsr_layer_rev  H_g = f16(Z W2_g), Y = f16(W1_1 H_1 + f16(W1_0 H_0))   the layers 0, 2, 4: the vr blob stores these
//                   layers transposed (ndsr-native.md section 8.3), so the vr programs contract with W2 first.
// A weight tile is loaded once and used for all NB patches.
template <bool RELU, uint NB, typename P>
static inline void ndsr_layer(thread hmat (&X)[NB][2][2], P wb) {
    hmat H[NB][2][2][2];   // [patch][g][row tile][column tile]
    _Pragma("clang loop unroll(full)")
    for (int g = 0; g < 2; g++) {
        hmat A[2][2];   // W1_g tile [row tile mi][k tile ki]
        _Pragma("clang loop unroll(full)")
        for (int mi = 0; mi < 2; mi++) {
            _Pragma("clang loop unroll(full)")
            for (int ki = 0; ki < 2; ki++) simdgroup_load(A[mi][ki], wb + 256 * g + 128 * ki + 64 * mi, 8);
        }
        _Pragma("clang loop unroll(full)")
        for (uint b = 0; b < NB; b++) {
            _Pragma("clang loop unroll(full)")
            for (int mi = 0; mi < 2; mi++) {
                _Pragma("clang loop unroll(full)")
                for (int ni = 0; ni < 2; ni++) {
                    fmat acc = zero_acc();
                    hstep(acc, A[mi][0], A[mi][1], X[b][0][ni], X[b][1][ni]);
                    H[b][g][mi][ni] = to_half(acc);
                }
            }
        }
    }
    _Pragma("clang loop unroll(full)")
    for (int j = 0; j < 2; j++) {
        hmat B0[2], B1[2];   // W2_gj: k 0-7 and k 8-15
        _Pragma("clang loop unroll(full)")
        for (int g = 0; g < 2; g++) {
            simdgroup_load(B0[g], wb + 512 + 256 * g + 128 * j, 8);
            simdgroup_load(B1[g], wb + 512 + 256 * g + 128 * j + 64, 8);
        }
        _Pragma("clang loop unroll(full)")
        for (uint b = 0; b < NB; b++) {
            _Pragma("clang loop unroll(full)")
            for (int mi = 0; mi < 2; mi++) {
                fmat acc = zero_acc();
                hstep(acc, H[b][0][mi][0], H[b][0][mi][1], B0[0], B1[0]);
                hstep(acc, H[b][1][mi][0], H[b][1][mi][1], B0[1], B1[1]);
                X[b][mi][j] = RELU ? relu_half(acc) : to_half(acc);
            }
        }
    }
}

template <bool RELU, uint NB, typename P>
static inline void ndsr_layer_rev(thread hmat (&X)[NB][2][2], P wb) {
    fmat acc[NB][2][2];   // [patch][row tile][column tile], the chain over the two terms
    _Pragma("clang loop unroll(full)")
    for (uint b = 0; b < NB; b++) {
        _Pragma("clang loop unroll(full)")
        for (int mi = 0; mi < 2; mi++) {
            _Pragma("clang loop unroll(full)")
            for (int nj = 0; nj < 2; nj++) acc[b][mi][nj] = zero_acc();
        }
    }
    _Pragma("clang loop unroll(full)")
    for (int t = 0; t < 2; t++) {
        hmat W2[2][2], W1[2][2];   // W2_t tile [k tile][column tile], W1_t tile [row tile][k tile]
        _Pragma("clang loop unroll(full)")
        for (int a = 0; a < 2; a++) {
            _Pragma("clang loop unroll(full)")
            for (int b = 0; b < 2; b++) {
                simdgroup_load(W2[a][b], wb + 512 + 256 * t + 128 * b + 64 * a, 8);
                simdgroup_load(W1[a][b], wb + 256 * t + 128 * b + 64 * a, 8);
            }
        }
        _Pragma("clang loop unroll(full)")
        for (uint b = 0; b < NB; b++) {
            hmat Hc[2][2];   // f16(Z W2_t): [row tile][column tile]
            _Pragma("clang loop unroll(full)")
            for (int mi = 0; mi < 2; mi++) {
                _Pragma("clang loop unroll(full)")
                for (int nj = 0; nj < 2; nj++) {
                    fmat a0 = zero_acc();
                    hstep(a0, X[b][mi][0], X[b][mi][1], W2[0][nj], W2[1][nj]);
                    Hc[mi][nj] = to_half(a0);
                }
            }
            _Pragma("clang loop unroll(full)")
            for (int mi = 0; mi < 2; mi++) {
                _Pragma("clang loop unroll(full)")
                for (int nj = 0; nj < 2; nj++) hstep(acc[b][mi][nj], W1[mi][0], W1[mi][1], Hc[0][nj], Hc[1][nj]);
            }
        }
    }
    _Pragma("clang loop unroll(full)")
    for (uint b = 0; b < NB; b++) {
        _Pragma("clang loop unroll(full)")
        for (int mi = 0; mi < 2; mi++) {
            _Pragma("clang loop unroll(full)")
            for (int nj = 0; nj < 2; nj++) X[b][mi][nj] = RELU ? relu_half(acc[b][mi][nj]) : to_half(acc[b][mi][nj]);
        }
    }
}

// The output encoding of the variant A (sRGB, section 7.7).
static inline float encode_srgb(float lin) {
    if (!(lin < bits(0x3b4d2e1cu))) {   // FSETP.GEU: NaN takes the power branch
        // the game's MUFU.LG2 / MUFU.EX2; the precise versions cost 3 to 18 % of a variant A kernel
        const float e = fast::exp2(fast::log2(lin) * bits(0x3ed55555u));
        return fma(e, bits(0x3f870a3du), bits(0xbd6147aeu));
    }
    return lin * bits(0x414eb852u);
}

// The vr_light network program (ndsr-native.md section 15), one kernel per program: 15 instantiations.
//
// The threadgroup is the game's: B0 x B1 input pixels, NPX x NPY patches of 16x16 luma at stride IN. The network turns
// a patch into an OUT x OUT block of the grid, and the grid is the output tile itself (GW x GH pixels, push words 18,
// 19): no resample to an arbitrary size, everything after the network in f16 as the game does it.
//
//   1. window   the f16 luma of the sqrt-RGB texels (F32IN: the f32 luma, then f16), in threadgroup memory
//   2. network  NL layers (6, or 3 for the 4/3 model) per group of NB patches, the vr order (ndsr.metal), the result
//               N = Y[0..OUT)[0..OUT) is the grid
//   3. pixels   a thread owns PPT pixels of the tile: the grid at (fma(x, w20, w22), fma(y, w21, w23)) by f16 lerps,
//               plus the f16 colour sample, signed square, luma L into threadgroup memory (over the dead window)
//   4. sharpen  d = w28/2 L - w28/8 (4 neighbours, clamped to the tile), out = lin + d, sRGB for SRGB, write
// ---------------------------------------------------------------------------------------------------------------------

static inline half hbits(ushort u) { return as_type<half>(u); }

// The f16 luma of the input (B first) and of the result (G first): the game's orders, ndsr-native.md section 15.3.
static inline half light_luma_in(float4 t) {
    const half3 c = half3(t.xyz);
    return fma(c.y, hbits(0x39b8), fma(c.x, hbits(0x32cd), c.z * hbits(0x2c9e)));
}
static inline half light_luma_in_f32(float4 t) {
    return half(fma(t.z, bits(0x3d93dd98u), fma(t.x, bits(0x3e59b3d0u), t.y * bits(0x3f371759u))));
}
static inline half light_luma_out(half3 l) {
    return fma(l.z, hbits(0x2c9e), fma(l.x, hbits(0x32cd), l.y * hbits(0x39b8)));
}
static inline half light_lerp(half a, half b, half f) { return fma(f, b, fma(-f, a, a)); }

// The cell and the f16 fraction of one axis: clamped so that the right neighbour stays in the grid (fraction 1 then),
// and below the grid to the first cell.
static inline void light_axis(float t, int n, thread int &i, thread half &f) {
    const float fl = floor(t);
    if (fl > float(n - 2)) {
        i = n - 2;
        f = 1.0h;
    } else if (fl < 0.0f) {
        i = 0;
        f = 0.0h;
    } else {
        i = int(fl);
        f = half(t - fl);
    }
}

template <uint IN, uint OUT, uint B0, uint B1, uint NL, bool F32IN, bool SRGB, uint NSG, uint NB>
[[max_total_threads_per_threadgroup(32 * NSG)]]
kernel void ndsr_light(device const half *wsrc [[buffer(0)]], constant uint *pu [[buffer(1)]],
                       texture2d<float, access::sample> tex0 [[texture(0)]],
                       texture2d<float, access::write> dst [[texture(1)]], uint2 tg [[threadgroup_position_in_grid]],
                       uint tid [[thread_index_in_threadgroup]], uint sg [[simdgroup_index_in_threadgroup]],
                       uint lane [[thread_index_in_simdgroup]]) {
    constexpr sampler smp(coord::normalized, address::clamp_to_edge, filter::linear);
    constexpr uint NPX = (B0 + 1) / IN, NPY = (B1 + 1) / IN;
    constexpr uint GW = OUT * NPX, GH = OUT * NPY, NPIX = GW * GH;
    constexpr int M = int((16 - IN) / 2);
    constexpr uint WW = IN * (NPX - 1) + 16, WH = IN * (NPY - 1) + 16;
    constexpr uint SCR = WW * WH > NPIX ? WW * WH : NPIX;
    constexpr uint NTHREADS = 32 * NSG, PPT = (NPIX + NTHREADS - 1) / NTHREADS;
    constexpr uint NGROUPS = (NPX * NPY + NB - 1) / NB, ROUNDS = (NGROUPS + NSG - 1) / NSG;
    constexpr bool DIRECT = OUT == 8;   // the 8x8 result tile is the block of the grid: no scratch
    constexpr uint YS = DIRECT ? 1 : 256;
    threadgroup half grid[GW * GH];
    threadgroup half scr[SCR];   // the window, then the luma of the tile
    threadgroup half ys[NSG][YS];
    threadgroup half wt[1024 * NL];

    const int tx0 = int(B0 * tg.x), ty0 = int(B1 * tg.y);
    const int2 lim = int2(tex0.get_width(), tex0.get_height()) - 1;

    // 1. the window, texel coordinates clamped to the picture
    // Read the SSBO in its original vr fragment layout. In each 8x8 tile rows
    // of W1 (columns of W2) share a lane pair. Even layers swap W1 and W2
    // and transpose both. Convert while staging, so GPU updates, pool reuse
    // and a change of weights never require a readback or a CPU cache.
    for (uint i = tid; i < 1024 * NL; i += NTHREADS) {
        const uint layer = i / 1024, term = (i >> 8) & 1;
        const bool w2 = (i & 512) != 0, reverse = (layer & 1) == 0;
        const uint row = ((i >> 3) & 7) + ((i >> 3) & 8);
        const uint col = (i & 7) + ((i >> 4) & 8);
        const uint r = reverse ? col : row, c = reverse ? row : col;
        const uint src = 1024 * layer + 512 * term;
        wt[i] = w2 != reverse
            ? wsrc[src + 256 + 32 * (c % 8) + 8 * ((r % 8) / 2) + 4 * (c / 8) + 2 * (r / 8) + r % 2]
            : wsrc[src + 32 * (r % 8) + 8 * ((c % 8) / 2) + 2 * (r / 8) + 4 * (c / 8) + c % 2];
    }
    for (uint i = tid; i < WW * WH; i += NTHREADS) {
        const int x = clamp(tx0 - M + int(i % WW), 0, lim.x), y = clamp(ty0 - M + int(i / WW), 0, lim.y);
        const float4 t = tex0.read(uint2(x, y));
        scr[i] = F32IN ? light_luma_in_f32(t) : light_luma_in(t);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    // 2. the network per group of NB patches; its result is the grid
    for (uint rd = 0; rd < ROUNDS; rd++) {
        const uint p0 = (rd * NSG + sg) * NB;
        if (p0 >= NPX * NPY) break;
        hmat X[NB][2][2];
        _Pragma("clang loop unroll(full)")
        for (uint b = 0; b < NB; b++) {
            const uint pi = min(p0 + b, NPX * NPY - 1);
            const uint q = pi % NPX, p = pi / NPX;
            _Pragma("clang loop unroll(full)")
            for (int a = 0; a < 2; a++) {
                _Pragma("clang loop unroll(full)")
                for (int c = 0; c < 2; c++) simdgroup_load(X[b][a][c], &scr[(IN * p + 8 * a) * WW + IN * q + 8 * c], WW);
            }
        }
        ndsr_layer_rev<true>(X, wt);
        ndsr_layer<true>(X, wt + 1024);
        ndsr_layer_rev<(NL > 3)>(X, wt + 2048);
        if (NL > 3) {
            ndsr_layer<true>(X, wt + 3072);
            ndsr_layer_rev<true>(X, wt + 4096);
            ndsr_layer<false>(X, wt + 5120);
        }
        _Pragma("clang loop unroll(full)")
        for (uint b = 0; b < NB; b++) {
            if (p0 + b < NPX * NPY) {
                const uint q = (p0 + b) % NPX, p = (p0 + b) / NPX;
                if (DIRECT) {
                    simdgroup_store(X[b][0][0], &grid[(OUT * p) * GW + OUT * q], GW);
                } else {
                    _Pragma("clang loop unroll(full)")
                    for (int a = 0; a < 2; a++) {
                        _Pragma("clang loop unroll(full)")
                        for (int c = 0; c < 2; c++) simdgroup_store(X[b][a][c], &ys[sg][a * 128 + c * 8], 16);
                    }
                    simdgroup_barrier(mem_flags::mem_threadgroup);
                    for (uint e = lane; e < OUT * OUT; e += 32) {
                        const uint r = e / OUT, c = e % OUT;
                        grid[(OUT * p + r) * GW + OUT * q + c] = ys[sg][r * 16 + c];
                    }
                    simdgroup_barrier(mem_flags::mem_threadgroup);
                }
            }
        }
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    // 3. the linear colour of the thread's pixels, kept in registers; their luma to threadgroup memory
    const float sx = as_type<float>(pu[20]), sy = as_type<float>(pu[21]);
    const float gx0 = as_type<float>(pu[22]), gy0 = as_type<float>(pu[23]);
    const float rwo = as_type<float>(pu[26]), rho = as_type<float>(pu[27]);
    const int ox = int(GW * tg.x), oy = int(GH * tg.y);
    half3 lin[PPT];
    _Pragma("clang loop unroll(full)")
    for (uint k = 0; k < PPT; k++) {
        const uint n = tid + k * NTHREADS;
        if (n < NPIX) {
            const int xl = int(n % GW), yl = int(n / GW);
            int ix, iy;
            half fx, fy;
            light_axis(fma(float(xl), sx, gx0), int(GW), ix, fx);
            light_axis(fma(float(yl), sy, gy0), int(GH), iy, fy);
            const half top = light_lerp(grid[iy * GW + ix], grid[iy * GW + ix + 1], fx);
            const half bot = light_lerp(grid[(iy + 1) * GW + ix], grid[(iy + 1) * GW + ix + 1], fx);
            const half up = light_lerp(top, bot, fy);
            const float2 uv = float2(fma(float(ox + xl), rwo, 0.5f * rwo), fma(float(oy + yl), rho, 0.5f * rho));
            const half3 t = half3(tex0.sample(smp, uv).xyz) + up;
            lin[k] = t * abs(t);
            scr[n] = light_luma_out(lin[k]);
        }
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    // 4. the sharpening and the write
    const float w28 = as_type<float>(pu[28]);
    const half k1 = half(w28 * 0.5f), k2 = half(w28 * -0.125f);
    const int nx = min(int(GW), int(pu[24]) - ox), ny = min(int(GH), int(pu[25]) - oy);
    const uint2 off = uint2(pu[4], pu[5]);
    _Pragma("clang loop unroll(full)")
    for (uint k = 0; k < PPT; k++) {
        const uint n = tid + k * NTHREADS;
        const int xl = int(n % GW), yl = int(n / GW);
        if (n < NPIX && xl < nx && yl < ny) {
            const int xm = max(xl - 1, 0), xp = min(xl + 1, int(GW) - 1);
            const int ym = max(yl - 1, 0), yp = min(yl + 1, int(GH) - 1);
            const half left = fma(scr[yl * GW + xm], k2, scr[yl * GW + xp] * k2);
            const half centre = fma(scr[yl * GW + xl], k1, scr[yp * GW + xl] * k2);
            const half d = fma(scr[ym * GW + xl], k2, left + centre);
            float3 o = float3(lin[k] + d) + 0.0f;
            if (SRGB) o = float3(encode_srgb(o.x), encode_srgb(o.y), encode_srgb(o.z));
            dst.write(float4(o, 1.0f), uint2(uint(ox + xl), uint(oy + yl)) + off);
        }
    }
}

// One instantiation per vr_light network program (ndsr-native.md section 15): name, in, out, b0, b1, layers, f32
// luma, sRGB, simdgroups of a threadgroup, patches a simdgroup takes at once.
#define NDSR_LIGHT(NAME, IN, OUT, B0, B1, NL, F32IN, SRGB, NSG, NB) \
    template [[host_name(NAME)]] kernel void ndsr_light<IN, OUT, B0, B1, NL, F32IN, SRGB, NSG, NB>( \
        device const half *, constant uint *, texture2d<float, access::sample>, texture2d<float, access::write>, uint2, \
        uint, uint, uint);

NDSR_LIGHT("ndsr_light_r12_a", 10, 12, 40, 40, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r12_b", 10, 12, 40, 40, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r43_a", 6, 8, 48, 48, 3, true, true, 16, 1)
NDSR_LIGHT("ndsr_light_r43_b", 6, 8, 48, 24, 3, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r15_a", 8, 12, 32, 32, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r15_b", 8, 12, 32, 32, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r127_a", 7, 12, 28, 28, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r127_b", 7, 12, 28, 28, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r2_a", 6, 12, 24, 24, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r2_b", 6, 12, 24, 24, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r24_a", 5, 12, 20, 20, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r24_b", 5, 12, 20, 20, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r3_a", 4, 12, 16, 16, 6, false, true, 16, 1)
NDSR_LIGHT("ndsr_light_r3_b", 4, 12, 16, 16, 6, false, false, 16, 1)
NDSR_LIGHT("ndsr_light_r3_c", 4, 12, 16, 16, 6, true, false, 16, 1)
