// Periodic profiling closes at a frame boundary even when every frame is selected, rotates slots across in-flight frames without starting mid-frame, chains heaps past 2,048 encoders, and filters DM_NVN_GPUPROF_MIN on sum, span, GPU time, or overflow.
// Fake counter / event objects exercise production heap ownership without a GPU.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static uint64_t g_test_gap_ns;
@interface ProfileHeap : NSObject
@property int invalidations, resolutions;
@property NSUInteger last_len;
@end
@implementation ProfileHeap
- (void)invalidateCounterRange:(NSRange)range { (void)range; _invalidations++; }
- (NSData *)resolveCounterRange:(NSRange)range {
    _resolutions++; _last_len = range.length;
    uint64_t values[GP_MAX];
    for (NSUInteger i = 0; i < range.length; i += 2) {
        uint64_t start = 1000 + (i / 2) * (200 + g_test_gap_ns);
        values[i] = start;
        if (i + 1 < range.length) values[i + 1] = start + 100;
    }
    return [NSData dataWithBytes:values length:range.length * sizeof *values];
}
@end
@interface ProfileDevice : NSObject
@property int heaps_made;
@end
@implementation ProfileDevice
- (uint64_t)queryTimestampFrequency { return 1000000000; }
- (id)newCounterHeapWithDescriptor:(MTL4CounterHeapDescriptor *)d error:(NSError **)er {
    (void)d; (void)er; _heaps_made++; return [ProfileHeap new];
}
@end
@interface ProfileEvent : NSObject
@property NSMutableArray *blocks;
@property NSMutableArray *values;
@property int registrations;
@end
@implementation ProfileEvent
- (instancetype)init { self = [super init]; _blocks = [NSMutableArray new]; _values = [NSMutableArray new]; return self; }
- (void)notifyListener:(MTLSharedEventListener *)listener atValue:(uint64_t)value block:(MTLSharedEventNotificationBlock)block {
    (void)listener;
    [_blocks addObject:[block copy]]; [_values addObject:@(value)]; _registrations++;
}
- (uint64_t)lastValue { return _values.count ? [_values.lastObject unsignedLongLongValue] : 0; }
- (void)completeNext {
    CHECK(_blocks.count > 0, "the sampled frame registered a completion report");
    if (!_blocks.count) return;
    MTLSharedEventNotificationBlock block = _blocks[0]; uint64_t val = [_values[0] unsignedLongLongValue];
    [_blocks removeObjectAtIndex:0]; [_values removeObjectAtIndex:0];
    block((id)self, val);
}
- (void)completeAll { while (_blocks.count) [self completeNext]; }
@end
// A draw pass answers only the render encoder's timestamp selector, an upload encoder only the compute one: a stamp sent to the wrong kind throws, as Metal 4's encoders do.
@interface ProfileRender : NSObject
@property int stamps; @property NSUInteger last; @property(strong) id lastHeap;
@end
@implementation ProfileRender
- (void)writeTimestampWithGranularity:(MTL4TimestampGranularity)g afterStage:(MTLRenderStages)s intoHeap:(id)h atIndex:(NSUInteger)i { (void)g; (void)s; _lastHeap = h; _stamps++; _last = i; }
@end
@interface ProfileCompute : NSObject
@property int stamps, dispatches, indirect_dispatches;
@end
@implementation ProfileCompute
- (void)writeTimestampWithGranularity:(MTL4TimestampGranularity)g intoHeap:(id)h atIndex:(NSUInteger)i { (void)g; (void)h; (void)i; _stamps++; }
- (void)dispatchThreadgroups:(MTLSize)n threadsPerThreadgroup:(MTLSize)t { (void)n; (void)t; _dispatches++; }
- (void)dispatchThreadgroupsWithIndirectBuffer:(MTLGPUAddress)b threadsPerThreadgroup:(MTLSize)t { (void)b; (void)t; _indirect_dispatches++; }
@end

