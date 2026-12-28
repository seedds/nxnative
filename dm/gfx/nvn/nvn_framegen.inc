// ---------- scratch (2026-11-10): frame generation for Ocarina of Time, DM_FRAMEGEN=1. An evaluation build, not for main as it is. ----------
// A game held at 30 fps shown at 60: MetalFX's frame interpolator makes the frame between the previous scene and this one, from the scene before the HUD (the upscaler's
// input, 1440x810 linear), the scene depth and motion vectors reprojected from the game's camera block (zero where the depth says a pixel is not still scenery).
// The generated scene is upscaled by the same MetalFX spatial scaler (a second run), and the HUD is not interpolated: at the present, a pixel of the canvas that changed
// after the upscale (the HUD passes) keeps the real frame's picture, every other pixel takes the generated scene. The present thread (DM_PRESENT_LINK=0) shows the
// generated frame, then the real one, each for half the present's period; generated frames pause while frames come late (as seedds/nxnative#2241's FG_STEADY).
// Scratch limits: OoT only (the camera block is vertex uniform 0 of 13,568 bytes, the scene camera the binding with far plane 25000; the canvas is presented 1:1 inside the
// window texture's crop); DM_UPSCALER=metalfx, DM_NVN_ENC_THREAD=0 and DM_PRESENT_LINK=0 only; the constants belong in a profile if this goes further.
// Pacing and accounting borrow from seedds/nxnative#2241 (pause while late, own present allocators) and from framegen-stage1-v4.patch (the held frame's presented time shifted
// back by its hold; the first engagement delayed past boot).
// Switches: DM_FRAMEGEN=0|1 (0 still logs the shown-frame statistics, for comparison); DM_FRAMEGEN_PAUSE=0 shows every generated frame, late or not;
// DM_FRAMEGEN_VIEW=1 the generated scene without the HUD split, 2 = HUD pixels in magenta; DM_FRAMEGEN_FLIP=1 flips the canvas rows against the window's;
// DM_FRAMEGEN_SHOT=<dir>:<a>-<b> saves the generated and the real picture of frames a..b (slow: it waits for the GPU).
#if FG_PART == 0
extern int dm_focus_now(void);
extern int front_hdr_active(void);
#include "nvn_fg_policy.h"
extern int front_framegen_timing(double *, double *);
// A headless host has no display cadence and must never schedule interpolation.
__attribute__((weak,noinline)) int front_framegen_timing_epoch(double *next, double *interval, uint64_t *epoch) {
    *next = *interval = 0;
    *epoch = 0;
    return 0;
}
static _Atomic uint64_t g_fg_presented, g_fg_accepted, g_fg_budget_skips;
static _Atomic uint64_t g_fg_present_ns, g_fg_interval_ns;
static _Atomic int g_fg_queue_depth;
static _Atomic uint64_t g_fg_outcomes[DM_FG_OUTCOME_COUNT], g_fg_attempts[128];
// Submission-thread snapshots at the same scene boundary.
static struct { uint64_t frame, prefix, epoch; int generated, scaled; } g_fg_phase[128];
// Cumulative counts, including short runs of different rejection reasons.
static _Atomic uint64_t g_fg_decisions[DM_FG_MISSED_DEADLINE + 1];
static _Atomic uint64_t g_fg_prefix_used, g_fg_overlap_capped;
static _Atomic uint64_t g_fg_saved_captures, g_fg_warmups, g_fg_kept_history, g_fg_wait_skips;
static _Atomic uint64_t g_fg_rotations, g_fg_copies;
static dm_fg_draw_wait g_fg_draw_wait; // g_pq_mu
static uint64_t g_fg_draw_calls, g_fg_draw_ns, g_fg_draw_max_ns; // g_pq_mu
static _Atomic uint64_t g_fg_expired, g_fg_incomplete, g_fg_phase_miss, g_fg_drawable_miss;
static _Atomic uint64_t g_fg_before_draw, g_fg_wait_draw, g_fg_cadence_draw, g_fg_encode_draw;
static _Atomic uint64_t g_fg_draw_reused, g_fg_draw_discarded;
static _Atomic int g_fg_hooked;   // the hook was reached: an upscale of the game's was drawn by MetalFX (up_mfx_encode_from -> fg_frame)
static _Atomic uint64_t g_fg_unions, g_fg_union_adjusted, g_fg_union_ns, g_fg_bridged, g_fg_extra_admit;
static _Atomic int g_fg_fallback;
static uint64_t g_fg_reserved_epoch, g_fg_reserved_real_ns; // g_pq_mu; protects pair order before presented callbacks
enum { FG_COST_COMPOSITION, FG_COST_PRESENTATION, FG_COST_COUNT };
static struct { uint64_t end, combined, samples, epoch; NSUInteger iw, ih, ow, oh; dm_fg_probe probe[3]; } g_fg_mfx; // g_pq_mu
static dm_fg_cost g_fg_cost[FG_COST_COUNT]; // g_pq_mu; unmeasured scopes remain zero
static void fg_cost_note(unsigned scope, uint64_t attempt, double start, double end) {
    if (scope>=FG_COST_COUNT || !isfinite(start) || !isfinite(end) || !(start>0 && end>start) || end>(double)UINT64_MAX/1e9) return;
    pthread_mutex_lock(&g_pq_mu);
    dm_fg_cost_record(&g_fg_cost[scope],attempt,(uint64_t)(start*1e9),(uint64_t)(end*1e9));
    pthread_mutex_unlock(&g_pq_mu);
}
static int fg_finish(uint64_t id, dm_fg_outcome outcome) {
    if (!dm_fg_finish_once(&g_fg_attempts[id % 128], id, outcome)) return 0;
    atomic_fetch_add(&g_fg_outcomes[outcome], 1);
    return 1;
}
static void fg_late_at(uint64_t id, _Atomic uint64_t *stage) {
    if (fg_finish(id, DM_FG_REJECTED_LATE)) atomic_fetch_add(stage,1);
}
static void fg_drawable_late(uint64_t id, _Atomic uint64_t *reason) {
    if (!fg_finish(id, DM_FG_REJECTED_LATE)) return;
    atomic_fetch_add(&g_fg_drawable_miss,1);
    atomic_fetch_add(reason,1);
}
uint64_t mtl_generated_frame_count(void) { return atomic_load(&g_fg_presented); }
static _Atomic int g_asc_temporal;
static _Atomic int g_asc_fg_mode = -1;   // -1 unread, 0 off, 1 on
const char *mtl_framegen_status(void) {
    if (atomic_load(&g_asc_fg_mode) < 0) return "Awaiting renderer";
    if (atomic_load(&g_fg_fallback) == 101) return "Inactive: scene or camera mismatch";
    if (!atomic_load(&g_asc_fg_mode)) return "Off or unavailable; see requested setting and log";
    switch (atomic_load(&g_fg_fallback)) {
        case DM_FG_NO_CAPABILITY: return "Inactive: requires a 30 FPS target";
        case DM_FG_NO_CADENCE: return "Inactive: waiting for display timing";
        case DM_FG_NO_BASE_TIMING: case DM_FG_STALE_TIMING: return "Inactive: waiting for completed GPU timing";
        case DM_FG_GPU_BUDGET: return "Inactive: insufficient GPU headroom";
        case DM_FG_QUEUE_BUSY: return "Inactive: presentation queue busy";
        case DM_FG_NO_DEADLINE: case DM_FG_MISSED_DEADLINE: return "Inactive: no timely display opportunity";
        case 100: return "Inactive: HDR composition contract not verified";
        default: return "Eligible; activity requires actual generated presentations";
    }
}
static int asc_fg_on(void); static void fg_cam_note(const float *c); static void fg_depth_note(MTL4RenderPassDescriptor *pd);
static void fg_shown(int gen, double tt, double tin);
static void fg_hdr_note(const char *key, int geometry_ok, int flip);
#elif FG_PART == 1
#include "nvn_framegen_color.h"
#define FG_WIN 3
static _Atomic int g_fg_seen;
static int g_fg_view, g_fg_flip, g_fg_pause = 1;
static int g_fg_upto = 9;   // DM_FRAMEGEN_UPTO=<n>, to split the cost in play: 0 nothing drawn, 1 the three copies, 2 + motion pass, 3 + interpolation, 4 + second upscale, 5 + window picture (not shown), 9 all
static float g_fg_soft;   // the real frame's upscale blends this share of a bilinear picture in (up_mfx_encode's soft); the generated frame's does the same (fg_comp)
static struct {
    id<MTL4FXFrameInterpolator> fi; NSUInteger iw, ih, ow, oh; MTLPixelFormat cvf; int bad;
    id<MTLTexture> c[2], d[2], mv, gen, gen_up, cv0, cv, depth_seen[4], win[FG_WIN];
    uint64_t win_serial[FG_WIN], win_ticket[FG_WIN], win_id[FG_WIN];
    unsigned win_next;
    uint64_t capture_ns, capture_epoch, last_recovery;
    double previous_vp[16];
    dm_fg_slot slot[FG_WIN]; double win_deadline[FG_WIN];
    dm_fg_pair pair, win_pair[FG_WIN];
    uint64_t attempt; double deadline; int reserved_slot;
    id<MTLTexture> match_cv; NSUInteger match_w, match_h;
    float hdr_rows[12]; long hdr_frame; uint64_t hdr_target;
    int hdr_matched, hdr_flip;
    id<MTL4CommandAllocator> walloc[FG_WIN]; id<MTL4CommandBuffer> wcb[FG_WIN]; id<MTLBuffer> wpar[FG_WIN];
    id<MTL4ArgumentTable> margs, wargs; id<MTLRenderPipelineState> mv_pso, comp_pso; MTLPixelFormat comp_fmt; id<MTLFunction> vf, f_mv, f_comp;
    int cur, warm, prev_ok, gen_ready; long last_frame, last_encoded_frame, cam_frame, depth_frame[4]; float cam[96];
    _Atomic uint64_t made, resets, nocam, nodepth, busy;
} FG;
static const char *g_fg_shot_dir; static long g_fg_shot_a = -1, g_fg_shot_b = -1;
static int asc_fg_on(void) {
    if (g_asc_fg_mode >= 0) return g_asc_fg_mode;
    const char *e = getenv("DM_FRAMEGEN"), *x; int v = e && atoi(e) > 0; g_fg_seen = e != NULL;
    if ((x = getenv("DM_FRAMEGEN_VIEW"))) g_fg_view = atoi(x);
    if ((x = getenv("DM_FRAMEGEN_FLIP"))) g_fg_flip = atoi(x);
    if ((x = getenv("DM_FRAMEGEN_PAUSE"))) g_fg_pause = atoi(x);
    if ((x = getenv("DM_FRAMEGEN_UPTO"))) g_fg_upto = atoi(x);
    if ((x = getenv("DM_FRAMEGEN_SHOT"))) { const char *c = strrchr(x, ':'); if (c && sscanf(c + 1, "%ld-%ld", &g_fg_shot_a, &g_fg_shot_b) == 2) g_fg_shot_dir = strndup(x, (size_t)(c - x)); }
    FG.last_frame = FG.last_encoded_frame = -2; FG.cam_frame = -1;
    if (v && !(g_q4 && [MTLFXFrameInterpolatorDescriptor supportsMetal4FX:g_dev])) { MLOG("[RED] frame generation (DM_FRAMEGEN): this GPU has no Metal 4 MetalFX frame interpolator; frames are shown as the game draws them"); v = 0; }
    if (v && (strcmp(DM_GAME_ID, "0400486024DEC000") ||
              !dm_main_build() || strcmp(dm_main_build(), "e0f3ccfaf50065ae4ea01eb5aeb13b1a"))) v = 0;
    if (v && g_dm_present_link) {
        MLOG("frame generation inactive: classic presentation is required");
        v = 0;
    }
    if (v && rec_on()) { MLOG("[RED] frame generation (scratch build): not with DM_NVN_ENC_THREAD=1; frames are shown as the game draws them"); v = 0; }
    if (v) MLOG("frame generation (DM_FRAMEGEN=1, scratch build): the scene before the HUD is interpolated from depth and the camera, upscaled a second time, and the HUD is kept from the real frame; "
                "pause while late %d, view %d, flip %d, stages up to %d", g_fg_pause, g_fg_view, g_fg_flip, g_fg_upto);
    else if (g_fg_seen) MLOG("frame generation %s: the shown-frame statistics are still logged, for comparison",
                              e && atoi(e) > 0 ? "requested On but inactive" : "off (DM_FRAMEGEN=0)");
    const char *aa = getenv("DM_ASC_AA");
    g_asc_temporal = !v && aa && !strcmp(aa,"temporal") && !strcmp(DM_GAME_ID,"0400486024DEC000");
    return g_asc_fg_mode = v;
}
// The camera block as the game binds it (encode_args_): the scene camera's binding has far plane 25000; the environment probe's (far 10000, one cube face a frame) is not taken
static void fg_cam_note(const float *c) {
    if (!asc_fg_on() && !g_asc_temporal) return;
    if (!c) { FG.cam_frame=-1; return; } // the currently bound camera cannot be read safely
    if (isfinite(c[57]) && c[57]>0 && c[57]<=20000.0f) return; // a readable environment-probe camera is not the scene camera
    FG.cam_frame=-1; // a later malformed scene binding must not leave an earlier camera valid this frame
    if (!(c[56]>0 && c[57]>20000.0f && c[57]>c[56] && c[62]>0 && c[70]>0 && c[70]<3.141593f)) return;
    for (int i=12;i<44;i++) if (!isfinite(c[i])) return;
    for (int i=84;i<96;i++) if (!isfinite(c[i])) return;
    if (!isfinite(c[56]) || !isfinite(c[57]) || !isfinite(c[62]) || !isfinite(c[70])) return;
    memcpy(FG.cam,c,sizeof FG.cam); FG.cam_frame=(long)atomic_load(&g_cur_frame);
}
// Each render pass (td_note): the last few D32F depth attachments, newest first. The scene depth is the newest of them that holds the scene being upscaled
// (fg_frame); with dynamic resolution the scene is narrower than a shadow map, so "the last large one" is not it
static void fg_depth_note(MTL4RenderPassDescriptor *pd) {
    if (!pd || (!asc_fg_on() && !g_asc_temporal)) return;
    id<MTLTexture> d = pd.depthAttachment.texture;
    if (!d || d.pixelFormat != MTLPixelFormatDepth32Float || d.textureType != MTLTextureType2D) return;
    long frame=(long)atomic_load(&g_cur_frame);
    if (d==FG.depth_seen[0]) { FG.depth_frame[0]=frame; return; }
    int n = 3; for (int i = 1; i < 4; i++) if (FG.depth_seen[i] == d) { n = i; break; }
    for (int i = n; i > 0; i--) { FG.depth_seen[i] = FG.depth_seen[i - 1]; FG.depth_frame[i]=FG.depth_frame[i-1]; }
    FG.depth_seen[0] = d; FG.depth_frame[0]=frame;
}
static int fg_inv4(const double a_[16], double r[16]) {
    double a[16]; memcpy(a, a_, sizeof a); for (int i = 0; i < 16; i++) r[i] = i % 5 == 0;
    for (int c = 0; c < 4; c++) { int p = c; for (int k = c + 1; k < 4; k++) if (fabs(a[k * 4 + c]) > fabs(a[p * 4 + c])) p = k;
        if (fabs(a[p * 4 + c]) < 1e-12) return 0;
        if (p != c) for (int k = 0; k < 4; k++) { double t = a[c * 4 + k]; a[c * 4 + k] = a[p * 4 + k]; a[p * 4 + k] = t; t = r[c * 4 + k]; r[c * 4 + k] = r[p * 4 + k]; r[p * 4 + k] = t; }
        double s = 1.0 / a[c * 4 + c]; for (int k = 0; k < 4; k++) { a[c * 4 + k] *= s; r[c * 4 + k] *= s; }
        for (int q = 0; q < 4; q++) if (q != c) { double f = a[q * 4 + c]; if (f != 0) for (int k = 0; k < 4; k++) { a[q * 4 + k] -= f * a[c * 4 + k]; r[q * 4 + k] -= f * r[c * 4 + k]; } } }
    return 1;
}
static void fg_mul4(const double a[16], const double b[16], double r[16]) { for (int i = 0; i < 4; i++) for (int j = 0; j < 4; j++) { double s = 0; for (int k = 0; k < 4; k++) s += a[i * 4 + k] * b[k * 4 + j]; r[i * 4 + j] = s; } }
// Capture only the known terminal HDR pass, including the bound canvas and
// immutable matrix of this frame. Unknown postprocessing retains the real picture.
static void fg_hdr_note(const char *key, int geometry_ok, int flip) {
    if (g_asc_fg_mode <= 0 || !FG.match_cv || !R.has_rt || !R.rt.n || !R.rt.color[0]) return;
    uint64_t target = R.rt.color[0]->serial;
    if (strncmp(key, "a4200b53be47212c", 16)) {
        if (FG.hdr_matched && target == FG.hdr_target) FG.hdr_matched = 0;
        return;
    }
    FG.hdr_matched = 0;
    if (!geometry_ok) return;
    if (g_pass.cfmt[0] != MTLPixelFormatRGB10A2Unorm || R.rt.n != 1 ||
        (S.color.blend_en & 1u) || S.color.logic_op != NVN_LOGIC_OP_COPY) return;
    int tid = (int)(tex_slot_h(S.tex[1], S.img[1], 0) & 0xfffff);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> sampled = tid > 0 && tid < g_ntreg && g_treg[tid].ok ? tex_by_id(tid) : nil;
    int sid = (int)(S.tex[1][0] >> 20);
    int sampler_ok = sid > 0 && sid < g_nsreg && g_sreg_ok[sid];
    samp_par sampler = sampler_ok ? g_sreg[sid] : (samp_par){0};
    os_unfair_lock_unlock(&g_rmu);
    if (!sampler_ok || sampler.cmp_mode || sampler.reduction ||
        (sampled.mipmapLevelCount > 1 && sampler.minf >= 2 && (sampler.lod_min != 0 || sampler.lod_max != 0))) return;
    id<MTLTexture> base = sampled.parentTexture ?: sampled, canvas = FG.match_cv.parentTexture ?: FG.match_cv;
    if (!sampled || base != canvas || sampled.width != FG.match_w || sampled.height != FG.match_h ||
        sampled.parentRelativeLevel != FG.match_cv.parentRelativeLevel || sampled.parentRelativeSlice != FG.match_cv.parentRelativeSlice ||
        sampled.pixelFormat != FG.match_cv.pixelFormat) return;
    if (!S.has_vp && (g_pass.tw != FG.match_w || g_pass.th != FG.match_h)) return;
    MTLTextureSwizzleChannels swz = sampled.swizzle;
    if (swz.red != MTLTextureSwizzleRed || swz.green != MTLTextureSwizzleGreen || swz.blue != MTLTextureSwizzleBlue) return;
    if (S.has_vp && (S.vp[0][0] != 0 || S.vp[0][1] != 0 || S.vp[0][2] != FG.match_w || S.vp[0][3] != FG.match_h)) return;
    if (R.has_sc && (R.sc.x != 0 || R.sc.y != 0 || R.sc.w != FG.match_w || R.sc.h != FG.match_h)) return;
    float rows[12] = {0};
    for (int r = 0; r < 3; r++) for (int c = 0; c < 3; c++)
        if (!ubo_float(1, ((18+r) << 2) | c, &rows[4*r+c]) || !isfinite(rows[4*r+c])) return;
    memcpy(FG.hdr_rows, rows, sizeof rows); FG.hdr_frame = (long)atomic_load(&g_cur_frame);
    FG.hdr_target = target; FG.hdr_matched = 1; FG.hdr_flip = flip;
    static int once; if (!once++) MLOG("frame generation: matched native HDR terminal a4200b53be47212c, canvas %lux%lu, exact guest matrix + PQ; no additional tone map",
                                     (unsigned long)FG.match_w, (unsigned long)FG.match_h);
}
static NSString *const FG_MSL = @"#include <metal_stdlib>\nusing namespace metal;\n"
    "struct V { float4 p [[position]]; };\n"
    "vertex V fg_vs(uint id [[vertex_id]]) { float2 uv = float2((id << 1) & 2, id & 2); V o; o.p = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); return o; }\n"
    "struct MP { float4x4 reproj; float2 size; float2 inv_size; };\n"
    "static float vz(float d) { return 1.0 / max(1.0 - d, 1e-7); }\n"
    // Motion in pixels toward the previous position: this pixel's depth reprojected through the previous view-projection; zero where the previous depth there disagrees (a moving
    // object, or a disocclusion): the test of MacNativeGames' mfx_mv (MIT), as the offline test used it
    "fragment float4 fg_mv(V in [[stage_in]], depth2d<float> d [[texture(0)]], depth2d<float> pd [[texture(1)]], constant MP *p [[buffer(0)]]) {\n"
    "  uint2 g = uint2(in.p.xy); float2 uv = (float2(g) + 0.5) * p->inv_size; float d0 = d.read(g); float2 m = 0.0; int still = -1;\n"
    "  float4 c = p->reproj * float4(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0, d0 * 2.0 - 1.0, 1.0);\n"
    "  if (c.w > 1e-7) { float2 n = c.xy / c.w; float2 prev = float2(n.x * 0.5 + 0.5, 0.5 - 0.5 * n.y); m = (prev - uv) * p->size; int2 qq = int2(floor(prev * p->size));\n"
    "    if (d0 < 1.0 && all(qq >= int2(1)) && all(qq < int2(p->size) - int2(1))) { float ze = vz(c.z / c.w * 0.5 + 0.5), zmin = 3.4e38, zmax = 0.0; bool nr = false;\n"
    "      for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) { float z = vz(pd.read(uint2(qq + int2(x, y)))); zmin = min(zmin, z); zmax = max(zmax, z); nr = nr || fabs(z - ze) <= ze * 0.01; }\n"
    "      still = (zmax <= zmin * 1.05 ? (ze >= zmin * 0.99 && ze <= zmax * 1.01) : nr) ? 1 : 0; } }\n"
    "  if (still == 0) m = 0.0; if (any(isnan(m)) || any(isinf(m))) m = 0.0; return float4(m, 0.0, 0.0); }\n"
    FG_HDR_COLOR_MSL
    "struct CP { int2 org; int2 csize; int flip; int view; int encode; float soft; float4 hdr_rows[3]; };\n"
    "static float3 oetf(float3 c) { c = saturate(c); return mix(12.92 * c, 1.055 * pow(c, float3(1.0 / 2.4)) - 0.055, step(float3(0.0031308), c)); }\n"
    // The generated frame's window picture: win = the real frame's window texture (encoded bytes), gen = the generated scene upscaled (linear), cv = the canvas now (with the HUD),
    // cv0 = the canvas right after the real frame's upscale. A canvas pixel that changed is HUD: it keeps the real frame's picture. Any other takes the real picture plus the
    // difference between the generated and the real scene, both encoded, so a still scene comes out exactly as the real frame whatever the game's last pass does to the colour
    "fragment float4 fg_comp(V in [[stage_in]], texture2d<float> win [[texture(0)]], texture2d<float> gen [[texture(1)]], texture2d<float> cv [[texture(2)]], texture2d<float> cv0 [[texture(3)]], texture2d<float> gs [[texture(4)]], constant CP *p [[buffer(0)]]) {\n"
    "  uint2 g = uint2(in.p.xy); float4 w = win.read(g); int2 q = int2(g) - p->org; if (p->flip != 0) q.y = p->csize.y - 1 - q.y;\n"
    "  if (any(q < int2(0)) || any(q >= p->csize)) return w;\n"
    "  float3 a = cv.read(uint2(q)).rgb; float3 b = cv0.read(uint2(q)).rgb; bool hud = any(a != b);\n"
    "  if (p->view == 2 && hud) return float4(1.0, 0.0, 1.0, 1.0);\n"
    "  if (hud && p->view != 1) return w;\n"
    // soft: the share of a bilinear picture of the scaler's own input in the real frame's upscale (the profile's upscaler_sharpness, seedds/nxnative#2366): the generated
    // scene (gs, before its upscale) is blended in the same way, or generated frames would be crisper than real ones
    "  float3 c = gen.read(uint2(q)).rgb;\n"
    "  if (p->soft > 0.0) { constexpr sampler ls(coord::normalized, address::clamp_to_edge, filter::linear); c = mix(c, gs.sample(ls, (float2(q) + 0.5) / float2(p->csize)).rgb, p->soft); }\n"
    "  if (p->encode == 2) { if (all(c == b)) return w; return float4(fghdr_encode(c, p->hdr_rows), w.a); }\n"
    "  if (p->encode == 0) return float4(c, w.a);\n"
    "  if (p->view == 1) return float4(oetf(c), w.a);\n"
    "  return float4(saturate(w.rgb + oetf(c) - oetf(b)), w.a); }\n";
