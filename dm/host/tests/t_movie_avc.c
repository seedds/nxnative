// Synthetic SPS prefixes and pixel buffers, no game files. Exercise the real
// parameter-set selection, output queue and end-of-stream drain without requiring a hardware codec. Only second_movie and
// format_while_session_ends decode real H.264, three synthetic key frames, with VideoToolbox.
// Include the real decoder, without registering unrelated SDK hooks in this test.
#include "../hle.h"
#undef HLE_FORCE
#define HLE_FORCE(mangled, why, ret, cname, ...) static ret cname(__VA_ARGS__)
#include <VideoToolbox/VideoToolbox.h>
static OSStatus synthetic_decode(VTDecompressionSessionRef, CMSampleBufferRef, VTDecodeFrameFlags, void *, VTDecodeInfoFlags *);
#define VTDecompressionSessionDecodeFrame synthetic_decode
#include "../hle_movie_avc.h"
static mavc *held_mavc_new(struct movie_vt_control *);   // configure_lock
#define mavc_new held_mavc_new
#include "../hle_movie.c"
#undef mavc_new
static CFPropertyListRef held_extension(CMFormatDescriptionRef, CFStringRef);   // format_while_session_ends
#define CMFormatDescriptionGetExtension held_extension
#include "../hle_movie_avc.c"
#undef CMFormatDescriptionGetExtension
#undef VTDecompressionSessionDecodeFrame
#include <assert.h>
#include "movie_client.h"

uint64_t now_ns(void) { return 1; }
__thread _Atomic int dm_host_work;   // hle_thread.c
// Pause only the test acquisition at its deferred-event lock, after it released
// the decoder queue lock, to order a concurrent Flush / Stop without sleeps.
static pthread_mutex_t rearm_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t rearm_cv = PTHREAD_COND_INITIALIZER;
static _Thread_local int pause_rearm;
static int rearm_waiting, rearm_continue;
static pthread_mutex_t flush_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t flush_cv = PTHREAD_COND_INITIALIZER;
static _Thread_local pthread_mutex_t *flush_reset_mutex;
static _Thread_local int flush_after_reset;
static int flush_reset_waiting, flush_reset_continue, flush_fence_entered, flush_done;
static int pause_flush_fence, flush_fence_continue;
// A thread that finds contended_mutex taken says so before it waits (configure_lock). Relaxed: ThreadSanitizer must not take it for an order between the threads.
static pthread_mutex_t *contended_mutex;
static _Atomic int contended;
void dm_host_lock(pthread_mutex_t *m) {
    if (m == contended_mutex) {
        if (!pthread_mutex_trylock(m)) return;
        atomic_store_explicit(&contended, 1, memory_order_relaxed);
    }
    if (m == flush_reset_mutex) {
        // The initial deferred-event drop is complete; pause before reset.
        pthread_mutex_lock(&flush_mu); flush_reset_waiting = 1; pthread_cond_broadcast(&flush_cv);
        while (!flush_reset_continue) pthread_cond_wait(&flush_cv, &flush_mu);
        pthread_mutex_unlock(&flush_mu); flush_after_reset = 1;
    } else if (flush_after_reset && m == &g_dfmu) {
        pthread_mutex_lock(&flush_mu);
        flush_fence_entered = 1;
        pthread_cond_broadcast(&flush_cv);
        while (pause_flush_fence && !flush_fence_continue) pthread_cond_wait(&flush_cv, &flush_mu);
        pthread_mutex_unlock(&flush_mu);
    }
    if (m == &g_dfmu && pause_rearm) {
        pause_rearm = 0;
        pthread_mutex_lock(&rearm_mu); rearm_waiting = 1; pthread_cond_broadcast(&rearm_cv);
        while (!rearm_continue) pthread_cond_wait(&rearm_cv, &rearm_mu);
        pthread_mutex_unlock(&rearm_mu);
    }
    pthread_mutex_lock(m);
}
void dm_host_helper_qos(qos_class_t q) { (void)q; }
module_t *module_of(const void *p) { (void)p; return NULL; }   // md_syms: a build without inlining keeps its call
void *dm_guest_thread_spawn(void (*fn)(void *), void *arg, int prio, size_t stack_size) { (void)fn; (void)arg; (void)prio; (void)stack_size; return NULL; }   // fixtures start the signaller explicitly or inspect its queue