int main(void) { @autoreleasepool {
    ProfileDevice *dev = [ProfileDevice new]; ProfileEvent *event = [ProfileEvent new];
    g_dev = (id)dev; g_ev = (id)event;
    setenv("DM_NVN_GPUPROF", "every:1", 1);
    atomic_store(&g_cur_frame, 0); gp_begin(nil, 'C', nil); CHECK(!g_gp_state, "frame zero is not profiled");

    // Four consecutive every:1 frames can all be in flight simultaneously on separate slots without dropping encoder 0.
    for (uint64_t frame = 1; frame <= GP_SLOTS; frame++) {
        atomic_store(&g_cur_frame, frame); gp_begin(nil, 'C', nil); gp_end(nil);
        CHECK(g_gp_state == 1 && g_gp_frame == frame && g_gp_n == 1, "consecutive in-flight every:1 frame starts from encoder 0");
        gp_begin(nil, 'C', nil); gp_end(nil);
        CHECK(g_gp_n == 2, "all encoders in the frame share its sample");
        g_fence = frame * 10;
    }
    // Advancing to frame 5 closes frame 4, filling all GP_SLOTS pending reports. Frame 5 must skip completely and never start mid-frame when slot 0 frees.
    atomic_store(&g_cur_frame, GP_SLOTS + 1); gp_begin(nil, 'C', nil); gp_end(nil);
    CHECK(g_gp_state == 0 && g_gp_skip_frame == GP_SLOTS + 1, "frame skipped cleanly when all slots are busy");
    CHECK(event.registrations == GP_SLOTS && event.lastValue == GP_SLOTS * 10, "each closed frame waits for its own committed fence");
    [event completeNext];
    gp_begin(nil, 'C', nil); gp_end(nil);
    CHECK(g_gp_state == 0 && g_gp_n == 0, "a frame skipped at its start never starts profiling mid-frame once a slot frees");
    // Frame 6 now claims the freed slot from encoder 0.
    atomic_store(&g_cur_frame, GP_SLOTS + 2); gp_begin(nil, 'C', nil); gp_end(nil);
    CHECK(g_gp_state == 1 && g_gp_frame == GP_SLOTS + 2 && g_gp_n == 1, "the following frame starts cleanly from encoder 0");
    g_fence = 60;
    atomic_store(&g_cur_frame, GP_SLOTS + 3); gp_begin(nil, 'C', nil); gp_end(nil);
    [event completeAll];
    for (int s = 0; s < GP_SLOTS; s++) CHECK(!atomic_load(&g_gp_slots[s].busy), "completed reports release every slot");

    // Sparse periodic selection also closes without waiting for a later unprofiled commit.
    g_gp_every = 5; g_gp_state = 0; g_gp_slot = -1; g_gp_skip_frame = 0;
    int regs0 = event.registrations;
    atomic_store(&g_cur_frame, 10); gp_begin(nil, 'C', nil); gp_end(nil); g_fence = 100;
    atomic_store(&g_cur_frame, 11); gp_begin(nil, 'C', nil); [event completeAll];
    CHECK(event.registrations == regs0 + 1, "sparse periodic selection reports per frame");

    // An upload flush ending its own encoder inside a profiled draw pass (#531) leaves the pass's label alone; the pass's own end still stamps it.
    ProfileRender *pass = [ProfileRender new]; ProfileCompute *upload = [ProfileCompute new];
    atomic_store(&g_cur_frame, 15); gp_begin(pass, 'R', nil); int k = g_gp_cur;
    @try { gp_end(upload); } @catch (NSException *x) { CHECK(0, "another queue's encoder got the open pass's timestamp"); }
    CHECK(upload.stamps == 0 && g_gp_cur == k, "another queue's encoder does not close the open pass");
    gp_end(pass); CHECK(pass.stamps == 2 && pass.last == 2 * (NSUInteger)k + 1 && g_gp_cur < 0, "the pass's own end writes its end stamp");
    CHECK(g_gp_lab[k].cpu_begin > 0 && g_gp_lab[k].cpu_end >= g_gp_lab[k].cpu_begin, "profiled encoder records monotonic submit-thread CPU begin and end");
    gp_begin(pass, 'R', nil); int open_k = g_gp_cur;
    CHECK(g_gp_lab[open_k].cpu_begin >= g_gp_lab[k].cpu_begin && g_gp_lab[open_k].cpu_end == 0, "unclosed encoder leaves cpu_end zero until gp_end");
    g_fence = 150; atomic_store(&g_cur_frame, 16); gp_begin(nil, 'C', nil); [event completeAll];

    // >2,048 encoders chain across multiple counter heaps in one slot without dropping encoders.
    g_gp_every = 1;
    atomic_store(&g_cur_frame, 20);
    for (int i = 0; i < GP_ENC_CHUNK + 452; i++) { gp_begin(pass, 'R', nil); gp_end(pass); }
    int multi_slot = g_gp_slot;
    CHECK(g_gp_n == GP_ENC_CHUNK + 452 && g_gp_dropped == 0 && g_gp_slots[multi_slot].heaps_used == 2, "2,500 encoders chain cleanly across two counter heaps");
    ProfileHeap *h0 = (ProfileHeap *)g_gp_slots[multi_slot].heaps[0];
    ProfileHeap *h1 = (ProfileHeap *)g_gp_slots[multi_slot].heaps[1];
    CHECK(h0 != nil && h1 != nil && h0 != h1 && pass.lastHeap == h1 && pass.last == 2 * 451 + 1, "encoders past 2,048 stamp into the second counter heap");
    int h0_res = h0.resolutions, h1_res = h1.resolutions;
    g_fence = 200; atomic_store(&g_cur_frame, 21); gp_begin(nil, 'C', nil); [event completeNext];
    CHECK(h0.resolutions == h0_res + 1 && h0.last_len == GP_MAX && h1.resolutions == h1_res + 1 && h1.last_len == 2 * 452, "completion resolves every chained counter heap");
    g_fence = 210; atomic_store(&g_cur_frame, 22); gp_begin(nil, 'C', nil); [event completeAll];

    // DM_NVN_GPUPROF_MIN filters on encoder sum, span (inter-encoder gaps), mtl_gpu_ms, and overflow.
    g_gp_min_ms = 80.0; g_gp_quiet = 1; g_gp_reported = 0; g_gp_state = 0; g_gp_slot = -1;
    // 1) Fast frame (< 80 ms sum, span, GPU) is suppressed.
    g_test_gap_ns = 0;
    atomic_store(&g_cur_frame, 30); gp_begin(nil, 'C', nil); gp_end(nil); gp_begin(nil, 'C', nil); gp_end(nil);
    g_fence = 300; atomic_store(&g_cur_frame, 31); gp_begin(nil, 'C', nil); [event completeNext];
    CHECK(g_gp_reported == 0 && g_gp_quiet == 2, "fast frame below DM_NVN_GPUPROF_MIN is suppressed");
    // 2) Tiny encoder sum (0.0002 ms) but wide inter-encoder gap (span = 120 ms) is reported.
    g_test_gap_ns = 120000000ull;
    gp_end(nil); gp_begin(nil, 'C', nil); gp_end(nil);
    g_fence = 310; atomic_store(&g_cur_frame, 32); gp_begin(nil, 'C', nil); [event completeNext];
    CHECK(g_gp_reported == 1, "frame whose first-start-to-last-end span exceeds DM_NVN_GPUPROF_MIN is reported");
    // 3) Tiny encoder sum and span, but mtl_gpu_ms(frame) >= 80 ms, is reported.
    g_test_gap_ns = 0;
    gp_end(nil);
    double now_s = CACurrentMediaTime();
    gpu_tag_begin(32); gpu_tag_done(32, now_s - 0.25, now_s - 0.10);
    g_fence = 320; atomic_store(&g_cur_frame, 33); gp_begin(nil, 'C', nil); [event completeNext];
    CHECK(g_gp_reported == 2, "frame whose command-buffer GPU time exceeds DM_NVN_GPUPROF_MIN is reported");
    // 4) Overflow past GP_ENC_MAX is counted and reported even when timestamps are fast.
    gp_end(nil);
    for (int i = 1; i < GP_ENC_MAX + 3; i++) { gp_begin(nil, 'C', nil); gp_end(nil); }
    CHECK(g_gp_n == GP_ENC_MAX && g_gp_dropped == 3, "encoders past GP_ENC_MAX are counted as dropped");
    g_fence = 330; atomic_store(&g_cur_frame, 34); gp_begin(nil, 'C', nil); [event completeAll];
    CHECK(g_gp_reported == 3, "frame that overflowed GP_ENC_MAX is reported under DM_NVN_GPUPROF_MIN");

    // Compute encoders count direct and indirect dispatches via enc_c_dispatch*, report zero when none are encoded,
    // and count recorded dispatches once on the submit side without double-counting during encode-thread replay.
    g_gp_min_ms = 0; g_gp_state = 0; g_gp_slot = -1;
    atomic_store(&g_cur_frame, 40);
    ProfileCompute *comp = [ProfileCompute new];
    gp_begin(comp, 'C', nil); int k_disp = g_gp_cur;
    enc_c_dispatch(comp, MTLSizeMake(2, 1, 1), MTLSizeMake(32, 1, 1));
    enc_c_dispatch_indirect(comp, 0x1000000ull, MTLSizeMake(64, 1, 1));
    enc_c_dispatch(comp, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    gp_end(comp);
    CHECK(g_gp_lab[k_disp].w == 3 && comp.dispatches == 2 && comp.indirect_dispatches == 1,
          "direct and indirect dispatches are counted per dispatch on the compute encoder");
    gp_begin(comp, 'C', nil); int k_empty = g_gp_cur;
    gp_end(comp);
    CHECK(g_gp_lab[k_empty].w == 0, "compute encoder with no dispatches reports zero");

    rec_blk blk = {0}; g_rb_cur = &blk; rec_singletons_init();
    gp_begin(g_rec_enc_singleton, 'C', nil); int k_rec = g_gp_cur;
    enc_c_dispatch(g_rec_enc_singleton, MTLSizeMake(4, 1, 1), MTLSizeMake(32, 1, 1));
    enc_c_dispatch_indirect(g_rec_enc_singleton, 0x2000000ull, MTLSizeMake(64, 1, 1));
    gp_end(g_rec_enc_singleton);
    CHECK(g_gp_lab[k_rec].w == 2, "recorded direct and indirect dispatches count once at record time");
    uint32_t disp_before = g_gp_disp;
    g_rx_enc = comp;
    for (const uint64_t *p = blk.w, *end = blk.w + blk.n; p < end; ) {
        uint64_t hdr = *p++;
        uint32_t op = (uint32_t)(hdr & 0xffffu), nobj = (uint32_t)((hdr >> 16) & 0xffffu), nargs = (uint32_t)(hdr >> 32);
        rec_exec(op, nobj, p);
        p += nargs;
    }
    g_rx_enc = nil; g_rb_cur = NULL;
    CHECK(g_gp_disp == disp_before && comp.dispatches == 3 && comp.indirect_dispatches == 2,
          "replaying recorded dispatches on the encode thread does not double-count");
    g_fence = 400; atomic_store(&g_cur_frame, 41); gp_begin(nil, 'C', nil); [event completeAll];

    printf("t_gpuprof: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
