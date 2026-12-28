// Synthetic 16x16 red key frames encoded with ffmpeg's libvpx encoders; no game data.
// Include the real decoder, without registering unrelated SDK hooks in this test.
#include "../hle.h"
#undef HLE_FORCE
#define HLE_FORCE(mangled, why, ret, cname, ...) static ret cname(__VA_ARGS__)
#include "../hle_movie.c"
#include <assert.h>
#include <math.h>
#include "movie_client.h"

static const uint8_t vp8[] = {
    0xf0,0x02,0x00,0x9d,0x01,0x2a,0x10,0x00,0x10,0x00,0x00,0x47,0x08,0x85,0x85,0x88,
    0x85,0x84,0x88,0x02,0x02,0x02,0x75,0xaa,0x03,0xf8,0x03,0xfa,0x02,0x0d,0x4d,0x18,
    0x00,0xfe,0xfd,0x6e,0xf3,0xff,0xe3,0x99,0x37,0x30,0xc4,0xff,0x8e,0x6d,0xff,0xf1,
    0x61,0x3c,0x0e,0x28,0xc8,0xff,0xf1,0x51,0x00,
};
static const uint8_t vp9[] = {
    0x82,0x49,0x83,0x42,0x00,0x00,0xf0,0x00,0xf6,0x00,0x38,0x24,0x1c,0x18,0x4a,0x00,
    0x00,0x30,0x60,0x00,0x00,0x10,0xbf,0xff,0xf7,0x1d,0xaf,0xff,0xff,0xff,0x5f,0xdf,
    0xff,0xff,0xff,0xf2,0x2a,0xc0,0x00,
};
static void decode(int type, int format, const uint8_t *packet, int size) {
    mdec_t d = { .type = type, .fmt = format, .w = 16, .h = 16 };
    assert(md_vpx(&d, packet, size, 0) == 1);
    const uint8_t *p = d.out[0].frm;
    if (format == MD_FMT_NV12) {
        assert(d.out[0].cap == 16 * 16 * 3 / 2);
        for (int i = 0; i < 256; i++) assert(abs(p[i] - 81) <= 3);
        for (int i = 256; i < 384; i += 2) { assert(abs(p[i] - 90) <= 3); assert(abs(p[i+1] - 240) <= 3); }
    } else {
        assert(d.out[0].cap == 16 * 16 * 4);
        for (int i = 0; i < 1024; i += 4) assert(p[i] >= 250 && p[i+1] <= 5 && p[i+2] <= 5 && p[i+3] == 255);
    }
    vpx_codec_destroy(&d.vpx);
    free(d.out[0].frm);
}
// The frame step's movie signal (dm_movie_hz): the rate of the video pictures handed out in the last MD_PLAYING_NS, from their times; audio outputs do not count
static uint64_t test_now = 1000000000ull;
uint64_t now_ns(void) { return test_now; }
__thread _Atomic int dm_host_work;   // hle_thread.c
void dm_host_lock(pthread_mutex_t *m) { pthread_mutex_lock(m); }
void *dm_guest_thread_spawn(void (*fn)(void *), void *arg, int prio, size_t stack_size) { (void)fn; (void)arg; (void)prio; (void)stack_size; return NULL; }
void mavc_drop(mavc *a) { (void)a; }   // hle_movie_avc.c: no H.264 here
mavc *mavc_new(struct movie_vt_control *c) { (void)c; return NULL; }
void mavc_free(mavc *a) { (void)a; }
void mavc_set_rgba(mavc *a) { (void)a; }
void mavc_param_sets(mavc *a, const uint8_t *p, size_t n) { (void)a; (void)p; (void)n; }
void mavc_avcc(mavc *a, const uint8_t *p, size_t n) { (void)a; (void)p; (void)n; }
int mavc_decode(mavc *a, const uint8_t *p, int n, int64_t pts) { (void)a; (void)p; (void)n; (void)pts; return 0; }
int mavc_take(mavc *a, int flush, uint8_t *dst, int w, int h, int64_t *pts) { (void)a; (void)flush; (void)dst; (void)w; (void)h; (void)pts; return 0; }
int mavc_ready(const mavc *a) { (void)a; return 0; }
int mavc_bt709(const mavc *a, int h) { (void)a; (void)h; return 0; }
void dm_host_helper_qos(qos_class_t q) { (void)q; }   // hle_thread.c
module_t *g_mod; int g_nmod;   // no game modules
static void playing(void) {
    static mdec_t video = { .type = MD_TYPE_VP9, .nout = MD_NOUT_VIDEO, .started = 1 }, audio = { .type = MD_TYPE_VORBIS, .nout = MD_NOUT, .started = 1 }, other = { .type = MD_TYPE_VP9, .nout = MD_NOUT_VIDEO, .started = 1 };
    pthread_mutex_init(&video.mu, NULL); pthread_mutex_init(&audio.mu, NULL); pthread_mutex_init(&other.mu, NULL);
    void *vs[2] = { NULL, &video }, *as[2] = { NULL, &audio }, *os[2] = { NULL, &other };
    int idx, left; int64_t pts; uint32_t flags;
#define HAND(d, q, slot, time) do { (d).outq[0] = (slot); (d).noutq = 1; (d).out[slot].pts = (time); assert(!h_movie_AcqOut(q, &idx, &pts, &flags, &left) && idx == (slot)); } while (0)
    assert(!dm_movie_hz());
    HAND(audio, as, 0, 0); HAND(audio, as, 0, 16667); HAND(audio, as, 0, 33333); assert(!dm_movie_hz());   // audio outputs are no movie
    HAND(video, vs, 3, 0); assert(!dm_movie_hz());   // one picture gives no rate yet
    test_now += 33000000; HAND(video, vs, 3, 33333); assert(dm_movie_hz() == 30);   // 33,333 µs apart: 30 a second
    test_now += MD_PLAYING_NS - 1; assert(dm_movie_hz() == 30);
    assert(h_movie_AcqOut(vs, &idx, &pts, &flags, &left) == MD_NO_OUTPUT && dm_movie_hz() == 30);   // no picture ready: nothing handed out, the signal is not renewed
    test_now += 1; assert(!dm_movie_hz());
    HAND(video, vs, 3, 2000000); assert(dm_movie_hz() == 30);   // after a pause the decoder keeps its rate
    HAND(other, os, 1, 0); test_now += 16000000; HAND(other, os, 1, 16667); assert(dm_movie_hz() == 60);   // two decoders: the faster one's rate
    dm_movie_stopped(&other); assert(dm_movie_hz() == 30);   // a stopped decoder leaves at once
    dm_movie_stopped(&video); assert(!dm_movie_hz());
    for (int k = 0; k < 20; k++) { test_now += 16666667; HAND(other, os, 1, k * 16667 / 1000 * 1000); if (k >= MD_RATE_PICS) assert(dm_movie_hz() == 60); }   // whole milliseconds (Ocarina of Time's times), 16 and 17 apart: 60 over the window
    dm_movie_stopped(&other);
    for (int k = 0; k < MD_RATE_AFTER; k++) { assert(!dm_movie_hz()); HAND(video, vs, 3, 0); }   // times that give no rate: nn::movie's pictures count as 30 after MD_RATE_AFTER
    assert(dm_movie_hz() == 30);
    dm_movie_stopped(&video);
    // Starvation-driven cap lift (issue #4073): under a lower target (30 / 40 fps), a 50+ fps video lifts the cap only once frame-cap-starved
    // 1. Time-paced 60 fps video at 30 fps (2 pictures per present, like Mario Kart World's 640x360 race screen): never lifts, even across hitches, loops or slow frames
    uint64_t pres = 1;
    dm_movie_present(pres, 30);
    for (int f = 0; f < 30; f++) {
        test_now += f == 10 ? 150000000 : f >= 20 ? 50000000 : 33333333;   // normal 30 fps, one 150 ms hitch, then slow 20 fps frames
        dm_movie_present(++pres, 30);
        int64_t base = (int64_t)((f % 15) * 2) * 16667;   // loops every 30 pictures
        HAND(other, os, 1, base);
        HAND(other, os, 1, base + 16667);
        assert(dm_movie_hz() == 0);
    }
    dm_movie_stopped(&other);
    // 2. Time-paced 60 fps video on its own 60 Hz thread while the game presents at 30 fps: never lifts
    for (int k = 0; k < 20; k++) {
        test_now += 16666667;
        if (k % 2 == 0) dm_movie_present(++pres, 30);
        HAND(other, os, 1, (int64_t)k * 16667);
        assert(dm_movie_hz() == 0);
    }
    dm_movie_stopped(&other);
    // 3. Slow CPU decoder (25 ms decode per picture, no queued output left) at 30 fps: decoder is the bottleneck, not the frame cap
    atomic_store(&other.dec_last, 25000000);
    for (int k = 0; k < 20; k++) {
        test_now += 33333333; dm_movie_present(++pres, 30);
        HAND(other, os, 1, (int64_t)k * 16667);
        assert(dm_movie_hz() == 0);
    }
    atomic_store(&other.dec_last, 0);
    dm_movie_stopped(&other);
    // 4. Paused presentation (presents not advancing): never lifts
    for (int k = 0; k < 20; k++) {
        test_now += 33333333;
        HAND(other, os, 1, (int64_t)k * 16667);
        assert(dm_movie_hz() == 0);
    }
    dm_movie_stopped(&other);
    // 5. Frame-limited 1-picture-per-frame 60 fps movie at 30 fps (after a 4-picture pre-fill burst): stays 0 during pre-fill, then lifts to 60 and holds 60 once presents rise
    atomic_store(&other.dec_last, 2000000);   // 2 ms decode: decoder is ahead
    for (int k = 0; k < 4; k++) { test_now += 1000000; HAND(other, os, 1, (int64_t)k * 16667); assert(dm_movie_hz() == 0); }   // pre-fill burst
    for (int k = 4; k < 4 + MD_RATE_PICS; k++) {
        test_now += 33333333; dm_movie_present(++pres, 30);
        HAND(other, os, 1, (int64_t)k * 16667);
    }
    assert(dm_movie_hz() == 60);
    for (int k = 0; k < 12; k++) {   // once lifted, stays 60 while presenting at 60 fps until stopped
        test_now += 16666667; dm_movie_present(++pres, 30);
        HAND(other, os, 1, (int64_t)(4 + MD_RATE_PICS + k) * 16667);
        assert(dm_movie_hz() == 60);
    }
    dm_movie_stopped(&other); assert(dm_movie_hz() == 0);
    // 6. Frame-limited 1-picture-per-frame 60 fps movie at 40 fps: 0.67× speed lifts to 60
    for (int k = 0; k < MD_RATE_PICS; k++) {
        test_now += 25000000; dm_movie_present(++pres, 40);
        HAND(other, os, 1, (int64_t)k * 16667);
    }
    assert(dm_movie_hz() == 60);
    dm_movie_stopped(&other);
    // 7. Lowering a higher cap stays immediate: 30 fps movie at 60 fps target, 60 fps movie at 120 fps target
    dm_movie_present(++pres, 60);
    HAND(video, vs, 3, 0); test_now += 33000000; HAND(video, vs, 3, 33333); assert(dm_movie_hz() == 30);
    dm_movie_stopped(&video);
    dm_movie_present(++pres, 120);
    HAND(other, os, 1, 0); test_now += 16666667; HAND(other, os, 1, 16667); assert(dm_movie_hz() == 60);
    dm_movie_stopped(&other);
    atomic_store(&other.dec_last, 0);
    dm_movie_present(0, 0);
#undef HAND
    puts("movie signal: the rate of the video pictures handed out in the last half second, the fastest decoder's; audio outputs do not count; a lower cap lifts only when starved; a stop ends it");
}
// A Flush (a seek, or a movie that loops) must not end the movie's Vorbis sound. A synthetic one-channel stream (both block sizes 64, all-zero residue; no game data), made as the demuxer hands it over:
// the identification and setup headers, then raw audio packets. Before the fix, stb_vorbis_flush_pushdata left the decoder searching for an Ogg page and it gave no sample again
typedef struct { unsigned char data[1024]; int bits; } vpkt;
static void vbits(vpkt *p, unsigned value, int n) { for (int i = 0; i < n; i++, p->bits++) p->data[p->bits / 8] |= ((value >> i) & 1) << (p->bits % 8); }
static void vhead(vpkt *p, int type) { vbits(p, type, 8); for (int i = 0; i < 6; i++) vbits(p, "vorbis"[i], 8); }
static void vcodebook(vpkt *p, int lookup) {
    vbits(p, 0x564342, 24); vbits(p, 1, 16); vbits(p, 1, 24);     // one dimension, one entry
    vbits(p, 0, 1); vbits(p, 0, 1); vbits(p, 0, 5);                // unordered, dense, one-bit code
    vbits(p, lookup, 4);
    if (lookup) { vbits(p, (788u << 21) | 1, 32); vbits(p, 0, 32); vbits(p, 0, 4); vbits(p, 0, 1); vbits(p, 0, 1); }   // minimum 1.0, delta 0.0, one-bit multiplicand, no sequence
}
static int vorbis_samples(mdec_t *d, vpkt *packets, int n) {
    int got = 0; for (int i = 0; i < n; i++) got += md_vorbis(d, packets[i].data, (packets[i].bits + 7) / 8, 0); return got;
}
// One channel, blocksizes as in the identification header (0x66: both 64; 0x86: 64 and 256), one mode per window size in use; packets as vaudio makes them
static void vstream(mdec_t *d, vpkt *id, vpkt *setup, int blocksizes, int modes) {
    vhead(id, 1); vbits(id, 0, 32); vbits(id, 1, 8); vbits(id, 48000, 32); for (int i = 0; i < 3; i++) vbits(id, 0, 32); vbits(id, blocksizes, 8); vbits(id, 1, 8);
    vhead(setup, 5); vbits(setup, 1, 8); vcodebook(setup, 0); vcodebook(setup, 1);
    vbits(setup, 0, 6); vbits(setup, 0, 16);                                          // one time configuration
    vbits(setup, 0, 6); vbits(setup, 1, 16); vbits(setup, 0, 5); vbits(setup, 0, 2); vbits(setup, 5, 4); vbits(setup, 0, 6);   // one floor 1, no partitions
    vbits(setup, 0, 16); vbits(setup, 0, 24); vbits(setup, 32, 24); vbits(setup, 31, 24); vbits(setup, 0, 6); vbits(setup, 0, 8);   // residue 0: partition size 32, classbook 0
    vbits(setup, 1, 3); vbits(setup, 0, 1); vbits(setup, 1, 8);                       // pass 0 uses vector codebook 1
    vbits(setup, 0, 6); vbits(setup, 0, 16); vbits(setup, 0, 1); vbits(setup, 0, 1); vbits(setup, 0, 2);   // one mapping, no coupling, reserved bits
    vbits(setup, 0, 8); vbits(setup, 0, 8); vbits(setup, 0, 8);
    vbits(setup, modes - 1, 6); for (int m = 0; m < modes; m++) { vbits(setup, m, 1); vbits(setup, 0, 16); vbits(setup, 0, 16); vbits(setup, 0, 8); }   // mode m: short (0) or long (1) window
    vbits(setup, 1, 1);
    d->vhdr[0] = id->data; d->vhdr_n[0] = (id->bits + 7) / 8; d->vhdr[1] = setup->data; d->vhdr_n[1] = (setup->bits + 7) / 8;
    pthread_mutex_init(&d->mu, NULL); pthread_mutex_init(&d->dmu, NULL);
}
static void vaudio(vpkt *p, int modes, int blockflag, int prev_long, int next_long) {   // the window flags are only in a long window's packet
    vbits(p, 0, 1);
    if (modes > 1) { vbits(p, blockflag, 1); if (blockflag) { vbits(p, prev_long, 1); vbits(p, next_long, 1); } }
    vbits(p, 1, 1); vbits(p, 255, 8); vbits(p, 255, 8); vbits(p, 0, 1); vbits(p, 0, 32);
}
static void vorbis_flush(void) {
    static vpkt id, setup, audio[8]; static mdec_t d = { .type = MD_TYPE_VORBIS, .nout = MD_NOUT, .started = 1 };
    vstream(&d, &id, &setup, 0x66, 1);
    for (int i = 0; i < 8; i++) vaudio(&audio[i], 1, 0, 0, 0);
    int before = vorbis_samples(&d, audio, 8);
    assert(before > 0);
    void *self[2] = { NULL, &d };
    assert(h_movie_Flush(self) == 0);
    assert(vorbis_samples(&d, audio, 8) == before);   // the stream starts afresh: the same samples again
    assert(h_movie_Flush(self) == 0 && h_movie_Flush(self) == 0);   // Dread and others flush twice in a row
    assert(vorbis_samples(&d, audio, 8) == before);
    puts("Vorbis movie sound: the samples come again after a Flush");
}