typedef struct { uint8_t p[512]; unsigned bit; } writer;
static void put(writer *w, unsigned v, unsigned n) {
    while (n--) { w->p[w->bit / 8] |= ((v >> n) & 1) << (7 - w->bit % 8); w->bit++; }
}
static void ue(writer *w, unsigned v) {
    unsigned n = 0, x = ++v;
    while (x >>= 1) n++;
    put(w, 0, n); put(w, v, n + 1);
}
static size_t sps(writer *w, unsigned profile, unsigned poc, unsigned chroma, int scaling) {
    *w = (writer){0}; put(w, 0x67, 8); put(w, profile, 8); put(w, 0, 8); put(w, 41, 8); ue(w, 0);
    if (profile == 100 || profile == 244) {
        ue(w, chroma); if (chroma == 3) put(w, 0, 1);
        ue(w, 0); ue(w, 0); put(w, 0, 1); put(w, scaling, 1);
        if (scaling) for (unsigned i = 0; i < (chroma == 3 ? 12u : 8u); i++) {
            put(w, i == 0, 1);
            if (!i) ue(w, 16); // delta_scale = -8, nextScale = 0: default matrix
        }
    }
    ue(w, 0); ue(w, poc); put(w, 1, 1); // prefix ends here; rbsp stop bit
    return (w->bit + 7) / 8;
}
static void queue_picture(mavc *a) {
    CVPixelBufferRef pb = NULL;
    assert(!CVPixelBufferCreate(NULL, 16, 16, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, NULL, &pb));
    CVPixelBufferLockBaseAddress(pb, 0);
    for (int i = 0; i < 2; i++) memset(CVPixelBufferGetBaseAddressOfPlane(pb, i), i ? 128 : 16,
                                      CVPixelBufferGetBytesPerRowOfPlane(pb, i) * CVPixelBufferGetHeightOfPlane(pb, i));
    CVPixelBufferUnlockBaseAddress(pb, 0);
    on_frame(a, NULL, 0, 0, pb, CMTimeMake(0, 1000000), kCMTimeInvalid);
    CVPixelBufferRelease(pb);
}
// Replace only decompression: the fixture's NAL headers are synthetic, not
// encoded media. Production still parses the access unit, builds its sample,
// passes its frame refcon, queues the callback and copies the output picture.
static int encoded_media;   // the packets are real H.264: leave them to VideoToolbox (second_movie, format_while_session_ends)
static OSStatus synthetic_decode(VTDecompressionSessionRef session, CMSampleBufferRef sample, VTDecodeFrameFlags flags,
                                void *source, VTDecodeInfoFlags *info) {
    if (encoded_media) return VTDecompressionSessionDecodeFrame(session, sample, flags, source, info);
    assert(!flags && !info);   // the production callback must remain synchronous
    uint8_t bytes[64]; CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sample); assert(block);
    size_t n = CMBlockBufferGetDataLength(block);
    assert(n <= sizeof bytes && !CMBlockBufferCopyDataBytes(block, 0, n, bytes));
    int marker = -1;
    for (size_t i = 0; i + 4 <= n;) {
        size_t len = (size_t)bytes[i] << 24 | (size_t)bytes[i + 1] << 16 | (size_t)bytes[i + 2] << 8 | bytes[i + 3]; i += 4;
        assert(len && len <= n - i);
        int type = bytes[i] & 31;
        if (type >= 1 && type <= 5) {
            assert(len >= 2 && (marker < 0 || marker == bytes[i + len - 1]));
            marker = bytes[i + len - 1];   // multiple slices still produce one picture; the synthetic payload ends in its identity
        }
        i += len;
    }
    if (marker < 0) return noErr;
    CVPixelBufferRef pb = NULL;
    assert(!CVPixelBufferCreate(NULL, 16, 16, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, NULL, &pb));
    CVPixelBufferLockBaseAddress(pb, 0);
    for (int i = 0; i < 2; i++) memset(CVPixelBufferGetBaseAddressOfPlane(pb, i), i ? 128 : marker,
                                      CVPixelBufferGetBytesPerRowOfPlane(pb, i) * CVPixelBufferGetHeightOfPlane(pb, i));
    CVPixelBufferUnlockBaseAddress(pb, 0);
    on_frame((mavc *)session, source, noErr, 0, pb, CMSampleBufferGetPresentationTimeStamp(sample), kCMTimeInvalid);
    CVPixelBufferRelease(pb);
    return noErr;
}
static mavc *synthetic_avc(void) {
    mavc *a = mavc_new(NULL); a->depth = 4;
    assert(!CMVideoFormatDescriptionCreate(NULL, kCMVideoCodecType_H264, 16, 16, NULL, &a->fd));
    a->vs = (VTDecompressionSessionRef)a;   // test-only sentinel; no hardware session
    return a;
}
static void synthetic_free(mavc *a) { a->vs = NULL; mavc_free(a); }
static void submit_picture(mavc *a, int short_sc, int idr, int marker, int64_t pts) {   // start codes of 3 bytes, or of 4 (zero_byte first)
    uint8_t au[12]; size_t n = 0;
    for (int slice = 0; slice < (idr ? 2 : 1); slice++) {
        if (!short_sc) au[n++] = 0;
        au[n++] = 0; au[n++] = 0; au[n++] = 1;
        au[n++] = idr ? 0x65 : 0x41; au[n++] = (uint8_t)marker;
    }
    assert(!mavc_decode(a, au, (int)n, pts));
}
// Packets and csd are Annex B (hle_movie_avc.c each_nal). Leading zero bytes are allowed before the first start code; a packet without a start code is refused whole,
// and NAL length prefixes are not read: 00 00 01 0d is a start code and a NAL header, not a 269-byte length (issue #629)
static void annex_b_only(void) {
    mavc *a = synthetic_avc(); uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    const uint8_t lead[] = {0, 0, 0, 0, 0, 1, 0x65, 50};
    assert(!mavc_decode(a, lead, sizeof lead, 0) && mavc_queued(a) == 1);
    const uint8_t lengths[] = {0, 0, 0, 2, 0x41, 51}, late[] = {0x41, 52, 0, 0, 1, 0x41, 53}, none[] = {0, 0, 0, 0};
    assert(mavc_decode(a, lengths, sizeof lengths, 1000) == -1 && mavc_decode(a, late, sizeof late, 1000) == -1);
    assert(mavc_decode(a, none, sizeof none, 1000) == -1 && mavc_decode(a, none, 0, 1000) == 0 && mavc_queued(a) == 1);
    assert(mavc_take(a, 1, out, 16, 16, &pts) && out[0] == 50 && !mavc_queued(a));
    synthetic_free(a);
    a = mavc_new(NULL); writer w; uint8_t ps[64] = {0, 0, 0, 1}; size_t n = sps(&w, 100, 2, 1, 0); memcpy(ps + 4, w.p, n);
    mavc_param_sets(a, ps, n + 4); assert(a->nsps == (int)n && a->depth == 0);
    size_t m = sps(&w, 100, 0, 1, 0); uint8_t len[64] = {0, 0, 0, (uint8_t)m}; memcpy(len + 4, w.p, m);   // a length-prefixed SPS
    a->dirty = 0; mavc_param_sets(a, len, m + 4); assert(!a->dirty && a->nsps == (int)n && a->depth == 0);
    mavc_free(a);
}
static void loop_order(int short_sc) {
    static const int decode[] = {0, 3, 1, 2, 6, 4, 5, 9, 7, 8, 11, 10};
    mavc *a = synthetic_avc(); uint8_t out[16 * 16 * 3 / 2]; int64_t pts; int got = 0;
    for (int loop = 0; loop < 3; loop++) for (int i = 0; i < 12; i++) {
        submit_picture(a, short_sc, !i, 16 + loop * 12 + decode[i], decode[i] * 1000);
        // md_avc takes at most one picture for each input packet.
        if (mavc_take(a, 0, out, 16, 16, &pts)) {
            assert(pts == (got % 12) * 1000 && out[0] == 16 + got); got++;
        }
    }
    while (mavc_take(a, 1, out, 16, 16, &pts)) {
        assert(pts == (got % 12) * 1000 && out[0] == 16 + got); got++;
    }
    assert(got == 36 && !mavc_queued(a));
    synthetic_free(a);
}
static void sequence_boundaries(void) {
    mavc *a = synthetic_avc(); uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    submit_picture(a, 1, 1, 90, 9000);
    submit_picture(a, 1, 0, 60, 6000);
    assert(!mavc_take(a, 0, out, 16, 16, &pts)); // a backward PTS alone is not a boundary
    const uint8_t sei[] = {0, 0, 1, 6, 128};
    assert(!mavc_decode(a, sei, sizeof sei, 0));
    assert(mavc_queued(a) == 2 && !mavc_take(a, 0, out, 16, 16, &pts));
    submit_picture(a, 1, 1, 16, 0);
    // Even a previous sequence shorter than the reorder depth is now complete.
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 6000 && out[0] == 60);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 9000 && out[0] == 90);
    assert(!mavc_take(a, 0, out, 16, 16, &pts)); // the new sequence still needs lookahead
    submit_picture(a, 0, 0, 17, 1000);
    assert(mavc_queued(a) == 2);
    mavc_drop(a); // Flush discards a populated queue, unlike the EOS drain
    assert(!mavc_queued(a) && !mavc_take(a, 1, out, 16, 16, &pts));
    submit_picture(a, 0, 1, 32, -1000);
    assert(!mavc_take(a, 0, out, 16, 16, &pts));
    assert(mavc_take(a, 1, out, 16, 16, &pts) && pts == -1000 && out[0] == 32);
    assert(!mavc_queued(a));
    a->depth = 0; // Baseline / POC type 2 still returns every picture immediately
    for (int i = 0; i < 3; i++) {
        submit_picture(a, 0, 1, 40 + i, 0);
        assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 0 && out[0] == 40 + i);
        assert(!mavc_queued(a));
    }
    synthetic_free(a);
}
// Real SPS/PPS and slice-header syntax, synthetic decoded pixels. The SPS describes four frame buffers (1080p, level 4.1),
// four sliding-window references, POC type 0 and a 4-bit POC/frame_num to exercise both wraps. No VUI restriction is needed.
static size_t escaped_nal(writer *w, uint8_t *out) {
    size_t n = 0; int zeros = 0;
    for (unsigned i = 0; i < (w->bit + 7) / 8; i++) {
        uint8_t v = w->p[i];
        if (zeros == 2 && v <= 3) { out[n++] = 3; zeros = 0; }
        out[n++] = v; zeros = v ? 0 : zeros + 1;
    }
    return n;
}
static void dpb_params_ex(mavc *a, unsigned profile, int refs, int frame_only, int restriction, int reorder, int capacity) {
    writer w = {0}; uint8_t nal[1024];
    put(&w, 0x67, 8); put(&w, profile, 8); put(&w, 0, 8); put(&w, 41, 8); ue(&w, 0);
    if (profile == 100) { ue(&w, 1); ue(&w, 0); ue(&w, 0); put(&w, 0, 2); } // chroma, bit depths, bypass, scaling list
    ue(&w, 0); ue(&w, 0); ue(&w, 0); ue(&w, (unsigned)refs); put(&w, 0, 1);
    ue(&w, 119); ue(&w, frame_only ? 67 : 33); put(&w, (unsigned)frame_only, 1);
    if (!frame_only) put(&w, 1, 1); // mb_adaptive_frame_field_flag
    put(&w, 1, 1); put(&w, 0, 1);
    put(&w, restriction, 1);
    if (restriction) {
        put(&w, 0, 8); put(&w, 1, 1); put(&w, 1, 1);
        for (int i = 0; i < 4; i++) ue(&w, 0);
        ue(&w, (unsigned)reorder); ue(&w, (unsigned)capacity);
    }
    put(&w, 1, 1); size_t n = escaped_nal(&w, nal); keep_ps(a, nal, n);
    w = (writer){0}; put(&w, 0x68, 8); ue(&w, 0); ue(&w, 0); put(&w, 0, 2); ue(&w, 0);
    ue(&w, 0); ue(&w, 0); put(&w, 0, 3); ue(&w, 0); ue(&w, 0); ue(&w, 0); put(&w, 0, 3); put(&w, 1, 1);
    n = escaped_nal(&w, nal); keep_ps(a, nal, n); a->dirty = 0; // the sentinel session substitutes decompression only
}
static void dpb_params(mavc *a, unsigned profile, int refs, int restriction, int reorder, int capacity) {
    dpb_params_ex(a, profile, refs, 1, restriction, reorder, capacity);
}
static void dpb_picture_ex(mavc *a, int idr, int reference, int slice_type, int frame, int poc, int marker, int64_t pts,
                           int field_pic, int idr_discard, int idr_lt, const avc_mmco *mmco, int nmmco) {
    writer w = {0}; uint8_t au[1024] = {0, 0, 0, 1};
    put(&w, idr ? 0x65 : reference ? 0x41 : 1, 8);
    ue(&w, 0); ue(&w, (unsigned)slice_type); ue(&w, 0); put(&w, (unsigned)frame & 15, 4);
    if (!a->sp.frame_only) { put(&w, (unsigned)field_pic, 1); if (field_pic) put(&w, 0, 1); }
    if (idr) ue(&w, 0);
    put(&w, (unsigned)poc & 15, 4);
    if (!idr) {
        if (slice_type == 1) put(&w, 1, 1); // B direct prediction
        if (slice_type != 2) {
            put(&w, 0, 1); put(&w, 0, 1); // reference override, list 0 modification
            if (slice_type == 1) put(&w, 0, 1); // list 1 modification
        }
    }
    if (reference) {
        if (idr) { put(&w, (unsigned)idr_discard, 1); put(&w, (unsigned)idr_lt, 1); }
        else if (nmmco >= 0) {
            put(&w, 1, 1);
            for (int i = 0; i < nmmco; i++) {
                ue(&w, mmco[i].op);
                if (mmco[i].op == 1 || mmco[i].op == 3) ue(&w, mmco[i].a);
                if (mmco[i].op == 2) ue(&w, mmco[i].a);
                if (mmco[i].op == 3 || mmco[i].op == 6) ue(&w, mmco[i].b);
                if (mmco[i].op == 4) ue(&w, mmco[i].a);
            }
            ue(&w, 0);
        } else put(&w, 0, 1);
    }
    put(&w, 1, 1); while (w.bit % 8) put(&w, 0, 1); put(&w, (unsigned)marker, 8);
    size_t n = escaped_nal(&w, au + 4);
    assert(!mavc_decode(a, au, (int)n + 4, pts));
}
static void dpb_picture(mavc *a, int idr, int reference, int frame, int poc, int marker, int64_t pts, int adaptive) {
    dpb_picture_ex(a, idr, reference, idr ? 2 : reference ? 0 : 1, frame, poc, marker, pts,
                   0, idr ? adaptive : 0, 0, NULL, !idr && adaptive ? 0 : -1);
}
static int64_t dpb_time(int frame, int cadence) {
    if (cadence == 0) return 0; // POC still orders streams with no useful timestamps
    if (cadence == 1) return frame <= 8 ? frame * 2000 : 16000 + (frame - 8) * 1000; // later intervals shrink: the PR released future pictures early
    return frame * 4000; // a later sequence has a slower cadence
}
static void dpb_check_output(mavc *a, int flush, int cadence, int *got) {
    uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    while (mavc_take(a, flush, out, 16, 16, &pts)) {
        assert(out[0] == 16 + *got && pts == dpb_time(*got, cadence)); (*got)++;
    }
}
static void dpb_order(void) {
    mavc *a = synthetic_avc(); dpb_params(a, 100, 4, 0, 0, 0);
    assert(a->sp.valid && a->pp.valid && a->sp.refs == 4 && a->sp.dpb == 4 && a->sp.reorder == 4);
    for (int cadence = 0; cadence < 3; cadence++) {
        int got = 0, ref = 0;
        // 73 pictures: both POC and frame_num wrap, and non-reference pictures precede their already decoded reference in output order.
        dpb_picture(a, 1, 1, 0, 0, 16, 0, 0);
        for (int group = 1; group <= 24; group++) {
            int p = group * 3; ref++;
            dpb_picture(a, 0, 1, ref, 2 * p, 16 + p, dpb_time(p, cadence), 0); dpb_check_output(a, 0, cadence, &got);
            for (int b = p - 2; b < p; b++) {
                dpb_picture(a, 0, 0, ref + 1, 2 * b, 16 + b, dpb_time(b, cadence), 0); dpb_check_output(a, 0, cadence, &got);
            }
        }
        assert(a->ordered && got == 72 && mavc_queued(a) == 1 && !mavc_ready(a));
        dpb_check_output(a, 1, cadence, &got); assert(got == 73);
        if (cadence == 1) { mavc_drop(a); assert(!a->ordered && !mavc_ready(a)); }
    }
    synthetic_free(a);
}
// Another valid layout: three references leave room to retain a B-picture before a later decoded B-picture with a lower POC.
// Odd POCs also rule out treating POC + 2 as a universal next-picture guarantee.
static void dpb_reordered_b(void) {
    mavc *a = synthetic_avc(); dpb_params(a, 100, 3, 0, 0, 0);
    const int poc[] = {0, 5, 3, 1, 9, 7}, rank[] = {0, 3, 2, 1, 5, 4};
    int frame = 0, got = 0; uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    for (int i = 0; i < 6; i++) {
        int reference = i == 0 || i == 1 || i == 4;
        dpb_picture(a, !i, reference, i ? frame + 1 : 0, poc[i], 16 + rank[i], rank[i] * 1000, 0);
        if (i && reference) frame++;
        while (mavc_take(a, 0, out, 16, 16, &pts)) { assert(out[0] == 16 + got && pts == got * 1000); got++; }
        if (i == 3) assert(got == 0); // no DPB bump was justified before the lower-POC B-picture arrived
    }
    assert(a->ordered && got == 3);
    while (mavc_take(a, 1, out, 16, 16, &pts)) { assert(out[0] == 16 + got && pts == got * 1000); got++; }
    assert(got == 6);
    // An IDR with no_output_of_prior_pics_flag discards the preceding sequence's pending output.
    dpb_picture(a, 1, 1, 0, 0, 32, 0, 0);
    dpb_picture(a, 0, 1, 1, 4, 33, 1000, 0); assert(mavc_queued(a) == 2);
    dpb_picture(a, 1, 1, 0, 0, 48, 0, 1); assert(mavc_queued(a) == 1);
    assert(mavc_take(a, 1, out, 16, 16, &pts) && out[0] == 48 && !pts);
    synthetic_free(a);
}
static void dpb_limits(void) {
    mavc *a = synthetic_avc(); dpb_params(a, 100, 4, 1, 1, 4);
    assert(a->sp.valid && a->sp.reorder == 1);
    dpb_picture(a, 1, 1, 0, 0, 16, 0, 0);
    dpb_picture(a, 0, 1, 1, 6, 19, 3000, 0);
    uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 0 && !mavc_ready(a));
    // A future reference at 3000 is not next merely because earlier PTS gaps were 3000.
    dpb_picture(a, 0, 0, 2, 2, 17, 1000, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 1000 && !mavc_ready(a));
    dpb_picture(a, 0, 0, 2, 4, 18, 2000, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 2000 && !mavc_ready(a));
    // An IDR drains the old sequence and starts its own DPB, even with restarting PTS.
    dpb_picture(a, 1, 1, 0, 0, 32, 0, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 3000 && !mavc_ready(a));
    // A frame_num gap drops exact DPB fullness tracking while keeping POC presentation order (even with zero PTS).
    mavc_drop(a); dpb_picture(a, 1, 1, 0, 0, 16, 0, 0); assert(a->ordered && a->dpb_tracked);
    dpb_picture(a, 0, 1, 3, 6, 19, 0, 0); assert(a->ordered && !a->dpb_tracked);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && out[0] == 16 && !pts && !mavc_ready(a));
    dpb_picture(a, 0, 0, 4, 2, 17, 0, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && out[0] == 17 && !pts && !mavc_ready(a));
    dpb_picture(a, 0, 0, 4, 4, 18, 0, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && out[0] == 18 && !pts && !mavc_ready(a));
    assert(mavc_take(a, 1, out, 16, 16, &pts) && out[0] == 19 && !pts && !mavc_queued(a));
    // An invalid MMCO operation falls back to PTS lookahead.
    mavc_drop(a); dpb_picture(a, 1, 1, 0, 0, 32, 0, 0);
    const avc_mmco bad_op = {.op = 7};
    dpb_picture_ex(a, 0, 1, 0, 1, 6, 33, 1000, 0, 0, 0, &bad_op, 1); assert(!a->ordered && !a->dpb_tracked);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && pts == 0 && !mavc_ready(a));
    mavc_drop(a); dpb_params(a, 100, 4, 1, 5, 4); assert(!a->sp.valid); // reorder exceeds capacity
    dpb_params(a, 100, 4, 1, 2, 3); assert(!a->sp.valid); // capacity cannot hold the declared four references
    dpb_params(a, 100, 4, 1, 2, 5); assert(!a->sp.valid); // exceeds the level limit
    // Baseline stays immediate even when its complete SPS has POC type 0 and no VUI reorder restriction.
    dpb_params(a, 66, 4, 0, 0, 0); assert(a->sp.valid && a->sp.poc == 0 && a->sp.reorder == 4 && !a->depth);
    dpb_picture(a, 1, 1, 0, 0, 16, 0, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && out[0] == 16 && !mavc_queued(a));
    dpb_picture(a, 0, 1, 1, 2, 17, 1000, 0);
    assert(mavc_take(a, 0, out, 16, 16, &pts) && out[0] == 17 && pts == 1000 && !mavc_queued(a));
    synthetic_free(a);
}
// Adaptive reference marking (MMCO 1–6), long-term references and MBAFF frame pictures:
// CRI Sofdec2 hands zero timestamps to the decoder, so B-pyramid streams with MMCO 1 must keep POC ordering.
static void dpb_adaptive_and_long_term(void) {
    mavc *a = synthetic_avc(); uint8_t out[16 * 16 * 3 / 2]; int64_t pts;
    // 1. Hierarchical B-pyramid strict with MMCO 1 and zero PTS (max_num_reorder_frames = 2, max_dec_frame_buffering = 4).
    dpb_params(a, 100, 4, 1, 2, 4);
    int got = 0;
    const avc_mmco m1_prev = {.op = 1, .a = 0};  // unmark frame_num - 1 (the B-ref)
    const avc_mmco m1_old  = {.op = 1, .a = 3};  // unmark frame_num - 4 (the oldest ref)
    dpb_picture_ex(a, 1, 1, 2, 0, 0, 16 + 0, 0, 0, 0, 0, NULL, -1); // I0 (fn 0)
    dpb_picture_ex(a, 0, 1, 0, 1, 4, 16 + 4, 0, 0, 0, 0, NULL, -1); // P4 (fn 1)
    dpb_picture_ex(a, 0, 1, 1, 2, 2, 16 + 2, 0, 0, 0, 0, NULL, -1); // B2 ref (fn 2)
    dpb_picture_ex(a, 0, 0, 1, 3, 1, 16 + 1, 0, 0, 0, 0, NULL, -1); // B1 (fn 3)
    dpb_picture_ex(a, 0, 0, 1, 3, 3, 16 + 3, 0, 0, 0, 0, NULL, -1); // B3 (fn 3)
    while (mavc_take(a, 0, out, 16, 16, &pts)) { assert(out[0] == 16 + got && !pts); got++; }
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 3 && got == 3);
    // P8 (fn 3) marks B2 (fn 2) unused with MMCO 1; B6 ref (fn 4) marks I0 (fn 0) unused with MMCO 1.
    dpb_picture_ex(a, 0, 1, 0, 3, 8, 16 + 8, 0, 0, 0, 0, &m1_prev, 1);
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 3);
    dpb_picture_ex(a, 0, 1, 1, 4, 6, 16 + 6, 0, 0, 0, 0, &m1_old, 1);
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 3);
    dpb_picture_ex(a, 0, 0, 1, 5, 5, 16 + 5, 0, 0, 0, 0, NULL, -1); // B5
    dpb_picture_ex(a, 0, 0, 1, 5, 7, 16 + 7, 0, 0, 0, 0, NULL, -1); // B7
    while (mavc_take(a, 0, out, 16, 16, &pts)) { assert(out[0] == 16 + got && !pts); got++; }
    assert(got == 7 && mavc_queued(a) == 2 && !mavc_ready(a));
    while (mavc_take(a, 1, out, 16, 16, &pts)) { assert(out[0] == 16 + got && !pts); got++; }
    assert(got == 9 && !mavc_queued(a));

    // 2. Long-term references (IDR long_term_reference_flag, MMCO 4, 3, 6, 2) and MMCO 5 sequence/POC/frame_num reset.
    mavc_drop(a); got = 0;
    dpb_picture_ex(a, 1, 1, 2, 0, 0, 32 + 0, 0, 0, 0, 1, NULL, -1); // IDR long-term idx 0
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 1 && a->max_lt_idx == 0);
    const avc_mmco lt_setup[] = {{.op = 4, .a = 3}, {.op = 6, .b = 1}}; // max_lt=2, mark current as lt 1
    dpb_picture_ex(a, 0, 1, 0, 1, 6, 32 + 3, 0, 0, 0, 0, lt_setup, 2);
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 2 && a->max_lt_idx == 2);
    dpb_picture_ex(a, 0, 0, 1, 2, 2, 32 + 1, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 4, 32 + 2, 0, 0, 0, 0, NULL, -1);
    while (mavc_take(a, 0, out, 16, 16, &pts)) { assert(out[0] == 32 + got && !pts); got++; }
    assert(got == 2);
    // P (fn 2, poc 8) short-term, then P (fn 3, poc 10) promotes fn 2 -> lt 2 (MMCO 3) and unmarks lt 0 (MMCO 2).
    dpb_picture_ex(a, 0, 1, 0, 2, 8, 32 + 4, 0, 0, 0, 0, NULL, -1);
    const avc_mmco lt_prom[] = {{.op = 3, .a = 0, .b = 2}, {.op = 2, .a = 0}};
    dpb_picture_ex(a, 0, 1, 0, 3, 10, 32 + 5, 0, 0, 0, 0, lt_prom, 2);
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 3);
    // MMCO 5 (fn 4, poc 12): drains all earlier pictures in POC order, resets POC and frame_num to 0.
    const avc_mmco m5 = {.op = 5};
    dpb_picture_ex(a, 0, 1, 0, 4, 12, 32 + 6, 0, 0, 0, 0, &m5, 1);
    assert(a->ordered && a->dpb_tracked && avc_active_count(a) == 1 && a->prev_frame == 0 && a->prev_lsb == 0);
    while (mavc_take(a, 0, out, 16, 16, &pts)) { assert(out[0] == 32 + got && !pts); got++; }
    assert(got == 6 && mavc_queued(a) == 1 && !mavc_ready(a)); // 32+6 (MMCO 5, poc 0) waits in new sequence
    // Next B-group after MMCO 5 starts at frame_num 1, poc 6/2/4 with zero PTS.
    dpb_picture_ex(a, 0, 1, 0, 1, 6, 32 + 9, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 2, 32 + 7, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 4, 32 + 8, 0, 0, 0, 0, NULL, -1);
    while (mavc_take(a, 1, out, 16, 16, &pts)) { assert(out[0] == 32 + got && !pts); got++; }
    assert(got == 10 && a->ordered && a->dpb_tracked);

    // 3. MMCO 1 targeting a nonexistent reference drops DPB tracking but preserves POC ordering.
    mavc_drop(a);
    dpb_picture_ex(a, 1, 1, 2, 0, 0, 64 + 0, 0, 0, 0, 0, NULL, -1);
    const avc_mmco miss = {.op = 1, .a = 5};
    dpb_picture_ex(a, 0, 1, 0, 1, 6, 64 + 3, 0, 0, 0, 0, &miss, 1);
    assert(a->ordered && !a->dpb_tracked);
    dpb_picture_ex(a, 0, 0, 1, 2, 2, 64 + 1, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 4, 64 + 2, 0, 0, 0, 0, NULL, -1);
    got = 0; while (mavc_take(a, 1, out, 16, 16, &pts)) { assert(out[0] == 64 + got && !pts); got++; }
    assert(got == 4);

    // 4. frame_mbs_only_flag = 0: frame-coded MBAFF pictures keep POC/DPB tracking; field pictures fall back.
    mavc_drop(a); dpb_params_ex(a, 100, 4, 0, 1, 2, 4);
    assert(a->sp.valid && !a->sp.frame_only && a->sp.reorder == 2);
    dpb_picture_ex(a, 1, 1, 2, 0, 0, 80 + 0, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 1, 0, 1, 6, 80 + 3, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 2, 80 + 1, 0, 0, 0, 0, NULL, -1);
    dpb_picture_ex(a, 0, 0, 1, 2, 4, 80 + 2, 0, 0, 0, 0, NULL, -1);
    assert(a->ordered && a->dpb_tracked);
    got = 0; while (mavc_take(a, 1, out, 16, 16, &pts)) { assert(out[0] == 80 + got && !pts); got++; }
    assert(got == 4);
    dpb_picture_ex(a, 0, 1, 0, 2, 8, 84, 0, 1, 0, 0, NULL, -1); // field_pic_flag = 1
    assert(!a->ordered && !a->dpb_tracked);
    synthetic_free(a);
}
// Ready output without another input packet: all slots occupied, release, then resume until only the codec's pending reference remains.
static void pump_due(void) {
    static mdec_t d; d = (mdec_t){.type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .nout = 1, .started = 1, .w = 16, .h = 16};
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
    assert(!pthread_create(&d.wk, NULL, md_worker, &d));
    d.avc = synthetic_avc(); dpb_params(d.avc, 100, 4, 0, 0, 0);
    dpb_picture(d.avc, 1, 1, 0, 0, 16, 0, 0);
    for (int g = 1; g <= 3; g++) {
        dpb_picture(d.avc, 0, 1, g, 6 * g, 16 + 3 * g, g * 3000, 0);
        for (int b = 3 * g - 2; b < 3 * g; b++) dpb_picture(d.avc, 0, 0, g + 1, 2 * b, 16 + b, b * 1000, 0);
    }
    assert(mavc_ready(d.avc)); d.out[0].used = d.out[0].cli = 1;
    md_pump(&d); assert(!d.noutq && d.avc_due);
    void *self[2] = {NULL, &d}; int idx = 0, left; int64_t pts; uint32_t flags;
    for (int got = 0; got < 9; got++) {
        assert(md_rel(&d, idx) && d.noutq == 1);
        assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && d.out[idx].pic && pts == got * 1000 && !flags);
    }
    assert(!d.avc_due && mavc_queued(d.avc) == 1 && !mavc_ready(d.avc));
    md_defer_drop(&d); synthetic_free(d.avc); d.avc = NULL;
    md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
    for (int i = 0; i < MD_NOUT; i++) free(d.out[i].frm);
}
// One output per auto-cleared event, as Hagi consumes movie replacements.
// Run the real deferred signaller; replace only the guest EventType boundary.
typedef struct { int signalled, count, hold, entered, release; } movie_test_event;
static pthread_mutex_t event_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event_cv = PTHREAD_COND_INITIALIZER;
static void movie_test_signal(void *p) {
    movie_test_event *ev = p;
    pthread_mutex_lock(&event_mu);
    ev->entered = 1; pthread_cond_broadcast(&event_cv);
    while (ev->hold && !ev->release) pthread_cond_wait(&event_cv, &event_mu);
    ev->signalled = 1; ev->count++; pthread_cond_broadcast(&event_cv); pthread_mutex_unlock(&event_mu);
}
static void movie_test_wait(movie_test_event *ev) {
    struct timespec limit; assert(!clock_gettime(CLOCK_REALTIME, &limit)); limit.tv_sec += 2;
    pthread_mutex_lock(&event_mu);
    while (!ev->signalled) assert(!pthread_cond_timedwait(&event_cv, &event_mu, &limit));
    ev->signalled = 0; pthread_mutex_unlock(&event_mu);
}
static void event_unlock(void *mu) { pthread_mutex_unlock(mu); }
static void *movie_test_signaller(void *arg) {
    // Cancellation at its idle condition wait reacquires g_dfmu first.
    pthread_cleanup_push(event_unlock, &g_dfmu);
    md_defer_body(arg);
    pthread_cleanup_pop(1);
    return NULL;
}
static void output_batch(mdec_t *d) {
    pthread_mutex_lock(&d->mu); d->noutq = 4;
    for (int i = 0; i < 4; i++) { d->outq[i] = i; d->out[i].used = 1; d->out[i].pts = i * 33333; d->out[i].flags = i == 3 ? 4 : 0; }
    pthread_mutex_unlock(&d->mu);
}
static void *delayed_acquire(void *arg) {
    void *self[2] = {NULL, arg}; int idx, left; int64_t pts; uint32_t flags;
    pause_rearm = 1;
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == 0 && left == 3);
    return NULL;
}
static void *ordered_flush(void *arg) {
    mdec_t *d = arg;
    void *self[2] = {NULL, d}; flush_reset_mutex = &d->dmu;
    assert(!h_movie_Flush(self));
    pthread_mutex_lock(&flush_mu); flush_done = 1; pthread_cond_broadcast(&flush_cv); pthread_mutex_unlock(&flush_mu);
    return NULL;
}
static void output_flush_fence(void) {
    mdec_t d = {.type = MD_TYPE_AVC, .started = 1, .nout = 4};
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    movie_test_event output = {.hold = 1}; d.ev[1] = &output;
    output_batch(&d); G.signal = movie_test_signal;
    assert(!g_ndfq); g_dfthr = 1;
    pthread_t flusher, signaller; assert(!pthread_create(&flusher, NULL, ordered_flush, &d));
    pthread_mutex_lock(&flush_mu);
    while (!flush_reset_waiting) pthread_cond_wait(&flush_cv, &flush_mu);
    pthread_mutex_unlock(&flush_mu);
    // Flush has dropped pending events. A later event now sees ready output,
    // enters SignalEvent and is held there while Flush clears the output queue.
    md_defer_at(&d, 1, now_ns());
    assert(!pthread_create(&signaller, NULL, movie_test_signaller, NULL));
    pthread_mutex_lock(&event_mu);
    while (!output.entered) pthread_cond_wait(&event_cv, &event_mu);
    pthread_mutex_unlock(&event_mu);
    pthread_mutex_lock(&flush_mu); flush_reset_continue = 1; pthread_cond_broadcast(&flush_cv);
    while (!flush_fence_entered && !flush_done) pthread_cond_wait(&flush_cv, &flush_mu);
    assert(!flush_done && !d.noutq);   // queue reset alone must not let Flush return
    pthread_mutex_unlock(&flush_mu);
    pthread_mutex_lock(&event_mu); assert(!output.count); output.release = 1; pthread_cond_broadcast(&event_cv); pthread_mutex_unlock(&event_mu);
    movie_test_wait(&output);
    assert(!pthread_join(flusher, NULL) && flush_done && output.count == 1);
    assert(!pthread_cancel(signaller) && !pthread_join(signaller, NULL));
    md_defer_drop(&d); G.signal = NULL;
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu);
    puts("movie Flush: already-ready output notification completes before Flush returns, even after its initial event drop");
}
static void output_after_flush_reset(void) {
    mdec_t d = {.type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .nout = 2, .started = 1, .fmt_sent = 1, .w = 16, .h = 16};
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
    assert(!pthread_create(&d.wk, NULL, md_worker, &d));
    d.avc = synthetic_avc();
    movie_test_event output = {0}; d.ev[1] = &output; G.signal = movie_test_signal;
    assert(!g_ndfq); g_dfthr = 1;

    // Let Flush reset the decoder, then hold it at the fence. Keep the signaller
    // idle until Flush returns so a second drop would lose the new wake.
    flush_reset_continue = pause_flush_fence = 1;
    flush_fence_entered = flush_done = 0;
    pthread_t flusher; assert(!pthread_create(&flusher, NULL, ordered_flush, &d));
    pthread_mutex_lock(&flush_mu);
    while (!flush_fence_entered && !flush_done) pthread_cond_wait(&flush_cv, &flush_mu);
    assert(!flush_done);
    pthread_mutex_unlock(&flush_mu);

    void *self[2] = {NULL, &d}; int idx, left; int64_t pts; uint32_t flags;
    queue_picture(d.avc);
    assert(!h_movie_AcqIn(self, &idx, &left));
    assert(!h_movie_SendIn(self, idx, 0, 0, 777, 4));
    assert(d.noutq == 2 && g_ndfq == 1);
    pthread_mutex_lock(&flush_mu);
    flush_fence_continue = 1; pthread_cond_broadcast(&flush_cv);
    pthread_mutex_unlock(&flush_mu);
    assert(!pthread_join(flusher, NULL));

    pthread_t signaller; assert(!pthread_create(&signaller, NULL, movie_test_signaller, NULL));
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && d.out[idx].pic && !flags && left == 1);
    assert(md_rel(&d, idx));
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && pts == 777 && flags == 4 && !left);
    assert(md_rel(&d, idx));
    assert(!pthread_cancel(signaller) && !pthread_join(signaller, NULL));
    md_defer_drop(&d); G.signal = NULL;
    synthetic_free(d.avc); d.avc = NULL;
    md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
    for (int i = 0; i < MD_NOUT; i++) free(d.out[i].frm);
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu);
    pthread_mutex_destroy(&d.wmu); pthread_cond_destroy(&d.wcv);
    puts("movie Flush: a fresh picture and EOS queued after reset still signal after Flush returns");
}
static void output_notifications(void) {
    mdec_t d = {.type = MD_TYPE_AVC, .started = 1, .nout = 4};
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
    assert(!pthread_create(&d.wk, NULL, md_worker, &d));
    movie_test_event output = {0}, fence = {0};
    d.ev[1] = &output;
    mdec_t marker = {.started = 1}; marker.ev[3] = &fence; pthread_mutex_init(&marker.mu, NULL);
    G.signal = movie_test_signal;
    assert(!g_ndfq); g_dfthr = 1;   // explicitly run the real body below, not the guest-spawn stub
    void *self[2] = {NULL, &d}; int idx, left; int64_t pts; uint32_t flags;
    output_batch(&d);
    for (int i = 0; i < 4; i++) md_defer_at(&d, 1, now_ns());   // a completed batch coalesces before delivery
    assert(g_ndfq == 1);
    pthread_t signaller; assert(!pthread_create(&signaller, NULL, movie_test_signaller, NULL));
    for (int i = 0; i < 4; i++) {
        movie_test_wait(&output);
        assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left));
        assert(idx == i && pts == i * 33333 && left == 3 - i && flags == (i == 3 ? 4u : 0u));
        // Deliver Acquire's re-arm before Release (as happens while GetOutputBuffer copies a frame), then fence again:
        // Release must not fire a second event for the same queued output.
        if (left) { md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence); }
        assert(md_rel(&d, idx));
        if (left) { md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence); }
    }
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && idx == -1 && !left);
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == 4 && !output.signalled);
    // An acquisition can leave mu before Flush/Stop, but reach the deferred
    // queue afterwards. The old output notification must not survive either.
    for (int stop = 0; stop < 2; stop++) {
        output_batch(&d);
        pthread_mutex_lock(&rearm_mu); rearm_waiting = rearm_continue = 0; pthread_mutex_unlock(&rearm_mu);
        pthread_t acquirer; assert(!pthread_create(&acquirer, NULL, delayed_acquire, &d));
        pthread_mutex_lock(&rearm_mu);
        while (!rearm_waiting) pthread_cond_wait(&rearm_cv, &rearm_mu);
        pthread_mutex_unlock(&rearm_mu);
        assert(!(stop ? h_movie_Stop(self) : h_movie_Flush(self)));
        pthread_mutex_lock(&rearm_mu); rearm_continue = 1; pthread_cond_broadcast(&rearm_cv); pthread_mutex_unlock(&rearm_mu);
        assert(!pthread_join(acquirer, NULL));
        md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
        assert(output.count == 4 && !output.signalled && !d.noutq);
        assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && !left);
    }
    // A stopped decoder with a stale queued index neither hands it out nor signals.
    output_batch(&d);
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && !left);
    md_defer_at(&d, 1, now_ns());
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == 4 && !output.signalled);
    assert(!pthread_cancel(signaller) && !pthread_join(signaller, NULL));
    md_defer_drop(&d); md_defer_drop(&marker); G.signal = NULL; pthread_mutex_destroy(&marker.mu);
    md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu); pthread_mutex_destroy(&d.wmu); pthread_cond_destroy(&d.wcv);
    puts("movie output events: coalesced batch and EOS drain one per event; empty, stopped and concurrent Flush/Stop stay quiet");
}
// End of stream with three pictures held for reordering (POC type 0): an end-of-stream packet without data, nout output slots of which the client
// returns each one it takes. Every picture comes out without the end-of-stream flag, then one output without a picture carries it with the packet's time
static void drain(int nout) {
    static mdec_t d; d = (mdec_t){ .type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .nout = nout, .started = 1, .fmt_sent = 1, .w = 16, .h = 16 };
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
    assert(!pthread_create(&d.wk, NULL, md_worker, &d));
    md_avc_open(&d); writer w; size_t n = sps(&w, 100, 0, 1, 0); keep_ps(d.avc, w.p, n);
    for (int i = 0; i < 3; i++) queue_picture(d.avc);
    void *self[2] = { NULL, &d }; int got = 0, idx, left, inputs[MD_NIN]; int64_t pts; uint32_t flags;
    d.ninfree = MD_NIN; for (int i = 0; i < MD_NIN; i++) d.infree[i] = i;
    for (int i = 0; i < MD_NIN; i++) assert(!h_movie_AcqIn(self, &inputs[i], &left));
    // Hold every output so the actual Send entry point queues the first EOS without decoding it. The other three inputs were already held by the client.
    for (int i = 0; i < nout; i++) d.out[i].used = 1;
    for (int i = 0; i < MD_NIN; i++) assert(!h_movie_SendIn(self, inputs[i], 0, 0, 777 + i, 4));
    assert(d.in_eos && d.npend == 1 && d.pend[0].pts == 777 && d.ninfree == MD_NIN - 1 && !g_ndfq);
    assert(h_movie_AcqIn(self, &idx, &left) == MD_NO_INPUT);
    assert(h_movie_SendIn(self, inputs[0], 0, 0, 888, 4) == 0x100b);   // the first EOS is still queued, not a client-owned buffer
    assert(h_movie_SendIn(self, inputs[1], 0, 0, 888, 4) == 0x100b);   // an already returned late input is not returned twice
    assert(d.npend == 1 && d.ninfree == MD_NIN - 1);
    for (int i = 0; i < nout; i++) d.out[i].used = 0;
    md_pump(&d);
    // The pump's notifications coalesce. The client takes one output per auto-cleared event, including when the pump has finished and nothing more will be decoded.
    for (;;) {
        assert(g_ndfq == 1 && g_dfq[0].d == &d && g_dfq[0].ev == 1 && g_dfq[0].due == now_ns());
        md_defer_drop(&d);   // the guest consumed this notification before calling AcquireOutputBufferIndex
        assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left));
        if (++got < 4) assert(d.out[idx].pic && pts == 0 && !(flags & 4));
        else { assert(!d.out[idx].pic && pts == 777 && flags == 4 && !d.avc_drain && !mavc_queued(d.avc) && !left); break; }
        assert(md_rel(&d, idx));
    }
    assert(md_rel(&d, idx));
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && d.ninfree == MD_NIN && !g_ndfq);
    assert(h_movie_SendIn(self, inputs[0], 0, 0, 999, 4) == 0x100b && d.ninfree == MD_NIN);   // the consumed first EOS is no longer client-owned
    assert(!h_movie_Flush(self) && !d.in_eos);
    assert(!h_movie_AcqIn(self, &idx, &left));
    assert(!h_movie_SendIn(self, idx, 0, 0, 999, 4));
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && pts == 999 && flags == 4 && !left);
    assert(md_rel(&d, idx));
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT);
    md_defer_drop(&d);
    md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
    for (int i = 0; i < MD_NOUT; i++) free(d.out[i].frm);
}
// No output slots: submissions remain queued, so input ownership and the EOS commit can be checked independently of decode scheduling.
static void terminal_inputs(void) {
    mdec_t d = { .type = MD_TYPE_AVC, .mode = MD_MODE_CPU, .fmt_sent = 1, .started = 1, .ninfree = MD_NIN_AVC };
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    void *self[2] = { NULL, &d }; int inputs[MD_NIN_AVC], idx, left;
    for (int i = 0; i < MD_NIN_AVC; i++) d.infree[i] = i;
    for (int i = 0; i < MD_NIN_AVC; i++) assert(!h_movie_AcqIn(self, &inputs[i], &left));
    assert(h_movie_AcqIn(self, &idx, &left) == MD_NO_INPUT);
    assert(h_movie_SendIn(self, -1, 0, 0, 0, 4) == 0x100b);
    assert(h_movie_SendIn(self, MD_NIN_AVC, 0, 0, 0, 4) == 0x100b);
    assert(h_movie_SendIn(self, inputs[0], -1, 0, 0, 4) == 0x100b);
    assert(h_movie_SendIn(self, inputs[0], 0, MD_INCAP + 1, 0, 4) == 0x100b);
    assert(!d.in_eos && !d.npend && d.inown[inputs[0]]);
    assert(!h_movie_SendIn(self, inputs[0], 0, 1, 111, 0));
    assert(h_movie_SendIn(self, inputs[0], 0, 0, 222, 4) == 0x100b);
    assert(!d.in_eos && d.npend == 1 && d.pend[0].size == 1 && d.pend[0].pts == 111);
    assert(!h_movie_SendIn(self, inputs[1], 0, 1, 222, 4));   // the accepted EOS can carry payload
    assert(!h_movie_SendIn(self, inputs[2], 0, 1, 333, 0));   // ordinary data after EOS is returned too
    for (int i = 3; i < MD_NIN_AVC; i++) assert(!h_movie_SendIn(self, inputs[i], 0, 0, 444, 4));
    assert(d.in_eos && d.npend == 2 && d.pend[0].pts == 111 && d.pend[1].pts == 222 && d.pend[1].size == 1 && d.ninfree == MD_NIN_AVC - 2);
    // The pump removes a packet before decoding it: it is neither pending nor free nor client-owned. A repeat must not return its index while the worker still uses it.
    d.npend = 0;
    assert(h_movie_SendIn(self, inputs[1], 0, 0, 555, 4) == 0x100b && d.ninfree == MD_NIN_AVC - 2);
    assert(!h_movie_Flush(self) && !d.in_eos && d.ninfree == MD_NIN_AVC);
    for (int i = 0; i < MD_NIN_AVC; i++) assert(!h_movie_AcqIn(self, &inputs[i], &left));
    for (int i = 0; i < MD_NIN_AVC; i++) assert(!h_movie_SendIn(self, inputs[i], 0, 1, i, 0));
    assert(d.npend == MD_NIN_AVC && !d.in_eos);
    assert(h_movie_SendIn(self, inputs[3], 0, 0, 0, 4) == 0x100b && !d.in_eos && d.npend == MD_NIN_AVC);
    // Flush returns still-held inputs before their late sends. They already occur in the free list and must not be added a second time after the next EOS.
    assert(!h_movie_Flush(self));
    for (int i = 0; i < MD_NIN_AVC; i++) assert(!h_movie_AcqIn(self, &inputs[i], &left));
    assert(!h_movie_Flush(self));
    assert(!h_movie_SendIn(self, inputs[0], 0, 0, 666, 4));
    for (int i = 1; i < MD_NIN_AVC; i++) assert(!h_movie_SendIn(self, inputs[i], 0, 0, 666, 4));
    assert(d.npend == 1 && d.ninfree == MD_NIN_AVC - 1);
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu);
}
// Native-texture slots (md_rendered): one written into the client's texture stays taken, so no packet is decoded into it before the client's own release can come (GitHub
// issue #700). A client that releases what it rendered keeps every slot until its release; one that has not yet gets the earlier slot back at its next GetOutputBuffer
static void take(mdec_t *d, int i) { d->out[i].used = d->out[i].cli = 1; }
static int rendered(mdec_t *d, int i) { pthread_mutex_lock(&d->mu); int n = md_rendered(d, i); pthread_mutex_unlock(&d->mu); return n; }
static void tex_slots(void) {
    static mdec_t d; d = (mdec_t){ .type = MD_TYPE_AVC, .mode = MD_MODE_TEX, .nout = 4, .started = 1 };
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    take(&d, 0); assert(!rendered(&d, 0) && d.out[0].used && d.out[0].rnd);
    take(&d, 1); assert(rendered(&d, 1) == 1 && !d.out[0].used && !d.out[0].cli && d.out[1].rnd);   // never released: slot 0 returns at the next GetOutputBuffer
    assert(md_rel(&d, 1) && d.tex_rel && !d.out[1].used);   // the client releases a rendered slot itself
    take(&d, 2); assert(!rendered(&d, 2));
    take(&d, 3); assert(!rendered(&d, 3) && d.out[2].used && d.out[2].rnd);   // now its slots wait for its release
    take(&d, 0); assert(md_rel(&d, 0) && d.tex_rel && !d.out[0].used);   // a frame dropped without GetOutputBuffer
    assert(md_rel(&d, 2) && md_rel(&d, 3) && !md_rel(&d, 3));   // a second release changes nothing
    take(&d, 1); md_reset(&d, 0); assert(!d.out[1].used && !d.out[1].rnd && d.tex_rel);
}
// Native output buffers describe an opaque NVN object, not a byte allocation.
static int native_texture, native_copies;
typedef struct { void *object; size_t capacity; } native_buffer;
static void *native_data(const void *b) { return ((const native_buffer *)b)->object; }
static size_t native_capacity(const void *b) { return ((const native_buffer *)b)->capacity; }
void *guest_sym(const char *name) { static uint64_t vtable[32]; return !strcmp(name, "_ZTVN5movie7DecoderE") ? vtable : NULL; }
module_t *g_mod; int g_nmod;   // no game modules
int nvn_host_signal_sync(void *sync) { (void)sync; return 0; }
int nvn_host_write_texture(const void *tex, const void *src, int w, int h, size_t row, int *tw, int *th) {
    if (tex != &native_texture) return -1;
    if (tw) *tw = 2;
    if (th) *th = 2;
    if (src) { assert(w == 2 && h == 2 && row == 8); native_copies++; }
    return 0x25;
}
static void native_buffers(void) {
    mdec_t d = { .type = MD_TYPE_AVC, .mode = MD_MODE_TEX, .nout = 1, .w = 2, .h = 2 };
    uint8_t pixels[16] = {0};
    pthread_mutex_init(&d.mu, NULL);
    d.out[0].pic = 1; d.out[0].frm = pixels;
    G.data = native_data; G.cap = native_capacity;
    native_buffer b = { &native_texture, 0 };
    assert(!md_out_tex(&d, 0, &b) && native_copies == 1); // MK11
    b.capacity = 8;
    assert(!md_out_tex(&d, 0, &b) && native_copies == 2); // Dread
    b.object = NULL;
    assert(md_out_tex(&d, 0, &b) == 0x100b && native_copies == 2);
    b.object = pixels;
    assert(md_out_tex(&d, 0, &b) == 0x100b && native_copies == 2);
    pthread_mutex_destroy(&d.mu);
}
static int last_range_off, last_range_size;
static void save_range(void *b, int off, int size) { (void)b; last_range_off = off; last_range_size = size; }
static void sdk3_cpu_output_capacity(void) {
    // SDK 3's DecoderImpl::GetOutputBuffer (NintendoSDK_movie 3.7.0) copies the full NV12 frame
    // into Buffer::Base() without checking Buffer::Capacity(); SDK 4+ keeps the capacity check.
    mdec_t d = { .type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .mode = MD_MODE_CPU, .nout = 1, .w = 4, .h = 4, .out_align = 0x20 };
    uint8_t src[24], dst[24];
    for (size_t i = 0; i < sizeof src; i++) src[i] = (uint8_t)(0x20 + i);
    memset(dst, 0, sizeof dst);
    d.out[0].pic = 1; d.out[0].frm = src;
    void *self[2] = { NULL, &d };
    G.data = native_data; G.cap = native_capacity; G.set_range = save_range;

    native_buffer b = { dst, 16 }; // width * height, matching GO VACATION's SetDataAndCapacity call
    assert(!h_movie_GetOut(self, 0, &b));
    assert(!memcmp(dst, src, sizeof src) && last_range_off == 0 && last_range_size == (int)sizeof src);

    b.object = NULL;
    assert(h_movie_GetOut(self, 0, &b) == 0x100b && last_range_size == 0);

    d.out_align = 0; // SDK 4+ still enforces capacity on CPU video buffers
    memset(dst, 0, sizeof dst);
    b = (native_buffer){ dst, 16 };
    assert(h_movie_GetOut(self, 0, &b) == 0x100b && last_range_size == 0 && dst[0] == 0);
    b.capacity = sizeof dst;
    assert(!h_movie_GetOut(self, 0, &b) && !memcmp(dst, src, sizeof src) && last_range_size == (int)sizeof src);
}
// CPU-mode video exposes NintendoSDK_movie's 4-buffer low-buffer output port (indices 0..3) while keeping 16 internal decoded slots for lookahead.
static void cpu_video_output_port(void) {
    static mdec_t d;
    d = (mdec_t){
        .type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .mode = MD_MODE_CPU,
        .nout = MD_NOUT_VIDEO, .nout_cli = MD_NOUT_VIDEO_CPU,
        .started = 1, .fmt_sent = 1, .w = 16, .h = 16, .ninfree = MD_NIN_AVC,
    };
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
    assert(!pthread_create(&d.wk, NULL, md_worker, &d));
    d.avc = synthetic_avc(); d.avc->depth = 0;
    uint8_t inbufs[MD_NIN_AVC][16];
    for (int i = 0; i < MD_NIN_AVC; i++) { d.in[i] = inbufs[i]; d.infree[i] = i; }
    movie_test_event output = {0}, fence = {0};
    d.ev[1] = &output;
    mdec_t marker = {.started = 1}; marker.ev[3] = &fence; pthread_mutex_init(&marker.mu, NULL);
    G.signal = movie_test_signal; G.data = native_data; G.cap = native_capacity; G.set_range = save_range;
    assert(!g_ndfq); g_dfthr = 1;

    void *self[2] = {NULL, &d};
    uint8_t dst[16 * 16 * 3 / 2]; native_buffer buf = {dst, sizeof dst};
    int idx, left; int64_t pts; uint32_t flags;

    // Decode 8 pictures + EOS (with pts 0, as Mega Mix sends) before starting the signaller:
    // all 9 queue internally, every input returns, notifications coalesce, and the empty EOS keeps the last picture's timestamp (7000).
    for (int f = 0; f < 8; f++) {
        assert(!h_movie_AcqIn(self, &idx, &left));
        const uint8_t au[] = {0, 0, 0, 1, 0x65, (uint8_t)(20 + f)};
        memcpy(d.in[idx], au, sizeof au);
        assert(!h_movie_SendIn(self, idx, 0, (int)sizeof au, f * 1000, 0));
    }
    assert(!h_movie_AcqIn(self, &idx, &left));
    assert(!h_movie_SendIn(self, idx, 0, 0, 0, 4));
    assert(d.noutq == 9 && d.ninfree == MD_NIN_AVC);

    pthread_t signaller; assert(!pthread_create(&signaller, NULL, movie_test_signaller, NULL));

    // Client holds all 4 CPU output indices (0..3), covering Unity 2019.4's 3-deep deferred release deque:
    // *left clamps to the remaining free port count, 5th acquire fails, no spurious output event fires.
    for (int p = 0; p < MD_NOUT_VIDEO_CPU; p++) {
        movie_test_wait(&output);
        assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == p && pts == p * 1000 && !flags && left == MD_NOUT_VIDEO_CPU - 1 - p);
    }
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && idx == -1 && !left);
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == MD_NOUT_VIDEO_CPU && !output.signalled);

    // Out-of-range client indices are rejected; held indices copy their bound internal pictures.
    assert(h_movie_GetOut(self, MD_NOUT_VIDEO_CPU, &buf) == 0x100b && h_movie_RelOut(self, MD_NOUT_VIDEO_CPU) == 0x100b);
    for (int p = 0; p < MD_NOUT_VIDEO_CPU; p++) assert(!h_movie_GetOut(self, p, &buf) && dst[0] == 20 + p);

    // Releasing index 0 immediately re-arms output_ready, reuses index 0 for picture 4, and leaves indices 1..3 intact.
    assert(!h_movie_RelOut(self, 0));
    assert(!h_movie_GetOut(self, 0, &buf) && dst[0] == 16);   // released index has no picture (black frame)
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == 0 && pts == 4000 && !flags && left == 0);
    assert(!h_movie_GetOut(self, 0, &buf) && dst[0] == 24);
    for (int p = 1; p < MD_NOUT_VIDEO_CPU; p++) assert(!h_movie_GetOut(self, p, &buf) && dst[0] == 20 + p);

    // Releasing a second index while the port already has room must not fire a duplicate output event after the first release's event was delivered.
    assert(!h_movie_RelOut(self, 1));
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == MD_NOUT_VIDEO_CPU + 2 && output.signalled);
    assert(!h_movie_RelOut(self, 2));
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == MD_NOUT_VIDEO_CPU + 2 && output.signalled);
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == 1 && pts == 5000 && !flags && left == 1);
    assert(!h_movie_GetOut(self, 1, &buf) && dst[0] == 25);
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == 2 && pts == 6000 && !flags && left == 0);
    assert(!h_movie_GetOut(self, 2, &buf) && dst[0] == 26);

    // Drain remaining pictures and EOS rotating releases across indices 0..3.
    int next_rel = 3;
    for (int f = 7; f <= 8; f++) {
        int r = next_rel; next_rel = (next_rel + 1) % MD_NOUT_VIDEO_CPU;
        assert(!h_movie_RelOut(self, r));
        movie_test_wait(&output);
        int64_t want_pts = f < 8 ? f * 1000 : 7000;
        assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == r && pts == want_pts && left == 0);
        if (f < 8) { assert(!flags && !h_movie_GetOut(self, idx, &buf) && dst[0] == 20 + f); }
        else { assert(flags == 4 && !h_movie_GetOut(self, idx, &buf) && dst[0] == 16); }
    }
    for (int p = 0; p < MD_NOUT_VIDEO_CPU; p++) assert(!h_movie_RelOut(self, p));
    assert(h_movie_AcqOut(self, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && !d.ncli && !d.noutq);
    md_defer_at(&marker, 3, now_ns()); movie_test_wait(&fence);
    assert(output.count == 9 && !output.signalled);

    // Flush unbinds held indices while preserving the last picture for a post-Flush GetOutputBuffer; Stop clears it.
    assert(!h_movie_Flush(self));
    assert(!h_movie_AcqIn(self, &idx, &left));
    const uint8_t au_flush[] = {0, 0, 0, 1, 0x65, 42};
    memcpy(d.in[idx], au_flush, sizeof au_flush);
    assert(!h_movie_SendIn(self, idx, 0, (int)sizeof au_flush, 9000, 0));
    movie_test_wait(&output);
    assert(!h_movie_AcqOut(self, &idx, &pts, &flags, &left) && idx == 0 && pts == 9000);
    assert(!h_movie_Flush(self) && !d.ncli && !d.cli_slot[0]);
    assert(!h_movie_GetOut(self, 0, &buf) && dst[0] == 42);
    synthetic_free(d.avc); d.avc = NULL;
    assert(!h_movie_Stop(self) && !d.cli_last[0]);
    assert(!h_movie_GetOut(self, 0, &buf) && dst[0] == 16);

    assert(!pthread_cancel(signaller) && !pthread_join(signaller, NULL));
    md_defer_drop(&d); md_defer_drop(&marker); G.signal = NULL; pthread_mutex_destroy(&marker.mu);
    md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
    for (int i = 0; i < MD_NOUT; i++) free(d.out[i].frm);
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu);
    pthread_mutex_destroy(&d.wmu); pthread_cond_destroy(&d.wcv);
    puts("CPU video output port: 4 client-visible indices over 16 internal slots, clamped left, release wake, and Flush/Stop cleanup");
}
static void save_color_key(void *md, const char *key, int value) {
    if (!strcmp(key, "nv12-colorspace")) *(int *)md = value;
}
typedef struct { int has_in_fps, in_fps, out_fps, saw_out_fps; } fps_md;
static int find_fps_i32(const void *md, const char *key, int *value) {
    const fps_md *m = md;
    if (!strcmp(key, "frame-rate") && m->has_in_fps) { *value = m->in_fps; return 1; }
    return 0;
}
static int find_no_buf(const void *md, const char *key, void **buf) {
    (void)md; (void)key; *buf = NULL; return 0;
}
static void save_fps_i32(void *md, const char *key, int value) {
    fps_md *m = md;
    if (!strcmp(key, "frame-rate")) { m->out_fps = value; m->saw_out_fps = 1; }
}
static void ignore_rect(void *md, const char *key, int l, int t, int r, int b) {
    (void)md; (void)key; (void)l; (void)t; (void)r; (void)b;
}
static const char *output_mime;
static void save_mime(void *md, const char *key, const char *mime) {
    (void)md; assert(!strcmp(key, "mime")); output_mime = mime;
}
static void frame_rate_format(void) {
    mdec_t d = {.type = MD_TYPE_VP9, .fmt = MD_FMT_NV12, .w = 1920, .h = 1080};
    pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL);
    void *self[2] = {NULL, &d};
    G.find_i32 = find_fps_i32;
    G.find_buf = find_no_buf;
    G.set_i32 = save_fps_i32;
    G.set_rect = ignore_rect;
    G.set_str = save_mime;

    fps_md m = {0};
    assert(!h_movie_Configure(self, &m));
    assert(!h_movie_OutFmt(self, &m) && m.saw_out_fps && m.out_fps == 30);

    m = (fps_md){.has_in_fps = 1, .in_fps = 60};
    assert(!h_movie_Configure(self, &m));
    assert(!h_movie_OutFmt(self, &m) && m.saw_out_fps && m.out_fps == 60);
    m.saw_out_fps = 0; m.out_fps = 0;
    assert(!h_movie_BufFmt(self, 0, &m) && m.saw_out_fps && m.out_fps == 60);

    m = (fps_md){.has_in_fps = 1, .in_fps = 24};
    assert(!h_movie_Configure(self, &m));
    assert(!h_movie_OutFmt(self, &m) && m.saw_out_fps && m.out_fps == 24);

    m = (fps_md){.has_in_fps = 1, .in_fps = 0};
    assert(!h_movie_Configure(self, &m));
    assert(!h_movie_OutFmt(self, &m) && m.saw_out_fps && m.out_fps == 30);

    d.type = MD_TYPE_AAC;
    m = (fps_md){0};
    assert(!h_movie_OutFmt(self, &m) && !m.saw_out_fps);
    pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu);
    puts("movie frame-rate metadata: Configure propagates frame-rate into output format and defaults to 30");
}
// Configure for the next movie while a packet of the last one is decoded: the client reset the decoder, started it (a stopped one drops the packet, second_movie) and then sent an input it still held.
// The packet must find the decoder as it was before Configure or as Configure leaves it, and what Configure was given must be there afterwards. The order that broke it is forced here, not waited for.
static _Atomic int hold_open;   // 1: hold the decoder thread once it has made its next H.264 decoder, before it is stored; 2: held, until contended
static mavc *held_mavc_new(struct movie_vt_control *control) {
    mavc *a = mavc_new(control); int want = 1;
    if (atomic_compare_exchange_strong_explicit(&hold_open, &want, 2, memory_order_relaxed, memory_order_relaxed))
        while (!atomic_load_explicit(&contended, memory_order_relaxed)) sched_yield();
    return a;
}
typedef struct { native_buffer csd[2]; int ch, rate; void *late; pthread_t feeder; } next_movie;   // Configure's MediaData; late: the decoder that gets the held packet while Configure reads it
static _Atomic int late_sent;
static void *late_packet(void *self) {
    assert(!h_movie_SendIn(self, 0, 0, 6, 0, 0));
    atomic_store_explicit(&late_sent, 1, memory_order_relaxed); return NULL;
}
static int next_find_buf(const void *md, const char *key, void **buf) {
    next_movie *m = (next_movie *)md; int i = !strcmp(key, "csd-0") ? 0 : !strcmp(key, "csd-1") ? 1 : -1;
    if (m->late) {   // decoded now, or kept waiting by Configure
        assert(!pthread_create(&m->feeder, NULL, late_packet, m->late)); m->late = NULL;
        while (!atomic_load_explicit(&late_sent, memory_order_relaxed) && !atomic_load_explicit(&contended, memory_order_relaxed)) sched_yield();
    }
    if (i < 0 || !m->csd[i].object) return 0;
    *buf = &m->csd[i]; return 1;
}
static int next_find_i32(const void *md, const char *key, int *value) {
    const next_movie *m = md; int v = !strcmp(key, "channel-count") ? m->ch : !strcmp(key, "sample-rate") ? m->rate : 0;
    if (v) *value = v;
    return v != 0;
}
static void configure_lock(void) {
    static uint8_t packet[] = {0, 0, 0, 1, 0x65, 16}, sps_ab[] = {0, 0, 0, 1, 0x67, 66, 0, 10, 0xd9, 0x0d}, pps_ab[] = {0, 0, 0, 1, 0x68, 0xcb, 0x81, 0x12, 0xc8}, he_aac[] = {0x13, 0x10, 0x56, 0xe5, 0x98};
    int failed = 0;
    for (int audio = 0; audio < 2; audio++) {
        static mdec_t d; d = (mdec_t){.type = audio ? MD_TYPE_AAC : MD_TYPE_AVC, .fmt = audio ? MD_FMT_PCM16 : MD_FMT_NV12, .mode = MD_MODE_CPU, .nout = 4, .started = 1, .w = 16, .h = 16, .ch = 2, .rate = 24000};
        pthread_mutex_init(&d.mu, NULL); pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.wmu, NULL); pthread_cond_init(&d.wcv, NULL);
        pthread_mutex_init(&d.pkm, NULL); pthread_cond_init(&d.pkc, NULL);
        d.ninfree = md_input_count(&d); for (int i = 0; i < d.ninfree; i++) { d.in[i] = packet; d.infree[i] = i; }
        G.data = native_data; G.size = native_capacity; G.find_buf = next_find_buf; G.find_i32 = next_find_i32; g_dfthr = 1;
        contended_mutex = &d.dmu; contended = 0; late_sent = 0;
        assert(!pthread_create(&d.wk, NULL, md_worker, &d));
        if (!audio) { assert(!pthread_create(&d.pk, NULL, md_pump_thread, &d)); d.pk_on = 1; }
        void *self[2] = {NULL, &d}; int idx, left;
        assert(!h_movie_AcqIn(self, &idx, &left) && !idx && !h_movie_Reset(self) && !h_movie_Start(self));
        next_movie next = {.csd = {{sps_ab, sizeof sps_ab}, {pps_ab, sizeof pps_ab}}};
        if (audio) next = (next_movie){.csd = {{he_aac, sizeof he_aac}}, .ch = 2, .rate = 24000, .late = self};
        else {
            hold_open = 1; late_packet(self);
            while (atomic_load_explicit(&hold_open, memory_order_relaxed) != 2) sched_yield();
        }
        assert(!h_movie_Configure(self, &next));
        atomic_store_explicit(&contended, 1, memory_order_relaxed);
        if (audio) pthread_join(next.feeder, NULL);
        dm_host_lock(&d.dmu); pthread_mutex_unlock(&d.dmu);   // the late packet is done
        if (audio && md_out_rate(&d) != 48000) { failed++; printf("FAIL Configure (AAC): the decoder gives %d Hz, not the 48000 of the configuration: it was opened without it\n", md_out_rate(&d)); }   // AAC-LC with SBR
        if (!audio && (!d.avc->nsps || !d.avc->npps)) { failed++; printf("FAIL Configure (H.264): the decoder has an SPS of %d bytes and a PPS of %d: the movie stays black\n", d.avc->nsps, d.avc->npps); }
        if (!audio) { pthread_mutex_lock(&d.pkm); d.pk_quit = 1; pthread_cond_signal(&d.pkc); pthread_mutex_unlock(&d.pkm); pthread_join(d.pk, NULL); }
        contended_mutex = NULL; md_defer_drop(&d); md_job(&d, MDJ_QUIT); pthread_join(d.wk, NULL);
        for (int i = 0; i < MD_NOUT; i++) free(d.out[i].frm);
        for (int k = 0; k < 2; k++) free(d.vhdr[k]);
        pthread_mutex_destroy(&d.mu); pthread_mutex_destroy(&d.dmu); pthread_mutex_destroy(&d.wmu); pthread_cond_destroy(&d.wcv); pthread_mutex_destroy(&d.pkm); pthread_cond_destroy(&d.pkc);
    }
    memset(&G, 0, sizeof G); fflush(stdout);
    assert(!failed);
    puts("movie Configure: a packet sent late, after Reset and Start, is decoded before or after it; the next movie keeps its H.264 parameter sets and its AAC configuration");
}
static void color_keys(void) {
    mdec_t d = {.type = MD_TYPE_AVC, .fmt = MD_FMT_NV12, .w = 1920, .h = 1080, .avc = mavc_new(NULL)};
    G.set_i32 = save_color_key;
    G.set_rect = ignore_rect;
    G.set_str = save_mime;
    int key = -1;
    md_format(&d, &key);
    assert(key == 3);   // SDK 4.4.1, BT.709 limited
    assert(!strcmp(output_mime, "video/raw"));
    G.native_color_keys = 1;
    md_format(&d, &key);
    assert(key == 2);   // SDK 7.3.2, same planes
    d.h = 480;
    md_format(&d, &key);
    assert(key == 4);   // BT.601 limited
    mavc_free(d.avc);
    d.avc = NULL;
    d.type = MD_TYPE_VP9;
    d.vpx_full = 1;
    d.vpx_cs = VPX_CS_BT_601;
    md_format(&d, &key);
    assert(key == 1);   // BT.601 full
    d.vpx_cs = VPX_CS_BT_709;
    md_format(&d, &key);
    assert(key == 3);   // BT.709 full
    G.native_color_keys = 0;
    md_format(&d, &key);
    assert(key == 4);
    d.type = MD_TYPE_AAC;
    md_format(&d, &key);
    assert(!strcmp(output_mime, "audio/raw"));
    puts("movie NV12 metadata: SDK 4.4.1 and 7.3.2 keys match the matrix and delivered range");
}