static id<MTLRenderPipelineState> asc_mid_pso;
static id<MTL4ArgumentTable> asc_mid_args;
static int fg_pipes(void) {
    static int st; if (st) return st > 0;
    st = -1; NSError *e = nil; uint64_t t0 = now_ns();
    MTLCompileOptions *options = [MTLCompileOptions new]; options.mathMode = MTLMathModeSafe;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:FG_MSL options:options error:&e];
    if (!lib) { MLOG("[RED] frame generation: its shaders do not compile: %s", e.localizedDescription.UTF8String); return 0; }
    FG.vf = [lib newFunctionWithName:@"fg_vs"]; FG.f_mv = [lib newFunctionWithName:@"fg_mv"]; FG.f_comp = [lib newFunctionWithName:@"fg_comp"];
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; pd.vertexFunction = FG.vf; pd.fragmentFunction = FG.f_mv; pd.colorAttachments[0].pixelFormat = MTLPixelFormatRG16Float;
    FG.mv_pso = FG.vf && FG.f_mv ? [g_dev newRenderPipelineStateWithDescriptor:pd error:&e] : nil;
    MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 5; ad.maxBufferBindCount = 1;
    FG.margs = rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]); FG.wargs = [g_dev newArgumentTableWithDescriptor:ad error:&e];
    if (!FG.mv_pso || !FG.f_comp || !FG.margs || !FG.wargs) { MLOG("[RED] frame generation: no pipeline or argument table: %s", e.localizedDescription.UTF8String); return 0; }
    const char *method = getenv("DM_FG_METHOD");
    if (method && (!strcmp(method,"project") || (!strcmp(method,"auto") && !front_hdr_active()))) {
        NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\nfragment float4 asc_mid(float4 xy [[position]], texture2d<float> now [[texture(0)]],\n texture2d<float> old [[texture(1)]], texture2d<float> motion [[texture(2)]]) {\n constexpr sampler linearEdge(coord::pixel, filter::linear, address::clamp_to_edge);\n float2 x=xy.xy, end=float2(now.get_width(),now.get_height())-0.5f;\n float4 real=now.read(uint2(x));\n float2 v=motion.read(uint2(x)).xy;\n if (!all(isfinite(v)) || dot(v,v)<0.04f || dot(v,v)>9216.f) return real;\n // Backward motion points from this frame to the previous one. Refine\n // the inverse midpoint once, rejecting inconsistent silhouettes.\n float2 q=x-v*0.5f;\n if (any(q<0.5f)||any(q>end)) return real;\n float2 u=motion.sample(linearEdge,q).xy;\n if (!all(isfinite(u))) return real;\n float residual=length(u-v);\n float2 a=x-u*0.5f,b=x+u*0.5f;\n if (residual>=2.0f||any(min(a,b)<0.5f)||any(max(a,b)>end)) return real;\n float4 ca=now.sample(linearEdge,a),cb=old.sample(linearEdge,b);\n float3 delta=abs(ca.rgb-cb.rgb)/(0.15f+abs(ca.rgb)+abs(cb.rgb));\n float trust=(1.f-smoothstep(0.04f,0.24f,max(delta.r,max(delta.g,delta.b))))*\n             (1.f-smoothstep(0.3f,2.f,residual));\n if (!isfinite(trust)||trust<=0.f) return real;\n return float4(mix(real.rgb,0.5f*(ca.rgb+cb.rgb),trust),real.a);\n}\n";
        id<MTLLibrary> mid = [g_dev newLibraryWithSource:src options:options error:&e];
        pd.fragmentFunction = [mid newFunctionWithName:@"asc_mid"];
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA16Float;
        asc_mid_args = [g_dev newArgumentTableWithDescriptor:ad error:&e];
        if (asc_mid_args && pd.fragmentFunction)
            asc_mid_pso = [g_dev newRenderPipelineStateWithDescriptor:pd error:&e];
        MLOG("Ascension midpoint: %s", asc_mid_pso ? "motion projection" : "MetalFX fallback");
    }
    MLOG("frame generation: shaders compiled in %.1f ms", (now_ns() - t0) / 1e6);
    st = 1; return 1;
}
static id<MTLTexture> fg_tex(MTLPixelFormat f, NSUInteger w, NSUInteger h, MTLTextureUsage u, NSString *label) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:w height:h mipmapped:NO]; td.storageMode = MTLStorageModePrivate; td.usage = u;
    id<MTLTexture> t = [g_dev newTextureWithDescriptor:td]; if (t) { t.label = label; res_add(t); } return t;
}
// The interpolator and its textures for a scene of iw x ih upscaled to ow x oh (made again when a size changes: dynamic resolution)
static int fg_setup(NSUInteger iw, NSUInteger ih, NSUInteger ow, NSUInteger oh, MTLPixelFormat cvf, id<MTL4FXSpatialScaler> sc) {
    if (FG.iw == iw && FG.ih == ih && FG.ow == ow && FG.oh == oh && FG.cvf == cvf) return !FG.bad;
    id<MTLTexture> old[] = {FG.c[0], FG.c[1], FG.d[0], FG.d[1], FG.mv, FG.gen, FG.gen_up, FG.cv0};
    // A slot may still be read by a recorded or in-flight scaler/interpolator.
    // As in up_mfx_scaler_for, retire residency and ownership together at the fence.
    for (unsigned i = 0; i < sizeof old / sizeof *old; i++) if (old[i]) defer_obj_release(old[i]);
    if (FG.fi) defer_obj_release(FG.fi);
    FG.c[0] = FG.c[1] = FG.d[0] = FG.d[1] = FG.mv = FG.gen = FG.gen_up = FG.cv0 = nil; FG.fi = nil;
    FG.iw = iw; FG.ih = ih; FG.ow = ow; FG.oh = oh; FG.cvf = cvf; FG.bad = 1; FG.warm = 0; FG.prev_ok = 0; FG.gen_ready = 0; FG.last_frame = FG.last_encoded_frame = -2;
    NSError *err = nil; uint64_t t0 = now_ns();
    if (!g_fx_comp) g_fx_comp = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
    MTLFXFrameInterpolatorDescriptor *d = [MTLFXFrameInterpolatorDescriptor new];
    d.colorTextureFormat = MTLPixelFormatRGBA16Float; d.outputTextureFormat = MTLPixelFormatRGBA16Float; d.depthTextureFormat = MTLPixelFormatDepth32Float; d.motionTextureFormat = MTLPixelFormatRG16Float;
    d.inputWidth = iw; d.inputHeight = ih; d.outputWidth = iw; d.outputHeight = ih;
    id<MTL4FXFrameInterpolator> fi = g_fx_comp ? [d newFrameInterpolatorWithDevice:g_dev compiler:g_fx_comp] : nil;
    if (!fi) { MLOG("[RED] frame generation: MetalFX makes no frame interpolator for %lux%lu RGBA16Float; frames are shown as the game draws them", (unsigned long)iw, (unsigned long)ih); return 0; }
    MTLTextureUsage rd = MTLTextureUsageShaderRead;
    MTLTextureUsage colorUsage = fi.colorTextureUsage | sc.colorTextureUsage | MTLTextureUsageRenderTarget | rd;
    for (int i = 0; i < 2; i++) {
        FG.c[i] = fg_tex(MTLPixelFormatRGBA16Float, iw, ih, colorUsage, @"framegen colour");
        if (!FG.c[i]) FG.c[i] = fg_tex(MTLPixelFormatRGBA16Float, iw, ih, fi.colorTextureUsage | rd, @"framegen colour (copy)");
        FG.d[i] = fg_tex(MTLPixelFormatDepth32Float, iw, ih, fi.depthTextureUsage | rd, @"framegen depth");
    }
    FG.mv = fg_tex(MTLPixelFormatRG16Float, iw, ih, fi.motionTextureUsage | MTLTextureUsageRenderTarget | rd, @"framegen motion");
    FG.gen = fg_tex(MTLPixelFormatRGBA16Float, iw, ih, fi.outputTextureUsage | sc.colorTextureUsage | rd | (asc_mid_pso ? MTLTextureUsageRenderTarget : 0), @"framegen generated scene");
    FG.gen_up = fg_tex(MTLPixelFormatRGBA16Float, ow, oh, sc.outputTextureUsage | rd, @"framegen generated scene, upscaled");
    FG.cv0 = fg_tex(cvf, ow, oh, rd, @"framegen canvas before the HUD");
    res_commit();
    if (!FG.c[0] || !FG.c[1] || !FG.d[0] || !FG.d[1] || !FG.mv || !FG.gen || !FG.gen_up || !FG.cv0) { MLOG("[RED] frame generation: a texture could not be made; frames are shown as the game draws them"); return 0; }
    FG.fi = fi; FG.bad = 0;
    MLOG("frame generation: MetalFX frame interpolator %lux%lu RGBA16Float, generated scene upscaled to %lux%lu (canvas format %lu), made in %.1f ms; about %.0f MB of textures",
         (unsigned long)iw, (unsigned long)ih, (unsigned long)ow, (unsigned long)oh, (unsigned long)cvf, (now_ns() - t0) / 1e6, (iw * ih * (8 * 3 + 4 * 3) + ow * oh * (8 + 4)) / 1048576.0);
    return 1;
}
static void fg_barrier(void) {
    // Interpolation and scaling open their own encoders. An empty encoder
    // between them cannot carry a dependency. Use the same one-word blit
    // as the real scene scaler, including its consumer barrier bookkeeping.
    mfx_order(g_cb, nil, MTLOriginMake(0, 0, 0), MTLSizeMake(0, 0, 0), nil);
}
// Sample the existing MetalFX command stream without splitting it or
// introducing a GPU wait. Only resolve and reuse a heap after positive
// retirement of its tagged frame.
static id<MTL4CounterHeap> g_fg_phase_heap;
static uint64_t g_fg_phase_epoch, g_fg_phase_pending, g_fg_phase_next, g_fg_phase_last_ns;
static NSUInteger g_fg_phase_iw, g_fg_phase_ih, g_fg_phase_ow, g_fg_phase_oh;
static id<MTL4CounterHeap> fg_phase_begin(uint64_t frame, uint64_t attempt, uint64_t now) {
    if (!frame || g_fg_phase_pending || !dm_fg_sample_due(attempt,g_fg_phase_next,now,g_fg_phase_last_ns) || rec_on()) return nil;
    if (!g_fg_phase_heap) {
        MTL4CounterHeapDescriptor *hd = [MTL4CounterHeapDescriptor new];
        hd.type = MTL4CounterHeapTypeTimestamp; hd.count = 2;
        NSError *err = nil;
        g_fg_phase_heap = [g_dev newCounterHeapWithDescriptor:hd error:&err];
        if (!g_fg_phase_heap) { g_fg_phase_next = UINT64_MAX; return nil; }
    }
    [g_fg_phase_heap invalidateCounterRange:NSMakeRange(0,2)];
    g_fg_phase_epoch = g_fg_phase[frame % 128].epoch;
    g_fg_phase_pending = frame;
    g_fg_phase_iw=FG.iw; g_fg_phase_ih=FG.ih; g_fg_phase_ow=FG.ow; g_fg_phase_oh=FG.oh;
    g_fg_phase_last_ns = now;
    g_fg_phase_next = attempt + 16;
    return g_fg_phase_heap;
}
static void fg_phase_poll(uint64_t frame) {
    uint64_t end = 0;
    if (!g_fg_phase_pending || frame <= g_fg_phase_pending) return;
    int done = mtl_gpu_done(g_fg_phase_pending, &end);
    if (!done) return;
    if (done < 0) {
        // An extended suspension can wrap the tag ring. Never resolve or
        // reuse an unconfirmed heap. Retire it on the ordered queue.
        if (frame - g_fg_phase_pending < GRING) return;
        defer_obj_release(g_fg_phase_heap);
        g_fg_phase_heap = nil;
        g_fg_phase_pending = 0;
        return;
    }
    g_fg_phase_pending = 0;
    NSData *d = [g_fg_phase_heap resolveCounterRange:NSMakeRange(0,2)];
    const MTL4TimestampHeapEntry *t = d.bytes;
    uint64_t combined;
    if (!end || !t || d.length < 2*sizeof *t ||
        !dm_fg_phase_ns(t[0].timestamp,t[1].timestamp,
                        [g_dev queryTimestampFrequency],&combined)) return;
    pthread_mutex_lock(&g_pq_mu);
    if (g_fg_mfx.epoch != g_fg_phase_epoch || end <= g_fg_mfx.end ||
        g_fg_mfx.iw!=g_fg_phase_iw || g_fg_mfx.ih!=g_fg_phase_ih ||
        g_fg_mfx.ow!=g_fg_phase_ow || g_fg_mfx.oh!=g_fg_phase_oh) {
        memset(g_fg_mfx.probe,0,sizeof g_fg_mfx.probe);
    }
    g_fg_mfx.epoch=g_fg_phase_epoch;
    g_fg_mfx.probe[2]=g_fg_mfx.probe[1];
    g_fg_mfx.probe[1]=g_fg_mfx.probe[0];
    g_fg_mfx.probe[0]=(dm_fg_probe){end,combined};
    g_fg_mfx.end=end; g_fg_mfx.combined=combined; g_fg_mfx.samples++;
    g_fg_mfx.iw=g_fg_phase_iw; g_fg_mfx.ih=g_fg_phase_ih; g_fg_mfx.ow=g_fg_phase_ow; g_fg_mfx.oh=g_fg_phase_oh;
    pthread_mutex_unlock(&g_pq_mu);
}

