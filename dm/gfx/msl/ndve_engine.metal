// nn::ndve's movie network (Ocarina of Time's title and opening movies) in place of its translated dispatches (nvn_mtl.m ndve_*, DM_NDVE_ENGINE=1; shaders.md, "The NDVE movie
// network by the host"). The same arithmetic as the translated shaders in the same order, so the same bits: each HMMA.16816.F16 is what dmsh_rewrite.py's HMMA_BODY makes of it,
// two simdgroup_multiply_accumulate from simdgroup_half8x8 into an f32 matrix (input channels 0-7 of a 16-channel block, then 8-15), each rounded to the f16 accumulator, a
// zero C for a chain's first call; a chain runs over the taps, then the 16-channel blocks, as the game's code does. Epilogues as the game's: f16 D plus the f16 bias in f32, ReLU, one rounding.
// Tensors: f16 NHWC with a one-pixel zero border: element (x, y, c) of a W x H x C tensor at ((y + 1) * (W + 2) + x + 1) * C + c, with spare zero rows below (the last row
// tile may run past H). Writers store only the interior, so the border stays zero (the 3x3 convolutions' padding).
// Safe math: the epilogues' additions stay in the game's order (the picture plus D, then the bias) and nothing is contracted into an FMA the game does not have
#pragma METAL fp math_mode(safe)
#include <metal_stdlib>
using namespace metal;

typedef simdgroup_half8x8 hmat;

struct LayerArgs { uint W, H; uint tiles_x, tiles_y; };   // output size (pixels), tiles of 8 x RY

// one HMMA.16816 for an 8-pixel by 8-channel slice: a0/a1 = input channels 0-7 / 8-15 of the block, b0/b1 the matching weight rows; first: C = 0. Each block of 8
// products is summed in f32 onto the f16 accumulator and rounded once to f16, as Ampere does (shaders.md, "HMMA rounds its f16 accumulator once per 8 products").
// The rounding builds a new matrix: writing the rounded halves into acc's own thread_elements() (an element of the callers' accumulator arrays) made the layers
// 15 to 50 times slower on an M6
static inline hmat hmma_round(simdgroup_float8x8 f) { hmat h; h.thread_elements()[0] = half(f.thread_elements()[0]); h.thread_elements()[1] = half(f.thread_elements()[1]); return h; }
static inline void hmma(thread hmat &acc, hmat a0, hmat a1, hmat b0, hmat b1, bool first) {
    simdgroup_float8x8 f;
    if (first) simdgroup_multiply(f, a0, b0);
    else simdgroup_multiply_accumulate(f, a0, b0, acc);
    const hmat c = hmma_round(f);
    simdgroup_multiply_accumulate(f, a1, b1, c);
    acc = hmma_round(f);
}
// lane -> (row, first of two columns) of an 8x8 simdgroup matrix (Apple7 layout, measured)
static inline ushort2 lane_rc(uint l) { return ushort2(((l >> 4) & 1) * 4 + ((l >> 1) & 3), ((l >> 3) & 1) * 4 + (l & 1) * 2); }
// the epilogue of a lane's two outputs: D + bias in f32, ReLU, rounded to f16
template <bool RELU>
static inline half2 epi(hmat acc, device const half *bias, int c) {
    float v0 = float(acc.thread_elements()[0]) + float(bias[c]), v1 = float(acc.thread_elements()[1]) + float(bias[c + 1]);
    if (RELU) { v0 = max(v0, 0.0f); v1 = max(v1, 0.0f); }
    return half2(half(v0), half(v1));
}

