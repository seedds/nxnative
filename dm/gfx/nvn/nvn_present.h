// Layer 4: Swapchain presentation, HDR output (BT.2446 / PQ), MetalFX present upscaling,
// CAMetalDisplayLink pacing & watchdog, present queue & snapshots, frame generation,
// GPU clock keeper, and screenshot / window capture.
// Depends on Layer 0 (nvn_device.h), Layer 1 (nvn_owner.h, nvn_mem.h),
// Layer 2 (nvn_shader.h, nvn_tex_mtl.h), and Layer 3 (nvn_pso.h).
// Peer replay hooks from nvn_mtl.m are injected via nvn_present_set_runtime_hooks().
#pragma once
#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#import <QuartzCore/CAMetalLayer.h>
#import <QuartzCore/CAMetalDisplayLink.h>
#import <MetalFX/MetalFX.h>
#undef I
#import <TargetConditionals.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <time.h>
#import "nvn_device.h"
#import "nvn_owner.h"
#import "nvn_mem.h"
#import "nvn_shader.h"
#import "nvn_tex_mtl.h"
#import "nvn_pso.h"
#include "nvn_mtl.h"
#include "nvn_obj.h"
#include "nvn_link_drain.h"
#include "nvn_link_latch.h"
#include "nvn_gpu_keep.h"
#include "nvn_present_history.h"
#include "../../host/front.h"
#include "../../host/front_mac_present.h"

// Peer runtime hooks from nvn_mtl.m (registered at startup; optional for standalone unit tests).
typedef struct {
    int (*sw_mode)(const char *name, int dflt);
    int (*sw_on)(int mode);
    id<MTLCommandBuffer> (*q_cb)(void);
    void (*cb_end)(id cb, id<MTLResidencySet> also);
    void (*q4_commit_slow)(uint64_t elapsed, const char *where);
    void (*at_addr)(id t, uint64_t gpu, NSUInteger i, const char *where, int aside);
    void (*mfx_order)(id<MTL4CommandBuffer> cb, id<MTLTexture> src, MTLOrigin o, MTLSize z, id<MTLTexture> dst);
    int (*gpu_lost)(void);
    void (*gpu_lost_check)(NSError *e, const char *where);
    void (*finish_gpu)(void);
    uint64_t (*cur_frame)(void);
    double (*gpu_ms)(uint64_t frame);
    int (*gpu_frame_end)(uint64_t frame, double cb, double *end_out);
    int (*rx_inflight)(void);
    int (*origin_ll)(void);
    void (*bootprof_log)(uint64_t present_n);
    int (*ws_on)(void);
    void (*ws_snap_put)(uint64_t t0, int blocked);
    void (*ws_report)(uint64_t frame, uint64_t frames);
    void (*sub_commit_wait)(uint64_t fence);
    void (*rec_note_wait)(_Atomic uint64_t *slot, uint64_t target);
    int (*snap_rec_commit)(id<MTL4CommandBuffer> cb, MTL4CommitOptions *o, id<MTLSharedEvent> snap_ev, uint64_t v, _Atomic uint64_t *cmt, id<MTLSharedEvent> pres_ev, uint64_t pt);
    id<MTLTexture> (*resolve_present_tex)(const tex_t *t, uint64_t ev_val, uint64_t *sub_fence_out);
    void (*passdump_present)(uint64_t src_ser, uint64_t snap_ser);
} nvn_present_hooks;
void nvn_present_set_runtime_hooks(const nvn_present_hooks *hooks);

// Testable OS/system hooks replacing preprocessor #define overrides in unit tests (NULL restores real calls).
typedef struct {
    int (*clock_gettime_fn)(clockid_t clock, struct timespec *t);
    double (*media_time_fn)(void);
    int (*cond_timedwait_fn)(pthread_cond_t *cv, pthread_mutex_t *mu, const struct timespec *abstime);
    int (*cond_timedwait_rel_fn)(pthread_cond_t *cv, pthread_mutex_t *mu, const struct timespec *reltime);
    Class (*display_link_class_fn)(void);
    int (*game_fps_fn)(void);
} nvn_present_sys_ops;
void nvn_present_set_sys_ops(const nvn_present_sys_ops *ops);

// Constants and types shared across nvn_present.m, nvn_mtl.m, and white-box tests.
enum { PRESENT_UNIFORMS = 16 };
enum { PRESENT_FAILED, PRESENT_STANDARD, PRESENT_METALFX };
enum { ROUTE_COPY, ROUTE_ITM, ROUTE_PQ_LINEAR, ROUTE_PQ_SDR, ROUTE_N };
enum { HDR_LAYER_SDR, HDR_LAYER_HDR };
#define EXT_SERIAL (1ull << 62)
#define PRING NVN_PRESENT_HISTORY_CAP
#define FX_REMAKE_PRESENTS 30
#define PQ 8
#define FG_STEADY 3
#define STALL_NS 100000000ull
#define STALL_RED_NS 2000000000ull
#define LINK_RESCUE_NS 500000000ull
#define LINK_PROBE_NS 67000000ull
#define SNAP_MAX 4
#define FGW_LEVELS 5