// One decoder playing two H.264 movies of different sizes or colour matrices, each configured with its size and parameter sets as a demuxer gives them, on the real VideoToolbox. After Stop or Reset the
// client must see the second as a new decoder shows it, also when it still sends an input of the first. Synthetic key frames, 48x32 red, 96x64 blue and a 48x32 red one that declares BT.709 (ffmpeg's
// libx264, SEI removed): SPS, PPS, one IDR slice; no game data
static uint8_t red_48x32[] = {
    0x00,0x00,0x00,0x01,0x67,0x42,0xc0,0x0a,0xd9,0x0d,0x6c,0x04,0x40,0x00,0x00,0x03,0x00,0x40,0x00,0x00,0x0f,0x03,0xc4,0x89,0x92,
    0x00,0x00,0x00,0x01,0x68,0xcb,0x81,0x12,0xc8,
    0x00,0x00,0x01,0x65,0x88,0x84,0x09,0xf1,0x18,0xa0,0x00,0x21,0x6b,0x1c,0x00,0x04,0x13,0x63,0x80,0x00,0x89,0x24,0x9c,0x9d,0x75,0xd7,0x80,
};
static uint8_t blue_96x64[] = {
    0x00,0x00,0x00,0x01,0x67,0x42,0xc0,0x0a,0xd9,0x06,0x26,0xc0,0x44,0x00,0x00,0x03,0x00,0x04,0x00,0x00,0x03,0x00,0xf0,0x3c,0x48,0x99,0x20,
    0x00,0x00,0x00,0x01,0x68,0xcb,0x81,0x12,0xc8,
    0x00,0x00,0x01,0x65,0x88,0x84,0x09,0xf1,0x18,0xa0,0x00,0x22,0xdb,0x1c,0x00,0x04,0x49,0x23,0x80,0x00,0x80,0x9c,0x9c,0x9c,0x9c,0x9c,0x9d,0x75,0xd7,0x5d,0x75,0xd7,0x5d,0x75,0xd7,0x5d,
    0x75,0xd7,0x5d,0x75,0xe0,
};
static uint8_t red_bt709[] = {
    0x00,0x00,0x00,0x01,0x67,0x42,0xc0,0x0a,0xd9,0x0d,0x6c,0x05,0xa8,0x10,0x10,0x0a,0x00,0x00,0x03,0x00,0x02,0x00,0x00,0x03,0x00,0x04,0x1e,0x24,0x4c,0x90,
    0x00,0x00,0x00,0x01,0x68,0xcb,0x83,0xcb,0x20,
    0x00,0x00,0x01,0x65,0x88,0x84,0x05,0x7c,0x46,0x28,0x00,0x0d,0x03,0xc7,0x00,0x01,0x26,0xd8,0xe0,0x00,0x35,0xd9,0x27,0x27,0x5d,0x75,0xe0,
};
typedef struct { const char *name; int w, h, luma, color; uint8_t *data; size_t sps, pps, n; } avc_movie;   // color: its nv12-colorspace, in SDK 4.4.1's numbers
static const avc_movie movies[] = {{"H.264 48x32", 48, 32, 81, 1, red_48x32, 25, 9, sizeof red_48x32}, {"H.264 96x64", 96, 64, 41, 1, blue_96x64, 27, 9, sizeof blue_96x64},
    {"H.264 48x32 BT.709", 48, 32, 63, 3, red_bt709, 30, 9, sizeof red_bt709}};