// Convolution: KS = 3 (stride 1, zero padding 1) or 2 (stride 2), K input / N output channels, RY output rows a SIMD-group (8 pixels wide). Weights w[t][k][n]
// (t = KS dy + dx), bias b[n]
template <int KS, int K, int N, int RY>
static inline bool conv_acc(thread hmat (&acc)[RY][N / 8], device const half *in, device const half *w, constant LayerArgs &a, uint tile, thread uint &x0, thread uint &y0) {
    const uint tx = tile % a.tiles_x, ty = tile / a.tiles_x;
    if (ty >= a.tiles_y) return false;
    x0 = tx * 8; y0 = ty * RY;
    const uint IW = KS == 3 ? a.W + 2 : a.W * 2 + 2;   // input row pitch (pixels)
    _Pragma("unroll") for (int t = 0; t < KS * KS; t++) {
        const int dy = t / KS, dx = t % KS;
        _Pragma("unroll") for (int kb = 0; kb < K; kb += 16) {
            hmat b0[N / 8], b1[N / 8];
            _Pragma("unroll") for (int q = 0; q < N / 8; q++) {
                device const half *wp = w + (t * K + kb) * N + q * 8;
                simdgroup_load(b0[q], wp, N); simdgroup_load(b1[q], wp + 8 * N, N);
            }
            _Pragma("unroll") for (int r = 0; r < RY; r++) {
                // input pixel of output (x0 + i, y0 + r) for this tap: 3x3 at (x + dx - 1, y + dy - 1), 2x2 at (2x + dx, 2y + dy), +1 for the border
                uint iy, ix; ulong st;
                if (KS == 3) { iy = y0 + r + dy; ix = x0 + dx; st = K; }
                else { iy = 2 * (y0 + r) + dy + 1; ix = 2 * x0 + dx + 1; st = 2 * K; }
                device const half *ap = in + ((ulong)iy * IW + ix) * K + kb;
                hmat a0, a1; simdgroup_load(a0, ap, st); simdgroup_load(a1, ap + 8, st);
                _Pragma("unroll") for (int q = 0; q < N / 8; q++) hmma(acc[r][q], a0, a1, b0[q], b1[q], t == 0 && kb == 0);
            }
        }
    }
    return true;
}
template <int KS, int K, int N, int RY>
static inline void conv_body(device const half *in, device half *out, device const half *w, device const half *bias, constant LayerArgs &a, uint tile, uint lane) {
    hmat acc[RY][N / 8]; uint x0, y0;
    if (!conv_acc<KS, K, N, RY>(acc, in, w, a, tile, x0, y0)) return;
    const ushort2 rc = lane_rc(lane);
    for (int r = 0; r < RY; r++) {
        if (y0 + r >= a.H) break;
        for (int q = 0; q < N / 8; q++) *(device half2 *)(out + ((ulong)(y0 + r + 1) * (a.W + 2) + x0 + rc.x + 1) * N + q * 8 + rc.y) = epi<true>(acc[r][q], bias, q * 8 + rc.y);
    }
}
#define CONV(name, KS, K, N, RY) \
kernel void name(device const half *in [[buffer(0)]], device half *out [[buffer(1)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], \
                 constant LayerArgs &a [[buffer(4)]], uint sg [[simdgroup_index_in_threadgroup]], uint nsg [[simdgroups_per_threadgroup]], \
                 uint tgi [[threadgroup_position_in_grid]], uint lane [[thread_index_in_simdgroup]]) { conv_body<KS, K, N, RY>(in, out, w, b, a, tgi * nsg + sg, lane); }
CONV(down_16_32, 2, 16, 32, 2)
CONV(down_32_64, 2, 32, 64, 1)

// The 3x3 convolutions with the threadgroup's input tile staged in threadgroup memory: 4 SIMD-groups side by side cover 32 x RY outputs and share (RY + 2) x 34 x K
// inputs; each HMMA's A then comes from threadgroup memory. The same operations in the same order as conv_acc
template <int K, int N, int RY>
static inline void conv3s_body(device const half *in, device half *out, device const half *w, device const half *bias, constant LayerArgs &a,
                               uint tgi, uint sg, uint lane, uint tid, threadgroup half *st) {
    const uint tgx = (a.W + 31) / 32;
    const uint tx = tgi % tgx, ty = tgi / tgx;
    if (ty >= a.tiles_y) return;
    const uint X0 = tx * 32, y0 = ty * RY, IW = a.W + 2;
    constexpr uint SW = 34, ROWH = SW * K;
    for (int r = 0; r < RY + 2; r++) {   // padded rows y0 + r (input rows y0 + r - 1), padded columns X0 .. X0 + 33
        device const half4 *sp = (device const half4 *)(in + ((ulong)(y0 + r) * IW + X0) * K);
        threadgroup half4 *tp = (threadgroup half4 *)(st + r * ROWH);
        for (uint i = tid; i < ROWH / 4; i += 128) tp[i] = sp[i];
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    const uint x0 = X0 + sg * 8;
    if (x0 >= a.W) return;
    hmat acc[RY][N / 8];
    for (int t = 0; t < 9; t++) {
        const int dy = t / 3, dx = t % 3;
        for (int kb = 0; kb < K; kb += 16) {
            hmat b0[N / 8], b1[N / 8];
            for (int q = 0; q < N / 8; q++) {
                device const half *wp = w + (t * K + kb) * N + q * 8;
                simdgroup_load(b0[q], wp, N); simdgroup_load(b1[q], wp + 8 * N, N);
            }
            for (int r = 0; r < RY; r++) {
                threadgroup const half *ap = st + (r + dy) * ROWH + (sg * 8 + dx) * K + kb;
                hmat a0, a1; simdgroup_load(a0, ap, K); simdgroup_load(a1, ap + 8, K);
                for (int q = 0; q < N / 8; q++) hmma(acc[r][q], a0, a1, b0[q], b1[q], t == 0 && kb == 0);
            }
        }
    }
    const ushort2 rc = lane_rc(lane);
    for (int r = 0; r < RY; r++) {
        if (y0 + r >= a.H) break;
        for (int q = 0; q < N / 8; q++) *(device half2 *)(out + ((ulong)(y0 + r + 1) * IW + x0 + rc.x + 1) * N + q * 8 + rc.y) = epi<true>(acc[r][q], bias, q * 8 + rc.y);
    }
}
#define CONV3S(name, K, N, RY) \
kernel void name(device const half *in [[buffer(0)]], device half *out [[buffer(1)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], \
                 constant LayerArgs &a [[buffer(4)]], uint sg [[simdgroup_index_in_threadgroup]], uint tgi [[threadgroup_position_in_grid]], \
                 uint lane [[thread_index_in_simdgroup]], uint tid [[thread_index_in_threadgroup]]) { \
    threadgroup half st[(RY + 2) * 34 * K]; conv3s_body<K, N, RY>(in, out, w, b, a, tgi, sg, lane, tid, st); }
CONV3S(conv3s_16_16, 16, 16, 4)
CONV3S(conv3s_32_32, 32, 32, 2)
CONV3S(conv3s_64_64, 64, 64, 1)

// 2x2 stride-2 transposed convolution with the skip connection as the chains' C: output (2x + dx, 2y + dy, n), t = 2 dy + dx, is the chain over the 16-channel blocks
// of in(x, y) x w[t] starting from skip(2x + dx, 2y + dy, n); then bias, ReLU. a.W, a.H: the input's size; tiles of 8 x RY input pixels
template <int K, int N, int RY>
static inline void up_body(device const half *in, device const half *skip, device half *out, device const half *w, device const half *bias, constant LayerArgs &a,
                           uint tile, uint lane) {
    const uint tx = tile % a.tiles_x, ty = tile / a.tiles_x;
    if (ty >= a.tiles_y) return;
    const uint x0 = tx * 8, y0 = ty * RY, IW = a.W + 2, OW = 2 * a.W + 2;
    const ushort2 rc = lane_rc(lane);
    _Pragma("unroll") for (int t = 0; t < 4; t++) {
        const int dy = t >> 1, dx = t & 1;
        hmat acc[RY][N / 8];
        _Pragma("unroll") for (int r = 0; r < RY; r++) for (int q = 0; q < N / 8; q++)
            simdgroup_load(acc[r][q], skip + ((ulong)(2 * (y0 + r) + dy + 1) * OW + 2 * x0 + dx + 1) * N + q * 8, 2 * N);
        _Pragma("unroll") for (int kb = 0; kb < K; kb += 16) {
            hmat b0[N / 8], b1[N / 8];
            _Pragma("unroll") for (int q = 0; q < N / 8; q++) {
                device const half *wp = w + (t * K + kb) * N + q * 8;
                simdgroup_load(b0[q], wp, N); simdgroup_load(b1[q], wp + 8 * N, N);
            }
            _Pragma("unroll") for (int r = 0; r < RY; r++) {
                device const half *ap = in + ((ulong)(y0 + r + 1) * IW + x0 + 1) * K + kb;
                hmat a0, a1; simdgroup_load(a0, ap, K); simdgroup_load(a1, ap + 8, K);
                _Pragma("unroll") for (int q = 0; q < N / 8; q++) hmma(acc[r][q], a0, a1, b0[q], b1[q], false);
            }
        }
        _Pragma("unroll") for (int r = 0; r < RY; r++) {
            if (y0 + r >= a.H) break;
            _Pragma("unroll") for (int q = 0; q < N / 8; q++)
                *(device half2 *)(out + ((ulong)(2 * (y0 + r) + dy + 1) * OW + 2 * (x0 + rc.x) + dx + 1) * N + q * 8 + rc.y) = epi<true>(acc[r][q], bias, q * 8 + rc.y);
        }
    }
}
#define UP(name, K, N, RY) \
kernel void name(device const half *in [[buffer(0)]], device half *out [[buffer(1)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], \
                 constant LayerArgs &a [[buffer(4)]], device const half *skip [[buffer(5)]], uint sg [[simdgroup_index_in_threadgroup]], uint nsg [[simdgroups_per_threadgroup]], \
                 uint tgi [[threadgroup_position_in_grid]], uint lane [[thread_index_in_simdgroup]]) { up_body<K, N, RY>(in, skip, out, w, b, a, tgi * nsg + sg, lane); }
UP(up_64_32, 64, 32, 1)
UP(up_32_16, 32, 16, 2)

// The network's last layer (5a7d69b0): 3x3 16 -> 16 without ReLU, unpacked 2x2 and added to the input picture: output pixel (2x + sx, 2y + sy), s = 2 sy + sx,
// component c from channel n = (2s, 2s + 1, 8 + 2s, 9 + 2s)[c], is (rgba(c) + D[n]) + bias[n] in f32 (rgba: the texture read's float), written as a float4 into
// the RGB10A2 picture. D goes through threadgroup memory so each lane writes whole pixels
kernel void out_16(device const half *in [[buffer(0)]], device const half *w [[buffer(2)]], device const half *bias [[buffer(3)]], constant LayerArgs &a [[buffer(4)]],
                   texture2d<float, access::read> rgba [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]],
                   uint sg [[simdgroup_index_in_threadgroup]], uint nsg [[simdgroups_per_threadgroup]], uint tgi [[threadgroup_position_in_grid]], uint lane [[thread_index_in_simdgroup]]) {
    constexpr int RY = 4;
    threadgroup half dd[4][RY][8][16];   // a SIMD-group's D: [row][pixel][channel]
    hmat acc[RY][2]; uint x0, y0;
    if (!conv_acc<3, 16, 16, RY>(acc, in, w, a, tgi * nsg + sg, x0, y0)) return;
    for (int r = 0; r < RY; r++) for (int q = 0; q < 2; q++) simdgroup_store(acc[r][q], &dd[sg][r][0][0], 16, ulong2(q * 8, 0));
    simdgroup_barrier(mem_flags::mem_device | mem_flags::mem_threadgroup);   // mem_device: AGX1 drops bare mem_threadgroup simdgroup barriers (shaders.md)
    // 128 output pixels a tile (8 x RY packed pixels x 4 sub-pixels): a lane writes 4
    for (int j = 0; j < 4; j++) {
        const uint idx = j * 32 + lane, sub = idx & 3, px = (idx >> 2) & 7, r = idx >> 5;
        if (y0 + r >= a.H) continue;
        const uint2 p = uint2(2 * (x0 + px) + (sub & 1), 2 * (y0 + r) + (sub >> 1));
        const float4 t = rgba.read(p);
        threadgroup const half *d = &dd[sg][r][px][0];
        const uint n0 = 2 * sub, n1 = 8 + 2 * sub;   // components 0, 1 from channels 2s, 2s + 1; 2, 3 from 8 + 2s, 9 + 2s
        float4 v;
        v.x = (t.x + float(d[n0])) + float(bias[n0]); v.y = (t.y + float(d[n0 + 1])) + float(bias[n0 + 1]);
        v.z = (t.z + float(d[n1])) + float(bias[n1]); v.w = (t.w + float(d[n1 + 1])) + float(bias[n1 + 1]);
        dst.write(v, p);
    }
}

// The network's input: the converted movie frame (RGBA8, 2W x 2H) packed 2x2 into 16 channels, channel 4 (2 sy + sx) + c = pixel (2x + sx, 2y + sy) channel c,
// each the texture read's float rounded to f16 (as the game's first convolution loads it)
kernel void pack_input(texture2d<float, access::read> img [[texture(0)]], device half *out [[buffer(1)]], constant LayerArgs &a [[buffer(4)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= a.W || g.y >= a.H) return;
    device half *op = out + ((ulong)(g.y + 1) * (a.W + 2) + g.x + 1) * 16;
    for (int s = 0; s < 4; s++) {
        float4 v = img.read(uint2(2 * g.x + (s & 1), 2 * g.y + (s >> 1)));
        *(device half4 *)(op + 4 * s) = half4(v);
    }
}

// ---------- the resampler 4f41ccf2: the picture 1920x1080 to 2560x1440 ----------
// Push constants as the game's: rin the input rectangle (x0, y0, x1, y1), s2.zw the output pixel size in uv, c4.z / c4.w the vertical flip (row base, on), c5.x dither on
struct RsConst { int4 rin; int4 rout; float4 s2; float4 s3; int4 c4; int4 c5; };
// luma of the network picture, f16, as the game's shader computes it from the RGB10A2 read() floats
kernel void rs_luma(texture2d<float, access::read> pic [[texture(0)]], device half *luma [[buffer(1)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= 1920 || g.y >= 1080) return;
    const float3 c = pic.read(g).xyz;
    const float t = c.y * 0.715200006961822509765625f;
    luma[g.y * 1920 + g.x] = half(fma(c.z, 0.072200000286102294921875f, fma(c.x, 0.2125999927520751953125f, t)));
}
// One SIMD-group = one 8x8 output block (bx, by): the 16x16 luma window at 6 bx - 5 .., 6 by - 5 .. (clamped), six blocks of
//   H_g = W1_g X (one HMMA an 8x8 tile, C = 0), Y = H_0 W2_0j + H_1 W2_1j (a chain of two HMMAs), ReLU but after the last,
// then the delta Y6[y][x] added to a bilinear sample of the picture at the pixel's centre, dithered, rounded to 8 bits
static inline hmat relu_h(hmat a) { hmat h; h.thread_elements()[0] = half(max(float(a.thread_elements()[0]), 0.0f)); h.thread_elements()[1] = half(max(float(a.thread_elements()[1]), 0.0f)); return h; }
// one block of the resampler network on the 16x16 patch X (in place): stage 1 H_g = W1_g X, stage 2 Y = H_0 W2_0 + H_1 W2_1, ReLU. Fixed loop bounds so the
// matrices stay in registers
static inline void rs_block(thread hmat (&X)[2][2], device const half *wb) {
    hmat H[2][2][2];
    _Pragma("unroll") for (int g = 0; g < 2; g++) {
        hmat A[2][2];
        _Pragma("unroll") for (int mi = 0; mi < 2; mi++) _Pragma("unroll") for (int ki = 0; ki < 2; ki++) simdgroup_load(A[mi][ki], wb + 256 * g + 128 * ki + 64 * mi, 8);
        _Pragma("unroll") for (int mi = 0; mi < 2; mi++) _Pragma("unroll") for (int ni = 0; ni < 2; ni++) hmma(H[g][mi][ni], A[mi][0], A[mi][1], X[0][ni], X[1][ni], true);
    }
    _Pragma("unroll") for (int mi = 0; mi < 2; mi++) _Pragma("unroll") for (int j = 0; j < 2; j++) {
        hmat acc;
        _Pragma("unroll") for (int g = 0; g < 2; g++) {
            hmat B0, B1; device const half *wp = wb + 512 + 256 * g + 128 * j;
            simdgroup_load(B0, wp, 8); simdgroup_load(B1, wp + 64, 8);
            hmma(acc, H[g][mi][0], H[g][mi][1], B0, B1, g == 0);
        }
        X[mi][j] = relu_h(acc);   // X is not read again in this block (H holds stage 1)
    }
}
// the last block: output rows 0-7 and columns 0-7 only, no ReLU
static inline hmat rs_last(thread hmat (&X)[2][2], device const half *wb) {
    hmat H[2][2];
    _Pragma("unroll") for (int g = 0; g < 2; g++) {
        hmat A0, A1; simdgroup_load(A0, wb + 256 * g, 8); simdgroup_load(A1, wb + 256 * g + 128, 8);
        _Pragma("unroll") for (int ni = 0; ni < 2; ni++) hmma(H[g][ni], A0, A1, X[0][ni], X[1][ni], true);
    }
    hmat acc;
    _Pragma("unroll") for (int g = 0; g < 2; g++) {
        hmat B0, B1; device const half *wp = wb + 512 + 256 * g;
        simdgroup_load(B0, wp, 8); simdgroup_load(B1, wp + 64, 8);
        hmma(acc, H[g][0], H[g][1], B0, B1, g == 0);
    }
    return acc;
}
kernel void resample(device const half *luma [[buffer(0)]], device const half *w [[buffer(2)]], constant RsConst &cc [[buffer(3)]],
                     texture2d<float, access::sample> pic [[texture(0)]], texture2d<float, access::read> dith [[texture(1)]], texture2d<float, access::write> dst [[texture(2)]],
                     uint sg [[simdgroup_index_in_threadgroup]], uint2 tgp [[threadgroup_position_in_grid]], uint lane [[thread_index_in_simdgroup]]) {
    constexpr sampler smp(coord::normalized, address::clamp_to_edge, filter::linear, min_filter::nearest, mag_filter::linear, mip_filter::linear);
    threadgroup half win[4][16 * 16];
    const uint bx = tgp.x * 4 + sg, by = tgp.y;
    for (uint i = lane; i < 256; i += 32) {
        const int r = int(i >> 4), c = int(i & 15);
        const int y = min(max(0, int(6 * by) - 5 + r), cc.rin.w), x = min(max(0, int(6 * bx) - 5 + c), cc.rin.z);
        win[sg][i] = luma[y * 1920 + x];
    }
    simdgroup_barrier(mem_flags::mem_device | mem_flags::mem_threadgroup);   // mem_device: AGX1 drops bare mem_threadgroup simdgroup barriers (shaders.md)
    hmat X[2][2];   // [k block (rows)][n block (columns)]
    for (int a = 0; a < 2; a++) for (int b = 0; b < 2; b++) simdgroup_load(X[a][b], &win[sg][0], 16, ulong2(8 * b, 8 * a));
    for (int blk = 0; blk < 5; blk++) rs_block(X, w + 1024 * blk);
    const hmat d6 = rs_last(X, w + 1024 * 5);
    // epilogue: the lane's two deltas, pixels (8 bx + col, 8 by + row)
    const ushort2 rc = lane_rc(lane);
    for (int e = 0; e < 2; e++) {
        const uint x = 8 * bx + rc.y + e, y = 8 * by + rc.x;
        const float delta = float(d6.thread_elements()[e]);
        const float2 uv = float2((float(x) + 0.5f) * cc.s2.z, (float(y) + 0.5f) * cc.s2.w);
        const float3 s = pic.sample(smp, uv, level(0.0f)).xyz;
        const float3 dv = dith.read(uint2(x & 511, y & 511)).xyz;
        const float3 off = fma(dv, 2.0f, -1.0f);
        const float3 v = -0.0f + (s + delta);
        const float3 k = rint(fma(v, 255.0f, off));
        const uint yo = cc.c4.w ? uint(cc.c4.z - int(y)) : y;
        dst.write(float4(k * 0.0039215688593685626983642578125f, 1.0f), uint2(x, yo));
    }
}

// DM_NDVE_ENGINE=check: the game's image against the engine's, texel by texel: n[0] the texels that differ at all, n[1] those that differ by more than 1/255 in a
// component, n[2] the largest difference of a component (1/1023 of its range)
kernel void cmp_img(texture2d<float, access::read> a [[texture(0)]], texture2d<float, access::read> b [[texture(1)]], device atomic_uint *n [[buffer(1)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= a.get_width() || g.y >= a.get_height()) return;
    const float4 d = abs(a.read(g) - b.read(g));
    const float m = max(max(d.x, d.y), max(d.z, d.w));
    if (m == 0.0f) return;
    atomic_fetch_add_explicit(&n[0], 1u, memory_order_relaxed);
    if (m > 1.0f / 255.0f) atomic_fetch_add_explicit(&n[1], 1u, memory_order_relaxed);
    atomic_fetch_max_explicit(&n[2], uint(rint(m * 1023.0f)), memory_order_relaxed);
}

// ---------- Winograd F(2x2, 3x3) kernels for 3x3 U-Net layers (DM_NDVE_WINO=1, default) ----------
// Same tensors as the stock engine (f16 NHWC, 1-pixel zero border, 16 spare zero rows).
// Transformed weights: G w G^T packed as [pt][kb][q][8][8] f16, where G = 1 0 0 | .5 .5 .5 | .5 -.5 .5 | 0 0 1,
// computed once on the GPU by wino_xform when a model's weight table is first bound or changes.
typedef simdgroup_float8x8 fmat;
#define WINO_UNROLL _Pragma("unroll")

struct WinoXformArgs { uint K, N; };

kernel void wino_xform(device const half *src [[buffer(0)]], device half *dst [[buffer(1)]],
                       constant WinoXformArgs &a [[buffer(2)]], uint gid [[thread_position_in_grid]]) {
    const uint total = a.K * a.N;
    if (gid >= total) return;
    const uint k = gid / a.N, n = gid % a.N;
    const uint NB = a.N >> 3, kb = k >> 3, r8 = k & 7, q = n >> 3, c8 = n & 7;
    float g[3][3];
    for (int r = 0; r < 3; r++)
        for (int c = 0; c < 3; c++)
            g[r][c] = float(src[((ulong)(r * 3 + c) * a.K + k) * a.N + n]);
    float t[4][3];
    for (int c = 0; c < 3; c++) {
        t[0][c] = g[0][c];
        t[1][c] = 0.5f * g[0][c] + 0.5f * g[1][c] + 0.5f * g[2][c];
        t[2][c] = 0.5f * g[0][c] - 0.5f * g[1][c] + 0.5f * g[2][c];
        t[3][c] = g[2][c];
    }
    const ulong base_kn = ((ulong)kb * NB + q) * 64 + r8 * 8 + c8;
    const ulong stride = (ulong)a.K * a.N;
    for (int i = 0; i < 4; i++) {
        const float u0 = t[i][0];
        const float u1 = 0.5f * t[i][0] + 0.5f * t[i][1] + 0.5f * t[i][2];
        const float u2 = 0.5f * t[i][0] - 0.5f * t[i][1] + 0.5f * t[i][2];
        const float u3 = t[i][2];
        dst[(ulong)(i * 4 + 0) * stride + base_kn] = half(u0);
        dst[(ulong)(i * 4 + 1) * stride + base_kn] = half(u1);
        dst[(ulong)(i * 4 + 2) * stride + base_kn] = half(u2);
        dst[(ulong)(i * 4 + 3) * stride + base_kn] = half(u3);
    }
}

static inline half2 epi_relu(float2 d, device const half *bias, uint c) {
    float v0 = d.x + float(bias[c]), v1 = d.y + float(bias[c + 1]);
    v0 = max(v0, 0.0f); v1 = max(v1, 0.0f);
    return half2(half(v0), half(v1));
}
static inline float2 lane2(hmat m) { return float2(float(m.thread_elements()[0]), float(m.thread_elements()[1])); }
static inline fmat h2f(hmat h) {
    fmat f;
    f.thread_elements()[0] = float(h.thread_elements()[0]);
    f.thread_elements()[1] = float(h.thread_elements()[1]);
    return f;
}

template <int K, int ROWS>
static inline void stage_buf(threadgroup half *st, device const half *in, constant LayerArgs &a, uint X0, uint Y0, uint tid) {
    constexpr uint N4 = 34 * K / 4;
    for (int r = 0; r < ROWS; r++) {
        device const half4 *sp = (device const half4 *)(in + ((ulong)(Y0 + uint(r)) * (a.W + 2) + X0) * K);
        threadgroup half4 *tp = (threadgroup half4 *)(st + r * 34 * K);
        for (uint i = tid; i < N4; i += 128) tp[i] = sp[i];
    }
}
template <int ROWS>
static inline void stage_pic(threadgroup half *st, texture2d<float, access::read> img, constant LayerArgs &a, uint X0, uint Y0, uint tid) {
    for (uint i = tid; i < uint(34 * ROWS); i += 128) {
        const int x = int(X0 + i % 34) - 1, y = int(Y0 + i / 34) - 1;
        const bool inside = x >= 0 && y >= 0 && x < int(a.W) && y < int(a.H);
        threadgroup half4 *tp = (threadgroup half4 *)(st + i * 16);
        for (int s = 0; s < 4; s++) tp[s] = inside ? half4(img.read(uint2(uint(2 * x + (s & 1)), uint(2 * y + (s >> 1))))) : half4(0.0h);
    }
}
static inline void put_pic(float2 d0, float2 d1, texture2d<float, access::read> rgba, texture2d<float, access::write> dst, device const half *bias, uint x, uint y, uint c) {
    const uint s = c >> 1; const uint2 p = uint2(2 * x + (s & 1), 2 * y + (s >> 1));
    const float4 t = rgba.read(p);
    float4 v;
    v.x = (t.x + d0.x) + float(bias[c]);     v.y = (t.y + d0.y) + float(bias[c + 1]);
    v.z = (t.z + d1.x) + float(bias[8 + c]); v.w = (t.w + d1.y) + float(bias[9 + c]);
    dst.write(v, p);
}

template <int K, typename P>
static inline fmat wino_v(P s, ulong pitch, int i, int j, int kb) {
    const int i2 = i < 2 ? 2 : 1, j2 = j < 2 ? 2 : 1;
    const float si = i == 1 ? 1.0f : -1.0f, sj = j == 1 ? 1.0f : -1.0f;
    hmat a, b, c, d;
    simdgroup_load(a, s + i * pitch + j * K + kb * 8, 2 * K);  simdgroup_load(b, s + i * pitch + j2 * K + kb * 8, 2 * K);
    simdgroup_load(c, s + i2 * pitch + j * K + kb * 8, 2 * K); simdgroup_load(d, s + i2 * pitch + j2 * K + kb * 8, 2 * K);
    const float2 v = (lane2(a) + sj * lane2(b)) + si * (lane2(c) + sj * lane2(d));
    fmat m; m.thread_elements()[0] = v.x; m.thread_elements()[1] = v.y; return m;
}
template <bool FIRST, int K, int N, int RT, typename P>
static inline void wino_step(thread fmat (&M)[RT][N / 8], P s, ulong pitch, int i, int j, int kb, device const half *wp) {
    fmat V[RT];
    WINO_UNROLL for (int r = 0; r < RT; r++) V[r] = wino_v<K>(s + 2 * r * pitch, pitch, i, j, kb);
    WINO_UNROLL for (int q = 0; q < N / 8; q++) {
        hmat Bh; simdgroup_load(Bh, wp + 64 * q, 8);
        const fmat B = h2f(Bh);
        WINO_UNROLL for (int r = 0; r < RT; r++) {
            fmat f;
            if (FIRST) simdgroup_multiply(f, V[r], B);
            else simdgroup_multiply_accumulate(f, V[r], B, M[r][q]);
            M[r][q] = f;
        }
    }
}
template <int K, int N, int RT, typename YT, typename P>
static inline void wino_core(thread vec<YT, 2> (&Y)[RT][4][N / 8], P s, ulong pitch, device const half *w) {
    WINO_UNROLL for (int r = 0; r < RT; r++) WINO_UNROLL for (int p = 0; p < 4; p++) WINO_UNROLL for (int q = 0; q < N / 8; q++) Y[r][p][q] = vec<YT, 2>(YT(0));
    for (int pt = 0; pt < 16; pt++) {
        const int i = pt >> 2, j = pt & 3;
        device const half *wp = w + pt * K * N;
        fmat M[RT][N / 8];
        wino_step<true, K, N, RT>(M, s, pitch, i, j, 0, wp);
        for (int kb = 1; kb < K / 8; kb++) wino_step<false, K, N, RT>(M, s, pitch, i, j, kb, wp + kb * N * 8);
        const float2 ci = float2(i == 3 ? 0.0f : 1.0f, i == 0 ? 0.0f : i == 2 ? -1.0f : 1.0f), cj = float2(j == 3 ? 0.0f : 1.0f, j == 0 ? 0.0f : j == 2 ? -1.0f : 1.0f);
        const float4 co = float4(ci.x * cj.x, ci.x * cj.y, ci.y * cj.x, ci.y * cj.y);
        WINO_UNROLL for (int r = 0; r < RT; r++) WINO_UNROLL for (int q = 0; q < N / 8; q++) {
            const float2 m = float2(M[r][q].thread_elements()[0], M[r][q].thread_elements()[1]);
            WINO_UNROLL for (int p = 0; p < 4; p++) Y[r][p][q] = vec<YT, 2>(fma(float2(co[p]), m, float2(Y[r][p][q])));
        }
    }
}
template <int N, int RT, typename YT>
static inline void put_wino(thread vec<YT, 2> (&Y)[RT][4][N / 8], device half *out, device const half *bias, constant LayerArgs &a, uint x0, uint y0, uint lane) {
    const ushort2 rc = lane_rc(lane);
    WINO_UNROLL for (int r = 0; r < RT; r++) WINO_UNROLL for (int p = 0; p < 4; p++) {
        const uint x = x0 + 2 * rc.x + (p & 1), y = y0 + 2 * uint(r) + (p >> 1);
        if (y >= a.H) continue;
        device half *op = out + ((ulong)(y + 1) * (a.W + 2) + x + 1) * N + rc.y;
        WINO_UNROLL for (int q = 0; q < N / 8; q++) *(device half2 *)(op + q * 8) = epi_relu(float2(Y[r][p][q]), bias, q * 8 + rc.y);
    }
}

#define WINO_ARGS_BUF device const half *in [[buffer(0)]], device half *out [[buffer(1)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], constant LayerArgs &a [[buffer(4)]]
#define WINO_ARGS_IN  device half *out [[buffer(1)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], constant LayerArgs &a [[buffer(4)]], texture2d<float, access::read> img [[texture(0)]]
#define WINO_ARGS_OUT device const half *in [[buffer(0)]], device const half *w [[buffer(2)]], device const half *b [[buffer(3)]], constant LayerArgs &a [[buffer(4)]], \
    texture2d<float, access::read> rgba [[texture(0)]], texture2d<float, access::write> dst [[texture(1)]]
#define WINO_ARGS_SG  uint sg [[simdgroup_index_in_threadgroup]], uint tgi [[threadgroup_position_in_grid]], uint lane [[thread_index_in_simdgroup]]
#define WINO_ARGS_TID uint tid [[thread_index_in_threadgroup]]

#define WINO_HEAD(C, RT, STAGE) \
    threadgroup half st[(4 * RT + 2) * 34 * C]; \
    const uint X0 = tgi % a.tiles_x * 32, Y0 = tgi / a.tiles_x * 4 * RT, x0 = X0 + (sg & 1) * 16, y0 = Y0 + (sg >> 1) * 2 * RT; \
    STAGE; \
    threadgroup_barrier(mem_flags::mem_threadgroup); \
    if (x0 >= a.W || y0 >= a.H) return; \
    threadgroup const half *s = (threadgroup const half *)st + (y0 - Y0) * 34 * C + (x0 - X0) * C;

#define WINO_STAGED(name, C, RT) \
kernel void name(WINO_ARGS_BUF, WINO_ARGS_SG, WINO_ARGS_TID) { \
    WINO_HEAD(C, RT, (stage_buf<C, 4 * RT + 2>(st, in, a, X0, Y0, tid))) \
    float2 Y[RT][4][C / 8]; wino_core<C, C, RT, float>(Y, s, 34 * C, w); \
    put_wino<C, RT, float>(Y, out, b, a, x0, y0, lane); }

WINO_STAGED(w_s16_2f, 16, 2)
WINO_STAGED(w_s32_2f, 32, 2)
WINO_STAGED(w_s64_1f, 64, 1)

kernel void win_2f(WINO_ARGS_IN, WINO_ARGS_SG, WINO_ARGS_TID) {
    WINO_HEAD(16, 2, (stage_pic<4 * 2 + 2>(st, img, a, X0, Y0, tid)))
    float2 Y[2][4][2]; wino_core<16, 16, 2, float>(Y, s, 34 * 16, w);
    put_wino<16, 2, float>(Y, out, b, a, x0, y0, lane);
}

kernel void wout_2f(WINO_ARGS_OUT, WINO_ARGS_SG, WINO_ARGS_TID) {
    WINO_HEAD(16, 2, (stage_buf<16, 4 * 2 + 2>(st, in, a, X0, Y0, tid)))
    float2 Y[2][4][2]; wino_core<16, 16, 2, float>(Y, s, 34 * 16, w);
    const ushort2 rc = lane_rc(lane);
    WINO_UNROLL for (int r = 0; r < 2; r++) WINO_UNROLL for (int p = 0; p < 4; p++) {
        const uint y = y0 + 2 * uint(r) + (p >> 1);
        if (y < a.H) put_pic(Y[r][p][0], Y[r][p][1], rgba, dst, b, x0 + 2 * rc.x + (p & 1), y, rc.y);
    }
}