typedef struct {
    id<MTLTexture> tex, view;
    id<MTL4CommandBuffer> cb;
} nvn_pring_slot;

typedef struct {
    id<MTL4FXSpatialScaler> sc;
    id<MTLTexture> in, out;
    uint64_t made_at, in_place_n, direct_n;
    int made;
    NSUInteger refused[6];
} fx_state;

typedef struct {
    tex_t t;
    void *src;
    double period;
    uint64_t frame;
    int crop[4];
    double t_in;
    uint64_t ev_val, snap_v, sub_v, gen;
    void *gen_src;
    unsigned flags;
} pq_item;

typedef struct {
    id<MTLTexture> tex, old, gen, gen_old;
    id<MTLTexture> pyr[FGW_LEVELS], pyr_old[FGW_LEVELS];
    uint64_t serial, gen_serial, seq;
    int gen_ok;
    _Atomic uint64_t ticket, ev, pq;
} nvn_snap_slot;

@interface NvMetalDisplayLinkDelegate : NSObject <CAMetalDisplayLinkDelegate>
@end

// Startup helpers called from mtl_init_once().
void nvn_present_init_env(void);
void nvn_present_init_m4(void);

// Shared state owned by nvn_present.m (exposed for replay diagnostics and white-box tests).
extern id<MTL4CommandQueue> g_pq4;
extern dispatch_group_t g_present_readbacks;
extern id<MTL4CommandAllocator> g_present_alloc4[6];
extern id<MTL4CommandBuffer> g_present_cb[6];
extern nvn_pring_slot g_pring[3];
extern id<MTLSharedEvent> g_pring_ev, g_pres_ev;
extern id<MTL4ArgumentTable> g_present_args;
extern id<MTLBuffer> g_present_uv[6];
extern uint64_t g_present_alloc_done[6];
extern pthread_mutex_t g_pq_mu;
extern pthread_cond_t g_pq_cv;
extern pthread_cond_t g_link_cv;
extern pthread_mutex_t g_link_mu;
extern uint64_t g_link_tick_ns, g_link_tick_n;
extern uint64_t g_link_dropped;
extern uint64_t g_link_empty;
extern nvn_link_drain g_link_drain;
extern _Atomic int g_link_drain_req;
extern _Atomic uint64_t g_link_blocked_ns, g_link_drain_ns, g_link_drained;
extern uint64_t g_link_waiter, g_link_latched, g_link_latch_out, g_link_latch_exits;
extern unsigned g_link_latch_misses;
extern int g_link_waiter_end;
extern _Atomic uint64_t g_link_latch_late_gpu;
extern nvn_link_latch_health g_link_latch_health;
extern double g_link_hold_until;
extern uint64_t g_link_hold_tick, g_link_held;
extern int g_pq_inflight;
extern int g_classic_busy;
extern _Atomic int g_present_suspended;
extern int g_dm_present_link;
extern int g_present_latency;
extern _Atomic int g_present_link_env;
extern uint64_t g_pq_done;
extern uint64_t g_pq_read;
extern int g_present_queue_mode;
extern uint64_t g_present_n;
extern uint64_t g_present_ser;
extern __thread int t_present_origin_ll;
extern nvn_present_history g_present_history;
extern _Atomic uint64_t g_pres_seen, g_sdw_n, g_sdw_ns, g_sdw_to;
extern int g_sdw_depth;
extern uint64_t g_pres_frm[PRING];
extern _Atomic uint64_t g_rec_frame, g_seen_frame;
extern _Atomic int g_hdr_req;
extern _Atomic int g_hdr_game_native;
extern _Atomic int g_hdr_vi_on;
extern __thread int t_present_vi;
extern pthread_mutex_t g_hdr_mu;
extern float g_edr_pot, g_edr_live;
extern int g_edr_pushed;
extern int g_hdr_cap, g_hdr_cap_raw;
extern uint64_t g_hdr_cap_since;
extern double g_hdr_s;
extern uint64_t g_hdr_s_at;
extern double g_hdr_test_peak;
extern uint64_t g_present_pso_made;
extern fx_state g_fx_present;
extern id<MTL4Compiler> g_fx_comp;
extern int g_fx_mode;
extern int g_fg_owing;
extern id<MTLSharedEvent> g_ext_ev;
extern id<MTLSharedEvent> g_snap_ev;
extern int g_pq_used_q4;
extern pq_item g_pq[PQ];
extern uint64_t g_pq_in;
extern double g_link_vperiod, g_link_vhalf;
extern uint64_t g_fg_late;
extern int g_fg_steady, g_fg_starved;
extern uint64_t g_fg_paused_late, g_fg_paused_behind;
extern uint64_t g_stall_t0, g_stall_drop, g_stall_n;
extern int g_stall_red, g_stall_logged;
extern _Atomic int g_rescue_mode;
extern uint64_t g_rescue_back_at, g_rescue_back_ns, g_rescue_n;
extern int g_link_probe_pending;
extern uint64_t g_link_probe_at, g_link_probe_fail;
extern _Atomic int g_covered;
extern _Atomic int g_vrr_no_link;
extern int g_link_drain_on;
extern CAMetalDisplayLink *g_link;
extern CFRunLoopRef g_link_rl;
extern int g_link_started;
extern int g_link_owns_layer;
extern _Atomic int g_test_link_hold;
extern int g_link_mode;
extern _Atomic int g_present_discard;
extern nvn_snap_slot g_snap[SNAP_MAX];
extern uint64_t g_snap_v;
extern _Atomic uint64_t g_snap_next, g_snap_cmt;
extern int g_snap_n;
extern int g_sdw_mode, g_sdw_silent;
extern uint64_t g_link_started_tick;