// Generate AAC with the system encoder, then seek back to the first packet.
// A flushed decoder must produce the same samples as a freshly opened decoder,
// not overlap them with the tail of the old playback position. No game media.
typedef struct { int16_t samples[48000 * 6]; unsigned pos, ch; } aac_input;
static OSStatus aac_pcm(AudioConverterRef c, UInt32 *n, AudioBufferList *b, AudioStreamPacketDescription **pd, void *u) {
    (void)c; (void)pd; aac_input *s = u;
    if (*n > 48000 - s->pos) *n = 48000 - s->pos;
    b->mNumberBuffers = 1;
    b->mBuffers[0] = (AudioBuffer){s->ch, *n * s->ch * 2, s->samples + s->pos * s->ch};
    s->pos += *n; return 0;
}
static void aac_output_capacity(void) {
    static uint8_t halley[] = "text\0Movie/NX\0N6Halley13NXMoviePlayerE";
    static uint8_t other[] = "text\0Movie/NX\0OtherMoviePlayer";
    module_t main = {.base = other, .size = sizeof other, .ro_off = 5, .data_off = sizeof other};
    mdec_t d = {.type = MD_TYPE_AAC, .mode = MD_MODE_CPU, .ch = 2};
    void *self[2] = {NULL, &d};
    int size, mode;
    d.aac_sdk_capacity = md_has_halley_nx_movie_player(&main);
    assert(!h_movie_OutSize(self, &size, &mode) && size == 4096 && mode == MD_MODE_CPU);
    main = (module_t){.base = halley, .size = sizeof halley, .ro_off = 5, .data_off = sizeof halley - 1};
    assert(!md_has_halley_nx_movie_player(&main));  // the player name must be complete and in read-only data
    main.data_off = sizeof halley;
    d.aac_sdk_capacity = md_has_halley_nx_movie_player(&main);
    assert(!h_movie_OutSize(self, &size, &mode) && size == 8192 && mode == MD_MODE_CPU);
    uint8_t sbr = 5 << 3;
    d.aac_sdk_capacity = 0;
    d.vhdr[0] = &sbr; d.vhdr_n[0] = 1;
    assert(!h_movie_OutSize(self, &size, &mode) && size == 8192 && mode == MD_MODE_CPU);
}