static mc_movie play_avc(mc *c, const avc_movie *m) {
    mc_conf conf = {.w = m->w, .h = m->h, .csd = {{m->data, m->sps, m->sps}, {m->data + m->sps, m->pps, m->pps}}};
    return mc_play(c, &conf, m->data + m->sps + m->pps, m->n - m->sps - m->pps, 2, NULL);
}
static int second_movie(void) {
    int failed = 0; encoded_media = 1;
    for (int pair = 0; pair < 6; pair++) for (int reset = 0; reset < 2; reset++) for (int late = 0; late < 2; late++) {
        const avc_movie *one = &movies[pair / 2], *two = &movies[(pair / 2 + 1 + pair % 2) % 3]; char what[96];
        snprintf(what, sizeof what, "%s after %s, %s%s", two->name, one->name, reset ? "Reset" : "Stop", late ? " and an input sent late" : "");
        mc a, b; mc_open(&a, MD_TYPE_AVC, MD_FMT_NV12, MD_MODE_CPU);
        mc_movie before = play_avc(&a, one);
        assert(before.format.w == one->w && before.format.h == one->h && before.format.color == one->color && before.pictures == 2 && before.formats == 1);
        int held = late ? mc_put(&a, one->data, one->n) : -1;
        assert(!(reset ? h_movie_Reset(a.self) : h_movie_Stop(a.self)));
        if (late) mc_send(&a, held, one->n, 0);
        mc_movie got = play_avc(&a, two); mc_close(&a);
        mc_open(&b, MD_TYPE_AVC, MD_FMT_NV12, MD_MODE_CPU);
        mc_movie want = play_avc(&b, two); mc_close(&b);
        assert(want.format.w == two->w && want.format.h == two->h && want.format.color == two->color && want.size == two->w * two->h * 3 / 2 && (int)want.n == want.size && want.pictures == 2 && want.formats == 1 && !want.refused);
        assert(abs(want.px[0] - two->luma) <= 3 && abs(want.px[two->w * two->h - 1] - two->luma) <= 3);
        failed += !mc_same(what, &got, &want);
        free(before.px); free(got.px); free(want.px);
    }
    encoded_media = 0;
    if (!failed) puts("AVC: a decoder used again after Stop or Reset shows the second movie at its own size and colours, as a new decoder does; an input sent after either is dropped");
    return failed;
}
// One thread asks for the output format while the decoder thread lets go of the H.264 session: at Stop, at Reset, and in the middle of a movie at a packet with other parameter sets. A format read that has
// the session's format description in hand is held until that is done. The test keeps the description alive, so a read of one the decoder has released is reported here; a game's thread reads freed memory
static _Thread_local mdec_t *format_of;   // set in the thread that asks: its decoder
static _Atomic int format_held, format_go, format_done;   // relaxed, as contended
static CFTypeRef format_desc; static int format_released;
static CFPropertyListRef held_extension(CMFormatDescriptionRef fd, CFStringRef key) {
    if (format_of) {
        format_desc = CFRetain(fd); atomic_store_explicit(&format_held, 1, memory_order_relaxed);
        while (!atomic_load_explicit(&format_go, memory_order_relaxed)) sched_yield();
        format_released = !format_of->avc || format_of->avc->fd != fd;
    }
    return CMFormatDescriptionGetExtension(fd, key);
}
typedef struct { void *self; mc_data md; } format_read;
static void *read_format(void *arg) {
    format_read *r = arg; format_of = md_of(r->self);
    assert(!h_movie_OutFmt(r->self, &r->md));
    atomic_store_explicit(&format_done, 1, memory_order_relaxed); return NULL;
}
static int format_while_session_ends(void) {
    static const char *const ways[] = {"Stop", "Reset", "a packet with other parameter sets"};
    const avc_movie *one = &movies[0], *two = &movies[2]; int failed = 0; encoded_media = 1;
    for (int way = 0; way < 3; way++) {
        mc c; mc_open(&c, MD_TYPE_AVC, MD_FMT_NV12, MD_MODE_CPU);
        mc_movie m = play_avc(&c, one); assert(m.pictures == 2);
        format_held = format_go = format_done = format_released = 0; format_desc = NULL;
        format_read r = {.self = c.self}; pthread_t reader; assert(!pthread_create(&reader, NULL, read_format, &r));
        while (!atomic_load_explicit(&format_held, memory_order_relaxed) && !atomic_load_explicit(&format_done, memory_order_relaxed)) sched_yield();
        if (way == 2) mc_send(&c, mc_put(&c, two->data, two->n), two->n, 66666);
        else assert(!(way ? h_movie_Reset(c.self) : h_movie_Stop(c.self)));
        atomic_store_explicit(&format_go, 1, memory_order_relaxed);
        assert(!pthread_join(reader, NULL) && r.md.w == one->w && r.md.color == one->color);
        if (format_released) { failed++; printf("FAIL GetOutputFormat during %s: it reads the H.264 session's format description after the decoder thread released it\n", ways[way]); }
        if (format_desc) CFRelease(format_desc);
        if (way == 2) {   // a client that takes each picture before it sends the next packet gets it with its own stream's colours; a Flush keeps them
            mc_take(&c, &m, NULL); assert(m.pictures == 3 && m.format.color == two->color);
            mc_send(&c, mc_put(&c, one->data, one->n), one->n, 99999); mc_take(&c, &m, NULL); assert(m.pictures == 4 && m.format.color == one->color);
            mc_send(&c, mc_put(&c, two->data, two->n), two->n, 133333); mc_take(&c, &m, NULL); assert(m.pictures == 5 && m.format.color == two->color);
            assert(!h_movie_Flush(c.self) && !h_movie_OutFmt(c.self, &m.format) && m.format.color == two->color);
        } else assert(!h_movie_OutFmt(c.self, &m.format) && m.format.color == one->color);
        mc_close(&c); free(m.px);
    }
    encoded_media = 0;
    if (!failed) puts("AVC output format: asked for while the decoder thread closes or replaces the session, it uses nothing of the session's; a change of colours comes with its first picture");
    return failed;
}
int main(void) {
    configure_lock();
    if (getenv("CONFIGURE_ONLY")) return 0;   // the ThreadSanitizer run (tsan-run-movie)
    output_notifications(); output_flush_fence(); output_after_flush_reset();
    dpb_order(); dpb_reordered_b(); dpb_limits(); dpb_adaptive_and_long_term(); pump_due();
    puts("AVC DPB: reference occupancy (sliding-window, adaptive MMCO 1–6, long-term) drives output, with variable/zero PTS, POC and frame_num wraps, IDR/Flush, reordered B-pictures, MBAFF frames, gaps and slot-release pumping");
    loop_order(1); loop_order(0);
    puts("AVC loops: all 36 pictures ordered through packet parsing and callback refcons, with 3- and 4-byte start codes");
    annex_b_only();
    puts("AVC framing: leading zeros before the first start code are skipped; packets and parameter sets without a start code are refused, not read as NAL lengths");
    sequence_boundaries();
    puts("AVC boundaries: short sequences drain, non-IDR timestamps and SEI retain lookahead, Flush discards, zero-depth output stays immediate");
    native_buffers();
    puts("native texture buffers: zero and eight capacity accepted; null and invalid objects rejected");
    sdk3_cpu_output_capacity();
    puts("SDK 3 CPU video output buffers: undersized capacity accepted when data is valid; null and SDK 4+ undersized buffers rejected");
    cpu_video_output_port();
    tex_slots();
    puts("native texture: a rendered slot waits for the client's release, or for its next GetOutputBuffer while it has never released one");
    writer w;
    for (unsigned profile = 100; profile <= 244; profile += 144) for (unsigned chroma = 0; chroma <= 3; chroma++) {
        for (int scaling = 0; scaling < 2; scaling++) {
            size_t n = sps(&w, profile, 2, chroma, scaling);
            assert(avc_read_sps(w.p, n).depth == 0);
            for (size_t cut = 0; cut < n; cut++) assert(avc_read_sps(w.p, cut).depth == 4);
        }
    }
    for (unsigned poc = 0; poc <= 1; poc++) {
        size_t n = sps(&w, 100, poc, 1, 0);
        assert(avc_read_sps(w.p, n).depth == 4);
    }
    size_t n = sps(&w, 66, 0, 1, 0); assert(avc_read_sps(w.p, n).depth == 0);
    memset(w.p, 0, sizeof w.p); w.p[0] = 0x67; w.p[1] = 100;
    assert(avc_read_sps(w.p, sizeof w.p).depth == 4); // unterminated Exp-Golomb code
    assert(avc_read_sps(w.p, sizeof w.p + 1).depth == 4);

    mavc *a = mavc_new(NULL); uint8_t out[16 * 16 * 3 / 2]; int64_t pts = -1;
    n = sps(&w, 100, 2, 1, 0); keep_ps(a, w.p, n); queue_picture(a);
    assert(a->depth == 0 && mavc_take(a, 0, out, 16, 16, &pts) == 1 && pts == 0 && !mavc_queued(a));
    assert(out[0] == 16 && out[256] == 128);
    n = sps(&w, 100, 0, 1, 0); keep_ps(a, w.p, n); queue_picture(a);
    assert(a->depth == 4 && !mavc_take(a, 0, out, 16, 16, &pts) && mavc_queued(a) == 1);
    assert(mavc_take(a, 1, out, 16, 16, &pts) == 1 && !mavc_queued(a));
    mavc_free(a);
    puts("AVC: POC type 2 returns the final picture without EOS; other POC modes retain reordering and EOS drain");
    drain(MD_NOUT_VIDEO); drain(2);
    puts("AVC end of stream: one output per event drains every picture, then a pictureless output carries the flag; an empty queue stays quiet");
    terminal_inputs();
    color_keys();
    frame_rate_format();
    int failed = second_movie() + format_while_session_ends(); fflush(stdout); assert(!failed);
    puts("movie inputs: already-held inputs after EOS are returned once without another output; rejected sends keep the stream open, Flush accepts a new stream");
}