// The real upscale and its blend have already captured color. Keep that exact
// private texture for interpolation and give the scaler the older history slot
// for its next full overwrite. The previous scene stays untouched. All three
// textures remain resident on the game queue; the next write uses enc_r_begin's
// queue barrier. Presentation reads the generated output, never these slots.
static int fg_rotate_color(id<MTLTexture> __strong *scratch, id<MTLTexture> color,
                           id<MTLTexture> __strong *slot, id<MTLTexture> previous, MTLTextureUsage usage) {
    if (!scratch || *scratch != color || !color || color == previous) return 0;
    id<MTLTexture> spare = *slot;
    if (!spare || spare == previous || spare == color ||
        color.pixelFormat != MTLPixelFormatRGBA16Float || spare.pixelFormat != color.pixelFormat ||
        color.width != spare.width || color.height != spare.height ||
        color.storageMode != MTLStorageModePrivate || spare.storageMode != MTLStorageModePrivate ||
        (color.usage & usage) != usage || (spare.usage & usage) != usage) return 0;
    *slot = color;
    *scratch = spare;
    return 1;
}
// After the game's upscale of this frame (up_mfx_encode): color = the scene, linear RGBA16F (the scaler's input), out = the canvas the upscaled scene was just drawn into
static void fg_frame(id<MTL4FXSpatialScaler> sc, id<MTLTexture> color, id<MTLTexture> out, const NVNcopyRegion *orr, NSUInteger cw, NSUInteger ch,
                     id<MTLTexture> __strong *scratch) {
    if (!asc_fg_on()) return;
    if (FG.gen_ready) { fg_finish(FG.attempt, DM_FG_REJECTED_UNAVAILABLE); FG.gen_ready = 0; }
    if (dm_focus_now() != 1) { FG.prev_ok = FG.warm = 0; return; }
    FG.hdr_matched = 0;
    atomic_store(&g_fg_hooked, 1);
    long f = (long)atomic_load(&g_cur_frame); NSUInteger ow = (NSUInteger)orr->width, oh = (NSUInteger)orr->height;
    uint64_t shape = atomic_load(&g_screen_shape);
    float cameraAspect = FG.cam[62], vertical = FG.cam[70];
    int expanded = shape && !dm_fg_camera_shape_verified((uint32_t)shape, shape >> 32);
    int compatible = expanded
        ? FG.cam_frame == f && dm_fg_expanded_camera(shape, cw, ch, ow, oh,
              FG.cam[28], FG.cam[33], &cameraAspect, &vertical)
        : dm_fg_camera_shape_verified(cw, ch) && dm_fg_camera_shape_verified(ow, oh);
    if (!compatible) {
        FG.prev_ok = FG.gen_ready = FG.warm = 0;
        FG.last_frame = FG.last_encoded_frame = -2;
        atomic_store(&g_fg_fallback, 101);
        static int once; if (!once++) MLOG("frame generation inactive: camera or scene does not match display layout; genuine frame retained");
        return;
    }
    if (orr->xoffset || orr->yoffset || ow != out.width || oh != out.height || cw != color.width || ch != color.height) {
        static int once; if (!once++) MLOG("[RED] frame generation: the upscale is not whole textures (%lux%lu of %lux%lu into %lux%lu of %lux%lu); frames are shown as the game draws them",
                                           (unsigned long)cw, (unsigned long)ch, (unsigned long)color.width, (unsigned long)color.height, (unsigned long)ow, (unsigned long)oh, (unsigned long)out.width, (unsigned long)out.height);
        return; }
    FG.match_cv = out; FG.match_w = ow; FG.match_h = oh;
    // Not in the first 300 upscaled frames: its shaders and the interpolator are made at first use, and making them under the boot's compile load is what framegen-stage1-v4
    // blames a crash in the shader compiler's cache on (a base M5). A stopgap as that patch's: the pipelines belong in the prebuilt set if this goes further
    { static int seen; if (seen < 300) { seen++; return; } }
    // Prefer the last completed frame. Use f-2 when f-1 is still in
    // flight, without crediting any unobserved progress in the queue.
    fg_phase_poll((uint64_t)f);
    double tick = 0, refresh = 0;
    uint64_t epoch=0;
    int cadence = front_framegen_timing_epoch(&tick, &refresh, &epoch);
    uint64_t sf = f > 1 ? (uint64_t)f - 1 : 0;
    uint64_t gs = 0, ge = 0, frontier = 0;
    if (sf && !mtl_gpu_span(sf,&gs,&ge)) sf--;
    double gpu = mtl_gpu_ms(sf);
    uint64_t bound = gpu > 0 && mtl_gpu_span(sf,&gs,&ge)
        ? dm_fg_gpu_bound((uint64_t)(gpu*1e6),gs,ge) : 0;
    uint64_t prior_bound = bound;
    // A recent completed frame is the only source of sustained GPU credit.
    // Keep f-2 on the conservative path if the previous frame is pending.
    if (bound && sf+1 == (uint64_t)f && cadence && epoch && g_fg_phase[sf%128].frame == sf &&
        g_fg_phase[sf%128].epoch == epoch) {
        uint64_t covered = mtl_gpu_union_ns(sf);
        if (covered) {
            atomic_fetch_add(&g_fg_unions,1);
            bound = dm_fg_union_bound(bound,covered);
            if (bound < prior_bound) {
                atomic_fetch_add(&g_fg_union_adjusted,1);
                atomic_fetch_add(&g_fg_union_ns,prior_bound-bound);
            }
        }
    }
    // Only completed, tagged work that precedes *both* upscale hooks
    // counts. A pending command buffer gives no partial credit.
    uint64_t prefix = mtl_gpu_completed_prefix((uint64_t)f,&frontier);
    uint64_t now = (uint64_t)(CACurrentMediaTime()*1e9);
    if (frontier > now || sf+1 != (uint64_t)f) prefix = 0;
    unsigned idx = (unsigned)sf % 128;
    int matched = sf && g_fg_phase[idx].frame == sf && g_fg_phase[idx].epoch == epoch;
    int generated = matched && g_fg_phase[idx].generated;
    unsigned here = (unsigned)f % 128;
    g_fg_phase[here].frame = (uint64_t)f; g_fg_phase[here].epoch = epoch;
    g_fg_phase[here].prefix = prefix;
    g_fg_phase[here].generated = g_fg_phase[here].scaled = 0;
    double period = 1.0 / 30.0;
    double deadline = 0;
    dm_fg_cadence observed={epoch,tick>0?(uint64_t)(tick*1e9):0,refresh>0?(uint64_t)(refresh*1e9):0};
    dm_fg_pair pair={0};
    uint64_t previous_real=atomic_load(&g_fg_present_ns);
    pthread_mutex_lock(&g_pq_mu);
    int draw_paused = dm_fg_draw_paused(&g_fg_draw_wait,epoch,now);
    if (g_fg_reserved_epoch==epoch && g_fg_reserved_real_ns>previous_real) previous_real=g_fg_reserved_real_ns;
    // Composition and display are separate commits outside the game
    // tags. Reserve them even on a sample containing MetalFX. Respect
    // the measured full-resolution cost when no current samples exist.
    const uint64_t max_age = 1000000000;
    uint64_t tail = 0;
    for (int n=0;n<FG_COST_COUNT;n++)
        tail += dm_fg_cost_fresh(&g_fg_cost[n],now,max_age) ? g_fg_cost[n].duration_ns : 750000;
    int same = epoch && g_fg_mfx.epoch == epoch &&
                 g_fg_mfx.iw == cw && g_fg_mfx.ih == ch && g_fg_mfx.ow == ow && g_fg_mfx.oh == oh;
    // A timestamp waits for earlier work but later work can overlap it.
    // Only use the combined interval. A sample from an unscaled warmup
    // still needs a separate budget for the missing spatial upscale.
    uint64_t scale = 1250000;
    int bridged = 0;
    uint64_t fallback = cw*ch >= 1920*1080 ? 11500000 : 8000000;
    uint64_t reserve = dm_fg_reserve_ns(same ? g_fg_mfx.probe : NULL,now,fallback,&bridged);
    if (bridged && !generated) atomic_fetch_add(&g_fg_bridged,1);
    pthread_mutex_unlock(&g_pq_mu);
    // Warmup encodes deliberately skip the unused secondary upscale.
    uint64_t extra = generated ? (g_fg_phase[idx].scaled ? 0 : scale) : reserve;
    uint64_t total = bound + extra + tail;
    uint64_t credit = dm_fg_phase_credit(matched ? g_fg_phase[idx].prefix : 0,
                                         prefix,total,reserve+tail);
    if (credit) atomic_fetch_add(&g_fg_prefix_used,1);
    if (bound && gpu*1e6 > bound+1000) atomic_fetch_add(&g_fg_overlap_capped,1);
    uint64_t ready = 0;
    dm_fg_remaining_ready(now,credit ? frontier : now,total-credit,bound != 0,&ready);
    cadence = cadence && dm_fg_pair_plan(&observed,now,now + (uint64_t)(period*1e9),
                                         previous_real,(uint64_t)(period*1e9),500000,&pair);
    if (cadence) deadline=pair.generated_ns/1e9;
    dm_fg_admission admission = {
        .now_ns=now, .target_period_ns=(uint64_t)(period * 1e9),
        .display_interval_ns=(uint64_t)(refresh * 1e9), .cadence_tolerance_ns=500000,
        .sample_end_ns=bound ? ge : 0, .max_sample_age_ns=250000000,
        .sample_total_ns=bound, .additional_gpu_ns=generated ? 0 : extra,
        .excluded_gpu_ns=tail + (generated ? extra : 0),
        .sample_has_generation=generated, .sample_is_same_generated_path=generated,
        .predicted_ready_ns=ready,
        .deadline_ns=dm_fg_work_deadline(pair.generated_ns,now,(uint64_t)(period*1e9),FG.warm),
        .queued_real_frames=(unsigned)atomic_load(&g_fg_queue_depth), .max_queued_real_frames=1,
        // nvn_game_fps() may return 60 for recovery vsyncs at a real 30
        // FPS cap. Use the host cap published by present_period instead.
        .capable=dm_fg_base_eligible(mtl_present_cap_fps()), .cadence_valid=cadence, .deadline_valid=cadence,
    };
    dm_fg_admission_reason reason = dm_fg_admit(&admission);
    if (draw_paused && reason == DM_FG_ADMIT) {
        reason = DM_FG_QUEUE_BUSY;
        atomic_fetch_add(&g_fg_wait_skips,1);
    }
    // Both recovery paths share the same eight-frame cooldown and require
    // a contiguous, measured previous encode. Only a genuinely displayed
    // sequence may use a hidden interpolation to keep history continuous.
    int recovery = !draw_paused && !asc_mid_pso && g_fg_upto >= 5 && sf+1 == (uint64_t)f &&
        FG.prev_ok && FG.last_frame == f-1 && FG.last_encoded_frame == f-1 &&
        FG.iw == cw && FG.ih == ch && FG.ow == ow && FG.oh == oh && FG.cvf == out.pixelFormat &&
        dm_fg_capture_contiguous(FG.capture_ns,now,FG.capture_epoch,epoch) &&
        dm_fg_capture_only(&admission,reason,(uint64_t)f,FG.last_recovery,FG.warm);
    int keep_history = recovery && dm_fg_keep_history(&admission,recovery,g_fg_phase[idx].scaled,
        FG.warm,FG.attempt,atomic_load(&g_fg_attempts[FG.attempt % 128]),
        atomic_load(&g_fg_attempts[(FG.attempt-1) % 128]));
    // Reserve a composition slot before paying the interpolation cost. Its
    // allocator is protected by actual producer/reader completion, not real-frame tickets.
    int k = -1;
    if (reason == DM_FG_ADMIT) {
        pthread_mutex_lock(&g_pq_mu);
        k = dm_fg_find_slot(FG.slot, FG_WIN, FG.win_next);
        pthread_mutex_unlock(&g_pq_mu);
        if (k < 0) { FG.busy++; reason = DM_FG_QUEUE_BUSY; }
    }
    if (reason == DM_FG_ADMIT && prior_bound + (bridged && !generated ? fallback : extra) + tail > admission.target_period_ns)
        atomic_fetch_add(&g_fg_extra_admit,1);
    atomic_fetch_add(&g_fg_decisions[reason], 1);
    if (reason != DM_FG_ADMIT) {
        atomic_store(&g_fg_fallback, reason);
        if (!keep_history) FG.prev_ok = FG.gen_ready = FG.warm = 0;
        uint64_t skipped = atomic_fetch_add(&g_fg_budget_skips, 1) + 1;
        if (skipped == 1 || skipped % 300 == 0)
            MLOG("frame generation: %llu early skips, reason %d, %s, cap %d, pacing %d, observed refresh %.3f ms, GPU sample %.2f ms (%s), extra estimate %.2f ms, bounded GPU %.2f ms, prefix credit %.2f ms, display tail %.2f ms",
                 (unsigned long long)skipped, atomic_load(&g_fg_fallback), mtl_framegen_status(),
                 mtl_present_cap_fps(), mtl_fps_target(), refresh * 1000, gpu,
                 generated ? "includes generation" : "baseline", extra/1e6, bound/1e6, credit/1e6, tail/1e6);
        if (!recovery) return;
    } else {
        atomic_store(&g_fg_fallback, 0); FG.deadline = deadline; FG.reserved_slot = k; FG.pair=pair;
    }
    if (!fg_pipes() || !fg_setup(cw, ch, ow, oh, out.pixelFormat, sc)) return;
    if (g_fg_upto < 1) return;
    id<MTLTexture> dep = nil;   // the newest recent depth attachment of exactly the scene's size (devMlGUE, seedds/nxnative#2279: with dynamic resolution the scene is 953x536 or 854x480 and the last large one is a shadow map)
    for (int i = 0; i < 4 && !dep; i++) { id<MTLTexture> d = FG.depth_seen[i]; if (d && FG.depth_frame[i]==f && d.width == cw && d.height == ch) dep = d; }
    int have_d = dep != nil, have_cam = FG.cam_frame == f, cur = FG.cur, prev = cur ^ 1;
    if (!have_d) FG.nodepth++; if (!have_cam) FG.nocam++;
    { static NSUInteger lw, lh, ldw; static int n; NSUInteger dw = dep ? dep.width : 0;
      if ((lw != cw || lh != ch || ldw != dw) && n < 40) { n++; lw = cw; lh = ch; ldw = dw; char b[96] = ""; int k = 0;
          for (int i = 0; i < 4; i++) if (FG.depth_seen[i]) k += snprintf(b + k, sizeof b - k, " %lux%lu", (unsigned long)FG.depth_seen[i].width, (unsigned long)FG.depth_seen[i].height);
          MLOG("frame generation: scene %lux%lu, depth used %lux%lu, recent depth attachments:%s", (unsigned long)cw, (unsigned long)ch, (unsigned long)dw, (unsigned long)(dep ? dep.height : 0), b); } }
    // No valid pair can use an incomplete capture. Do not copy a full scene
    // or HUD canvas on those frames. Match the temporal path's gap guard.
    if (!have_cam || !have_d) { FG.prev_ok = FG.warm = 0; return; }
    double vp[16], inv[16], m[16];
    for (int i = 0; i < 16; i++) vp[i] = FG.cam[12+i];
    if (!fg_inv4(vp, inv)) { FG.prev_ok = FG.warm = 0; return; }
    int ok = FG.prev_ok && FG.last_frame == f - 1 &&
             dm_fg_capture_contiguous(FG.capture_ns, now, FG.capture_epoch, epoch);
    if (ok) {
        // Use the projection associated with the previous colour, including
        // zoom changes, just as the temporal AA path does.
        fg_mul4(FG.previous_vp, inv, m);
        for (int i = 0; i < 16; i++) if (!isfinite((float)m[i])) ok = 0;
    }
    memcpy(FG.previous_vp, vp, sizeof vp);
    FG.capture_ns = now; FG.capture_epoch = epoch;
    MTLOrigin o0 = MTLOriginMake(0, 0, 0);
    id<MTL4ComputeCommandEncoder> b = blit();
    MTLTextureUsage usage = FG.fi.colorTextureUsage | sc.colorTextureUsage | MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    int rotated = fg_rotate_color(scratch, color, &FG.c[cur], FG.c[prev], usage);
    atomic_fetch_add(rotated ? &g_fg_rotations : &g_fg_copies, 1);
    if (!rotated) enc_b_copy_texture(b, color, 0, 0, o0, MTLSizeMake(cw, ch, 1), FG.c[cur], 0, 0, o0);
    static unsigned reported;
    if (!(reported & (1u << rotated))) {
        reported |= 1u << rotated;
        MLOG("frame generation: %lux%lu colour history via %s", (unsigned long)cw, (unsigned long)ch, rotated ? "scratch rotation" : "texture copy");
    }
    enc_b_copy_texture(b, dep, 0, 0, o0, MTLSizeMake(cw, ch, 1), FG.d[cur], 0, 0, o0);
    if (recovery) FG.last_recovery = (uint64_t)f;
    // Catch a new queue backlog or a CPU stall since the measurement.
    // Keep at least half the 1 ms margin even during recovery setup.
    if (keep_history && (atomic_load(&g_fg_queue_depth) ||
        (uint64_t)(CACurrentMediaTime()*1e9)-now >= 500000)) keep_history = 0;
    if (recovery && (!keep_history || !ok)) {
        FG.warm = 0;
        FG.prev_ok = 1; FG.last_frame = f; FG.cur = prev;
        atomic_fetch_add(&g_fg_saved_captures,1);
        return;
    }
    // Only the third and later encodes can reach fg_compose.
    if (!keep_history && ok && FG.warm >= 2 && g_fg_upto >= 5)
        enc_b_copy_texture(b, out, 0, 0, o0, MTLSizeMake(ow, oh, 1), FG.cv0, 0, 0, o0);
    FG.cv = out; FG.gen_ready = 0;
    if (ok && g_fg_upto >= 2) {
        uint64_t next = atomic_load(&FG.made) + 1;
        if (!dm_fg_attempt_begin(&g_fg_attempts[next % 128], next)) {
            FG.prev_ok = FG.warm = 0; atomic_fetch_add(&g_fg_budget_skips, 1); return;
        }
        FG.attempt = next;
        rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
        id<MTLBuffer> pb; size_t po = arena_alloc(96, &pb); float *p = (float *)((uint8_t *)pb.contents + po);
        for (int c = 0; c < 4; c++) for (int r = 0; r < 4; r++) p[c * 4 + r] = (float)m[r * 4 + c];
        p[16] = cw; p[17] = ch; p[18] = 1.0f / cw; p[19] = 1.0f / ch;
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        rp.colorAttachments[0].texture = FG.mv; rp.colorAttachments[0].loadAction = MTLLoadActionDontCare; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTL4RenderCommandEncoder> en = enc_r_begin(rp);
        [en setArgumentTable:FG.margs atStages:MTLRenderStageFragment];
        [FG.margs setTexture:FG.d[cur].gpuResourceID atIndex:0]; [FG.margs setTexture:FG.d[prev].gpuResourceID atIndex:1]; [FG.margs setAddress:pb.gpuAddress + po atIndex:0];
        [en setViewport:(MTLViewport){0, 0, cw, ch, 0, 1}]; [en setScissorRect:(MTLScissorRect){0, 0, cw, ch}];
        [en setRenderPipelineState:FG.mv_pso]; [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; enc_r_end(en);
        id<MTL4FXFrameInterpolator> fi = FG.fi; id<MTLTexture> c1 = FG.c[cur], c0 = FG.c[prev], d1 = FG.d[cur], mv = FG.mv, gen = FG.gen, gup = FG.gen_up;
        int reset = FG.warm == 0 || dm_fg_history_reset((uint64_t)f,(uint64_t)FG.last_frame,(uint64_t)FG.last_encoded_frame,FG.prev_ok);
        float nearp = FG.cam[56], farp = FG.cam[57], fov = vertical * 57.29578f, aspect = cameraAspect;
        int scale_output = !keep_history && (g_fg_upto == 4 || (g_fg_upto >= 5 && FG.warm >= 2));
        id<MTL4CounterHeap> marks = scale_output && !asc_mid_pso ? fg_phase_begin((uint64_t)f,next,now) : nil;
        if (g_fg_upto >= 3) {
        fg_barrier();
        if (asc_mid_pso) {
            MTL4RenderPassDescriptor *mid = [MTL4RenderPassDescriptor new];
            mid.colorAttachments[0].texture = gen;
            mid.colorAttachments[0].loadAction = MTLLoadActionDontCare;
            mid.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTL4RenderCommandEncoder> pass = enc_r_begin(mid);
            [asc_mid_args setTexture:c1.gpuResourceID atIndex:0];
            [asc_mid_args setTexture:(reset ? c1 : c0).gpuResourceID atIndex:1];
            [asc_mid_args setTexture:mv.gpuResourceID atIndex:2];
            [pass setArgumentTable:asc_mid_args atStages:MTLRenderStageFragment];
            [pass setViewport:(MTLViewport){0,0,cw,ch,0,1}];
            [pass setScissorRect:(MTLScissorRect){0,0,cw,ch}];
            [pass setRenderPipelineState:asc_mid_pso];
            [pass drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            enc_r_end(pass);
        } else rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) {
            fi.colorTexture = c1; fi.prevColorTexture = c0; fi.depthTexture = d1; fi.motionTexture = mv; fi.outputTexture = gen;
            if (reset) atomic_fetch_add(&FG.resets,1);
            fi.motionVectorScaleX = 1; fi.motionVectorScaleY = 1; fi.jitterOffsetX = 0; fi.jitterOffsetY = 0; fi.deltaTime = 1.0f / 30;
            fi.nearPlane = nearp; fi.farPlane = farp; fi.fieldOfView = fov; fi.aspectRatio = aspect; fi.depthReversed = NO; fi.shouldResetHistory = reset;
            if (marks) [cb writeTimestampIntoHeap:marks atIndex:0];
            [fi encodeToCommandBuffer:cb];
        });
        FG.last_encoded_frame=f;
        }
        // The spatial scaler has no history. The first two reset outputs
        // cannot be presented, so leave only interpolation active then.
        if (scale_output) {
        fg_barrier();
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) {   // the generated scene through the game's own upscale, a second time
            sc.colorTexture = gen; sc.outputTexture = gup; sc.inputContentWidth = cw; sc.inputContentHeight = ch;
            [sc encodeToCommandBuffer:cb];
            if (marks) [cb writeTimestampIntoHeap:marks atIndex:1];
        });
        }
        g_last_end_relaxed = 0; args_dirty_all(); g_pso_dirty = g_dss_dirty = 1;
        atomic_fetch_add(&FG.made, 1);
        g_fg_phase[here].generated = g_fg_upto >= 3;
        g_fg_phase[here].scaled = scale_output;
        if (++FG.warm >= 3 && g_fg_upto >= 5 && !keep_history) FG.gen_ready = 1;
        else {
            if (keep_history) atomic_fetch_add(&g_fg_kept_history,1);
            if (FG.warm <= 2) atomic_fetch_add(&g_fg_warmups,1);
            fg_finish(FG.attempt, DM_FG_REJECTED_UNAVAILABLE);
        }
    } else if (!ok) { FG.warm = 0; }
    FG.prev_ok = have_d && have_cam; FG.last_frame = f; FG.cur = prev;
}
// At the present (present_enqueue, the game's thread): the generated frame's window picture into a ring texture of the host's, in a command buffer of its own committed
// behind the frame's work. Returns the texture's serial (0 = no generated frame for this present) and its ring slot
static uint64_t fg_compose(const tex_t *t, const int crop[4], int *slot) {
    if (g_asc_fg_mode <= 0 || !FG.gen_ready) return 0;
    FG.gen_ready = 0;
    #define FG_REJECT(why) do { fg_finish(FG.attempt, why); return 0; } while (0)
    // Do not enqueue an already expired composition ahead of a real frame.
    if (!(FG.deadline > CACurrentMediaTime())) {
        fg_late_at(FG.attempt,&g_fg_expired); return 0;
    }
    if (g_dm_present_link) { static int once; if (!once++) MLOG("[RED] frame generation (scratch build): DM_PRESENT_LINK is not 0, generated frames are not shown (it paces on the present thread only)"); FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
    id<MTLTexture> src = tex_mtl(t); if (!src) FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    id<MTLTexture> raw = present_raw_src(src); NSUInteger r[4];
    if (raw.pixelFormat != MTLPixelFormatRGBA8Unorm && raw.pixelFormat != MTLPixelFormatBGRA8Unorm && raw.pixelFormat != MTLPixelFormatRGB10A2Unorm) FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    int hdr = raw.pixelFormat == MTLPixelFormatRGB10A2Unorm;
    if (hdr && (!FG.hdr_matched || FG.hdr_frame != (long)atomic_load(&g_cur_frame) || FG.hdr_target != t->serial)) {
        atomic_store(&g_fg_fallback, 100);
        static int once; if (!once++) MLOG("frame generation: HDR terminal shader/canvas contract not matched; original HDR frame retained");
        FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    }
    if (!present_crop_rect(src, crop, r)) FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    if (hdr && (r[0] || r[1])) FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    if (r[2] != FG.ow || r[3] != FG.oh) { static int once; if (!once++) MLOG("[RED] frame generation: the present shows %lux%lu of the window texture, not the %lux%lu canvas 1:1; frames are shown as the game draws them",
                                                                           (unsigned long)r[2], (unsigned long)r[3], (unsigned long)FG.ow, (unsigned long)FG.oh); FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
    int k = FG.reserved_slot;
    pthread_mutex_lock(&g_pq_mu); int busy = !dm_fg_slot_reusable(&FG.slot[k]); pthread_mutex_unlock(&g_pq_mu);
    if (busy) { FG.busy++; FG_REJECT(DM_FG_REJECTED_QUEUE); }
    NSError *e = nil;
    if (!FG.comp_pso || FG.comp_fmt != raw.pixelFormat) {
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; pd.vertexFunction = FG.vf; pd.fragmentFunction = FG.f_comp; pd.colorAttachments[0].pixelFormat = raw.pixelFormat;
        FG.comp_pso = [g_dev newRenderPipelineStateWithDescriptor:pd error:&e]; FG.comp_fmt = raw.pixelFormat;
        if (!FG.comp_pso) { MLOG("[RED] frame generation: no pipeline for the window format %lu: %s", (unsigned long)raw.pixelFormat, e.localizedDescription.UTF8String); FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
    }
    if (!FG.comp_pso) FG_REJECT(DM_FG_REJECTED_UNAVAILABLE);
    id<MTLTexture> dst = FG.win[k];
    if (!dst || dst.width != src.width || dst.height != src.height || dst.pixelFormat != raw.pixelFormat) {
        if (dst) { res_remove(dst); defer_obj_release(dst); }
        dst = fg_tex(raw.pixelFormat, src.width, src.height, MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead, @"framegen window picture");
        if (!dst) { MLOG("[RED] frame generation: no texture for the generated frame's window picture"); FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
        if (!FG.win_serial[k]) { static uint64_t n; FG.win_serial[k] = (1ull << 61) + (1ull << 40) + ++n; }
        serial_put(FG.win_serial[k], dst); FG.win[k] = dst;
        MLOG("frame generation: window picture ring slot %d %lux%lu format %lu", k, (unsigned long)dst.width, (unsigned long)dst.height, (unsigned long)dst.pixelFormat);
    }
    if (!FG.walloc[k]) { FG.walloc[k] = [g_dev newCommandAllocator]; FG.wcb[k] = [g_dev newCommandBuffer]; FG.wpar[k] = [g_dev newBufferWithLength:80 options:MTLResourceStorageModeShared];
        if (!FG.walloc[k] || !FG.wcb[k] || !FG.wpar[k]) { MLOG("[RED] frame generation: no command allocator or buffer for the window picture"); FG.walloc[k] = nil; FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
        res_add(FG.wpar[k]); }
    res_commit();
    int32_t *p = (int32_t *)FG.wpar[k].contents; p[0] = (int32_t)r[0]; p[1] = (int32_t)r[1]; p[2] = (int32_t)FG.ow; p[3] = (int32_t)FG.oh; p[4] = hdr ? FG.hdr_flip : g_fg_flip; p[5] = g_fg_view;
    p[6] = hdr ? 2 : 1; ((float *)p)[7] = g_fg_soft; memcpy((float *)p + 8, FG.hdr_rows, sizeof FG.hdr_rows);
    [FG.walloc[k] reset];
    id<MTL4CommandBuffer> cb = FG.wcb[k];
    [cb beginCommandBufferWithAllocator:FG.walloc[k]];
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.colorAttachments[0].texture = dst; rp.colorAttachments[0].loadAction = MTLLoadActionDontCare; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTL4RenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    if (!en) { cb_end(cb, nil); MLOG("[RED] frame generation: no render encoder for the window picture"); FG_REJECT(DM_FG_REJECTED_UNAVAILABLE); }
    [en barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
    [en setArgumentTable:FG.wargs atStages:MTLRenderStageFragment];
    [FG.wargs setTexture:raw.gpuResourceID atIndex:0]; [FG.wargs setTexture:FG.gen_up.gpuResourceID atIndex:1]; [FG.wargs setTexture:FG.cv.gpuResourceID atIndex:2]; [FG.wargs setTexture:FG.cv0.gpuResourceID atIndex:3]; [FG.wargs setTexture:FG.gen.gpuResourceID atIndex:4];
    [FG.wargs setAddress:FG.wpar[k].gpuAddress atIndex:0];
    [en setViewport:(MTLViewport){0, 0, dst.width, dst.height, 0, 1}]; [en setScissorRect:(MTLScissorRect){0, 0, dst.width, dst.height}];
    [en setRenderPipelineState:FG.comp_pso]; [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [en endEncoding];
    cb_end(cb, nil);
    uint64_t attempt = FG.attempt;
    FG.win_id[k] = attempt; FG.win_deadline[k] = FG.deadline; FG.win_pair[k]=FG.pair;
    pthread_mutex_lock(&g_pq_mu);
    FG.slot[k].composition_submitted = attempt; FG.slot[k].queued = 1;
    FG.win_next = (unsigned)(k + 1) % FG_WIN;
    if (g_fg_reserved_epoch!=FG.pair.epoch || g_fg_reserved_real_ns<FG.pair.real_ns) {
        g_fg_reserved_epoch=FG.pair.epoch; g_fg_reserved_real_ns=FG.pair.real_ns;
    }
    pthread_mutex_unlock(&g_pq_mu);
    MTL4CommitOptions *opts = [MTL4CommitOptions new];
    [opts addFeedbackHandler:^(id<MTL4CommitFeedback> fb) {
        if (!fb.error) fg_cost_note(FG_COST_COMPOSITION,attempt,fb.GPUStartTime,fb.GPUEndTime);
        if (fb.error) { fg_finish(attempt, DM_FG_FAILED); gpu_lost_check(fb.error, "frame generation composition"); }
        pthread_mutex_lock(&g_pq_mu);
        if (FG.slot[k].composition_done < attempt) FG.slot[k].composition_done = attempt;
        pthread_cond_broadcast(&g_pq_cv); pthread_mutex_unlock(&g_pq_mu);
    }];
    pthread_mutex_t *commit_mu = &g_res_commit_mu;
    pthread_mutex_lock(commit_mu); [g_q4 commit:&cb count:1 options:opts]; pthread_mutex_unlock(commit_mu);
    *slot = k;
    #undef FG_REJECT
    return FG.win_serial[k];
}
// The present thread: whether this present's generated frame is shown. Not while frames come late or the queue is behind, until three presents in a row came in time
static int fg_pace(int slot, uint64_t id, double deadline, int waiting, double *target, double *real_target) {
    *target=*real_target=0;
    if (waiting > 2) { fg_finish(id, DM_FG_REJECTED_QUEUE); return 0; }
    // This waits only for work the real frame also follows on the same GPU queue.
    // The wait is bounded by the admitted deadline; failure immediately uses the real frame.
    pthread_mutex_lock(&g_pq_mu);
    while (FG.slot[slot].composition_done < id && !atomic_load(&g_gpu_lost)) {
        double remain = deadline - CACurrentMediaTime();
        if (remain <= 0) break;
        struct timespec ts = {(time_t)remain, (long)((remain - floor(remain)) * 1e9)};
        pthread_cond_timedwait_relative_np(&g_pq_cv, &g_pq_mu, &ts);
    }
    int complete = FG.slot[slot].composition_done >= id && atomic_load(&g_fg_attempts[id % 128]) == (id << 8);
    pthread_mutex_unlock(&g_pq_mu);
    double tick=0,refresh=0; uint64_t epoch=0;
    int cadence=front_framegen_timing_epoch(&tick,&refresh,&epoch);
    dm_fg_cadence c={epoch,tick>0?(uint64_t)(tick*1e9):0,refresh>0?(uint64_t)(refresh*1e9):0};
    dm_fg_pair p=FG.win_pair[slot]; uint64_t now=(uint64_t)(CACurrentMediaTime()*1e9);
    if (!complete || !cadence || !dm_fg_pair_valid(&p,&c,now,500000) || p.generated_ns>(uint64_t)(deadline*1e9)+1) {
        fg_late_at(id,complete ? &g_fg_phase_miss : &g_fg_incomplete); return 0;
    }
    *target=p.generated_ns/1e9; *real_target=p.real_ns/1e9;
    return 1;
}
// Each frame put on screen (the drawable's presented handler): the intervals between shown frames and, for real frames, the time from the game's enqueue to the screen
static void fg_shown(int gen, double tt, double tin) {
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER; static double last, first, iv[600], lat[600]; static int n, nl, ngen;
    if (!(tt > 0) || !g_fg_seen) return;
    pthread_mutex_lock(&mu);
    if (last > 0 && tt > last) { if (!n) first = last; iv[n++] = (tt - last) * 1e3; ngen += gen; }
    if (tt > last) {
        if (last > 0) atomic_store(&g_fg_interval_ns, (uint64_t)((tt - last) * 1e9));
        atomic_store(&g_fg_present_ns, (uint64_t)(tt * 1e9));
        last = tt;
    }
    if (!gen && tin > 0 && tt >= tin && nl < 600) lat[nl++] = (tt - tin) * 1e3;
    if (n == 600) {
        for (int i = 1; i < n; i++) { double x = iv[i]; int j = i - 1; while (j >= 0 && iv[j] > x) { iv[j + 1] = iv[j]; j--; } iv[j + 1] = x; }
        for (int i = 1; i < nl; i++) { double x = lat[i]; int j = i - 1; while (j >= 0 && lat[j] > x) { lat[j + 1] = lat[j]; j--; } lat[j + 1] = x; }
        int over = 0; for (int i = 0; i < n; i++) over += iv[i] > 25.0;
        MLOG("frame generation %s: 600 shown frames at %.1f a second, %d generated; interval between shown frames p50 %.2f ms, p95 %.2f, max %.2f, over 25 ms %d; game enqueue to screen (not input latency; -1 unavailable) p50 %.1f ms, p95 %.1f; "
             "interpolations %llu, history restarts %llu, no camera %llu, no depth %llu, ring slot busy %llu; generated frames not shown: late %llu, queue behind %llu, settling %llu",
             g_asc_fg_mode > 0 ? "on" : "off", 600.0 / (last - first), ngen, iv[299], iv[569], iv[599], over, nl ? lat[nl / 2] : -1.0, nl ? lat[nl * 95 / 100] : -1.0,
             (unsigned long long)FG.made, (unsigned long long)FG.resets, (unsigned long long)FG.nocam, (unsigned long long)FG.nodepth, (unsigned long long)FG.busy,
             (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_REJECTED_LATE]),
             (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_REJECTED_QUEUE]),
             (unsigned long long)atomic_load(&g_fg_warmups));
        MLOG("frame cadence: p99 %.2f ms, real shown %.2f/s, generated shown %.2f/s",
             iv[593], (600 - ngen) / (last - first), ngen / (last - first));
        unsigned long long decisions[DM_FG_MISSED_DEADLINE + 1];
        for (unsigned i = 0; i <= DM_FG_MISSED_DEADLINE; i++) decisions[i] = atomic_load(&g_fg_decisions[i]);
        MLOG("frame generation decisions: admitted %llu, capability %llu, cadence/pair %llu, timing %llu, stale %llu, GPU budget %llu, queue/slot %llu, no deadline %llu, missed deadline %llu",
             decisions[DM_FG_ADMIT], decisions[DM_FG_NO_CAPABILITY], decisions[DM_FG_NO_CADENCE],
             decisions[DM_FG_NO_BASE_TIMING], decisions[DM_FG_STALE_TIMING], decisions[DM_FG_GPU_BUDGET],
             decisions[DM_FG_QUEUE_BUSY], decisions[DM_FG_NO_DEADLINE], decisions[DM_FG_MISSED_DEADLINE]);
        MLOG("frame generation GPU accounting: %llu decisions capped overlapping tags, %llu credited completed prefix",
             (unsigned long long)atomic_load(&g_fg_overlap_capped), (unsigned long long)atomic_load(&g_fg_prefix_used));
        MLOG("frame generation recovery: %llu capture only, %llu hidden warmups, late by stage: %llu before composition, %llu incomplete, %llu timing, %llu drawable",
             (unsigned long long)atomic_load(&g_fg_saved_captures), (unsigned long long)atomic_load(&g_fg_warmups),
             (unsigned long long)atomic_load(&g_fg_expired), (unsigned long long)atomic_load(&g_fg_incomplete),
             (unsigned long long)atomic_load(&g_fg_phase_miss), (unsigned long long)atomic_load(&g_fg_drawable_miss));
        MLOG("frame generation drawable misses: %llu before request, %llu acquiring, %llu cadence or deadline, %llu encoding",
             (unsigned long long)atomic_load(&g_fg_before_draw), (unsigned long long)atomic_load(&g_fg_wait_draw),
             (unsigned long long)atomic_load(&g_fg_cadence_draw), (unsigned long long)atomic_load(&g_fg_encode_draw));
        MLOG("frame generation late drawables: %llu reused for native, %llu discarded",
             (unsigned long long)atomic_load(&g_fg_draw_reused), (unsigned long long)atomic_load(&g_fg_draw_discarded));
        MLOG("frame generation totals: %llu early skips, %llu submitted, %llu presented",
             (unsigned long long)atomic_load(&g_fg_budget_skips),
             (unsigned long long)atomic_load(&g_fg_accepted),
             (unsigned long long)atomic_load(&g_fg_presented));
        MLOG("frame generation outcomes: presented %llu, dropped %llu, late %llu, queue %llu, unavailable/history %llu, failed %llu",
             (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_PRESENTED]), (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_DROPPED]),
             (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_REJECTED_LATE]), (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_REJECTED_QUEUE]),
             (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_REJECTED_UNAVAILABLE]), (unsigned long long)atomic_load(&g_fg_outcomes[DM_FG_FAILED]));
        dm_fg_cost cost[FG_COST_COUNT];
        pthread_mutex_lock(&g_pq_mu);
        memcpy(cost,g_fg_cost,sizeof cost);
        uint64_t sampled=g_fg_mfx.end, combined=g_fg_mfx.combined, count=g_fg_mfx.samples;
        uint64_t draws=g_fg_draw_calls, wait=g_fg_draw_ns, max_wait=g_fg_draw_max_ns;
        pthread_mutex_unlock(&g_pq_mu);
        MLOG("frame generation GPU budget: %llu complete unions, %llu adjusted by %.3f ms total, %llu stable estimates, %llu extra admissions",
             (unsigned long long)atomic_load(&g_fg_unions), (unsigned long long)atomic_load(&g_fg_union_adjusted),
             atomic_load(&g_fg_union_ns)/1e6, (unsigned long long)atomic_load(&g_fg_bridged),
             (unsigned long long)atomic_load(&g_fg_extra_admit));
        MLOG("frame generation colour history: %llu rotated, %llu copied",
             (unsigned long long)atomic_load(&g_fg_rotations), (unsigned long long)atomic_load(&g_fg_copies));
        MLOG("frame generation continuity: %llu history only, %llu paused for drawable stalls, %llu acquisitions, wait mean %.3f ms, max %.3f ms",
             (unsigned long long)atomic_load(&g_fg_kept_history), (unsigned long long)atomic_load(&g_fg_wait_skips),
             (unsigned long long)draws, draws ? wait/1e6/draws : 0., max_wait/1e6);
        uint64_t now=(uint64_t)(CACurrentMediaTime()*1e9);
        int fresh = sampled && sampled<=now && now-sampled<=1000000000;
        MLOG("frame generation GPU scopes (latest completed, -1 unknown/stale): interpolation + reconstruction %.3f ms, composition %.3f ms, presentation %.3f ms; %llu MetalFX timestamp samples",
             fresh?combined/1e6:-1.0,
             dm_fg_cost_fresh(&cost[0],now,1000000000)?cost[0].duration_ns/1e6:-1.0,
             dm_fg_cost_fresh(&cost[1],now,1000000000)?cost[1].duration_ns/1e6:-1.0,
             (unsigned long long)count);
        n = nl = ngen = 0;
    }
    pthread_mutex_unlock(&mu);
}
#elif FG_PART == 2
// The generated frame onto the screen, ahead of its real frame (present_main; the present thread takes the drawable itself: DM_PRESENT_LINK=0). Command allocators of its
// own (two, in turn), as #2241 gives the picture after a generated frame one, so neither present waits for the other's GPU work
static id<MTL4CommandAllocator> g_fg_palloc[2]; static id<MTL4CommandBuffer> g_fg_pcb[2]; static id<MTLBuffer> g_fg_puv[2]; static uint64_t g_fg_pfence[2], g_fg_pdone[2], g_fg_pseq;
static int present_gen(const tex_t *t, double target, double deadline, int slot, uint64_t attempt, const int crop[4], fg_drawable_handoff *handoff) {
    if (!(target>0 && deadline>0) || CACurrentMediaTime()>=target) { fg_drawable_late(attempt,&g_fg_before_draw); return 0; }
    id<MTLTexture> src = tex_mtl(t);
    if (!src || dm_focus_now() != 1 || atomic_load(&g_gpu_lost)) return 0;
    CAMetalLayer *layer = (__bridge CAMetalLayer *)front_metal_layer();
    if (!layer || (layer.pixelFormat != MTLPixelFormatBGRA8Unorm && layer.pixelFormat != MTLPixelFormatRGBA16Float)) return 0;
    if ((layer.pixelFormat == MTLPixelFormatRGBA16Float) != (src.pixelFormat == MTLPixelFormatRGB10A2Unorm)) return 0;
    present_pipeline(layer.pixelFormat, present_route(src.pixelFormat, layer.pixelFormat));
    uint64_t seq = ++g_fg_pseq; int i = (int)(seq & 1);
    if (!g_fg_palloc[i]) { g_fg_palloc[i] = [g_dev newCommandAllocator]; g_fg_pcb[i] = [g_dev newCommandBuffer]; g_fg_puv[i] = [g_dev newBufferWithLength:sizeof(float) * PRESENT_UNIFORMS options:MTLResourceStorageModeShared];
        if (!g_fg_palloc[i] || !g_fg_pcb[i] || !g_fg_puv[i]) { g_fg_palloc[i] = nil; return 0; }
        res_add(g_fg_puv[i]); }
    res_commit();
    pthread_mutex_lock(&g_pq_mu);
    BOOL busy = g_fg_pdone[i] < g_fg_pfence[i];
    pthread_mutex_unlock(&g_pq_mu);
    if (busy) return 0;
    // Pipeline setup and residency commits can consume the remaining
    // slack. Never request a drawable for an already expired target.
    double requested = CACurrentMediaTime();
    if (requested >= target) { fg_drawable_late(attempt,&g_fg_before_draw); return 0; }
    id<CAMetalDrawable> dr = [layer nextDrawable];
    double acquired = CACurrentMediaTime();
    uint64_t start_ns = (uint64_t)(requested*1e9), end_ns = (uint64_t)(acquired*1e9);
    uint64_t wait_ns = end_ns >= start_ns ? end_ns-start_ns : 0;
    pthread_mutex_lock(&g_pq_mu);
    dm_fg_note_draw_wait(&g_fg_draw_wait,FG.win_pair[slot].epoch,start_ns,end_ns,FG.win_pair[slot].generated_ns);
    g_fg_draw_calls++; g_fg_draw_ns += wait_ns;
    if (wait_ns > g_fg_draw_max_ns) g_fg_draw_max_ns = wait_ns;
    pthread_mutex_unlock(&g_pq_mu);
    if (!dr || dr.texture.pixelFormat != layer.pixelFormat) return 0;
    double tick=0,refresh=0; uint64_t epoch=0;
    int cadence=front_framegen_timing_epoch(&tick,&refresh,&epoch);
    dm_fg_cadence c={epoch,tick>0?(uint64_t)(tick*1e9):0,refresh>0?(uint64_t)(refresh*1e9):0};
    if (!cadence || !dm_fg_pair_valid(&FG.win_pair[slot],&c,(uint64_t)(CACurrentMediaTime()*1e9),500000) || target>deadline+1e-9) {
        // No waitForDrawable, GPU write, signal, or presentation has run.
        // Only the real half of this same pair may consume this drawable.
        if (handoff && acquired >= target) {
            handoff->drawable = dr;
            handoff->epoch = FG.win_pair[slot].epoch;
            handoff->route = present_route(src.pixelFormat, dr.texture.pixelFormat);
        }
        fg_drawable_late(attempt,acquired >= target ? &g_fg_wait_draw : &g_fg_cadence_draw); return 0;
    }

    [g_fg_palloc[i] reset];
    [g_q4 waitForDrawable:dr];
    id<MTL4CommandBuffer> cb = g_fg_pcb[i];
    [cb beginCommandBufferWithAllocator:g_fg_palloc[i]];
    int kind = present_encode_m4(cb, src, dr.texture, crop, g_fg_puv[i], &g_fx_present);
    cb_end(cb, layer.residencySet);
    if (!kind || CACurrentMediaTime()>=target) { [g_q4 signalDrawable:dr]; if (kind) fg_drawable_late(attempt,&g_fg_encode_draw); return 0; }
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> fb) {
        if (!fb.error) fg_cost_note(FG_COST_PRESENTATION,attempt,fb.GPUStartTime,fb.GPUEndTime);
        if (fb.error) { MLOG("[RED] frame generation: display command buffer error: %s", fb.error.description.UTF8String); gpu_lost_check(fb.error, "display (generated frame)"); }
        pthread_mutex_lock(&g_pq_mu); if (FG.slot[slot].reader_done < attempt) FG.slot[slot].reader_done = attempt; if (seq > g_fg_pdone[i]) g_fg_pdone[i] = seq; g_pq_inflight--; pthread_cond_broadcast(&g_pq_cv); pthread_mutex_unlock(&g_pq_mu);
    }];
    pthread_mutex_lock(&g_pq_mu); g_pq_inflight++; FG.slot[slot].reader_submitted = attempt; pthread_mutex_unlock(&g_pq_mu);
    pthread_mutex_lock(&g_res_commit_mu);
    [g_q4 commit:&cb count:1 options:o];
    pthread_mutex_unlock(&g_res_commit_mu);
    [g_q4 signalDrawable:dr];
    g_fg_pfence[i] = seq;
    // The layer may change HDR route while a drawable is being encoded.
    // The reader fence still belongs to the submitted GPU work on this exit.
    if (dr.texture.pixelFormat != layer.pixelFormat) return 0;
    atomic_fetch_add(&g_fg_accepted, 1);
    [dr addPresentedHandler:^(id<MTLDrawable> d) {
        if (d.presentedTime > 0) {
            atomic_fetch_add(&g_displayed_frames, 1);
            if (atomic_fetch_add(&g_fg_presented, 1) == 0) MLOG("frame generation: first generated frame presented");
        }
        fg_finish(attempt, d.presentedTime > 0 ? DM_FG_PRESENTED : DM_FG_DROPPED);
        fg_shown(1, d.presentedTime, 0);
    }];
    [dr presentAtTime:target];
    return 1;
}
// DM_FRAMEGEN_SHOT: the generated and the real picture of a frame as PNGs (waits for the GPU: a diagnostic)
static void fg_shots(uint64_t frame, const tex_t *gen, const tex_t *real, const int crop[4]) {
    if (!g_fg_shot_dir || (long)frame < g_fg_shot_a || (long)frame > g_fg_shot_b) return;
    char path[1024]; mtl_finish_gpu();
    id<MTLTexture> g = gen ? tex_mtl(gen) : nil, r = tex_mtl(real);
    if (g) { snprintf(path, sizeof path, "%s/F%llu_generated.png", g_fg_shot_dir, (unsigned long long)frame); shot(g, path, 1, crop); }
    if (r) { snprintf(path, sizeof path, "%s/F%llu_real.png", g_fg_shot_dir, (unsigned long long)frame); shot(r, path, 1, crop); }
}
#endif