static void aac_flush(unsigned ch) {
    aac_input *input = calloc(1, sizeof *input); assert(input); input->ch = ch;
    for (unsigned i = 0; i < 48000 * ch; i++) input->samples[i] = (int16_t)((i * 37u % 24000) - 12000);
    AudioStreamBasicDescription pcm = {.mSampleRate = 48000, .mFormatID = kAudioFormatLinearPCM,
        .mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked,
        .mBytesPerPacket = 2 * ch, .mFramesPerPacket = 1, .mBytesPerFrame = 2 * ch, .mChannelsPerFrame = ch, .mBitsPerChannel = 16};
    AudioStreamBasicDescription compressed = {.mSampleRate = 48000, .mFormatID = kAudioFormatMPEG4AAC,
        .mFramesPerPacket = 1024, .mChannelsPerFrame = ch};
    AudioConverterRef encoder = NULL; assert(!AudioConverterNew(&pcm, &compressed, &encoder));
    uint8_t packets[12][8192]; unsigned lengths[12];
    for (int i = 0; i < 12; i++) {
        UInt32 n = 1; AudioStreamPacketDescription desc;
        AudioBufferList b = {1, {{ch, sizeof packets[i], packets[i]}}};
        assert(!AudioConverterFillComplexBuffer(encoder, aac_pcm, input, &n, &b, &desc));
        assert(n == 1 && b.mBuffers[0].mDataByteSize > 0);
        lengths[i] = b.mBuffers[0].mDataByteSize;
    }
    AudioConverterDispose(encoder); free(input);
    mdec_t d = {.type = MD_TYPE_AAC, .nout = MD_NOUT_AAC, .started = 1, .ch = (int)ch, .rate = 48000};
    pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.mu, NULL);
    uint8_t first[16384]; size_t first_n = 0;
    for (int i = 0; i < 12; i++) {
        assert(md_aac(&d, packets[i], (int)lengths[i], 0));
        assert(d.out[0].bytes == 1024 * ch * 2);
        if (!i) { first_n = d.out[0].bytes; assert(first_n <= sizeof first); memcpy(first, d.out[0].frm, first_n); }
    }
    // Negative control: replaying packet zero without resetting retains the
    // previous position's overlap. This is the behavior before the repair.
    assert(md_aac(&d, packets[0], (int)lengths[0], 0));
    assert(d.out[0].bytes == first_n && memcmp(first, d.out[0].frm, first_n));
    void *self[2] = {NULL, &d};
    for (int repeat = 0; repeat < 3; repeat++) {
        assert(!h_movie_Flush(self));
        assert(md_aac(&d, packets[0], (int)lengths[0], 0));
        assert(d.out[0].bytes == first_n && !memcmp(first, d.out[0].frm, first_n));
    }
    AudioConverterDispose(d.aac); free(d.out[0].frm);
    pthread_mutex_destroy(&d.dmu); pthread_mutex_destroy(&d.mu);
    printf("AAC %u channels: seek / repeated Flush restarts with the original PCM and frame count\n", ch);
}
typedef struct { const void *data; size_t size; } test_esds_buf;
typedef struct { test_esds_buf esds; int ch, rate; } test_audio_md;
static void *esds_buf_data(const void *buf) { return (void *)((const test_esds_buf *)buf)->data; }
static size_t esds_buf_size(const void *buf) { return ((const test_esds_buf *)buf)->size; }
static int audio_md_find_buf(const void *md, const char *k, void **buf) {
    const test_audio_md *m = md;
    if (!strcmp(k, "esds") && m->esds.data) { *buf = (void *)&m->esds; return 1; }
    return 0;
}
static int audio_md_find_i32(const void *md, const char *k, int *v) {
    const test_audio_md *m = md;
    if (!strcmp(k, "channel-count") && m->ch > 0) { *v = m->ch; return 1; }
    if (!strcmp(k, "sample-rate") && m->rate > 0) { *v = m->rate; return 1; }
    return 0;
}
// HE-AAC as an MP4 carries it (Pikmin 3 Deluxe's openingMovie.mp4): the game passes the demuxer's "esds" instead of csd-0, the AudioSpecificConfig signals SBR
// (explicitly, object type 5, or backward-compatibly after an AAC-LC config: 13 10 56 e5 98), and the SDK's decoder hands out 2048 samples at the SBR rate. Before the fix the
// host never read "esds", opened a plain AAC-LC decoder at the 24 kHz core rate and gave 1024 samples a packet: half the samples, the top octave missing. No game media.
static void aac_he_esds(void) {
    int r = 0;
    static const uint8_t lc24[] = {0x13, 0x10}, bc[] = {0x13, 0x10, 0x56, 0xe5, 0x98}, explicit5[] = {0x2b, 0x11, 0x88, 0x00};
    static const uint8_t pce_bc[] = {0x13, 0x00, 0x56, 0xe5, 0x98}, core_dep[] = {0x13, 0x12, 0x56, 0xe5, 0x98};
    assert(!aac_asc_sbr(lc24, sizeof lc24, &r) && r == 24000);
    assert(aac_asc_sbr(bc, sizeof bc, &r) && r == 48000);
    assert(aac_asc_sbr(explicit5, sizeof explicit5, &r) && r == 48000);
    assert(!aac_asc_sbr(bc, 2, &r));   // a truncated configuration is the plain one
    assert(!aac_asc_sbr(pce_bc, sizeof pce_bc, &r));     // channelConfiguration 0 (PCE) shifts the extension
    assert(!aac_asc_sbr(core_dep, sizeof core_dep, &r)); // dependsOnCoreCoder 1 shifts the extension
    // esds box payload: version and flags, ES_Descriptor › DecoderConfigDescriptor › DecoderSpecificInfo (the backward-compatible config)
    static const uint8_t esds[] = {0, 0, 0, 0, 0x03, 0x1c, 0x00, 0x01, 0x00, 0x04, 0x14, 0x40, 0x15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x05, 0x05, 0x13, 0x10, 0x56, 0xe5, 0x98, 0x06, 0x01, 0x02};
    static const uint8_t esds_lc24[] = {0x03, 0x16, 0x00, 0x01, 0x00, 0x04, 0x11, 0x40, 0x15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x05, 0x02, 0x13, 0x10};
    static const uint8_t esds_short_parent[] = {0x03, 0x05, 0x00, 0x01, 0x00, 0x04, 0x11, 0x40, 0x15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x05, 0x02, 0x13, 0x10};
    const uint8_t *asc = NULL;
    assert(esds_asc(esds, sizeof esds, &asc) == 5 && !memcmp(asc, bc, 5));
    assert(esds_asc(esds + 4, sizeof esds - 4, &asc) == 5 && !memcmp(asc, bc, 5));   // without version and flags
    assert(!esds_asc(esds, 12, &asc));   // cut short
    assert(!esds_asc(esds + 4, 1, &asc));   // tag only, no length
    assert(!esds_asc(esds_short_parent, sizeof esds_short_parent, &asc));   // child extends past parent descriptor
    // real HE-AAC packets from AudioToolbox's encoder, decoded through the configuration taken from its own esds
    const unsigned ch = 2;
    aac_input *input = calloc(1, sizeof *input); assert(input); input->ch = ch;
    for (unsigned i = 0; i < 48000; i++) for (unsigned c = 0; c < ch; c++) input->samples[i * ch + c] = (int16_t)(8000 * sin(i * 2 * M_PI * 1000 / 48000) + 4000 * sin(i * 2 * M_PI * 15000 / 48000));
    AudioStreamBasicDescription pcm = {.mSampleRate = 48000, .mFormatID = kAudioFormatLinearPCM, .mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked,
        .mBytesPerPacket = 2 * ch, .mFramesPerPacket = 1, .mBytesPerFrame = 2 * ch, .mChannelsPerFrame = ch, .mBitsPerChannel = 16};
    AudioStreamBasicDescription he = {.mSampleRate = 48000, .mFormatID = kAudioFormatMPEG4AAC_HE, .mFramesPerPacket = 2048, .mChannelsPerFrame = ch};
    AudioConverterRef encoder = NULL; assert(!AudioConverterNew(&pcm, &he, &encoder));
    uint8_t ck[256]; UInt32 ckn = sizeof ck; assert(!AudioConverterGetProperty(encoder, kAudioConverterCompressionMagicCookie, &ckn, ck));
    int an = esds_asc(ck, ckn, &asc); assert(an >= 2 && aac_asc_sbr(asc, an, &r) && r == 48000);
    uint8_t packets[16][4096]; unsigned lengths[16];
    for (int i = 0; i < 16; i++) {
        UInt32 n = 1; AudioStreamPacketDescription desc; AudioBufferList b = {1, {{ch, sizeof packets[i], packets[i]}}};
        assert(!AudioConverterFillComplexBuffer(encoder, aac_pcm, input, &n, &b, &desc) && n == 1);
        lengths[i] = b.mBuffers[0].mDataByteSize;
    }
    AudioConverterDispose(encoder); free(input);
    // the game's Configure: 24 kHz (the core rate, as Pikmin 3 Deluxe reports it) and the configuration from esds
    memset(&G, 0, sizeof G);
    G.data = esds_buf_data; G.size = esds_buf_size; G.find_buf = audio_md_find_buf; G.find_i32 = audio_md_find_i32;
    mdec_t d = {.type = MD_TYPE_AAC, .mode = MD_MODE_CPU, .nout = MD_NOUT_AAC, .started = 1};
    pthread_mutex_init(&d.dmu, NULL); pthread_mutex_init(&d.mu, NULL);
    void *self[2] = {NULL, &d}; int size, mode;
    test_audio_md he_md = {.esds = {ck, ckn}, .ch = (int)ch, .rate = 24000};
    assert(!h_movie_Configure(self, &he_md) && d.vhdr_n[0] == an);
    assert(md_out_rate(&d) == 48000);   // known before the decoder opens (GetOutputFormat may come first)
    assert(!h_movie_OutSize(self, &size, &mode) && size == 2048 * 2 * (int)ch);
    long frames = 0; int full = 0;   // the first packet may give fewer (the decoder's start-up delay), never more than one SBR frame
    for (int i = 0; i < 16; i++) if (md_aac(&d, packets[i], (int)lengths[i], 0)) { assert(d.out[0].bytes <= 2048 * ch * 2); full += d.out[0].bytes == 2048 * ch * 2; frames += (long)d.out[0].bytes / (2 * ch); }
    assert(full >= 14 && d.aac_out_rate == 48000 && md_out_rate(&d) == 48000);
    assert(!h_movie_Flush(self));
    assert(md_aac(&d, packets[0], (int)lengths[0], 0) && d.out[0].bytes <= 2048 * ch * 2);
    // Reusing the same decoder for an AAC-LC stream via esds must clear the prior HE-AAC header and rate.
    md_close(&d);
    test_audio_md lc_md = {.esds = {esds_lc24, sizeof esds_lc24}, .ch = (int)ch, .rate = 24000};
    assert(!h_movie_Configure(self, &lc_md) && d.vhdr_n[0] == 2 && !memcmp(d.vhdr[0], lc24, 2));
    assert(md_out_rate(&d) == 24000);
    assert(!h_movie_OutSize(self, &size, &mode) && size == 1024 * 2 * (int)ch);
    memset(&G, 0, sizeof G);
    free(d.out[0].frm); free(d.vhdr[0]);
    pthread_mutex_destroy(&d.dmu); pthread_mutex_destroy(&d.mu);
    printf("AAC HE: configuration from esds (explicit and backward-compatible SBR), 2048 samples a packet at 48000 Hz, %ld frames\n", frames);
}
// At a window change each packet leaves with (previous blocksize + its blocksize) / 4 samples. With blocksizes 64 / 256, stb_vorbis gives 176 and 32 for a long window before a short one and the short one,
// where the specification has 128 and 80. Samples kept across a change do not survive a Flush
static void vorbis_window_change(void) {
    static vpkt id, setup, audio[11]; static mdec_t d = { .type = MD_TYPE_VORBIS, .nout = MD_NOUT, .started = 1 };
    static const int window[11] = { 256, 256, 256, 64, 64, 256, 256, 64, 256, 64, 256 };
    vstream(&d, &id, &setup, 0x86, 2);
    for (int i = 0; i < 11; i++) vaudio(&audio[i], 2, window[i] == 256, i && window[i - 1] == 256, i == 10 || window[i + 1] == 256);
    void *self[2] = { NULL, &d };
    for (int run = 0; run < 2; run++) {
        assert(!md_vorbis(&d, audio[0].data, (audio[0].bits + 7) / 8, 0));   // the first packet only primes the overlap
        for (int i = 1; i < 11; i++) {
            assert(md_vorbis(&d, audio[i].data, (audio[i].bits + 7) / 8, 0));
            assert(d.out[0].bytes == (size_t)(window[i - 1] + window[i]) / 4 * sizeof(int16_t));
        }
        assert(!d.hold_n);   // the last window has a long one after it: nothing lies past its centre
        assert(h_movie_Flush(self) == 0);
        for (int i = 0; i < 3; i++) md_vorbis(&d, audio[i].data, (audio[i].bits + 7) / 8, 0);
        assert(d.hold_n);    // the long window before a short one left samples behind
        assert(h_movie_Flush(self) == 0 && !d.hold_n && !d.vb_prev);
    }
    puts("Vorbis movie sound: outputs as long as the specification says at a window change");
}
// An output takes the values asked for and leaves the rest for the next one; at most what is kept
static void vorbis_split(void) {
    static mdec_t d = { .type = MD_TYPE_VORBIS, .nout = MD_NOUT, .started = 1 };
    d.hold_cap = 1472 + 128; d.hold = malloc(d.hold_cap * sizeof *d.hold); d.hold_n = d.hold_cap;
    for (size_t i = 0; i < d.hold_n; i++) d.hold[i] = (int16_t)i;
    assert(md_vorbis_emit(&d, 0, 1024) && d.out[0].bytes == 1024 * sizeof *d.hold && d.hold_n == 576);
    assert(((int16_t *)d.out[0].frm)[1023] == 1023 && d.hold[0] == 1024);
    assert(md_vorbis_emit(&d, 0, 1024) && d.out[0].bytes == 576 * sizeof *d.hold && !d.hold_n);
    assert(!md_vorbis_emit(&d, 0, 1024));
    puts("Vorbis movie sound: an output takes the length asked for and leaves the rest");
}
// SDK 1 exports these three getters without const. Later SDKs export the const overloads.
typedef struct { char bytes[16]; size_t used; } test_buffer;
static void *buffer_data(const void *buf) { return (void *)((const test_buffer *)buf)->bytes; }
static size_t buffer_size(const void *buf) { return ((const test_buffer *)buf)->used; }
static size_t buffer_capacity(const void *buf) { return sizeof ((const test_buffer *)buf)->bytes; }
static void unused_export(void) { abort(); }
module_t *module_of(const void *p) { (void)p; return NULL; }
static int exports_const, exports_mutable, mutable_lookups;
void *guest_sym(const char *name) {
    static const struct { const char *modern, *early; void *fn; } getters[] = {
        {"_ZNK5movie6Buffer4DataEv", "_ZN5movie6Buffer4DataEv", buffer_data},
        {"_ZNK5movie6Buffer8CapacityEv", "_ZN5movie6Buffer8CapacityEv", buffer_capacity},
        {"_ZNK5movie6Buffer4SizeEv", "_ZN5movie6Buffer4SizeEv", buffer_size},
    };
    for (size_t i = 0; i < sizeof getters / sizeof *getters; i++) {
        if (!strcmp(name, getters[i].modern)) return exports_const ? getters[i].fn : NULL;
        if (!strcmp(name, getters[i].early)) { mutable_lookups++; return exports_mutable ? getters[i].fn : NULL; }
    }
    if (!strcmp(name, "_ZNK5movie6Buffer10GetNvnSyncEv")) return NULL;   // as in SDK 4: no sync object
    return unused_export;  // the other required SDK methods exist but this test never calls them
}
static void movie_buffer_exports(void) {
    test_buffer buf = {.bytes = "frame", .used = 5};
    for (int sdk = 1; sdk <= 3; sdk++) {  // mutable only, const only, both
        exports_const = sdk & 2; exports_mutable = sdk & 1; mutable_lookups = 0;
        memset(&G, 0, sizeof G);
        md_syms();
        assert(G.data(&buf) == buf.bytes && G.size(&buf) == 5 && G.cap(&buf) == 16);
        assert(mutable_lookups == (exports_const ? 0 : 3));
    }
    memset(&G, 0, sizeof G);
}
static _Atomic int vpx_alloc_seq, vpx_fail_at, vpx_live;
void *vpx_memalign(size_t align, size_t size) {
    int seq = atomic_fetch_add_explicit(&vpx_alloc_seq, 1, memory_order_relaxed) + 1;
    int fa = atomic_load_explicit(&vpx_fail_at, memory_order_relaxed);
    if (fa > 0 && seq == fa) return NULL;
    size_t a = align < sizeof(void *) ? sizeof(void *) : align;
    while (a & (a - 1)) a++;
    void *p = NULL;
    if (posix_memalign(&p, a, size ? size : 1) != 0) return NULL;
    atomic_fetch_add_explicit(&vpx_live, 1, memory_order_relaxed);
    return p;
}
void *vpx_malloc(size_t size) { return vpx_memalign(sizeof(void *), size); }
void *vpx_calloc(size_t num, size_t size) {
    if (num && size > SIZE_MAX / num) return NULL;
    size_t n = num * size;
    void *p = vpx_memalign(sizeof(void *), n);
    if (p && n) memset(p, 0, n);
    return p;
}
void vpx_free(void *memblk) {
    if (!memblk) return;
    atomic_fetch_sub_explicit(&vpx_live, 1, memory_order_relaxed);
    free(memblk);
}
static void vp9_row_mt_oom_recovery(void) {
    // Baseline: count vpx_* allocations during a first row-MT VP9 keyframe decode.
    vpx_codec_ctx_t ctx;
    assert(atomic_load(&vpx_live) == 0);
    assert(md_vpx_open(&ctx, 1, 16, 16) == VPX_CODEC_OK);
    atomic_store(&vpx_alloc_seq, 0);
    assert(vpx_codec_decode(&ctx, vp9, sizeof vp9, NULL, 0) == VPX_CODEC_OK);
    int total_allocs = atomic_load(&vpx_alloc_seq);
    vpx_codec_destroy(&ctx);
    assert(total_allocs > 10 && atomic_load(&vpx_live) == 0);

    // Fail each single-threaded setup allocation through jobq_buf and tile_worker_data in turn
    // (issue #4296: dqcoeff[1] OOM left num_sbs set with recon_map == NULL and leaked earlier planes).
    // Both retrying a same-size keyframe and destroying right after OOM must succeed with zero leaks.
    int saw_mutex = 0, saw_cond = 0, saw_dqcoeff = 0, saw_eob = 0;
    int saw_part = 0, saw_recon = 0, saw_thread = 0, saw_jobq = 0, saw_twd = 0;
    int row_mt_live_base = -1, tested = 0;
    uint8_t nv12[16 * 16 * 3 / 2];
    for (int fail = 1; fail <= total_allocs && !saw_twd; fail++) {
        // 1. OOM on first packet, then retry the same-size keyframe cleanly.
        assert(md_vpx_open(&ctx, 1, 16, 16) == VPX_CODEC_OK);
        atomic_store(&vpx_alloc_seq, 0);
        atomic_store(&vpx_fail_at, fail);
        vpx_codec_err_t e = vpx_codec_decode(&ctx, vp9, sizeof vp9, NULL, 0);
        atomic_store(&vpx_fail_at, 0);
        assert(e == VPX_CODEC_MEM_ERROR);
        const char *detail = vpx_codec_error_detail(&ctx);
        int is_row_mt_member = 0;
        if (detail && strstr(detail, "recon_sync_mutex")) { saw_mutex++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "recon_sync_cond")) { saw_cond++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "dqcoeff[plane]")) { saw_dqcoeff++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "eob[plane]")) { saw_eob++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "row_mt_worker_data->partition")) { saw_part++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "row_mt_worker_data->recon_map")) { saw_recon++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "row_mt_worker_data->thread_data")) { saw_thread++; is_row_mt_member = 1; }
        if (detail && strstr(detail, "jobq_buf")) saw_jobq++;
        if (detail && strstr(detail, "tile_worker_data")) saw_twd++;
        if (is_row_mt_member) {
            // Every partial allocation inside vp9_dec_alloc_row_mt_mem must roll back immediately.
            int live = atomic_load(&vpx_live);
            if (row_mt_live_base < 0) row_mt_live_base = live;
            else assert(live == row_mt_live_base);
        }
        assert(vpx_codec_decode(&ctx, vp9, sizeof vp9, NULL, 0) == VPX_CODEC_OK);
        vpx_codec_iter_t it = NULL;
        vpx_image_t *im = vpx_codec_get_frame(&ctx, &it);
        assert(im && im->fmt == VPX_IMG_FMT_I420 && im->d_w == 16 && im->d_h == 16);
        md_nv12(im, nv12, 16, 16);
        for (int i = 0; i < 256; i++) assert(abs(nv12[i] - 81) <= 3);
        vpx_codec_destroy(&ctx);
        assert(atomic_load(&vpx_live) == 0);

        // 2. OOM on first packet, then destroy immediately (must not touch uninitialized jobq mutex or leak).
        assert(md_vpx_open(&ctx, 1, 16, 16) == VPX_CODEC_OK);
        atomic_store(&vpx_alloc_seq, 0);
        atomic_store(&vpx_fail_at, fail);
        e = vpx_codec_decode(&ctx, vp9, sizeof vp9, NULL, 0);
        atomic_store(&vpx_fail_at, 0);
        assert(e == VPX_CODEC_MEM_ERROR);
        vpx_codec_destroy(&ctx);
        assert(atomic_load(&vpx_live) == 0);
        tested++;
    }
    assert(saw_mutex == 1 && saw_cond == 1 && saw_dqcoeff == 3 && saw_eob == 3 &&
           saw_part == 1 && saw_recon == 1 && saw_thread == 1 && saw_jobq == 1 && saw_twd == 1);
    printf("VP9 row-MT OOM recovery: %d setup allocation failure sites rolled back cleanly, retry + destroy leak-free\n", tested);
}
// One decoder playing two movies: after Stop or Reset, Configure describes the next movie, and the client must see it as a new decoder shows it. More synthetic key frames (ffmpeg, no game
// data): 32x24 blue, 8x8 green, and a 32x24 blue one that declares BT.709
static const uint8_t vp9_32x24[] = {
    0x82,0x49,0x83,0x42,0x00,0x01,0xf0,0x01,0x76,0x00,0x38,0x24,0x1c,0x18,0x8c,0x00,0x00,0x30,0x60,0x00,0x00,0x10,0xdf,0xff,
    0xf9,0x57,0x57,0xff,0xff,0xff,0xfd,0x44,0x63,0xff,0xff,0xfc,0x20,0x00,0x00,
};
static const uint8_t vp9_8x8[] = {
    0x82,0x49,0x83,0x42,0x00,0x00,0x70,0x00,0x76,0x00,0x38,0x24,0x1c,0x18,0x8c,0x00,0x00,0x20,0x00,0x00,0x11,0xbd,0x84,0x14,
    0xdf,0xff,0xf1,0x7c,0x7f,0xff,0xff,0xe1,0x64,0x00,
};
static const uint8_t vp9_bt709[] = {
    0x82,0x49,0x83,0x42,0x40,0x01,0xf0,0x01,0x76,0x00,0x38,0x24,0x1c,0x18,0x8c,0x00,0x00,0x30,0x60,0x00,0x00,0x10,0xdf,0xff,
    0xfa,0x8c,0x6b,0xff,0xff,0xff,0xfe,0x9d,0x01,0xff,0xff,0xf9,0xa9,0x00,0x00,
};
static const uint8_t vp8_32x24[] = {
    0xd0,0x02,0x00,0x9d,0x01,0x2a,0x20,0x00,0x18,0x00,0x00,0x47,0x08,0x85,0x85,0x88,0x85,0x84,0x88,0x02,0x02,0x02,0x75,0xaa,
    0x03,0xf8,0x02,0x08,0x21,0x08,0x3d,0x00,0xfe,0xff,0x4d,0x12,0xff,0xfc,0x58,0x57,0xf1,0x61,0x5f,0xc5,0x85,0x7f,0xf1,0x61,
    0x5f,0xfc,0xfc,0xce,0xed,0xc5,0xfc,0xe6,0x00,
};
static const uint8_t vp8_8x8[] = {
    0xf0,0x02,0x00,0x9d,0x01,0x2a,0x08,0x00,0x08,0x00,0x00,0x47,0x08,0x85,0x85,0x88,0x85,0x84,0x88,0x02,0x02,0x02,0x75,0xaa,
    0x03,0xf8,0x03,0xfa,0x02,0x0d,0x4d,0x18,0x00,0xfe,0xf1,0x72,0x0f,0xff,0x24,0x1e,0xbc,0x9e,0x7e,0x7f,0xe4,0x84,0x7f,0xfd,
    0x99,0xe6,0xdf,0xfc,0x99,0x7f,0xf6,0x5b,0x00,
};
typedef struct { const char *name; int type, w, h, luma; const uint8_t *data; size_t n; } key_frame;
static const key_frame frames[] = {
    {"VP9 16x16", MD_TYPE_VP9, 16, 16, 81, vp9, sizeof vp9}, {"VP9 32x24", MD_TYPE_VP9, 32, 24, 41, vp9_32x24, sizeof vp9_32x24}, {"VP9 8x8", MD_TYPE_VP9, 8, 8, 145, vp9_8x8, sizeof vp9_8x8},
    {"VP8 16x16", MD_TYPE_VP8, 16, 16, 81, vp8, sizeof vp8}, {"VP8 32x24", MD_TYPE_VP8, 32, 24, 41, vp8_32x24, sizeof vp8_32x24}, {"VP8 8x8", MD_TYPE_VP8, 8, 8, 145, vp8_8x8, sizeof vp8_8x8},
};
static struct { int w, h; size_t row; uint8_t px[64 * 64 * 4]; } tex_written;   // what the decoder last wrote into the client's 64x64 texture
int nvn_host_write_texture(const void *tex, const void *src, int w, int h, size_t row, int *tw, int *th) {
    assert(tex == &tex_written);
    if (tw) *tw = 64;
    if (th) *th = 64;
    if (src) { memset(&tex_written, 0, sizeof tex_written); tex_written.w = w; tex_written.h = h; tex_written.row = row; for (int y = 0; y < h; y++) memcpy(tex_written.px + y * 64 * 4, (const uint8_t *)src + y * row, (size_t)w * 4); }
    return 0x25;
}
int nvn_host_signal_sync(void *sync) { (void)sync; return 0; }
enum { BY_STOP, BY_RESET, LATE_SEND };   // how the first movie ends; + LATE_SEND: and the client then sends an input it still held
static int second_movie(const key_frame *one, const key_frame *two, int end, int sized, int texture) {
    int fmt = texture ? MD_FMT_ABGR : MD_FMT_NV12, mode = texture ? MD_MODE_TEX : MD_MODE_CPU, ok = 1; void *tex = texture ? &tex_written : NULL;
    static const char *const ends[] = {"Stop", "Reset", "Stop and an input sent late", "Reset and an input sent late"};
    char what[160]; snprintf(what, sizeof what, "%s after %s%s, %s, size from %s", two->name, one->name, texture ? " in a texture" : "", ends[end], sized ? "Configure" : "the key frame");
    mc_conf c1 = {.w = sized ? one->w : 0, .h = sized ? one->h : 0}, c2 = {.w = sized ? two->w : 0, .h = sized ? two->h : 0};
    mc a, b; mc_open(&a, one->type, fmt, mode);
    mc_movie first = mc_play(&a, &c1, one->data, one->n, 2, tex);
    assert(first.format.w == one->w && first.format.h == one->h && first.formats == 1 && first.pictures == 2);
    int held = end & LATE_SEND ? mc_put(&a, one->data, one->n) : -1, idx, left;
    assert(!(end & BY_RESET ? h_movie_Reset(a.self) : h_movie_Stop(a.self)));
    if (held >= 0) {   // a player's worker thread still sends the input it had acquired: a stopped decoder neither decodes it nor signals
        uint64_t before[4]; for (int i = 0; i < 4; i++) before[i] = mc_count(&a, i);
        mc_send(&a, held, one->n, 0);
        for (int i = 0; i < 4; i++) if (mc_count(&a, i) != before[i]) { printf("FAIL %s: event %d signalled\n", what, i); ok = 0; }
    }
    if (g_ndfq) { printf("FAIL %s: %d events pending\n", what, g_ndfq); ok = 0; }
    if (h_movie_AcqIn(a.self, &idx, &left) != MD_NO_INPUT) { printf("FAIL %s: input %d handed out before the next Start\n", what, idx); ok = 0; }
    if (dm_movie_hz()) { printf("FAIL %s: the frame step still follows a movie of %d pictures a second\n", what, dm_movie_hz()); ok = 0; }
    mc_movie got = mc_play(&a, &c2, two->data, two->n, 2, tex); __typeof__(tex_written) got_tex = tex_written;
    mc_close(&a);
    mc_open(&b, two->type, fmt, mode);
    mc_movie want = mc_play(&b, &c2, two->data, two->n, 2, tex);
    mc_close(&b);
    assert(want.format.w == two->w && want.format.h == two->h && want.format.stride == two->w && want.size == two->w * two->h * 3 / 2 && want.formats == 1 && want.pictures == 2 && !want.refused);
    if (texture) assert(tex_written.w == two->w && tex_written.h == two->h);
    else assert((int)want.n == want.size && abs(want.px[0] - two->luma) <= 3 && abs(want.px[two->w * two->h - 1] - two->luma) <= 3);
    ok &= mc_same(what, &got, &want);
    if (texture && memcmp(&got_tex, &tex_written, sizeof got_tex)) { printf("FAIL %s: %dx%d pixels written, a new decoder writes %dx%d\n", what, got_tex.w, got_tex.h, tex_written.w, tex_written.h); ok = 0; }
    free(first.px); free(got.px); free(want.px);
    return ok;
}
// What must stay as it is: the size is fixed from the first packet on, a loop by Flush and Start is the same movie, and so is a Start after Stop without a Configure
static void same_movie(const key_frame *k, const key_frame *other) {
    mc_conf c = {.w = k->w, .h = k->h}; mc_data md = {.in = {.w = other->w, .h = other->h}};
    mc a; mc_open(&a, k->type, MD_FMT_NV12, MD_MODE_CPU);
    mc_movie first = mc_play(&a, &c, k->data, k->n, 2, NULL);
    assert(!h_movie_Stop(a.self));
    mc_movie again = mc_play(&a, NULL, k->data, k->n, 2, NULL);
    assert(again.format.w == k->w && again.format.h == k->h && again.n == first.n && !memcmp(again.px, first.px, first.n));
    assert(!h_movie_Configure(a.self, &md));   // while the movie runs
    assert(!h_movie_Flush(a.self));
    mc_movie loop = mc_play(&a, NULL, k->data, k->n, 2, NULL);
    assert(!loop.formats && loop.format.w == k->w && loop.format.h == k->h && loop.n == first.n && !memcmp(loop.px, first.px, first.n));
    mc_close(&a); free(first.px); free(again.px); free(loop.px);
}
static void aac_packets(unsigned ch, unsigned rate, uint8_t packets[][8192], unsigned *lengths, int count) {   // from the system's encoder
    aac_input *input = calloc(1, sizeof *input); assert(input); input->ch = ch;
    for (unsigned i = 0; i < 48000 * ch; i++) input->samples[i] = (int16_t)((i * 37u % 24000) - 12000);
    AudioStreamBasicDescription pcm = {.mSampleRate = rate, .mFormatID = kAudioFormatLinearPCM, .mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked,
        .mBytesPerPacket = 2 * ch, .mFramesPerPacket = 1, .mBytesPerFrame = 2 * ch, .mChannelsPerFrame = ch, .mBitsPerChannel = 16};
    AudioStreamBasicDescription compressed = {.mSampleRate = rate, .mFormatID = kAudioFormatMPEG4AAC, .mFramesPerPacket = 1024, .mChannelsPerFrame = ch};
    AudioConverterRef encoder = NULL; assert(!AudioConverterNew(&pcm, &compressed, &encoder));
    for (int i = 0; i < count; i++) {
        UInt32 n = 1; AudioStreamPacketDescription desc; AudioBufferList b = {1, {{ch, sizeof packets[i], packets[i]}}};
        assert(!AudioConverterFillComplexBuffer(encoder, aac_pcm, input, &n, &b, &desc) && n == 1);
        lengths[i] = b.mBuffers[0].mDataByteSize;
    }
    AudioConverterDispose(encoder); free(input);
}
// Audio: the second track's channels and rate come from its own AudioSpecificConfig when Configure's MediaData does not name them
static int second_audio(int keys, int reset) {
    static uint8_t p1[4][8192], p2[4][8192]; unsigned l1[4], l2[4]; aac_packets(2, 48000, p1, l1, 4); aac_packets(1, 44100, p2, l2, 4);
    uint8_t asc1[] = {0x11, 0x90}, asc2[] = {0x12, 0x08};   // AAC-LC: 48 kHz stereo, 44.1 kHz mono
    mc_conf c1 = {.ch = keys ? 2 : 0, .rate = keys ? 48000 : 0, .csd = {{asc1, 2, 2}}}, c2 = {.ch = keys ? 1 : 0, .rate = keys ? 44100 : 0, .csd = {{asc2, 2, 2}}};
    mc a, b; mc_open(&a, MD_TYPE_AAC, MD_FMT_PCM16, MD_MODE_CPU);
    mc_movie first = mc_play(&a, &c1, p1[3], l1[3], 1, NULL);
    assert(first.format.ch == 2 && first.format.rate == 48000 && first.pictures == 1);
    int late = mc_put(&a, p1[3], l1[3]), ok = 1;   // sent after the Stop or Reset, as in second_movie: an audio decoder signals on the thread that sends
    assert(!(reset ? h_movie_Reset(a.self) : h_movie_Stop(a.self))); uint64_t in = mc_count(&a, 0), out = mc_count(&a, 1), fmt = mc_count(&a, 2);
    mc_send(&a, late, l1[3], 0);
    if (mc_count(&a, 0) != in || mc_count(&a, 1) != out || mc_count(&a, 2) != fmt) {
        printf("FAIL AAC, an input sent after %s: the game's events are signalled (%d input, %d output, %d format)\n", reset ? "Reset" : "Stop", (int)(mc_count(&a, 0) - in), (int)(mc_count(&a, 1) - out), (int)(mc_count(&a, 2) - fmt)); ok = 0; }
    mc_movie got = mc_play(&a, &c2, p2[3], l2[3], 1, NULL); mc_close(&a);
    mc_open(&b, MD_TYPE_AAC, MD_FMT_PCM16, MD_MODE_CPU);
    mc_movie want = mc_play(&b, &c2, p2[3], l2[3], 1, NULL); mc_close(&b);
    assert(want.format.ch == 1 && want.format.rate == 44100 && want.n == 2048 && !want.refused);
    char what[96]; snprintf(what, sizeof what, "AAC 44.1 kHz mono after 48 kHz stereo, %s%s", reset ? "Reset" : "Stop", keys ? "" : ", both from csd-0 alone");
    ok &= mc_same(what, &got, &want);
    free(first.px); free(got.px); free(want.px);
    return ok;
}
static void decoder_used_again(void) {
    int failed = 0;
    for (int vp8s = 0; vp8s < 6; vp8s += 3) {
        const key_frame *k = frames + vp8s;   // 16x16, 32x24, 8x8 of one codec
        for (int end = BY_STOP; end <= (BY_RESET | LATE_SEND); end++) for (int sized = 1; sized >= 0; sized--) for (int texture = 0; texture < 2; texture++) {
            failed += !second_movie(k, k + 1, end, sized, texture);       // a larger picture
            failed += !second_movie(k + 1, k + 2, end, sized, texture);   // a smaller one
        }
        same_movie(k, k + 1); same_movie(k + 1, k + 2);
    }
    static const key_frame bt709 = {"VP9 32x24 BT.709", MD_TYPE_VP9, 32, 24, 32, vp9_bt709, sizeof vp9_bt709};
    failed += !second_movie(&bt709, frames + 1, BY_STOP, 1, 0);   // the colours before the first packet
    failed += !second_movie(frames + 1, &bt709, BY_STOP, 1, 0);
    for (int reset = 0; reset < 2; reset++) { failed += !second_audio(1, reset); failed += !second_audio(0, reset); }
    if (failed) printf("a decoder used again: %d cases failed\n", failed);
    assert(!failed);
    puts("a decoder used again after Stop or Reset shows the second movie as a new decoder does: size, stride, planes, pixels, colours, format event; an input sent after either is dropped");
}
int main(void) {
    movie_buffer_exports();
    playing();
    vorbis_flush();
    aac_output_capacity();
    aac_flush(2); aac_flush(6);
    aac_he_esds();
    vorbis_window_change();
    vorbis_split();
    int w = 0, h = 0;
    assert(!vp8_size(vp8, 9, &w, &h));
    assert(vp8_size(vp8, sizeof vp8, &w, &h) && w == 16 && h == 16);
    for (int format = MD_FMT_ABGR; format <= MD_FMT_NV12; format++) {
        decode(3, format, vp9, sizeof vp9);
        decode(2, format, vp8, sizeof vp8);
    }
    decoder_used_again();
    vp9_row_mt_oom_recovery();
    puts("VP8 and VP9 key frames: NV12 and RGBA pixels match");
}