// Frame generation state exposed from nvn_fg.inc for white-box tests.
extern int g_fg_mode;
extern double g_fg_gpu_last;
extern int g_fg_warm;
extern id<MTLTexture> g_fgw_mv[FGW_LEVELS];
extern id<MTLTexture> g_fgw_msel;
extern size_t g_fgw_retire_n;
int fg_on(void);
int fg_scale(id<MTL4CommandBuffer> cb, int k, id<MTLTexture> src, id<MTLTexture> dst, const NSUInteger r[4]);

// Layer 4 functions exported for nvn_mtl.m and white-box tests.
uint64_t mtl_present_count(void);
void mtl_grab_next_present(void (^cb)(CGImageRef img));
void mtl_present_recorded(uint64_t frame);
uint32_t mtl_present_qos(void);
void mtl_present_progress(uint64_t *queued, uint64_t *done);
int mtl_present_screen_wait_timeout(double period, uint64_t timeout_ns, uint64_t *waited_ns);
uint64_t mtl_present_screen_wait(double period);
void mtl_present_discard(int on);
void mtl_link_pause(int on);
int mtl_link_wait_vsync(uint64_t *seen, uint64_t timeout_ns);
id<CAMetalDrawable> mtl_present_take_prefetched(void);
int present_queue_mode(void);
int present_queue_ensure(void);
int present_capture_size(id<MTLTexture> src, const int crop[4], size_t *out_w, size_t *out_h);
void grab_present(id<MTLTexture> src, const int crop[4], CGSize sz);
void grab_capture(id<MTLTexture> src, const int crop[4]);
void shot(id<MTLTexture> src, const char *path, int screen, const int crop[4]);
void pres_seen(uint64_t pn, double tt);
int hdr_mode(void);
int present_route(MTLPixelFormat src, MTLPixelFormat dst);
int hdr_capable_locked(uint64_t now);
double hdr_headroom_locked(uint64_t now);
double hdr_itm_lhdr(void);
void hdr_layer_update(MTLPixelFormat src);
MTLPixelFormat present_raw_pf(MTLPixelFormat f);
id<MTLTexture> present_raw_src(id<MTLTexture> src);
MTLViewport present_viewport(double pw, double ph, double dw, double dh);
void present_shape(double *w, double *h);
int present_crop_rect(id<MTLTexture> src, const int crop[4], NSUInteger r[4]);
int present_encode(id<MTLCommandBuffer> cb, id<MTLTexture> src, id<MTLTexture> dst, const int crop[4]);
int fx_mode(void);
int fx_wanted(MTLViewport vp, NSUInteger cw, NSUInteger ch);
int present_encode_m4(id<MTL4CommandBuffer> cb, id<MTLTexture> src, id<MTLTexture> dst, const int crop[4], id<MTLBuffer> uvb, fx_state *fx);
int present_offscreen_m4(id<MTLTexture> src, const int crop[4], id<MTLTexture> out, void (^done)(int));
int present_offscreen_wait(id<MTLTexture> src, const int crop[4], id<MTLTexture> out);
void present_drain_inflight(void);
void pq_done_catchup_locked(void);
id<MTLTexture> present_copy(id<MTLTexture> src, int k, uint64_t ticket);
int present_now(id<MTLTexture> src, uint64_t serial, double period, uint64_t frame, uint64_t ticket, const int crop[4], uint64_t ev_val, unsigned flags, id<CAMetalDrawable> supplied, double target_ts, double latch_ts, uint64_t snap_v, uint64_t pin_serial, int *pin_handed);
CAFrameRateRange link_range(int mode);
int link_latency(void);
void link_sync(void);
void present_drop_for_suspend(void);
void present_suspend_wait(void);
void gpu_keep_init(void);
void gpu_keep_wake(void);
void gpu_keep_drain(void);
void gpu_keep_quit(void);
void snap_commit_wait(uint64_t v);
void snap_drain(int strict);
int snap_slot_free(uint64_t ticket);
uint64_t snap_take(id<MTLTexture> src, double period, const int crop[4], int *whole, id<MTLTexture> *out_tex);
uint64_t present_enqueue(const tex_t *t, double period, const int crop[4], uint64_t ev_val, unsigned flags, uint64_t *copy);
