// The SDK's movie library (subsdk0 = NintendoSDK_movie, Engage): Extractor demuxes, Decoder uses NVIDIA's hardware decoder (NVOMX → NvRmChannelOpen opens the nvdrv device).
// The host has no nvdrv: the SDK aborts when the decoder thread opens the device. Extractor::SetDataSource returns 0x1000 (the same code the SDK returns when it has no implementation object); Engage's Unity demuxes WebM itself and does not use it.
// The host takes over Decoder (below; VP8 / VP9 are decoded with libvpx, H.264 with VideoToolbox in hle_movie_avc.c, Vorbis audio with stb_vorbis): Engage's movies are 103 VP9 WebM files under RomFS/Data/StreamingAssets/Movie (2.7 GB, no audio track), and the game does not go on until the opening movie S01F has played.
#include "hle.h"
#include <arm_neon.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <unistd.h>
#include "vpx/vpx_decoder.h"
#include "vpx/vp8dx.h"
#include "hle_movie_avc.h"   // H.264 on VideoToolbox
#include "hle_movie_vt.h"
#include "hle_movie_yuv.h"   // md_nv12 / md_rgba, shared with hle_codec_video.c
#include <AudioToolbox/AudioToolbox.h>   // AAC
// Vorbis (movie audio tracks, Link's Awakening): stb_vorbis, built into this file (dm/third_party/stb_vorbis); only its push-data API, floats out
#define STB_VORBIS_NO_STDIO
#define STB_VORBIS_NO_PULLDATA_API
#define STB_VORBIS_NO_INTEGER_CONVERSION
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Weverything"
#include "stb_vorbis.c"
#pragma clang diagnostic pop
#undef L
#undef C
#undef R

#if 0
HLE_FORCE("_ZN5movie9Extractor13SetDataSourceEPKc", "movie demuxer: the host does not play movies yet, opening fails (0x1000)", int, h_movie_SetSource, void *self, const char *path) {
    (void)self; static int red; if (!red++) LOG("[RED] movie: the host does not demux, opening reports failure (first %s)", path ? path : "(null)");
    return 0x1000;
}
#endif


// ---------- Decoder ----------
// The SDK's Decoder is a thin wrapper over Android's MediaCodec (DecoderImpl wraps android::MediaCodec):
//   · the client registers 4 nn::os events DecoderEvents {input available, output ready, format changed, error}, signalled with SignalEvent;
//   · input: AcquireInputBufferIndex takes a free input index (none: 0x1011) → GetInputBuffer hands its data area to the client's movie::Buffer → SendInputBufferForDecode(index, offset, size, time µs, flags);
//   · output: AcquireOutputBufferIndex(index, time, flags, remaining) (none: 0x100e) → GetOutputBufferFormat / GetOutputBuffer copy one NV12 frame into a buffer the client allocated → ReleaseOutputBufferIndex.
//   Unity (mode 1, output format 4 = NV12) allocates its output buffers by GetOutputBufferSize and reads width / height / crop / nv12-y-stride / nv12-y-offset / nv12-uv-offset / slice-height from the MediaData.
// The host implements the same protocol and decodes VP8 / VP9 with libvpx (dm/third_party/libvpx). Input packets queue in arrival order; whenever an output slot is free, the head packet is decoded and its input index returned, and a picture goes to the ready-output queue with its time and flags copied
// (the end-of-stream flag comes back with the last frame). While the client holds every output slot, packets stay queued and their input indices are not returned (as with MediaCodec: a decoder only consumes input when it has a free output); each output index the client returns lets one more packet be decoded.
// The size comes from Configure's MediaData, or else from the VP9 header of the first key frame. Unity allocates its output buffers itself as width × height × 1.5 (it does not call GetOutputBufferSize), so the stride is the width and the plane height the height, unaligned.
// Decoding runs on each decoder's own host thread, and the guest thread that sends a packet or returns an output index waits for it: guest threads run on guest stacks given by the SDK, and libvpx's stack frames are large. Events are still signalled by guest threads (SignalEvent is guest code).
// Buffer / MediaData / event operations call the SDK's own functions (guest_sym), so the host needs no knowledge of their layouts.
// Native mutex waits use dm_host_mutex_lock: a callback can wake a higher-priority guest thread that then waits for the decoder lock held by its signaller. That thread is blocked,
// not runnable guest work; counting it as runnable deadlocked Xenoblade Chronicles 3 at the first released output. Keep the locks across signalling for decoder/event lifetime safety.

#define MD_NIN 4                 // input buffers for other decoders
#define MD_NIN_AVC 10            // AVC CPU-mode input port in NintendoSDK_movie
#define MD_INCAP (4u << 20)      // 4 MB per input buffer (a 1080p VP9 packet is far smaller)
#define MD_NOUT 64               // output slots, at most (a Vorbis decoder's count)
#define MD_NOUT_AAC 32           // an AAC decoder's output slots
#define MD_NOUT_VIDEO 16         // a video decoder's internal decoded-picture slots
#define MD_NOUT_VIDEO_CPU 4      // CPU-mode video output port in NintendoSDK_movie (post-PortSettingsChanged low-buffer minimum: nDecodeSurfaces + 3)
#define MD_NO_INPUT 0x1011       // SDK: no free input
#define MD_NO_OUTPUT 0x100e      // SDK: no output ready
#define MD_STALE_NS 250000000ull // how long an input the client held across a flush stays withheld (h_movie_AcqIn)
#define MD_FMT_NV12 4
#define MD_FMT_ABGR 3            // 4-byte RGBA (memory order R G B A), only with the native texture mode
#define MD_MODE_CPU 1            // the decoder copies frames into the client's CPU buffer
#define MD_MODE_TEX 2            // native texture mode: the decoder writes frames into the client's NVN texture
#define MD_TYPE_AVC 1
#define MD_TYPE_VP8 2
#define MD_TYPE_VP9 3
#define MD_VPX(d) ((d)->type == MD_TYPE_VP8 || (d)->type == MD_TYPE_VP9)
#define MD_TYPE_AAC 4            // audio: the SDK's Decoder accepts AAC (4) and Vorbis (5) in CPU mode, output format 1 only (interleaved PCM16)
#define MD_TYPE_VORBIS 5
#define MD_AUDIO(d) ((d)->type == MD_TYPE_VORBIS || (d)->type == MD_TYPE_AAC)
#define MD_FMT_PCM16 1
#define MD_PCM_CAP (8192 * 8 * 2)   // bytes per audio output: a Vorbis packet gives at most 4096 samples per channel (blocksize 8192), 8 channels at most

typedef struct {
    pthread_mutex_t mu;                          // guards the queues and slots below
    int type, fmt, mode, nout;                   // nout: output slots, MD_NOUT_VIDEO for video, MD_NOUT_AAC for AAC, MD_NOUT for Vorbis (see the constructor)
    int out_align;                               // SDK 3's GetOutputBufferSize puts an alignment in its second output where later SDKs put the mode; 0 = the mode (h_movie_Decoder3)
    int aac_sdk_capacity;                        // the client sizes buffers from the SDK's advertised PCM capacity
    void *evc;                                   // the client's DecoderEvents: {input, output, format, error} EventType* (32-bit ptrs on arm32), read at signal time as the SDK does (md_event)
    void *ev[4];                                 // the entries that were events at registration: used when the client's entry no longer is one (by Metroid Dread's second movie its struct had been overwritten and Start crashed signalling)
    int w, h, fps, fmt_sent, started, in_eos;     // fmt_sent: the stream's first packet came: its size is fixed until Stop / Reset; fps: video frame-rate from Configure (0 = unset → default 30); in_eos: an end-of-stream packet was sent; no input until Flush / Stop (h_movie_AcqIn)
    uint8_t *in[MD_NIN_AVC]; int infree[MD_NIN_AVC], ninfree;             // queue of free input indices
    int inown[MD_NIN_AVC]; uint64_t instale[MD_NIN_AVC];                  // inown: acquired by the client and not sent yet; instale: when a Flush / Stop found it held (the client may still send it), 0 if not
    struct { int used, pic, cli, rnd; int64_t pts; uint32_t flags; uint8_t *frm; size_t cap, bytes; } out[MD_NOUT];   // pic: frm holds a decoded picture (audio: bytes of PCM); cli: acquired by the client and not released; rnd: written into the client's texture, waiting for the client's release (md_rendered); cap: bytes in frm
    int nout_cli, ncli;                                                   // nout_cli: client-visible output indices (MD_NOUT_VIDEO_CPU for CPU video, 0 = direct 1:1 with out[]); ncli: currently held
    int cli_slot[MD_NOUT_VIDEO], cli_last[MD_NOUT_VIDEO];                 // 1-based out[] index bound to client output index i (0 = unbound; cli_last keeps the last picture across Flush)
    int tex_rel;                                                          // the client released a slot written into its texture itself: rendered slots wait for its release (md_rendered)
    int outq[MD_NOUT], noutq;                                             // queue of ready output indices
    struct { int in, off, size; int64_t pts; uint32_t flags; } pend[MD_NIN_AVC]; int npend;   // input packets waiting to be decoded (in arrival order)
    // Decoding: dmu lets only one guest thread take and decode packets at a time (packets enter libvpx in order); wmu / wcv hand one job to the host thread and wait for it
    pthread_mutex_t dmu, wmu; pthread_cond_t wcv; pthread_t wk;
    pthread_mutex_t pkm; pthread_cond_t pkc; pthread_t pk; int pk_go, pk_quit, pk_on;   // the decoder's own thread: the SDK decodes on a codec thread, not on the caller's
    int job; const uint8_t *jp; int jn, jslot, jgot; int64_t jpts, jpts_out; int jflush;
    mavc *avc; int avc_drain; int64_t drain_pts; // H.264 (hle_movie_avc.c); avc_drain: the end-of-stream packet's output had a picture; the pictures still queued leave one per free slot, then an empty output with the
                                                 // end-of-stream flag and the packet's time (drain_pts)
    int64_t last_out_pts; int has_out_pts;       // last emitted video picture's timestamp (NvxLite stamps empty EOS outputs with it)
    movie_vt_control vt;
    int avc_due;                                 // H.264: a picture that is next in presentation order waits for a free slot (md_pump); a released slot pumps again
    vpx_codec_ctx_t vpx; int vpx_on, red_dec, red_img;
    _Atomic int vpx_cs, vpx_full;                // the stream's colour matrix (vpx_color_space_t) and range as last decoded, for md_format: set on the decoder's thread, read on the client's
    uint8_t *bgra; size_t bgra_cap;              // native-texture mode: the picture with red and blue swapped, for a BGRA8 / BGRX8 client texture (md_out_tex)
    // Vorbis: the identification and setup headers from Configure's MediaData ("csd-0", "csd-1", as with Android's MediaCodec), the decoder (opened at the first packet), channels / rate, Ogg page sequence
    uint8_t *vhdr[2]; int vhdr_n[2]; stb_vorbis *vb; int ch, rate; uint32_t ogg_seq; int64_t ogg_gran; int red_vb;
    int16_t *hold; size_t hold_n, hold_cap; int vb_prev;   // decoded samples (interleaved values) not handed out yet, and the last packet's blocksize, 0 at a stream's start (md_vorbis)
    // AAC (Monster Hunter Rise's movies): AudioToolbox's converter, opened at the first packet from the AudioSpecificConfig (Configure's csd-0, kept in vhdr[0]); the packet being fed
    AudioConverterRef aac; const uint8_t *aac_pkt; UInt32 aac_pkt_n; AudioStreamPacketDescription aac_desc;
    int aac_out_rate;                            // the decoded rate: the SBR output rate for HE-AAC, else the core rate (aac_asc_sbr)
    uint64_t dec_n, dec_ns, dec_max;            // decode timing (on the host thread, per packet)
    _Atomic uint64_t dec_last;                  // last packet's decode time, for dm_movie_picture when no picture waits in outq
    unsigned long ncall[24];
} mdec_t;

// OMX.Nvidia.h264.decode initializes its input port with 10 buffers (NintendoSDK_movie 8.2.0 and 9.3.1).
// With four, Shantae's extractor stops on the full video port before it can feed the audio track that advances playback.
static int md_input_count(const mdec_t *d) {
    return d->type == MD_TYPE_AVC && d->mode == MD_MODE_CPU ? MD_NIN_AVC : MD_NIN;
}
static int md_out_limit(const mdec_t *d) { return d->nout_cli ? d->nout_cli : d->nout; }
static int md_out_can_signal(const mdec_t *d) { return d->noutq && (!d->nout_cli || d->ncli < d->nout_cli); }
static int md_out_slot_locked(const mdec_t *d, int i, int allow_last) {
    if (i < 0 || i >= md_out_limit(d)) return -1;
    if (!d->nout_cli) return i;
    int s = d->cli_slot[i];
    if (!s && allow_last) s = d->cli_last[i];
    return s - 1;
}
// NvxLite (NintendoSDK_movie 8.3.2–16.2.4) saves each video output's timestamp and stamps an empty EOS output with it,
// rather than with the EOS input packet's timestamp (which players such as Project DIVA Mega Mix send as 0, or Monster Hunter Rise as -1).
static int64_t md_eos_pts(const mdec_t *d, int64_t eos_pts) {
    return !MD_AUDIO(d) && d->has_out_pts && eos_pts < d->last_out_pts ? d->last_out_pts : eos_pts;
}

static struct {
    void (*signal)(void *ev);
    void (*set_data)(void *buf, void *data, size_t cap);
    void (*set_range)(void *buf, int off, int size);
    void *(*data)(const void *buf);
    size_t (*cap)(const void *buf);
    void (*set_i32)(void *md, const char *k, int v);
    void (*set_str)(void *md, const char *k, const char *v);
    void (*set_rect)(void *md, const char *k, int l, int t, int r, int b);
    int (*find_i32)(const void *md, const char *k, int *v);
    int (*find_buf)(const void *md, const char *k, void **buf);
    size_t (*size)(const void *buf);
    void *(*nvn_sync)(const void *buf);   // used only by the native texture mode; Engage's subsdk0 has it too, but it is not required
    int native_color_keys;
} G;

// The movie signal of the frame step (hle_nvn.c fps_step_cap and high_cap_tick). Some games' movie players take one picture per game frame rather than by the picture's time,
// so the step follows the movie's picture rate: Breath of the Wild's movies (VP9 1080p, 30 pictures a second, nn::movie) went at twice their speed at 60 and left their sound
// behind (GitHub issue #636: 3,507 pictures in about 3,300 presents); Ocarina of Time's title and opening movies (AV1, 60 a second, nn::codec in hle_codec_video.c) went at half
// speed at a 30 fps cap before its player cut (PR #2622: 2 s of movie in 4 s). Each video decoder handing out pictures has a slot with its rate, from its pictures' times; the
// movie's rate is the fastest of the decoders that handed out a picture in the last MD_PLAYING_NS (a 30 fps movie gives one every 33 ms). Stopping or destroying a decoder ends
// its part at once. A decoder whose times give no rate counts as its library's unknown_hz once it has handed out MD_RATE_AFTER pictures: 30 for nn::movie (the rule before rates
// were read), none for nn::codec.
// A 50+ fps video lifts a lower configured target (DM_FPS_TARGET=30 or 40, reported by dm_movie_present) only once the decoder is actually starved by the frame cap: over the
// MD_RATE_PICS window (dropping the single longest wall gap so one hitch does not count), playback falls below 0.75× real time with at most ~1 picture per present while decode
// wait time stays under half the wall span. Time-paced videos (such as Mario Kart World's 640x360 looping in-race screen, issue #4073, which pulls 60 pictures/s at 2 per present
// under a 30 fps cap) never lift the cap. Every MD_PACE_PICS pictures a decoder's line says how much of its stream it handed out in how much time
#define MD_PLAYING_NS 500000000ull
#define MD_SLOTS 8
#define MD_RATE_AFTER 3
#define MD_PACE_PICS 600
#define MD_RATE_PICS 8   // the rate is taken over the last 8 pictures: Ocarina of Time's times are whole milliseconds, 16 and 17 apart, 63 and 59 a picture alone
typedef struct {
    const void *dec; const char *lib;
    uint64_t ns, base_ns, pres, win_ns[MD_RATE_PICS], win_pres[MD_RATE_PICS], win_dec[MD_RATE_PICS];
    int64_t ts, base_ts, win[MD_RATE_PICS];
    int hz, unknown_hz, logged_hz, nwin, starved;
    uint32_t n, pace_n;
} md_slot;
static md_slot g_md_slots[MD_SLOTS];
static pthread_mutex_t g_md_slots_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic uint64_t g_md_presents;
static _Atomic int g_md_target;
void dm_movie_present(uint64_t presents, int target) {
    atomic_store_explicit(&g_md_presents, presents, memory_order_relaxed);
    atomic_store_explicit(&g_md_target, target, memory_order_relaxed);
}
// iOS can refuse hardware decoders while inactive. Keep the current packet on
// its worker until activation; never consume the stream waiting for hardware.
static pthread_mutex_t g_vt_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_vt_cv = PTHREAD_COND_INITIALIZER;
static int g_vt_active = 1;
void dm_movie_active(int active) {
    pthread_mutex_lock(&g_vt_mu); g_vt_active = active; pthread_cond_broadcast(&g_vt_cv); pthread_mutex_unlock(&g_vt_mu);
}
void movie_vt_cancel(movie_vt_control *control) {
    pthread_mutex_lock(&g_vt_mu); control->cancelled = 1; pthread_cond_broadcast(&g_vt_cv); pthread_mutex_unlock(&g_vt_mu);
}
void movie_vt_continue(movie_vt_control *control) {
    pthread_mutex_lock(&g_vt_mu); control->cancelled = 0; pthread_mutex_unlock(&g_vt_mu);
}
int movie_vt_wait(movie_vt_control *control) {
    pthread_mutex_lock(&g_vt_mu);
    while (!g_vt_active && !(control && control->cancelled)) pthread_cond_wait(&g_vt_cv, &g_vt_mu);
    int ready = !(control && control->cancelled); pthread_mutex_unlock(&g_vt_mu); return ready;
}
int movie_vt_wait_unavailable(movie_vt_control *control) {
    pthread_mutex_lock(&g_vt_mu);
    int waited = !g_vt_active;
    while (!g_vt_active && !(control && control->cancelled)) pthread_cond_wait(&g_vt_cv, &g_vt_mu);
    int result = control && control->cancelled ? -1 : waited; pthread_mutex_unlock(&g_vt_mu); return result;
}
static int md_slot_hz(const md_slot *s, uint64_t now, int target) {
    if (!s->dec || now - s->ns >= MD_PLAYING_NS) return 0;
    int hz = s->hz ? s->hz : s->n >= MD_RATE_AFTER ? s->unknown_hz : 0;
    if (target > 0 && target < 50 && hz >= 50 && !s->starved) return 0;
    return hz;
}
void dm_movie_picture(const void *dec, const char *lib, int64_t ts_ns, int unknown_hz, uint64_t dec_ns) {
    uint64_t now = now_ns(), pres = atomic_load_explicit(&g_md_presents, memory_order_relaxed);
    int target = atomic_load_explicit(&g_md_target, memory_order_relaxed);
    pthread_mutex_lock(&g_md_slots_mu);
    md_slot *s = NULL, *spare = &g_md_slots[0];   // spare: a free slot, else one whose decoder handed out nothing for MD_PLAYING_NS, else the one idle longest
    for (int i = 0; i < MD_SLOTS && !s; i++) {
        md_slot *e = &g_md_slots[i];
        if (e->dec == dec) s = e;
        else if (spare->dec && (!e->dec || e->ns < spare->ns)) spare = e;
    }
    if (!s) { s = spare; *s = (md_slot){ .dec = dec, .lib = lib, .unknown_hz = unknown_hz }; }
    int64_t dt = s->n ? ts_ns - s->ts : 0;
    if (dt > 4000000 && dt < 200000000 && now >= s->ns && now - s->ns < MD_PLAYING_NS) {   // 250 to 5 pictures a second; a seek, a loop or a pause starts the window again and leaves the rate as it was
        if (!s->nwin) { s->win[0] = s->ts; s->win_ns[0] = s->ns; s->win_pres[0] = s->pres; s->win_dec[0] = 0; s->nwin = 1; }
        if (s->nwin == MD_RATE_PICS) {
            int keep = --s->nwin;
            memmove(s->win, s->win + 1, sizeof s->win[0] * keep);
            memmove(s->win_ns, s->win_ns + 1, sizeof s->win_ns[0] * keep);
            memmove(s->win_pres, s->win_pres + 1, sizeof s->win_pres[0] * keep);
            memmove(s->win_dec, s->win_dec + 1, sizeof s->win_dec[0] * keep);
        }
        s->win[s->nwin] = ts_ns; s->win_ns[s->nwin] = now; s->win_pres[s->nwin] = pres; s->win_dec[s->nwin] = dec_ns; s->nwin++;
        int64_t span = ts_ns - s->win[0], gaps = s->nwin - 1; s->hz = (int)((gaps * 1000000000 + span / 2) / span);
        if (s->nwin == MD_RATE_PICS && target > 0 && target < 50 && s->hz >= 50 && !s->starved) {
            int max_k = 1; uint64_t max_dt = s->win_ns[1] >= s->win_ns[0] ? s->win_ns[1] - s->win_ns[0] : 0;
            for (int k = 2; k < s->nwin; k++) {
                uint64_t wdt = s->win_ns[k] >= s->win_ns[k - 1] ? s->win_ns[k] - s->win_ns[k - 1] : 0;
                if (wdt > max_dt) { max_dt = wdt; max_k = k; }
            }
            int64_t rem_ts = 0; uint64_t rem_ns = 0, rem_pres = 0, rem_dec = 0;
            for (int k = 1; k < s->nwin; k++) {
                if (k == max_k) continue;
                rem_ts += s->win[k] - s->win[k - 1];
                if (s->win_ns[k] >= s->win_ns[k - 1]) rem_ns += s->win_ns[k] - s->win_ns[k - 1];
                if (s->win_pres[k] >= s->win_pres[k - 1]) rem_pres += s->win_pres[k] - s->win_pres[k - 1];
                rem_dec += s->win_dec[k];
            }
            int rem_gaps = s->nwin - 2;
            if (rem_ns > 0 && rem_pres > 0 && rem_gaps <= (int)rem_pres + 1 && rem_ts * 4 < (int64_t)rem_ns * 3 && rem_dec * 2 < rem_ns) {
                s->starved = 1;
                LOG("[movie] %s decoder %p: %d pictures a second playing at %.2f× (%d pictures in %llu presents): lifting the %d fps cap",
                    lib, dec, s->hz, (double)rem_ts / (double)rem_ns, rem_gaps, (unsigned long long)rem_pres, target);
            }
        }
    } else s->nwin = 0;
    if (!s->n || dt < 0 || dt > 1000000000) { s->base_ts = ts_ns; s->base_ns = now; s->pace_n = 0; }   // the pace line counts from here
    else if (++s->pace_n >= MD_PACE_PICS) {
        LOG("[movie] %s decoder %p: %.2f s of pictures in %.2f s (%d pictures a second)", lib, dec, (double)(ts_ns - s->base_ts) / 1e9, (double)(now - s->base_ns) / 1e9, s->hz);
        s->base_ts = ts_ns; s->base_ns = now; s->pace_n = 0;
    }
    if (s->nwin == MD_RATE_PICS && abs(s->hz - s->logged_hz) > 1) { LOG("[movie] %s decoder %p: %d pictures a second", lib, dec, s->hz); s->logged_hz = s->hz; }
    s->ts = ts_ns; s->ns = now; s->pres = pres; s->n++;
    pthread_mutex_unlock(&g_md_slots_mu);
}
void dm_movie_stopped(const void *dec) {
    pthread_mutex_lock(&g_md_slots_mu);
    for (int i = 0; i < MD_SLOTS; i++) if (g_md_slots[i].dec == dec) g_md_slots[i] = (md_slot){0};
    pthread_mutex_unlock(&g_md_slots_mu);
}
int dm_movie_hz(void) {
    uint64_t now = now_ns(); int target = atomic_load_explicit(&g_md_target, memory_order_relaxed), hz = 0;
    pthread_mutex_lock(&g_md_slots_mu);
    for (int i = 0; i < MD_SLOTS; i++) { int h = md_slot_hz(&g_md_slots[i], now, target); if (h > hz) hz = h; }
    pthread_mutex_unlock(&g_md_slots_mu);
    return hz;
}
static void *msym(const char *n) { void *p = guest_sym(n); if (!p) die("movie: missing SDK symbol %s", n); return p; }
// SDK 1.3.1 exports mutable Buffer getters. Both overloads take the same this pointer.
static void *buffer_getter(const char *const_name, const char *mutable_name) {
    void *p = guest_sym(const_name);
    if (!p) p = guest_sym(mutable_name);
    if (!p) die("movie: missing SDK symbol %s or %s", const_name, mutable_name);
    return p;
}
static void md_syms(void) {
    if (G.signal) return;
    G.set_data = msym(g_is_arm32 ? "_ZN5movie6Buffer18SetDataAndCapacityEPvj" : "_ZN5movie6Buffer18SetDataAndCapacityEPvm");
    G.set_range = msym("_ZN5movie6Buffer8SetRangeEii");
    G.data = buffer_getter("_ZNK5movie6Buffer4DataEv", "_ZN5movie6Buffer4DataEv");
    G.cap = buffer_getter("_ZNK5movie6Buffer8CapacityEv", "_ZN5movie6Buffer8CapacityEv");
    G.set_i32 = msym("_ZN5movie9MediaData8SetInt32EPKci");
    G.set_str = guest_sym("_ZN5movie9MediaData9SetStringEPKcS2_");
    G.set_rect = msym("_ZN5movie9MediaData7SetRectEPKciiii");
    G.find_i32 = msym("_ZNK5movie9MediaData9FindInt32EPKcPi");
    G.find_buf = msym("_ZNK5movie9MediaData10FindBufferEPKcPPNS_6BufferE");
    G.size = buffer_getter("_ZNK5movie6Buffer4SizeEv", "_ZN5movie6Buffer4SizeEv");
    const void *converter = guest_sym("_ZN5movie25convertMessageToMediaDataERKN7android2spINS0_8AMessageEEEPNS_9MediaDataE");
    const module_t *movie = converter ? module_of(converter) : NULL;
    G.native_color_keys = movie && movie->movie_native_color_keys;
    G.signal = msym("_ZN2nn2os11SignalEventEPNS0_9EventTypeE");
}

// Guest callback wrappers: direct calls on 64-bit; re-entrant arm32_call with 32-bit guest pointers on 32-bit ARM.
static void md_g_signal(void *ev) {
    if (!g_is_arm32) { G.signal(ev); return; }
    arm32_call(arm32_addr((const void *)G.signal), arm32_addr(ev), 0, 0, 0);
}
static void md_g_set_data(void *buf, void *data, size_t cap) {
    if (!g_is_arm32) { G.set_data(buf, data, cap); return; }
    arm32_call(arm32_addr((const void *)G.set_data), arm32_addr(buf), arm32_addr(data), (uint32_t)cap, 0);
}
static void md_g_set_range(void *buf, int off, int size) {
    if (!g_is_arm32) { G.set_range(buf, off, size); return; }
    arm32_call(arm32_addr((const void *)G.set_range), arm32_addr(buf), (uint32_t)off, (uint32_t)size, 0);
}
static void *md_g_data(const void *buf) {
    if (!g_is_arm32) return G.data(buf);
    return arm32_ptr(arm32_call(arm32_addr((const void *)G.data), arm32_addr(buf), 0, 0, 0));
}
static size_t md_g_cap(const void *buf) {
    if (!g_is_arm32) return G.cap(buf);
    return (size_t)arm32_call(arm32_addr((const void *)G.cap), arm32_addr(buf), 0, 0, 0);
}
static size_t md_g_size(const void *buf) {
    if (!g_is_arm32) return G.size(buf);
    return (size_t)arm32_call(arm32_addr((const void *)G.size), arm32_addr(buf), 0, 0, 0);
}
static void md_g_set_i32(void *md, const char *k, int v) {
    if (!g_is_arm32) { G.set_i32(md, k, v); return; }
    arm32_call(arm32_addr((const void *)G.set_i32), arm32_addr(md), arm32_dup_str(k), (uint32_t)v, 0);
}
static void md_g_set_str(void *md, const char *k, const char *v) {
    if (!G.set_str) return;
    if (!g_is_arm32) { G.set_str(md, k, v); return; }
    arm32_call(arm32_addr((const void *)G.set_str), arm32_addr(md), arm32_dup_str(k), arm32_dup_str(v), 0);
}
static void md_g_set_rect(void *md, const char *k, int l, int t, int r, int b) {
    if (!g_is_arm32) { G.set_rect(md, k, l, t, r, b); return; }
    arm32_call6(arm32_addr((const void *)G.set_rect), arm32_addr(md), arm32_dup_str(k), (uint32_t)l, (uint32_t)t, (uint32_t)r, (uint32_t)b);
}
static int md_g_find_i32(const void *md, const char *k, int *v) {
    if (!g_is_arm32) return G.find_i32(md, k, v);
    arm32_ctx_t *ctx = arm32_thread_ctx();
    uint32_t old_sp = ctx->r[13], slot = (old_sp - 16u) & ~7u;
    *(int32_t *)arm32_ptr(slot) = *v;
    ctx->r[13] = slot;
    uint32_t ret = arm32_call(arm32_addr((const void *)G.find_i32), arm32_addr(md), arm32_dup_str(k), slot, 0);
    *v = *(int32_t *)arm32_ptr(slot);
    ctx->r[13] = old_sp;
    return (int)(ret & 0xFFu);
}
static int md_g_find_buf(const void *md, const char *k, void **buf) {
    if (!g_is_arm32) return G.find_buf(md, k, buf);
    arm32_ctx_t *ctx = arm32_thread_ctx();
    uint32_t old_sp = ctx->r[13], slot = (old_sp - 16u) & ~7u;
    *(uint32_t *)arm32_ptr(slot) = 0;
    ctx->r[13] = slot;
    uint32_t ret = arm32_call(arm32_addr((const void *)G.find_buf), arm32_addr(md), arm32_dup_str(k), slot, 0);
    *buf = arm32_ptr(*(uint32_t *)arm32_ptr(slot));
    ctx->r[13] = old_sp;
    return (int)(ret & 0xFFu);
}
static void *md_g_nvn_sync(const void *buf) {
    if (!G.nvn_sync) return NULL;
    if (!g_is_arm32) return G.nvn_sync(buf);
    return arm32_ptr(arm32_call(arm32_addr((const void *)G.nvn_sync), arm32_addr(buf), 0, 0, 0));
}

// On 32-bit ARM, movie::Decoder is 8 bytes ({ uint32_t vtable; uint32_t impl; }), so store host mdec_t* in a small table.
#define MD32_TAG 0x5D000000u
#define MD32_MAX 32
static mdec_t *g_md32[MD32_MAX];
static pthread_mutex_t g_md32_mu = PTHREAD_MUTEX_INITIALIZER;
static uint32_t md32_put(mdec_t *d) {
    pthread_mutex_lock(&g_md32_mu);
    for (uint32_t i = 0; i < MD32_MAX; i++) if (!g_md32[i]) { g_md32[i] = d; pthread_mutex_unlock(&g_md32_mu); return MD32_TAG | (i + 1u); }
    pthread_mutex_unlock(&g_md32_mu);
    die("movie: too many concurrent 32-bit decoders");
    return 0;
}
static mdec_t *md_of(void *self) {
    if (!self) return NULL;
    if (!g_is_arm32) return (mdec_t *)((void **)self)[1];
    uint64_t w0 = 0;
    memcpy(&w0, self, sizeof w0);
    uint32_t tok = (uint32_t)(w0 >> 32);
    if ((tok & 0xFF000000u) != MD32_TAG) return NULL;
    uint32_t i = (tok & 0x00FFFFFFu) - 1u;
    return i < MD32_MAX ? g_md32[i] : NULL;
}
static void md_clear_self(void *self) {
    if (!self) return;
    if (!g_is_arm32) { ((void **)self)[1] = NULL; return; }
    uint64_t w0 = 0;
    memcpy(&w0, self, sizeof w0);
    uint32_t tok = (uint32_t)(w0 >> 32);
    w0 &= 0xFFFFFFFFull;
    memcpy(self, &w0, sizeof w0);
    if ((tok & 0xFF000000u) == MD32_TAG) {
        uint32_t i = (tok & 0x00FFFFFFu) - 1u;
        if (i < MD32_MAX) { pthread_mutex_lock(&g_md32_mu); g_md32[i] = NULL; pthread_mutex_unlock(&g_md32_mu); }
    }
}

// Reusable 32-bit guest input-buffer pool (MD_INCAP = 4 MiB each) so guest code can write demuxed packets via 32-bit addresses.
static uint8_t *g_md32_inpool[20];
static int g_md32_inpool_n;
static pthread_mutex_t g_md32_in_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t *md_alloc_in(void) {
    if (!g_is_arm32) return malloc(MD_INCAP);
    pthread_mutex_lock(&g_md32_in_mu);
    if (g_md32_inpool_n > 0) { uint8_t *p = g_md32_inpool[--g_md32_inpool_n]; pthread_mutex_unlock(&g_md32_in_mu); return p; }
    pthread_mutex_unlock(&g_md32_in_mu);
    return (uint8_t *)arm32_ptr(arm32_alloc_aux(MD_INCAP, 4096));
}
static void md_free_in(uint8_t *p) {
    if (!p) return;
    if (!g_is_arm32) { free(p); return; }
    pthread_mutex_lock(&g_md32_in_mu);
    if (g_md32_inpool_n < (int)(sizeof g_md32_inpool / sizeof *g_md32_inpool)) g_md32_inpool[g_md32_inpool_n++] = p;
    pthread_mutex_unlock(&g_md32_in_mu);
}

static int md_has_halley_nx_movie_player(const module_t *m) {
    static const char player[] = "N6Halley13NXMoviePlayerE";
    static const char plugin[] = "Movie/NX";
    if (!m->ro_off || m->ro_off >= m->data_off || m->data_off > m->size) return 0;
    const uint8_t *ro = m->base + m->ro_off;
    size_t size = m->data_off - m->ro_off;
    return memmem(ro, size, player, sizeof player) && memmem(ro, size, plugin, sizeof plugin);
}

static pthread_once_t md_aac_capacity_once = PTHREAD_ONCE_INIT;
static int md_aac_sdk_capacity;
static void md_detect_aac_capacity(void) {
    // Halley's Switch player halves the SDK capacity when allocating its PCM16 buffer.
    // Its player RTTI and plugin name are present in both shipped Halley generations.
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) {
        md_aac_sdk_capacity = md_has_halley_nx_movie_player(&g_mod[i]);
        break;
    }
}

// An EventType pointer that can be signalled: pointer-aligned and readable (vm_read_overwrite fails instead of faulting)
static int ev_ok(const void *p) {
    uint64_t w; vm_size_t got = 0; uintptr_t a = (uintptr_t)p;
    if (g_is_arm32) {
        uintptr_t b = (uintptr_t)g_guest32_base;
        if (a < b + 0x10000u || a >= b + 0x100000000ull || (a & 3)) return 0;
    } else if (a < 0x100000000ull || (a & 7)) return 0;
    return vm_read_overwrite(mach_task_self(), (vm_address_t)a, sizeof w, (vm_address_t)&w, &got) == KERN_SUCCESS && got == sizeof w;
}
static void *ev_slot_read(const void *evc, int i) {
    if (!evc) return NULL;
    vm_size_t got = 0;
    if (g_is_arm32) {
        uint32_t gptr = 0;
        if (vm_read_overwrite(mach_task_self(), (vm_address_t)((const uint32_t *)evc + i), sizeof gptr, (vm_address_t)&gptr, &got) != KERN_SUCCESS || got != sizeof gptr) return NULL;
        return arm32_ptr(gptr);
    }
    void *p = NULL;
    if (vm_read_overwrite(mach_task_self(), (vm_address_t)((void *const *)evc + i), sizeof p, (vm_address_t)&p, &got) != KERN_SUCCESS || got != sizeof p) return NULL;
    return p;
}
// The SDK keeps only the pointer to the client's struct (DecoderImpl::RegisterClientEvents: str x1, [x0, #0xd0]) and reads the entry each time it signals, skipping a null one
// (SendOutputBufferEventAvailableToClient and the others, subsdk0+0x1feb0 in DRAGON QUEST XI S). That game's movie player registers its struct before it fills it (main+0x39edab0, right after
// the Decoder constructor: leftover values such as 0xe00000010, sometimes 0 or a stray pointer), so the entry is read at signal time; when it is not an event (any longer), the event it held
// at registration is used, if any
static void md_event(mdec_t *d, int i) {   // 0 input 1 output 2 format 3 error
    void *p = ev_slot_read(d->evc, i);
    void *live = p;
    if (!p || !ev_ok(p)) p = d->ev[i];
    if (p) md_g_signal(p);
    else if (live) { static _Atomic int red; if (red++ < 8) LOG("[RED] movie: decoder %p event %d not delivered: the client's entry %p is not an event", (void *)d, i, live); }
}
// Deferred events: "input available" after Start / Flush. The SDK's decoder signals it asynchronously from its own codec thread; Metroid Dread calls InitializeMultiWaitHolder before RegisterClientEvents
// and only later links the holders into its MultiWait. Signalled synchronously inside Start, the holders were not linked yet and SignalEvent crashed in MultiWaitImpl::NotifyAndWakeupThread on a null MultiWait (0x20)
// (it showed only when a decoder was built a second time in the same memory). A guest thread now signals it about 2 ms later (SignalEvent is guest code and must be called on a guest thread); the destructor drops that decoder's pending signals under the same lock.
// The movie player's dispatcher and worker must also finish their requests before the posting thread continues; the shared SVC wake handoff supplies that ordering (hle_thread.c).
// g_dfmu and each decoder's dmu are held while guest code signals events, so guest threads take them with dm_host_lock: a thread waiting for one counts as blocked, and the
// signaller's handoff does not wait for it (Kirby and the Forgotten Land froze at its first guide movie: the handoff waited for the input thread, which waited for dmu)
void *dm_guest_thread_spawn(void (*fn)(void *), void *arg, int prio, size_t stack_size);
static pthread_mutex_t g_dfmu = PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t g_dfcv = PTHREAD_COND_INITIALIZER;
static struct { void *d; int ev; uint64_t due; } g_dfq[64]; static int g_ndfq, g_dfthr;
static void md_defer_body(void *arg);
static void md_defer_at(void *d, int ev, uint64_t due) {
    dm_host_lock(&g_dfmu);
    if (!g_dfthr) { g_dfthr = 1; dm_guest_thread_spawn(md_defer_body, NULL, 16, 64 << 10); }
    for (int i = 0; i < g_ndfq; i++) if (g_dfq[i].d == d && g_dfq[i].ev == ev && g_dfq[i].due <= due) { pthread_mutex_unlock(&g_dfmu); return; }   // already due by then
    if (g_ndfq < 64) g_dfq[g_ndfq++] = (__typeof__(g_dfq[0])){d, ev, due};
    else LOG("[RED] movie: deferred event queue full, dropping one");
    pthread_cond_signal(&g_dfcv); pthread_mutex_unlock(&g_dfmu);
}
static void md_defer(void *d, int ev) { md_defer_at(d, ev, now_ns() + 2000000); }
static void md_defer_drop(void *d) {
    dm_host_lock(&g_dfmu);
    int n = 0; for (int i = 0; i < g_ndfq; i++) if (g_dfq[i].d != d) g_dfq[n++] = g_dfq[i];
    g_ndfq = n; pthread_mutex_unlock(&g_dfmu);
}
// signal under the lock: the destructor first drops pending entries under it, so a signal never interleaves with destruction
static void md_defer_body(void *arg) {
    (void)arg;
    dm_host_lock(&g_dfmu);
    for (;;) {
        uint64_t now = now_ns(), next = 0; int k = -1;
        for (int i = 0; i < g_ndfq && k < 0; i++) { if (g_dfq[i].due <= now) k = i; else if (!next || g_dfq[i].due < next) next = g_dfq[i].due; }
        if (k >= 0) {
            mdec_t *d = g_dfq[k].d; int e = g_dfq[k].ev;
            memmove(g_dfq + k, g_dfq + k + 1, (size_t)(--g_ndfq - k) * sizeof *g_dfq);
            // Stop takes these locks in the same order. An acquisition can
            // re-arm video output after Flush has already emptied the queue.
            dm_host_mutex_lock(&d->mu);
            int ready = d->started && (e != 1 || md_out_can_signal(d));
            pthread_mutex_unlock(&d->mu);
            if (ready) md_event(d, e);
            continue;
        }
        if (!next) pthread_cond_wait(&g_dfcv, &g_dfmu);
        else { uint64_t w = next - now; struct timespec ts = { (time_t)(w / 1000000000u), (long)(w % 1000000000u) }; pthread_cond_timedwait_relative_np(&g_dfcv, &g_dfmu, &ts); }
    }
}
// log the first 12 calls one by one, then every 2^k-th (DM_MOVIE_TRACE=1: every call, with the calling thread and the decoder: Unity drives a movie's audio and video decoders from one thread)
static int md_trace_all(void) { static int on = -1; if (on < 0) on = getenv("DM_MOVIE_TRACE") != NULL; return on; }
#define MD_TRACE(d, slot, fmt, ...) do { unsigned long n_ = ++(d)->ncall[slot]; if (md_trace_all()) LOG("[movie] [%p] [%p] " fmt, (void *)pthread_self(), (void *)(d), ##__VA_ARGS__); \
                                         else if (n_ <= 12 || !(n_ & (n_ - 1))) LOG("[movie] " fmt, ##__VA_ARGS__); } while (0)

// VP9 key frame uncompressed header → width and height (VP9 spec 6.2: frame_marker, profile, show_existing_frame, frame_type, show_frame, error_resilient_mode, sync code, color config, frame_size)
static int vp9_size(const uint8_t *p, int n, int *w, int *h) {
    int bit = 0;
    #define RB(k) ({ unsigned v_ = 0; for (int i_ = 0; i_ < (k); i_++, bit++) { if (bit >> 3 >= n) return 0; v_ = v_ << 1 | (p[bit >> 3] >> (7 - (bit & 7)) & 1); } v_; })
    if (RB(2) != 2) return 0;
    unsigned lo = RB(1), hi = RB(1), prof = hi << 1 | lo;
    if (prof == 3) RB(1);
    if (RB(1)) return 0;                       // show_existing_frame
    if (RB(1) != 0) return 0;                  // not a key frame
    RB(2);                                     // show_frame, error_resilient_mode
    if (RB(24) != 0x498342) return 0;
    if (prof >= 2) RB(1);
    if (RB(3) != 7) { RB(1); if (prof == 1 || prof == 3) RB(3); }
    else if (prof == 1 || prof == 3) RB(1);
    *w = (int)RB(16) + 1; *h = (int)RB(16) + 1;
    #undef RB
    return 1;
}
// VP8 key frame: frame tag, sync code, then 14-bit width and height (RFC 6386 section 9.1).
static int vp8_size(const uint8_t *p, int n, int *w, int *h) {
    if (n < 10 || (p[0] & 1) || memcmp(p + 3, "\x9d\x01\x2a", 3)) return 0;
    int x = (p[6] | p[7] << 8) & 0x3fff, y = (p[8] | p[9] << 8) & 0x3fff;
    if (!x || !y) return 0;
    *w = x; *h = y; return 1;
}
static void md_dims(const mdec_t *d, int *w, int *h, int *stride, int *slice) {
    *w = d->w > 0 ? d->w : 1920; *h = d->h > 0 ? d->h : 1080;
    *stride = *w; *slice = *h;
}

// ---------- Host decoding thread ----------
enum { MDJ_NONE, MDJ_DECODE, MDJ_CLOSE, MDJ_QUIT, MDJ_TAKE };
static int md_threads(void) { long n = sysconf(_SC_NPROCESSORS_ONLN); return n >= 8 ? 4 : 2; }
vpx_codec_err_t md_vpx_open(vpx_codec_ctx_t *ctx, int vp9, unsigned w, unsigned h) {
    vpx_codec_dec_cfg_t cfg = { .threads = (unsigned)md_threads(), .w = w, .h = h };
    vpx_codec_err_t e = vpx_codec_dec_init(ctx, vp9 ? vpx_codec_vp9_dx() : vpx_codec_vp8_dx(), &cfg, 0);
    if (!e && vp9) vpx_codec_control(ctx, VP9D_SET_ROW_MT, 1);
    return e;
}
// I420 → NV12 (stride = width, plane height = height); a smaller picture is padded with black, a larger one cropped
void md_nv12(const vpx_image_t *im, uint8_t *dst, int w, int h) {
    int cw = (int)im->d_w < w ? (int)im->d_w : w, ch = (int)im->d_h < h ? (int)im->d_h : h;
    if (cw < w || ch < h) { memset(dst, 16, (size_t)w * h); memset(dst + (size_t)w * h, 128, (size_t)w * h / 2); }
    for (int y = 0; y < ch; y++) memcpy(dst + (size_t)y * w, im->planes[0] + (size_t)y * im->stride[0], cw);
    int cw2 = (cw + 1) / 2, ch2 = (ch + 1) / 2;
    for (int y = 0; y < ch2 && y < h / 2; y++) {
        const uint8_t *u = im->planes[1] + (size_t)y * im->stride[1], *v = im->planes[2] + (size_t)y * im->stride[2];
        uint8_t *o = dst + (size_t)w * h + (size_t)y * w;
        int x = 0;
        for (; x + 16 <= cw2; x += 16) { uint8x16x2_t t = { { vld1q_u8(u + x), vld1q_u8(v + x) } }; vst2q_u8(o + 2 * x, t); }
        for (; x < cw2 && 2 * x + 1 < w; x++) { o[2 * x] = u[x]; o[2 * x + 1] = v[x]; }
    }
}
// I420 → RGBA (native texture mode): by the colour space and range the picture declares (VP9 colour config; when undeclared BT.709 from 720 lines up, else BT.601), 16-bit fixed point; a smaller picture is padded with black, a larger one cropped
void md_rgba(const vpx_image_t *im, uint8_t *dst, int w, int h) {
    int full = im->range == VPX_CR_FULL_RANGE, b709 = im->cs == VPX_CS_BT_709 || (im->cs == VPX_CS_UNKNOWN && h >= 720);
    double ky = full ? 1.0 : 255.0 / 219.0, kc = full ? 1.0 : 255.0 / 224.0;
    double rv = b709 ? 1.5748 : 1.402, gu = b709 ? 0.1873 : 0.3441, gv = b709 ? 0.4681 : 0.7141, bu = b709 ? 1.8556 : 1.772;
    int Y = (int)(ky * 65536), RV = (int)(rv * kc * 65536), GU = (int)(gu * kc * 65536), GV = (int)(gv * kc * 65536), BU = (int)(bu * kc * 65536), y0 = full ? 0 : 16;
    int cw = (int)im->d_w < w ? (int)im->d_w : w, ch = (int)im->d_h < h ? (int)im->d_h : h;
    if (cw < w || ch < h) for (size_t i = 0; i < (size_t)w * h; i++) ((uint32_t *)dst)[i] = 0xff000000u;
    #define CL(v) ((v) < 0 ? 0 : (v) > 255 ? 255 : (v))
    for (int y = 0; y < ch; y++) {
        const uint8_t *py = im->planes[0] + (size_t)y * im->stride[0], *pu = im->planes[1] + (size_t)(y >> 1) * im->stride[1], *pv = im->planes[2] + (size_t)(y >> 1) * im->stride[2];
        uint8_t *o = dst + (size_t)y * w * 4;
        for (int x = 0; x < cw; x++) {
            int l = (py[x] - y0) * Y, u = pu[x >> 1] - 128, v = pv[x >> 1] - 128;
            int r = (l + RV * v + 32768) >> 16, g = (l - GU * u - GV * v + 32768) >> 16, b = (l + BU * u + 32768) >> 16;
            o[4 * x] = (uint8_t)CL(r); o[4 * x + 1] = (uint8_t)CL(g); o[4 * x + 2] = (uint8_t)CL(b); o[4 * x + 3] = 255;
        }
    }
    #undef CL
}
// decode one packet into output slot slot: 1 = a picture came out, 0 = none (hidden frame or error)
static int md_vpx(mdec_t *d, const uint8_t *p, int n, int slot) {
    const char *codec = d->type == MD_TYPE_VP8 ? "VP8" : "VP9";
    if (!d->vpx_on) {
        vpx_codec_err_t e = md_vpx_open(&d->vpx, d->type == MD_TYPE_VP9, (unsigned)d->w, (unsigned)d->h);
        if (e) { LOG("[RED] movie: libvpx failed to create the %s decoder: %s", codec, vpx_codec_err_to_string(e)); return 0; }
        d->vpx_on = 1;
        LOG("[movie] libvpx %s: %s decoder, %d threads", vpx_codec_version_str(), codec, md_threads());
    }
    if (vpx_codec_decode(&d->vpx, p, (unsigned)n, NULL, 0)) {
        if (!d->red_dec++) LOG("[RED] movie: %s decode error (first case, %d bytes): %s %s", codec, n, vpx_codec_error(&d->vpx), vpx_codec_error_detail(&d->vpx) ? vpx_codec_error_detail(&d->vpx) : "");
        return 0;
    }
    vpx_codec_iter_t it = NULL; vpx_image_t *im, *last = NULL;
    while ((im = vpx_codec_get_frame(&d->vpx, &it))) last = im;
    if (!last) return 0;
    if (last->fmt != VPX_IMG_FMT_I420) { if (!d->red_img++) LOG("[RED] movie: %s picture format %#x is not I420 (4:2:0 8-bit), outputting a black frame", codec, last->fmt); return 0; }
    d->vpx_cs = last->cs; d->vpx_full = last->range == VPX_CR_FULL_RANGE;
    if ((int)last->d_w != d->w || (int)last->d_h != d->h) { if (!d->red_img++) LOG("[RED] movie: %s picture %u×%u does not match the output %d×%d (first case), cropping / padding with black", codec, last->d_w, last->d_h, d->w, d->h); }
    int rgba = d->fmt == MD_FMT_ABGR;
    size_t need = (size_t)d->w * d->h * (rgba ? 4 : 3) / (rgba ? 1 : 2);
    if (d->out[slot].cap < need) { free(d->out[slot].frm); d->out[slot].frm = malloc(need); d->out[slot].cap = need; }   // a Configure after Stop or Reset may change the size
    if (rgba) md_rgba(last, d->out[slot].frm, d->w, d->h); else md_nv12(last, d->out[slot].frm, d->w, d->h);
    return 1;
}
// ---------- Vorbis ----------
// The demuxer hands over raw Vorbis packets (WebM blocks); stb_vorbis reads Ogg pages, so each packet goes in as one page of its own: the three headers first
// (identification and setup from Configure, a comment header made up here: stb_vorbis only checks its type), then one page per audio packet. The page CRC is filled in:
// stb_vorbis checks it while resynchronising after an error
static uint32_t ogg_crc(const uint8_t *p, size_t n) {
    static uint32_t t[256]; if (!t[1]) for (uint32_t i = 0; i < 256; i++) { uint32_t r = i << 24; for (int k = 0; k < 8; k++) r = r & 0x80000000u ? r << 1 ^ 0x04c11db7u : r << 1; t[i] = r; }
    uint32_t c = 0; for (size_t i = 0; i < n; i++) c = c << 8 ^ t[(c >> 24 ^ p[i]) & 0xff]; return c;
}
static size_t ogg_page(mdec_t *d, uint8_t *out, const uint8_t *pkt, int n, int bos) {   // out needs n + 27 + 255 bytes; n < 65025
    int seg = n / 255 + 1; uint8_t *h = out;
    memcpy(h, "OggS", 4); h[4] = 0; h[5] = bos ? 2 : 0;
    int64_t g = d->ogg_gran; memcpy(h + 6, &g, 8); uint32_t sn = 0x444d5642u; memcpy(h + 14, &sn, 4);   // granule, serial "BVMD"
    uint32_t q = d->ogg_seq++; memcpy(h + 18, &q, 4); memset(h + 22, 0, 4); h[26] = (uint8_t)seg;
    for (int i = 0; i < seg - 1; i++) h[27 + i] = 255;
    h[27 + seg - 1] = (uint8_t)(n % 255);
    memcpy(h + 27 + seg, pkt, (size_t)n);
    size_t len = 27 + (size_t)seg + (size_t)n; uint32_t c = ogg_crc(out, len); memcpy(h + 22, &c, 4);
    return len;
}
static int md_vorbis_open(mdec_t *d) {
    if (!d->vhdr[0] || !d->vhdr[1]) { if (!d->red_vb++) LOG("[RED] movie: the Vorbis decoder got no headers (csd-0 / csd-1), outputting silence"); return 0; }
    static const uint8_t comment[] = {3, 'v', 'o', 'r', 'b', 'i', 's', 0, 0, 0, 0, 0, 0, 0, 0, 1};
    size_t cap = (size_t)d->vhdr_n[0] + d->vhdr_n[1] + sizeof comment + 3 * (27 + 255); uint8_t *buf = malloc(cap); if (!buf) return 0;
    d->ogg_seq = 0; d->ogg_gran = 0;
    size_t n = ogg_page(d, buf, d->vhdr[0], d->vhdr_n[0], 1); n += ogg_page(d, buf + n, comment, sizeof comment, 0); n += ogg_page(d, buf + n, d->vhdr[1], d->vhdr_n[1], 0);
    int used = 0, err = 0; d->vb = stb_vorbis_open_pushdata(buf, (int)n, &used, &err, NULL); free(buf);
    if (!d->vb) { if (!d->red_vb++) LOG("[RED] movie: Vorbis headers cannot be decoded (stb_vorbis error %d), outputting silence", err); return 0; }
    stb_vorbis_info in = stb_vorbis_get_info(d->vb); d->ch = in.channels; d->rate = (int)in.sample_rate;
    LOG("[movie] Vorbis: %d channels %d Hz", d->ch, d->rate);
    return 1;
}
// Up to vals kept values go into the output slot; 0 when none are kept
static int md_vorbis_emit(mdec_t *d, int slot, size_t vals) {
    if (vals > d->hold_n) vals = d->hold_n;
    if (!vals) return 0;
    size_t need = vals * sizeof *d->hold;
    if (d->out[slot].cap < need) { free(d->out[slot].frm); d->out[slot].frm = malloc(need); d->out[slot].cap = need; }
    memcpy(d->out[slot].frm, d->hold, need);
    d->out[slot].bytes = need; d->hold_n -= vals;
    if (d->hold_n) memmove(d->hold, d->hold + vals, d->hold_n * sizeof *d->hold);
    return 1;
}
// A packet's blocksize, from the mode number after its type bit (at most 6 bits, so within the first byte); 0 for a mode the stream does not have
static int md_vorbis_blocksize(const stb_vorbis *f, const uint8_t *p, int n) {
    if (n < 1) return 0;
    int mode = p[0] >> 1 & ((1 << ilog(f->mode_count - 1)) - 1);
    return mode < f->mode_count ? f->blocksize[f->mode_config[mode].blockflag] : 0;
}
// one packet → PCM16 interleaved in the slot; returns 1 when there are samples (the first packet of a stream only primes the overlap and gives none)
// stb_vorbis ends a packet's samples at its window's right_start, which depends on the next window, while the specification ends them at the window's centre. With blocksizes 256 / 2048, a long window
// before a short one gives 1,472 samples, not 1,024, and the short one 128, not 576. The total is the same, but an output no longer matches the time of the next packet, and Smash's movie player played
// whole blocks of silence around each change. So the samples are kept here and each packet leaves with (previous blocksize + its blocksize) / 4 of them, as with Android's MediaCodec.
// Samples still kept after the last packet lie past the centre of its window: the specification has none there, so they are dropped
static int md_vorbis(mdec_t *d, const uint8_t *p, int n, int slot) {
    if (!d->vb && !md_vorbis_open(d)) return 0;
    if (n >= 65025) { if (!d->red_vb++) LOG("[RED] movie: Vorbis packet of %d bytes, larger than a page", n); return 0; }
    uint8_t *page = malloc((size_t)n + 27 + 255); if (!page) return 0;
    size_t len = ogg_page(d, page, p, n, 0);
    int cur = md_vorbis_blocksize(d->vb, p, n), prev = d->vb_prev;
    if (cur) d->vb_prev = cur;
    int ch = 0, ns = 0; float **pcm = NULL;
    stb_vorbis_decode_frame_pushdata(d->vb, page, (int)len, &ch, &pcm, &ns); free(page);
    if (ns <= 0 || ch <= 0 || !pcm) return 0;
    d->ogg_gran += ns;
    size_t vals = (size_t)ns * ch;
    if (d->hold_cap < d->hold_n + vals) { int16_t *h = realloc(d->hold, (d->hold_n + vals) * sizeof *h); if (!h) return 0; d->hold = h; d->hold_cap = d->hold_n + vals; }
    int16_t *o = d->hold + d->hold_n;
    for (int i = 0; i < ns; i++) for (int c = 0; c < ch; c++) { float v = pcm[c][i] * 32767.0f; o[i * ch + c] = (int16_t)(v > 32767.0f ? 32767 : v < -32768.0f ? -32768 : v); }
    d->hold_n += vals;
    return md_vorbis_emit(d, slot, (size_t)((prev + cur) / 4) * ch);
}
// ---------- AAC ----------
// The demuxer hands over raw AAC frames (1024 samples each) and the AudioSpecificConfig in csd-0. AudioToolbox takes the configuration as an MPEG-4 ES descriptor (the magic cookie built
// here as FFmpeg's AudioToolbox decoder builds it); without csd-0 an AAC-LC configuration is made from the sample rate and channel count
static uint8_t *esds_descr(uint8_t *p, int tag, unsigned n) { *p++ = (uint8_t)tag; for (int i = 3; i > 0; i--) *p++ = (uint8_t)(n >> (7 * i) | 0x80); *p++ = (uint8_t)(n & 0x7f); return p; }
static OSStatus aac_feed(AudioConverterRef c, UInt32 *np, AudioBufferList *bl, AudioStreamPacketDescription **pd, void *ud) {
    (void)c; mdec_t *d = ud;
    if (!d->aac_pkt) { *np = 0; return 1; }   // this packet is used up: a non-zero status ends the fill with what was decoded
    bl->mNumberBuffers = 1; bl->mBuffers[0].mData = (void *)d->aac_pkt; bl->mBuffers[0].mDataByteSize = d->aac_pkt_n; bl->mBuffers[0].mNumberChannels = (UInt32)d->ch;
    d->aac_desc = (AudioStreamPacketDescription){0, 0, d->aac_pkt_n}; if (pd) *pd = &d->aac_desc;
    *np = 1; d->aac_pkt = NULL; return 0;
}
static const int aac_rates[] = {96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350};
// What an AudioSpecificConfig says about SBR, as FDK-AAC (the SDK's decoder) reads it: HE-AAC stated as object type 5 or 29 (explicit, hierarchical), or as AAC-LC with the
// backward-compatible extension after its GASpecificConfig (sync 0x2b7, extension object type 5, sbrPresentFlag; Pikmin 3 Deluxe's openingMovie.mp4: 13 10 56 e5 98 =
// LC 24 kHz stereo + SBR to 48 kHz). Returns 1 with SBR, its output rate in *out_rate; 0 without (core rate in *out_rate when the config names one, else 0)
static int aac_asc_sbr(const uint8_t *a, int n, int *out_rate) {
    uint64_t v = 0; for (int i = 0; i < 8; i++) v = v << 8 | (i < n ? a[i] : 0);
#define ASC_BITS(at, w) ((int)(v >> (64 - (at) - (w)) & ((1u << (w)) - 1)))
    *out_rate = 0;
    if (n < 1) return 0;
    int aot = ASC_BITS(0, 5), fi = ASC_BITS(5, 4);
    if ((aot == 5 || aot == 29) && n < 3) return 1;   // SBR, its rate not given (the extension index ends in the third byte)
    if (n < 2 || aot == 31 || fi == 15) return 0;   // escaped object types and explicit frequencies: not in a movie so far
    if (fi < 13) *out_rate = aac_rates[fi];
    if (aot == 5 || aot == 29) { int xi = ASC_BITS(13, 4); if (xi < 13) *out_rate = aac_rates[xi]; return 1; }
    if (aot == 2 && n >= 5 && ASC_BITS(9, 4) != 0 && !ASC_BITS(14, 1) && ASC_BITS(16, 11) == 0x2b7 && ASC_BITS(27, 5) == 5 && ASC_BITS(32, 1)) { int xi = ASC_BITS(33, 4); if (xi < 13) *out_rate = aac_rates[xi]; return 1; }
#undef ASC_BITS
    return 0;
}
// The AudioSpecificConfig inside an MPEG-4 ES descriptor (an MP4's esds box: optional version and flags, ES_Descriptor 0x03 › DecoderConfigDescriptor 0x04 ›
// DecoderSpecificInfo 0x05). This SDK's demuxer hands AAC's configuration to the decoder as "esds" (as it hands H.264's as "avcc"), not as csd-0
static int esds_asc(const uint8_t *e, size_t n, const uint8_t **asc) {
    for (size_t start = 0; start <= 4 && start < n; start += 4) {
        size_t i = start, end = n; int want = 3;
        while (i < end) {
            int tag = e[i++]; size_t len = 0; int got = 0;
            for (int k = 0; k < 4 && i < end; k++) { uint8_t b = e[i++]; len = len << 7 | (b & 0x7f); got = 1; if (!(b & 0x80)) break; }
            if (!got || tag != want || len > end - i) break;
            end = i + len;
            if (tag == 5) { *asc = e + i; return (int)len; }
            if (tag == 3) { if (end - i < 3) break; int fl = e[i + 2]; i += 3; if (fl & 0x80) i += 2; if (fl & 0x40) { if (i >= end) break; i += 1 + e[i]; } if (fl & 0x20) i += 2; want = 4; }
            else { if (end - i < 13) break; i += 13; want = 5; }   // DecoderConfigDescriptor: object type, stream type, buffer size, bit rates
        }
    }
    return 0;
}
static int md_aac_open(mdec_t *d) {
    const int *rates = aac_rates;
    uint8_t asc[64]; int an = d->vhdr_n[0] > 0 && d->vhdr_n[0] <= (int)sizeof asc ? d->vhdr_n[0] : 0;
    if (an) memcpy(asc, d->vhdr[0], (size_t)an);
    if (an >= 2) {   // sampling frequency index and channel configuration from the configuration itself
        int fi = (asc[0] & 7) << 1 | asc[1] >> 7, cc = asc[1] >> 3 & 15;
        if (fi < 13 && d->rate <= 0) d->rate = rates[fi]; if (cc && cc < 8 && d->ch <= 0) d->ch = cc == 7 ? 8 : cc;
    }
    if (d->rate <= 0) d->rate = 48000; if (d->ch <= 0) d->ch = 2;
    if (!an) { int fi = 3; for (int i = 0; i < 13; i++) if (rates[i] == d->rate) fi = i; asc[0] = (uint8_t)(2 << 3 | fi >> 1); asc[1] = (uint8_t)((fi & 1) << 7 | (d->ch & 15) << 3); an = 2; }
    // HE-AAC goes through AudioToolbox's HE decoder, which applies SBR: 2048 samples per packet at the SBR rate, as FDK-AAC gives them; its plain AAC decoder ignores SBR
    // (1024 samples at the core rate, the top octave missing). No resampling: the output is the decoded native rate, as the SDK's movie::Decoder gives it
    int xr = 0, sbr = aac_asc_sbr(asc, an, &xr);
    d->aac_out_rate = sbr && xr > 0 ? xr : d->rate;
    AudioStreamBasicDescription in = {.mSampleRate = d->aac_out_rate, .mFormatID = sbr ? kAudioFormatMPEG4AAC_HE : kAudioFormatMPEG4AAC, .mFramesPerPacket = sbr ? 2048 : 1024, .mChannelsPerFrame = (UInt32)d->ch};
    AudioStreamBasicDescription out = {.mSampleRate = d->aac_out_rate, .mFormatID = kAudioFormatLinearPCM, .mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked,
                                       .mBytesPerPacket = 2u * d->ch, .mFramesPerPacket = 1, .mBytesPerFrame = 2u * d->ch, .mChannelsPerFrame = (UInt32)d->ch, .mBitsPerChannel = 16};
    OSStatus st = AudioConverterNew(&in, &out, &d->aac);
    if (st) { if (!d->red_vb++) LOG("[RED] movie: AudioToolbox cannot create an AAC decoder (%d; %d channels %d Hz), outputting silence", (int)st, d->ch, d->rate); d->aac = NULL; return 0; }
    uint8_t ck[128], *p = ck;
    p = esds_descr(p, 3, 3 + 5 + 13 + 5 + (unsigned)an); *p++ = 0; *p++ = 0; *p++ = 0;   // ES descriptor: ES ID 0, no flags
    p = esds_descr(p, 4, 13 + 5 + (unsigned)an); *p++ = 0x40; *p++ = 0x15; memset(p, 0, 11); p += 11;   // decoder configuration: MPEG-4 audio, audio stream; buffer size and bit rates 0
    p = esds_descr(p, 5, (unsigned)an); memcpy(p, asc, (size_t)an); p += an;
    st = AudioConverterSetProperty(d->aac, kAudioConverterDecompressionMagicCookie, (UInt32)(p - ck), ck);
    if (st && !d->red_vb++) LOG("[RED] movie: AAC configuration not accepted by AudioToolbox (%d)", (int)st);
    char sbr_log[32] = "";
    if (sbr) snprintf(sbr_log, sizeof sbr_log, d->aac_out_rate > 0 && d->aac_out_rate != d->rate ? ", SBR to %d Hz" : ", SBR", d->aac_out_rate);
    LOG("[movie] AAC: %d channels %d Hz%s, AudioSpecificConfig %d bytes (object type %d)", d->ch, d->rate, sbr_log, an, asc[0] >> 3);
    return 1;
}
// one packet → PCM16 interleaved in the slot; 1 when there are samples (the decoder's start-up delay may give none for the first packet)
static int md_aac(mdec_t *d, const uint8_t *p, int n, int slot) {
    if (!d->aac && !md_aac_open(d)) return 0;
    if (n <= 0) return 0;
    if (d->out[slot].cap < MD_PCM_CAP) { free(d->out[slot].frm); d->out[slot].frm = malloc(MD_PCM_CAP); d->out[slot].cap = MD_PCM_CAP; }
    d->aac_pkt = p; d->aac_pkt_n = (UInt32)n;
    UInt32 frames = (UInt32)(MD_PCM_CAP / (2 * d->ch));
    AudioBufferList ob = {1, {{(UInt32)d->ch, frames * 2u * d->ch, d->out[slot].frm}}};
    OSStatus st = AudioConverterFillComplexBuffer(d->aac, aac_feed, d, &frames, &ob, NULL);
    d->aac_pkt = NULL;
    if (st && st != 1 && !d->red_dec++) LOG("[RED] movie: AAC decode error (AudioToolbox %d, first case)", (int)st);
    d->out[slot].bytes = (size_t)frames * 2 * d->ch;
    return frames > 0;
}
// The H.264 decoder, made by Configure (when the stream's parameter sets come with it) or by the first packet; RGBA pictures in the native texture mode either way.
// Absolum's movies bring csd-0 / csd-1 to Configure, and a decoder made there used to stay NV12: the frames' bytes went into the RGBA texture as they were
static void md_avc_open(mdec_t *d) { if (!d->avc) { d->avc = mavc_new(&d->vt); if (d->fmt == MD_FMT_ABGR) mavc_set_rgba(d->avc); } }
// H.264: decode the packet (if any) and hand out the next picture in presentation order (with jflush every queued one in turn); 1 = a picture is in the slot, its time in jpts_out
static int md_avc(mdec_t *d, const uint8_t *p, int n, int slot, int take_only) {
    md_avc_open(d);
    if (!take_only && n > 0) {
        mavc_decode(d->avc, p, n, d->jpts);
        d->vpx_cs = mavc_bt709(d->avc, d->h) ? VPX_CS_BT_709 : VPX_CS_BT_601;   // here, not in md_format: Stop, Reset or the next packet can free what it reads
    }
    if (d->w <= 0 || d->h <= 0) return 0;
    size_t need = (size_t)d->w * d->h * (d->fmt == MD_FMT_ABGR ? 4 : 3) / (d->fmt == MD_FMT_ABGR ? 1 : 2);
    if (d->out[slot].cap < need) { free(d->out[slot].frm); d->out[slot].frm = malloc(need); d->out[slot].cap = need; }
    return mavc_take(d->avc, d->jflush, d->out[slot].frm, d->w, d->h, &d->jpts_out);
}
static void md_close(mdec_t *d) { if (d->vpx_on) { vpx_codec_destroy(&d->vpx); d->vpx_on = 0; } d->vpx_cs = d->vpx_full = 0; if (d->vb) { stb_vorbis_close(d->vb); d->vb = NULL; } if (d->aac) { AudioConverterDispose(d->aac); d->aac = NULL; } d->aac_out_rate = 0; if (d->avc) { mavc_free(d->avc); d->avc = NULL; } }
void dm_host_helper_qos(qos_class_t q);   // hle_thread.c
static void *md_worker(void *arg) {
    mdec_t *d = arg;
    pthread_setname_np("dm movie decoder");
    dm_host_helper_qos(QOS_CLASS_USER_INITIATED);   // under DM_QOS_MAP: decodes ahead of playback, not on the frame's critical path
    dm_host_mutex_lock(&d->wmu);
    for (;;) {
        while (d->job == MDJ_NONE) pthread_cond_wait(&d->wcv, &d->wmu);
        int job = d->job;
        pthread_mutex_unlock(&d->wmu);
        if (job == MDJ_DECODE || job == MDJ_TAKE) {
            uint64_t t0 = now_ns();
            d->jgot = d->type == MD_TYPE_AVC ? md_avc(d, d->jp, d->jn, d->jslot, job == MDJ_TAKE) : d->type == MD_TYPE_VORBIS ? md_vorbis(d, d->jp, d->jn, d->jslot) :
                      d->type == MD_TYPE_AAC ? md_aac(d, d->jp, d->jn, d->jslot) : md_vpx(d, d->jp, d->jn, d->jslot);
            uint64_t dt = now_ns() - t0; d->dec_n++; d->dec_ns += dt; if (dt > d->dec_max) d->dec_max = dt;
            atomic_store_explicit(&d->dec_last, dt, memory_order_relaxed);
        }
        else md_close(d);
        dm_host_mutex_lock(&d->wmu);
        d->job = MDJ_NONE; pthread_cond_broadcast(&d->wcv);
        if (job == MDJ_QUIT) break;
    }
    pthread_mutex_unlock(&d->wmu);
    return NULL;
}
// hand one job to the host thread and wait for it (the caller holds dmu)
static void md_job(mdec_t *d, int job) {
    dm_host_mutex_lock(&d->wmu);
    d->job = job; pthread_cond_broadcast(&d->wcv);
    while (d->job != MDJ_NONE) pthread_cond_wait(&d->wcv, &d->wmu);
    pthread_mutex_unlock(&d->wmu);
}
// The SDK queues a video packet and returns: its codec thread decodes it and signals each result once the hardware has finished it. The host decoded inside the call that
// started the decode, and Mario Strikers: Battle League's movie player crashed on it. Its worker (MoviePlayerWorker) feeds its decoder while the owner thread stops the movie,
// destroys the player and clears its pointer (main+0xab55a4); the worker, still in SendInputBufferForDecode / ReleaseOutputBufferIndex for the whole decode (3-8 ms a packet),
// then read the cleared player (main+0xab4e18, address 0) at the opening movie's first skip or a menu change. A video decoder now decodes on its own thread (md_pump_thread):
// the send and release calls queue the work and return, and the teardown lands between the worker's iterations. Its results are signalled from the deferred thread, due at
// once (the pump thread is not a guest thread, and SignalEvent is guest code); Stop, Flush and the destructor drop one still pending there, and Stop takes the deferred queue's
// lock, so none is delivered after Stop. Open: 2 runs in 12 still crashed on one Mac (none in 30 on another), both after GetOutputBuffer, which in texture mode still writes
// the whole frame on the caller (md_out_tex) where the SDK starts a GPU copy and returns (docs/reference/movies.md). Audio decoders decode on the caller and signal at once:
// their players feed one packet per signal and a packet decodes quickly
static void md_pump_ev(mdec_t *d, int ev) { if (MD_AUDIO(d)) md_event(d, ev); else md_defer_at(d, ev, now_ns()); }
static void md_pump(mdec_t *d);
static void *md_pump_thread(void *arg) {
    mdec_t *d = arg;
    pthread_setname_np("dm movie pump");
    pthread_mutex_lock(&d->pkm);
    for (;;) {
        while (!d->pk_go && !d->pk_quit) pthread_cond_wait(&d->pkc, &d->pkm);
        if (d->pk_quit) break;
        d->pk_go = 0; pthread_mutex_unlock(&d->pkm);
        md_pump(d);
        pthread_mutex_lock(&d->pkm);
    }
    pthread_mutex_unlock(&d->pkm);
    return NULL;
}
static void md_pump_async(mdec_t *d) {   // decode what is queued on the decoder's thread
    if (!d->pk_on) { md_pump(d); return; }
    pthread_mutex_lock(&d->pkm); d->pk_go = 1; pthread_cond_signal(&d->pkc); pthread_mutex_unlock(&d->pkm);
}
// while packets are queued and an output slot is free, decode the head packet, until the queue is empty or every slot is taken; signal the input / output events by the result
static void md_pump(mdec_t *d) {
    dm_host_lock(&d->dmu);
    for (;;) {
        dm_host_mutex_lock(&d->mu);
        if (d->avc_drain) {   // H.264 end of stream: the pictures still queued leave one per free slot, then an output without a picture carries the end-of-stream flag
            int s = -1; for (int k = 0; k < d->nout; k++) if (!d->out[k].used) { s = k; break; }
            if (s < 0) { pthread_mutex_unlock(&d->mu); break; }
            d->out[s].used = 1; pthread_mutex_unlock(&d->mu);
            d->jslot = s; d->jflush = 1; md_job(d, MDJ_TAKE); int got = d->jgot;
            dm_host_mutex_lock(&d->mu);
            if (got) { d->last_out_pts = d->jpts_out; d->has_out_pts = 1; }
            d->out[s].pic = got; d->out[s].pts = got ? d->jpts_out : md_eos_pts(d, d->drain_pts); d->out[s].flags = got ? 0 : 4; d->outq[d->noutq++] = s;
            if (!got) d->avc_drain = 0;
            int sig_out = md_out_can_signal(d);
            pthread_mutex_unlock(&d->mu);
            if (sig_out) md_pump_ev(d, 1);
            continue;
        }
        // H.264: a picture that became due without a packet (the next one in presentation order, mavc_ready) leaves in a free slot of its own: a player that never sends
        // end of stream otherwise waits for a stream's last pictures for good (Cozy Land, docs/reference/movies.md)
        d->avc_due = 0;
        if (d->avc && !d->in_eos && mavc_ready(d->avc)) {
            int s = -1; for (int k = 0; k < d->nout; k++) if (!d->out[k].used) { s = k; break; }
            if (s < 0) { d->avc_due = 1; pthread_mutex_unlock(&d->mu); break; }
            d->out[s].used = 1; pthread_mutex_unlock(&d->mu);
            d->jslot = s; d->jflush = 0; md_job(d, MDJ_TAKE); int got = d->jgot;
            dm_host_mutex_lock(&d->mu);
            int sig_out = 0;
            if (got) { d->last_out_pts = d->jpts_out; d->has_out_pts = 1; d->out[s].pic = 1; d->out[s].pts = d->jpts_out; d->out[s].flags = 0; d->outq[d->noutq++] = s; sig_out = md_out_can_signal(d); } else d->out[s].used = 0;
            pthread_mutex_unlock(&d->mu);
            if (got) { if (sig_out) md_pump_ev(d, 1); continue; }
            dm_host_mutex_lock(&d->mu);
        }
        int slot = -1;
        if (d->npend) for (int k = 0; k < d->nout; k++) if (!d->out[k].used) { slot = k; break; }
        if (slot < 0) { pthread_mutex_unlock(&d->mu); break; }
        __typeof__(d->pend[0]) pk = d->pend[0];
        memmove(d->pend, d->pend + 1, --d->npend * sizeof *d->pend);
        d->out[slot].used = 1;
        pthread_mutex_unlock(&d->mu);
        int got = 0, avc = d->type == MD_TYPE_AVC;
        int eos = (pk.flags & 4) != 0;   // MediaCodec BUFFER_FLAG_END_OF_STREAM
        if (eos && (pk.pts < 0 || (uint32_t)pk.size >= MD_INCAP)) pk.size = 0;   // Monster Hunter Rise ends a stream with time -1 and the whole input buffer (4 MB) as its length: no data (decoding it gave VideoToolbox -12909 and AudioToolbox -50); an end-of-stream packet as long as the whole buffer is the same, with a real time (from PR #36)
        // H.264 end of stream: this packet's output takes the first queued picture (jflush). Taking none put a black picture without the flag ahead of the last
        // `depth` pictures, a black flash before the movie's last frames. No picture carries the flag: CRI Sofdec2 (Catherine: Full Body) drops a picture flagged end-of-stream and then
        // waits for it for good, so every picture leaves as a frame of the movie and an output without one ends it, as for VP9 and Baseline streams whose end-of-stream packet has no data
        if ((pk.size > 0 && (MD_VPX(d) || MD_AUDIO(d) || avc)) || (avc && eos)) {
            d->jp = d->in[pk.in] + pk.off; d->jn = pk.size; d->jslot = slot; d->jpts = pk.pts; d->jflush = avc && eos; md_job(d, MDJ_DECODE); got = d->jgot; }
        int more = avc && eos && got;   // a picture in this output: the queued ones follow it, then the end-of-stream output (the drain)
        dm_host_mutex_lock(&d->mu);
        d->infree[d->ninfree++] = pk.in;
        int ready = got || eos;   // an end-of-stream packet without a picture still yields an output to carry the flag back
        if (ready) {
            int64_t pts = got ? (avc ? d->jpts_out : pk.pts) : md_eos_pts(d, pk.pts);
            if (got && !MD_AUDIO(d)) { d->last_out_pts = pts; d->has_out_pts = 1; }
            d->out[slot].pic = got; d->out[slot].pts = pts; d->out[slot].flags = more ? pk.flags & ~4u : pk.flags; d->outq[d->noutq++] = slot;
        } else d->out[slot].used = 0;
        if (more) { d->avc_drain = 1; d->drain_pts = pk.pts; }
        int ineos = d->in_eos, sig_out = ready && md_out_can_signal(d);
        pthread_mutex_unlock(&d->mu);
        if (!ineos) md_pump_ev(d, 0);   // no input is announced after an end-of-stream packet (h_movie_AcqIn)
        if (sig_out) md_pump_ev(d, 1);
    }
    pthread_mutex_unlock(&d->dmu);
}

HLE_FORCE("_ZN5movie7DecoderC1ENS_11DecoderTypeENS_19DecoderOutputFormatENS_11DecoderModeEi", "movie decoder: host implementation (no NVIDIA hardware decoder; VP8 / VP9 with libvpx, AVC with VideoToolbox)",
          void, h_movie_Decoder, void *self, int type, int fmt, int mode, int prio) {
    static void *vt; if (!vt) { uint8_t *t = guest_sym("_ZTVN5movie7DecoderE"); if (!t) die("movie: missing the vtable of movie::Decoder"); vt = t + (g_is_arm32 ? 0x08 : 0x10); }
    md_syms();
    if (g_is_arm32) { ((uint32_t *)self)[0] = arm32_addr(vt); ((uint32_t *)self)[1] = 0; }
    else { ((void **)self)[0] = vt; ((void **)self)[1] = NULL; }
    // Only video (AVC / VP8 / VP9 = 1..3): NV12 output (Engage's Unity, CPU buffers), or RGBA output into the client's NVN texture (mode 2: Metroid Dread's VP9, Monster Hunter Rise's AVC);
    // anything else (audio) keeps a null impl and every method returns the SDK's failure code. VP8 / VP9 use libvpx, AVC uses VideoToolbox (hle_movie_avc.c)
    // Audio: Vorbis to PCM16 (Link's Awakening's movies carry a Vorbis track; without a decoder the SDK's player plays them silent), AAC to PCM16 with AudioToolbox (Monster Hunter Rise)
    int audio = (type == MD_TYPE_VORBIS || type == MD_TYPE_AAC) && fmt == MD_FMT_PCM16;
    if (!audio && (type < 1 || type > 3 || (fmt != MD_FMT_NV12 && !(fmt == MD_FMT_ABGR && mode == MD_MODE_TEX)))) { LOG("[RED] movie: decoder type %d output %d mode %d not supported by the host, every method returns failure", type, fmt, mode); return; }
    mdec_t *d = calloc(1, sizeof *d);
    pthread_mutex_init(&d->mu, NULL); pthread_mutex_init(&d->dmu, NULL); pthread_mutex_init(&d->wmu, NULL); pthread_cond_init(&d->wcv, NULL);
    d->type = type; d->fmt = fmt; d->mode = mode;
    if (type == MD_TYPE_AAC) {
        pthread_once(&md_aac_capacity_once, md_detect_aac_capacity);
        d->aac_sdk_capacity = md_aac_sdk_capacity;
    }
    // A Vorbis decoder keeps 64 outputs, an AAC decoder 32 (about 0.7 s), a video decoder 16. The host decodes far faster than the Switch, and a player that feeds its decoders in file order
    // stops at the first track with no free input. DRAGON QUEST XI S's player fills every track before it plays (IsPreDecodingCompleted: one output queued on each, polled once a frame),
    // while its render thread's first fetch takes every decoded picture and shows the newest. With 8 audio outputs, both audio tracks were full before 240 ms of video was decoded: the
    // extractor waited for an audio input, no picture followed the ones that fetch took, and the opening movie never started (in about half the boots on the Mac: whichever of the poll and the fetch came first).
    // Unity 2022.3's movie player (Monster Train 2's intro, an MP4 of H.264 and AAC interleaved packet by packet) takes every output it is offered and starts playing once it holds about
    // half a second of audio: measured with 64 audio and 8 video slots, it starts holding 27 audio and 8 video outputs and peaks at 30 audio, close to 32 (8 audio slots hang it on a black
    // screen whatever the video count: 32 video slots did not help). An audio slot is a PCM buffer allocated when first used (MD_PCM_CAP, 128 KB), so 64 cost at most 8 MB.
    // AAC no more than 32: Mario vs. Donkey Kong's movie player (1.0.1) keeps the outputs it holds in a ring of 32 entries per track (main+0xe93d4c: 0x200 bytes) and pushes with no
    // bounds check (main+0xe94140), so with 64 the 33rd AAC output it took wrote its index and time over the next heap block, and the opening movie crashed in the heap's free a second in.
    // The console's AAC decoder cannot offer more than 32, or the game would overflow there too
    // Video got 16 slots for Animal Crossing: New Horizons' in-flight movie (Movie/OpeningMovie.webm, VP9 1080p and Vorbis through movie::Extractor): its player also holds every output it is
    // offered (16 of 16 video, 59 of 64 audio), so how far its extractor gets ahead of the picture on screen is the video slots plus the 4 queued packets. With 8 that was 0.4 s, and the
    // audio behind the next video packet, whose clock the player follows, ran dry: 86 pictures in 25 s, a black screen with a loading icon. With 16 (or 32) all 1,960 play at 30 fps.
    // A video slot is allocated when first used, so the 8 more cost a greedy player 24 MB of NV12 at 1080p (64 MB as RGBA)
    // NvxVideoDecoder::Init initializes port 1 with 2 placeholder buffers before sequence headers arrive, then NVMMLITE_TVMRDEC::cbBeginSequence + NvxLiteHandleStreamFormatChange
    // (NintendoSDK_movie 13.3.2 subsdk0+0x6a2f4, 0x2af4c, 0x2b46c, 0x2b7e8) resize port 1 to nDecodeSurfaces + 3 in ACodec's default low-buffer CPU mode (at least 4 buffers) and
    // fire OMX_EventPortSettingsChanged before delivering frames. Exposing all 16 internal slots directly deadlocks Hatsune Miku: Project DIVA Mega Mix, whose MovieVideoPolling
    // only wakes MovieVideoOutput when its combined list drops to <= 7 (stuck at 17 with 16 held); exposing only 2 deadlocks Unity 2019.4's Switch VideoPlayer (Unpacking
    // main+0x8a7808), which holds 2 displayed output indices in a pending-release deque and only calls ReleaseOutputBufferIndex once deque.size() >= 3. Keeping 16 internal slots
    // with 4 client-visible CPU output indices matches the SDK's low-buffer floor while satisfying both players without starving interleaved extractors (Shantae, Animal Crossing).
    d->nout = !audio ? MD_NOUT_VIDEO : type == MD_TYPE_AAC ? MD_NOUT_AAC : MD_NOUT;
    if (!audio && mode == MD_MODE_CPU) d->nout_cli = MD_NOUT_VIDEO_CPU;
    d->ninfree = md_input_count(d);
    for (int i = 0; i < d->ninfree; i++) { d->in[i] = md_alloc_in(); d->infree[i] = i; }
    pthread_mutex_init(&d->pkm, NULL); pthread_cond_init(&d->pkc, NULL);
    if (!audio) { if (pthread_create(&d->pk, NULL, md_pump_thread, d)) die("movie: failed to create the decoder's thread"); d->pk_on = 1; }
    pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setstacksize(&a, 1 << 20);
    if (pthread_create(&d->wk, &a, md_worker, d)) die("movie: failed to create the decoder thread");
    pthread_attr_destroy(&a);
    if (g_is_arm32) ((uint32_t *)self)[1] = md32_put(d);
    else ((void **)self)[1] = d;
    LOG("[movie] decoder %p: type %d output %d mode %d priority %d", (void *)self, type, fmt, mode, prio);
}
// SDK 4's constructor has no priority argument (Dark Souls Remastered, NintendoSDK_movie 4.5.0). Without this take-over the SDK built its own decoder and the host's Configure read it as a host one (a call through a null pointer)
HLE_FORCE("_ZN5movie7DecoderC1ENS_11DecoderTypeENS_19DecoderOutputFormatENS_11DecoderModeE", "movie decoder (SDK 4, no priority): host implementation", void, h_movie_Decoder4,
          void *self, int type, int fmt, int mode) { h_movie_Decoder(self, type, fmt, mode, 0); }
// SDK 3's constructor has neither a mode nor a priority (NintendoSDK_movie 3.5.1, Hyrule Warriors: Definitive Edition: Decoder(type, format) builds DecoderImpl(type, format), subsdk1+0x2de630):
// its decoders are CPU-mode ones (mode 1), and its GetOutputBufferSize puts 0x20 in the second output (subsdk1+0x2dcde8: mov w8,#0x20; str w8,[x2]), where SDK 4 and later put the mode.
// Its output formats are numbered one lower than later SDKs': ConvertDecoderOutputFormat (subsdk1+0x2dd16c) converts format 2 to ARGB and copies format 3 out as NV12 with stride = width
// (the host's layout, md_nv12), and GetOutputBufferSize gives 3 width × height × 1.5 bytes; 1 is PCM16 as later
HLE_FORCE("_ZN5movie7DecoderC1ENS_11DecoderTypeENS_19DecoderOutputFormatE", "movie decoder (SDK 3, no mode or priority): host implementation", void, h_movie_Decoder3,
          void *self, int type, int fmt) {
    h_movie_Decoder(self, type, fmt == 3 ? MD_FMT_NV12 : fmt == 2 ? MD_FMT_ABGR : fmt, 1, 0);
    mdec_t *d = md_of(self); if (d) d->out_align = 0x20;
}
// The base-object constructors: a game can reach C2 with no C1 (Mario Tennis Aces, NintendoSDK_movie 4.5.0: C1 is a thunk of 8 bytes, mov w4,#0; b C2, GitHub issue #1131). Left to the SDK, the guest's
// constructor put a DecoderImpl there, and h_movie_Configure read its vtable as the host's decoder and branched to 0. The class has no virtual bases, so both constructors do the same
HLE_FORCE("_ZN5movie7DecoderC2ENS_11DecoderTypeENS_19DecoderOutputFormatENS_11DecoderModeEi", "movie decoder (base-object constructor): host implementation", void, h_movie_Decoder_C2,
          void *self, int type, int fmt, int mode, int prio) { h_movie_Decoder(self, type, fmt, mode, prio); }
HLE_FORCE("_ZN5movie7DecoderC2ENS_11DecoderTypeENS_19DecoderOutputFormatENS_11DecoderModeE", "movie decoder (SDK 4, base-object constructor): host implementation", void, h_movie_Decoder4_C2,
          void *self, int type, int fmt, int mode) { h_movie_Decoder4(self, type, fmt, mode); }
HLE_FORCE("_ZN5movie7DecoderC2ENS_11DecoderTypeENS_19DecoderOutputFormatE", "movie decoder (SDK 3, base-object constructor): host implementation", void, h_movie_Decoder3_C2,
          void *self, int type, int fmt) { h_movie_Decoder3(self, type, fmt); }
static void md_free(void *self) {
    mdec_t *d = md_of(self); if (!d) return;
    movie_vt_cancel(&d->vt);
    // The pump thread first, before its pending signals are dropped, the decoder thread is told to quit and any buffer is freed: a pump still running queues signals for
    // this decoder (md_defer_at), and one queued after the drop would reach the deferred thread after free(d)
    if (d->pk_on) { pthread_mutex_lock(&d->pkm); d->pk_quit = 1; pthread_cond_signal(&d->pkc); pthread_mutex_unlock(&d->pkm); pthread_join(d->pk, NULL); }
    md_defer_drop(d);
    if (!MD_AUDIO(d)) dm_movie_stopped(d);
    md_clear_self(self);
    LOG("[movie] decoder %p destroyed: %lu packets in, %lu frames out; decoded %llu packets, average %.2f ms per packet, longest %.2f ms", (void *)self, d->ncall[7], d->ncall[8],
        (unsigned long long)d->dec_n, d->dec_n ? d->dec_ns / 1e6 / d->dec_n : 0.0, d->dec_max / 1e6);
    dm_host_lock(&d->dmu); md_job(d, MDJ_QUIT); pthread_mutex_unlock(&d->dmu);
    pthread_join(d->wk, NULL);
    for (int i = 0; i < md_input_count(d); i++) md_free_in(d->in[i]);
    for (int k = 0; k < MD_NOUT; k++) free(d->out[k].frm);
    free(d->bgra); free(d->vhdr[0]); free(d->vhdr[1]); free(d->hold);
    pthread_mutex_destroy(&d->pkm); pthread_cond_destroy(&d->pkc);
    pthread_mutex_destroy(&d->mu); pthread_mutex_destroy(&d->dmu); pthread_mutex_destroy(&d->wmu); pthread_cond_destroy(&d->wcv); free(d);
}
HLE_FORCE("_ZN5movie7DecoderD2Ev", "movie decoder destructor: frees the host object", void, h_movie_DecD2, void *self) { md_free(self); }
// complete-object destructor (D1): Metroid Dread calls it directly (main+0x225a08); without the take-over the SDK destroys the host object as a DecoderImpl and crashes
HLE_FORCE("_ZN5movie7DecoderD1Ev", "movie decoder destructor (complete object): frees the host object", void, h_movie_DecD1, void *self) { md_free(self); }
// deleting destructor: Unity allocates the object with its own allocator, calls D2 and frees it itself. Monster Hunter Rise deletes its decoders (new / delete), so after the host object the
// object itself goes back through the game's operator delete (guest code, called on the calling guest thread)
HLE_FORCE("_ZN5movie7DecoderD0Ev", "movie decoder deleting destructor: frees the host object, then the object with operator delete", void, h_movie_DecD0, void *self) {
    md_free(self);
    static void (*del)(void *); if (!del) del = (void (*)(void *))guest_sym("_ZdlPv");
    if (del) {
        if (g_is_arm32) arm32_call(arm32_addr((const void *)del), arm32_addr(self), 0, 0, 0);
        else del(self);
    } else LOG("[RED] movie: no operator delete in the game; the decoder object is not freed");
}

HLE_FORCE("_ZN5movie7Decoder9ConfigureEPNS_9MediaDataE", "movie decoder configure", int, h_movie_Configure, void *self, void *md) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    // The codec and what it is opened with belong to dmu: the pump thread outlives Stop and Reset, and a packet the client held across them may be decoding. Without it both sides made an
    // H.264 decoder, and the one stored last had no SPS / PPS (a black movie); an AAC decoder opened between two headers kept the wrong rate. The guest calls below only read the MediaData
    dm_host_lock(&d->dmu);
    if (MD_AUDIO(d)) {   // codec-specific data as Android's MediaCodec takes it: Vorbis csd-0 = identification header, csd-1 = setup header; AAC csd-0 = AudioSpecificConfig
        if (md) { for (int k = 0; k < 2; k++) { free(d->vhdr[k]); d->vhdr[k] = NULL; d->vhdr_n[k] = 0; } d->aac_out_rate = 0; }
        for (int k = 0; k < 2 && md; k++) { void *b = NULL; char key[8]; snprintf(key, sizeof key, "csd-%d", k);
            if (md_g_find_buf(md, key, &b) && b && md_g_data(b) && md_g_size(b)) { size_t n = md_g_size(b); d->vhdr[k] = malloc(n); memcpy(d->vhdr[k], md_g_data(b), n); d->vhdr_n[k] = (int)n; } }
        void *eb = NULL; const uint8_t *asc = NULL; int an = 0;   // AAC without csd-0: the configuration from "esds" (Pikmin 3 Deluxe passes its demuxer's format, which has only that)
        if (d->type == MD_TYPE_AAC && md && !d->vhdr_n[0] && md_g_find_buf(md, "esds", &eb) && eb && md_g_data(eb) && md_g_size(eb)
            && (an = esds_asc(md_g_data(eb), md_g_size(eb), &asc)) > 0) { d->vhdr[0] = malloc((size_t)an); memcpy(d->vhdr[0], asc, (size_t)an); d->vhdr_n[0] = an; }
        int ch = 0, rate = 0; if (md) { md_g_find_i32(md, "channel-count", &ch); md_g_find_i32(md, "sample-rate", &rate); }
        dm_host_mutex_lock(&d->mu);
        int next = md && !d->fmt_sent;   // a new stream: what its MediaData does not say comes from its own headers, not from the stream before
        if (ch > 0 || next) d->ch = ch; if (rate > 0 || next) d->rate = rate;
        pthread_mutex_unlock(&d->mu);
        MD_TRACE(d, 0, "Configure (%s): %d channels %d Hz, headers %d + %d bytes%s", d->type == MD_TYPE_AAC ? "AAC" : "Vorbis", ch, rate, d->vhdr_n[0], d->vhdr_n[1], an > 0 ? " (from esds)" : "");
        pthread_mutex_unlock(&d->dmu);
        return 0;
    }
    if (d->type == MD_TYPE_AVC && md) {   // SPS / PPS: csd-0 / csd-1 (Annex B, as Android's MediaCodec takes them) or, from this SDK's MP4 demuxer (Super Mario Odyssey), "avcc" = the avcC box
        md_avc_open(d);
        void *b = NULL;
        for (int k = 0; k < 2; k++) { char key[8]; snprintf(key, sizeof key, "csd-%d", k); if (md_g_find_buf(md, key, &b) && b && md_g_data(b) && md_g_size(b)) mavc_param_sets(d->avc, md_g_data(b), md_g_size(b)); }
        if (md_g_find_buf(md, "avcc", &b) && b && md_g_data(b) && md_g_size(b)) mavc_avcc(d->avc, md_g_data(b), md_g_size(b));
    }
    int w = 0, h = 0, fps = 0; if (md) { md_g_find_i32(md, "width", &w); md_g_find_i32(md, "height", &h); md_g_find_i32(md, "frame-rate", &fps); }
    dm_host_mutex_lock(&d->mu);
    if (md && !d->fmt_sent) { int sized = w > 0 && h > 0; d->w = sized ? w : 0; d->h = sized ? h : 0; }   // without a size, the key frame's (h_movie_SendIn), not the last movie's
    d->fps = fps > 0 ? fps : 0;
    pthread_mutex_unlock(&d->mu);
    MD_TRACE(d, 0, "Configure: MediaData width %d height %d fps %d", w, h, fps);
    pthread_mutex_unlock(&d->dmu);
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder20RegisterClientEventsEPNS_13DecoderEventsE", "movie decoder: register client events", int, h_movie_RegEv, void *self, void *ev) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    int late = 0;
    void *s[4] = {0};
    for (int i = 0; i < 4; i++) { s[i] = ev_slot_read(ev, i); d->ev[i] = s[i] && ev_ok(s[i]) ? s[i] : NULL; late += !d->ev[i]; }
    d->evc = ev;
    MD_TRACE(d, 1, "RegisterClientEvents: %p %p %p %p%s", s[0], s[1], s[2], s[3], late ? " (not all events yet: each entry is read when it is signalled)" : "");
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder5StartEv", "movie decoder start: all inputs empty, notify the client", int, h_movie_Start, void *self) {
    mdec_t *d = md_of(self); if (!d) return 0x2002;
    dm_host_mutex_lock(&d->mu); d->started = 1; pthread_mutex_unlock(&d->mu);
    MD_TRACE(d, 2, "Start");
    md_defer(d, 0);
    return 0;
}
// clear the queues and slots; with close, the libvpx decoder is closed too (rebuilt at the next packet)
static void md_reset(mdec_t *d, int close) {
    movie_vt_cancel(&d->vt);
    dm_host_lock(&d->dmu);   // wait for the packet being decoded
    if (close) md_job(d, MDJ_CLOSE);
    else {
        // Flush is a source discontinuity, not just an empty output queue.
        // Do this while dmu excludes decoding the first packet after the seek.
        if (d->aac) {
            OSStatus st = AudioConverterReset(d->aac);
            if (st) {
                LOG("[RED] movie: AAC flush failed (AudioToolbox %d), reopening the converter", (int)st);
                AudioConverterDispose(d->aac); d->aac = NULL;
            }
            d->aac_pkt = NULL; d->aac_pkt_n = 0;
        }
        // stb_vorbis_flush_pushdata enters page-search mode; our demuxer feeds
        // one newly constructed page per packet, so reopen from csd instead.
        if (d->vb) { stb_vorbis_close(d->vb); d->vb = NULL; }
    }
    if (d->avc) mavc_drop(d->avc);   // H.264 pictures waiting for their turn belong to the old position
    dm_host_mutex_lock(&d->mu);
    // Every input goes back to the free list, as with MediaCodec, but one the client holds may still be sent: Big Brain Academy: Brain vs. Brain's event thread acquires inputs while its
    // control thread flushes to loop an activity preview, and sends them after the flush (SendInputBufferForDecode claims them back). Those are withheld for a while (h_movie_AcqIn)
    uint64_t now = now_ns();
    d->ninfree = md_input_count(d);
    for (int i = 0; i < d->ninfree; i++) { d->infree[i] = i; d->instale[i] = d->inown[i] ? now : 0; d->inown[i] = 0; }
    d->noutq = 0; d->npend = 0; d->avc_drain = 0; d->avc_due = 0; d->in_eos = 0; d->hold_n = 0; d->vb_prev = 0; d->ncli = 0;
    d->last_out_pts = 0; d->has_out_pts = 0;
    // Stop and Reset end the stream: as with MediaCodec, which forgets its output format there, the next Configure gives the next movie's size and its first packet announces the format again.
    // Only Reset did, so a movie played after a Stop on the same decoder kept the first one's size
    if (close) d->fmt_sent = 0;
    for (int i = 0; i < d->nout_cli; i++) { d->cli_slot[i] = 0; if (close) d->cli_last[i] = 0; }
    // a flush keeps each slot's last picture: the same game reads an output it acquired before the flush right after it (a black frame in the loop otherwise)
    for (int i = 0; i < MD_NOUT; i++) { d->out[i].used = 0; d->out[i].cli = 0; d->out[i].rnd = 0; if (close) d->out[i].pic = 0; }
    pthread_mutex_unlock(&d->mu);
    movie_vt_continue(&d->vt);
    pthread_mutex_unlock(&d->dmu);
}
// Stop and Reset both end the movie, and the decoder runs again only after the next Start (MediaCodec leaves its executing state in both). Reset used to leave started set: an input the client sent
// after it was decoded, and the next movie kept this one's size
static void md_stop(mdec_t *d) {
    dm_host_lock(&g_dfmu); pthread_mutex_lock(&d->mu); d->started = 0; pthread_mutex_unlock(&d->mu); pthread_mutex_unlock(&g_dfmu);   // the deferred thread signals holding g_dfmu: taking it guarantees no signal afterwards
    md_defer_drop(d);
    if (!MD_AUDIO(d)) dm_movie_stopped(d);   // the movie ended: the frame step's cap need not wait out MD_PLAYING_NS
    md_reset(d, 1);
}
HLE_FORCE("_ZN5movie7Decoder4StopEv", "movie decoder stop", int, h_movie_Stop, void *self) {
    mdec_t *d = md_of(self); if (!d) return 0x2003;
    MD_TRACE(d, 3, "Stop"); md_stop(d); return 0;
}
HLE_FORCE("_ZN5movie7Decoder5ResetEv", "movie decoder reset", int, h_movie_Reset, void *self) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    MD_TRACE(d, 4, "Reset"); md_stop(d); return 0;
}
// flush: inputs and outputs all go back; libvpx is kept (the next packet after a seek is a key frame). No "input available": as with MediaCodec, nothing is announced after a flush until the next Start.
// Metroid Dread ends a movie with Flush, Flush, Stop, destroy; a signal raised at the flush let its "input available" handler post the wrapper object to the message queue, the object was destroyed right after, and the worker thread read the freed object; when looping it calls Start after the Flush
HLE_FORCE("_ZN5movie7Decoder5FlushEv", "movie decoder flush: all inputs and outputs returned", int, h_movie_Flush, void *self) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    MD_TRACE(d, 5, "Flush"); md_defer_drop(d); md_reset(d, 0);
    if (!MD_AUDIO(d)) {
        // A deferred video signal admitted after the initial drop can still be
        // running. Wait with both decoder locks released and keep new events.
        dm_host_lock(&g_dfmu);
        pthread_mutex_unlock(&g_dfmu);
    }
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder23AcquireInputBufferIndexEPiS1_", "movie decoder: acquire a free input index", int, h_movie_AcqIn, void *self, int *idx, int *left) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!idx || !left) return 0x100b;
    // No input indices after Stop or Reset (as with MediaCodec): Metroid Dread's "input available" handler (main+0x222f14) posts the decoder wrapper object to the player manager's message queue once it gets an index;
    // after Stop returned every input index, a late input event could still get one, the wrapper was destroyed afterwards, and the worker thread (main+0x223bd4) read the freed object and crashed
    dm_host_mutex_lock(&d->mu);
    int r = MD_NO_INPUT; *idx = -1; *left = 0;
    // An input the client held across a flush (md_reset) is not handed out again for MD_STALE_NS unless the client sends it first: handing it out while the client still meant to send
    // it gave the client one buffer twice (a packet dropped as sent twice, VideoToolbox -12909). A client that abandons it gets it back after that time instead of losing a buffer
    // No input after an end-of-stream packet until Flush / Stop either, as with MediaCodec, which movie::Decoder wraps (ACodec keeps the input buffers once the input port saw EOS).
    // DRAGON QUEST XI S's movie player sends an end-of-stream packet (length 0, time 0) for every input it gets once its extractor is done, until the game stops the movie: when the
    // prologue movie was skipped, each became an end-of-stream output, the player made each one an audio sample, and 2.25 GB were mapped within seconds (the allocator then broke)
    uint64_t now = now_ns(), wake = 0; int k = -1;
    for (int j = 0; j < d->ninfree && k < 0; j++) { int x = d->infree[j]; if (!d->instale[x] || now - d->instale[x] >= MD_STALE_NS) k = j; }
    if (d->in_eos) k = -1;
    if (k >= 0 && d->started) {
        *idx = d->infree[k]; memmove(d->infree + k, d->infree + k + 1, (size_t)(--d->ninfree - k) * sizeof *d->infree); *left = d->ninfree; r = 0;
        d->inown[*idx] = 1; d->instale[*idx] = 0;
    } else if (d->ninfree && d->started && !d->in_eos) {   // only withheld inputs are free: announce input when the first of them comes back
        wake = UINT64_MAX; for (int j = 0; j < d->ninfree; j++) { uint64_t t = d->instale[d->infree[j]] + MD_STALE_NS; if (t < wake) wake = t; }
    }
    pthread_mutex_unlock(&d->mu);
    if (wake) md_defer_at(d, 0, wake);   // after mu: Stop takes the deferred queue's lock before mu
    MD_TRACE(d, 6, "AcquireInputBufferIndex → %#x index %d left %d", r, *idx, *left);
    return r;
}
HLE_FORCE("_ZN5movie7Decoder14GetInputBufferEiPNS_6BufferE", "movie decoder: hand out an input buffer", int, h_movie_GetIn, void *self, int i, void *buf) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!buf || i < 0 || i >= md_input_count(d)) return 0x100b;
    md_g_set_data(buf, d->in[i], MD_INCAP); md_g_set_range(buf, 0, (int)MD_INCAP);
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder24SendInputBufferForDecodeEiiilj", "movie decoder: send a packet for decoding (VP8 / VP9 with libvpx, AVC with VideoToolbox)", int, h_movie_SendIn,
          void *self, int i, int off, int size, int64_t pts, uint32_t flags) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    int nin = md_input_count(d);
    if (i < 0 || i >= nin || off < 0 || size < 0 || (uint32_t)off + (uint32_t)size > MD_INCAP) return 0x100b;
    dm_host_mutex_lock(&d->mu);
    for (int k = 0; k < d->npend; k++) if (d->pend[k].in == i) { pthread_mutex_unlock(&d->mu); if (!d->red_dec++) LOG("[RED] movie: input index %d sent twice, the second packet is dropped (first case)", i); return 0x100b; }
    // ACodec::BaseState::onInputBufferFilled takes ownership of a client buffer but keeps it once mPortEOS[input] is set; MediaCodec's queueInputBuffer still succeeds.
    // Inputs already acquired before EOS can arrive afterwards, with or without the flag. Tied Together's Unity player submits all four held indices as EOS: decoding
    // each one produced four completion callbacks, and the first freed the event list still being traversed. Return only a client's buffer, once, without another decode or signal.
    // The same for an input a player's worker sends after another thread's Stop or Reset (MediaCodec takes packets only while it runs): decoded, its picture was the next movie's first, and an audio
    // decoder signalled its events after the Stop
    if (d->in_eos || !d->started) {
        if (!d->inown[i] && !d->instale[i]) { pthread_mutex_unlock(&d->mu); return 0x100b; }
        if (d->inown[i]) d->infree[d->ninfree++] = i;   // a stale buffer was already returned by Flush / Stop
        d->inown[i] = d->instale[i] = 0;
        pthread_mutex_unlock(&d->mu);
        MD_TRACE(d, 7, "SendInputBufferForDecode index %d after end of stream, Stop or Reset: returned without decoding", i);
        return 0;
    }
    if (d->npend == nin) { pthread_mutex_unlock(&d->mu); if (!d->red_dec++) LOG("[RED] movie: more packets pending than input buffers, one dropped (first case)"); return 0x100b; }
    // An index the client acquired before a Flush and sends after it (Big Brain Academy: Brain vs. Brain loops its activity previews this way): the flush put it back in the free list,
    // so it is claimed from there now. Before, it could be handed out a second time, two packets shared one buffer (VideoToolbox -12909 on the overwritten one) and the fifth pending
    // packet wrote past pend[] into npend and dmu (the process died destroying dmu, 2 runs in 5)
    for (int k = 0; k < d->ninfree; k++) if (d->infree[k] == i) {
        memmove(d->infree + k, d->infree + k + 1, (size_t)(--d->ninfree - k) * sizeof *d->infree);
        static int once; if (!once++) LOG("[movie] input index %d sent after a flush returned it: claimed from the free list (first case)", i);
        break;
    }
    d->inown[i] = d->instale[i] = 0;
    int fmt_now = 0;
    if (d->type == MD_TYPE_VP9 && !d->w && size > 0 && vp9_size(d->in[i] + off, size, &d->w, &d->h)) LOG("[movie] VP9 key frame: %d×%d", d->w, d->h);
    if (d->type == MD_TYPE_VP8 && !d->w && size > 0 && vp8_size(d->in[i] + off, size, &d->w, &d->h)) LOG("[movie] VP8 key frame: %d×%d", d->w, d->h);
    if (!d->fmt_sent) { d->fmt_sent = 1; fmt_now = 1; if (!d->w && !MD_AUDIO(d)) { d->w = 1920; d->h = 1080; } }   // the size is fixed from here on (slots are allocated by it)
    d->pend[d->npend].in = i; d->pend[d->npend].off = off; d->pend[d->npend].size = size; d->pend[d->npend].pts = pts; d->pend[d->npend].flags = flags; d->npend++;
    if (flags & 4) d->in_eos = 1;   // commit only an accepted EOS: no more input until Flush / Stop
    int queued = d->npend;
    pthread_mutex_unlock(&d->mu);
    MD_TRACE(d, 7, "SendInputBufferForDecode index %d offset %d length %d time %lld µs flags %#x (%d packets queued)", i, off, size, (long long)pts, flags, queued);
    if (fmt_now) md_event(d, 2);
    md_pump_async(d);
    return 0;
}

HLE_FORCE("_ZN5movie7Decoder24AcquireOutputBufferIndexEPiPlPjS1_", "movie decoder: acquire a ready output index", int, h_movie_AcqOut,
          void *self, int *idx, int64_t *pts, uint32_t *flags, int *left) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!idx || !pts || !flags || !left) return 0x100b;
    dm_host_mutex_lock(&d->mu);
    int r = MD_NO_OUTPUT, queued_out = 0; *idx = -1; *left = 0;
    if (d->started && md_out_can_signal(d)) {
        int out_idx = -1;
        if (d->nout_cli) {
            for (int p = 0; p < d->nout_cli; p++) if (!d->cli_slot[p]) { out_idx = p; break; }
        }
        if (!d->nout_cli || out_idx >= 0) {
            int s = d->outq[0]; memmove(d->outq, d->outq + 1, --d->noutq * sizeof *d->outq);
            if (d->nout_cli) {
                d->cli_slot[out_idx] = s + 1; d->cli_last[out_idx] = s + 1; d->ncli++;
            } else {
                out_idx = s;
            }
            int avail = d->nout_cli ? d->nout_cli - d->ncli : d->noutq;
            *idx = out_idx; *pts = d->out[s].pts; *flags = d->out[s].flags;
            queued_out = d->noutq;
            *left = d->noutq < avail ? d->noutq : avail;
            d->out[s].cli = 1; r = 0;
        }
    }
    if (r) {
        int pending = d->npend, queued = d->noutq, eos = d->in_eos;
        const char *why = !d->started ? "decoder not started" : queued ? "all client indices held" : "output queue empty";
        pthread_mutex_unlock(&d->mu);
        // ncall[8] counts frames handed out. An unsuccessful poll belongs only in the full trace.
        if (md_trace_all()) LOG("[movie] [%p] [%p] AcquireOutputBufferIndex → %#x (%s, %d pending inputs, %d queued outputs, input EOS %d)",
                                (void *)pthread_self(), (void *)d, r, why, pending, queued, eos);
        return r;
    }
    pthread_mutex_unlock(&d->mu);
    if (!MD_AUDIO(d)) {
        dm_movie_picture(d, "nn::movie", *pts * 1000, 30, queued_out ? 0 : atomic_load_explicit(&d->dec_last, memory_order_relaxed));   // its times are in µs
        // Deferred notifications coalesce. A client taking one output per event still needs a wake for the rest of the batch.
        if (*left) md_pump_ev(d, 1);
    }
    MD_TRACE(d, 8, "AcquireOutputBufferIndex → index %d time %lld flags %#x left %d", *idx, (long long)*pts, *flags, *left);
    return 0;
}
// The rate of the PCM handed out: AAC's decoded rate (the SBR rate for HE-AAC, which may be known from the configuration before the decoder opens), else the stream's
static int md_out_rate(const mdec_t *d) {
    if (d->type == MD_TYPE_AAC) {
        if (d->aac_out_rate > 0) return d->aac_out_rate;
        int xr = 0; if (d->vhdr_n[0] && aac_asc_sbr(d->vhdr[0], d->vhdr_n[0], &xr) && xr > 0) return xr;
    }
    return d->rate > 0 ? d->rate : 48000;
}
static void md_format(mdec_t *d, void *md) {
    // MediaCodec's decoded output identifies its media type. Halley uses
    // this key to select the fields that give the dimensions of its texture.
    if (G.set_str) md_g_set_str(md, "mime", MD_AUDIO(d) ? "audio/raw" : "video/raw");
    if (MD_AUDIO(d)) { md_g_set_i32(md, "channel-count", d->ch > 0 ? d->ch : 2); md_g_set_i32(md, "sample-rate", md_out_rate(d)); return; }
    int w, h, stride, slice; md_dims(d, &w, &h, &stride, &slice);
    md_g_set_i32(md, "width", w); md_g_set_i32(md, "height", h);
    md_g_set_rect(md, "crop", 0, 0, w - 1, h - 1);
    md_g_set_i32(md, "stride", stride); md_g_set_i32(md, "slice-height", slice);
    md_g_set_i32(md, "nv12-y-stride", stride); md_g_set_i32(md, "nv12-y-offset", 0); md_g_set_i32(md, "nv12-uv-offset", stride * slice);
    // The interleaved UV plane has the luma plane's byte stride. CRI Sofdec2's player (Catherine: Full Body, main+0x34e6bc) reads it with the other three and checks none of the results:
    // without it the chroma stride was stack garbage and its NV12 → RGB conversion read far outside guest memory on the first picture (main+0x344f74); in DRAGON QUEST VII Reimagined
    // every chroma row was read from the first one (a grey movie with vertical bands). The picture size again, as the SDK's DecoderImpl::GetOutputBufferFormatFromDecoder
    // (SDK 19 subsdk0+0x121f50) also sets it
    md_g_set_i32(md, "nv12-uv-stride", stride); md_g_set_i32(md, "nv12-width", w); md_g_set_i32(md, "nv12-height", h);
    // SDK 7.3.2 uses the hardware colour indices directly. SDK 4.4.1 adds one and also uses 1 for limited BT.601.
    // Keep the established mapping for unrecognized implementations and old rewrite outputs. H.264 planes from VideoToolbox are video range.
    int cs = d->vpx_cs, full = d->vpx_full, b709 = cs == VPX_CS_BT_709 || (cs == VPX_CS_UNKNOWN && h >= 720);
    int key = (b709 ? 3 : 1) + full;
    if (G.native_color_keys) key = b709 ? 2 + full : full ? 1 : 4;
    md_g_set_i32(md, "nv12-colorspace", key);
    // Stella of The End (Luca System): MoviePlayer::Play (main+0x22440c) reads "frame-rate" from GetOutputFormat's MediaData
    // and computes 1000.0f / fps; unset (0) yields +Inf and freezes playback on frame 1.
    md_g_set_i32(md, "frame-rate", d->fps > 0 ? d->fps : 30);
}
HLE_FORCE("_ZN5movie7Decoder15GetOutputFormatEPNS_9MediaDataE", "movie decoder: output format (NV12)", int, h_movie_OutFmt, void *self, void *md) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!md) return 0x100b;
    md_format(d, md); MD_TRACE(d, 9, "GetOutputFormat");
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder21GetOutputBufferFormatEiPNS_9MediaDataE", "movie decoder: output frame format (NV12)", int, h_movie_BufFmt, void *self, int i, void *md) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!md) return 0x100b;
    md_format(d, md); MD_TRACE(d, 10, "GetOutputBufferFormat index %d", i);
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder19GetOutputBufferSizeEPiS1_", "movie decoder: output buffer size (one NV12 frame)", int, h_movie_OutSize, void *self, int *size, int *mode) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!size || !mode) return 0x100b;
    // AAC: one frame, 1024 samples per channel (2048 with SBR: object type 5 or 29, or the backward-compatible extension, in the AudioSpecificConfig), which is what each output holds. Mario vs. Donkey Kong's player
    // (1.0.1) makes its AudioOut buffers this size, decodes into them and appends each whole, advancing its audio clock by size / 4 samples (main+0xe92a74): with the 128 KB
    // of a Vorbis bound every 4 KB AAC frame was played as 0.68 s, the clock crawled, the player stopped taking audio and the opening movie froze on its first second.
    // Vorbis packets vary in length (a long block gives far more than a short one), so its outputs stay at the bound
    if (MD_AUDIO(d)) {
        int xr = 0, sbr = d->vhdr_n[0] > 0 && aac_asc_sbr(d->vhdr[0], d->vhdr_n[0], &xr);   // explicit or backward-compatible signalling
        // The SDK's PCM16 capacity is 4096 bytes per channel (DecoderImpl::GetOutputBufferSize).
        // Halley's movie player allocates half that capacity for one LC frame. Keep the
        // frame-sized answer for clients such as Mario vs. Donkey Kong that append the
        // entire allocation to AudioOut, irrespective of the decoded byte count.
        *size = MD_PCM_CAP;
        if (d->type == MD_TYPE_AAC && d->ch > 0)
            *size = (d->aac_sdk_capacity || sbr ? 4096 : 2048) * d->ch;
        *mode = d->out_align ? d->out_align : d->mode;
        MD_TRACE(d, 11, "GetOutputBufferSize → %d (PCM)", *size); return 0;
    }
    int w, h, stride, slice; md_dims(d, &w, &h, &stride, &slice);
    *size = stride * slice * 3 / 2; *mode = d->out_align ? d->out_align : d->mode;   // the SDK fills the second output with the decoder mode (SDK 3: an alignment)
    MD_TRACE(d, 11, "GetOutputBufferSize → %d (%d×%d)", *size, w, h);
    return 0;
}
// Write one frame into the client buffer: the decoded picture, or a black frame (video range Y 16, UV 128) when there is none (an end-of-stream packet); a client texture keeps its last frame then
// Native texture mode: the client Buffer's data pointer is the NVNtexture object itself (capacity is not a byte extent; Metroid Dread gives 8, MK11 gives 0; Metroid Dread main+0x226c98: the texture object embedded at +0x18 of a texture pool entry), plus the NVN device and a sync object (SetNvnDev / SetNvnSync).
// In the SDK, NnCodecConsumer draws the decoded frame into that texture on the GPU and signals the sync when done; the host writes the texture storage on the CPU (as WriteTexels; the replay layer re-uploads dirty pages), and the sync counts as done once written
int nvn_host_write_texture(const void *nvntex, const void *src, int w, int h, size_t row, int *tw, int *th);
int nvn_host_signal_sync(void *nvnsync);
// The SDK returns a native-texture output to the decoder in GetOutputBuffer (below), and its hardware decoder fills it again later, so a client that also releases the index
// (Metroid Dread; TSUKIHIME, GitHub issue #700) always does so first. The host decodes inside a release: returned in GetOutputBuffer, the slot was decoded into again and
// announced at once, the client's decoder thread acquired it before its output thread's own release came, and that release freed the new picture. The slot was filled once
// more and the client showed a picture one slot cycle (16 frames) ahead, then went back: every 17 pictures in TSUKIHIME's prologue, the text burnt into it jumping.
// So a rendered slot waits for the client: for its release once it has released one rendered slot itself, else until its next GetOutputBuffer (Super Mario Party Jamboree
// and Metroid Prime 4: Beyond never release, and their decoders stopped with all 16 slots held when the slots waited for good). Called with mu held; → slots returned
static int md_rendered(mdec_t *d, int i) {
    int n = 0;
    if (!d->tex_rel) for (int k = 0; k < d->nout; k++) if (k != i && d->out[k].rnd && d->out[k].cli) {
        d->out[k].used = 0; d->out[k].pic = 0; d->out[k].cli = 0; d->out[k].rnd = 0; n++; }
    if (d->out[i].cli) d->out[i].rnd = 1;
    return n;
}
static int md_out_tex(mdec_t *d, int i, void *buf) {
    // SDK 4's Buffer has no sync object (Dark Souls Remastered's subsdk0 exports no GetNvnSync): the game reads the texture once GetOutputBuffer returns, which the CPU write already satisfies
    static int sync_looked; if (!sync_looked) { G.nvn_sync = guest_sym("_ZNK5movie6Buffer10GetNvnSyncEv"); sync_looked = 1; }
    // Native output is an opaque texture object, not a byte buffer. MK11's
    // NX64Render_AsyncTexture::Internal_CreateRHI passes its texture and capacity
    // zero to SetDataAndCapacity; the SDK consumer uses the pointer, not Capacity.
    uint8_t *p = md_g_data(buf);
    if (!p) { LOG("[RED] movie: client buffer in native-texture mode has no texture object"); return 0x100b; }
    void *tex = p; int tw = 0, th = 0, f = nvn_host_write_texture(tex, NULL, 0, 0, 0, &tw, &th);
    if (f < 0) { LOG("[RED] movie: buffer data %p in native-texture mode is not a texture object", tex); return 0x100b; }
    int bgr = f >= 0x99 && f <= 0x9C;   // BGRX8, BGRA8 and their sRGB forms (TRIANGLE STRATEGY): the SDK's consumer draws into the texture on the GPU, so the bytes follow its format
    if (f != 0x25 && f != 0x38 && f != 0x6d && f != 0x37 && !bgr && !d->red_img++) LOG("[RED] movie: client texture format %#x is not RGBA8 / RGBX8 / BGRA8 / BGRX8 (sRGB included), writing in RGBA byte order", f);   // Metroid Dread: RGBX8_SRGB
    int w = d->w < tw ? d->w : tw, h = d->h < th ? d->h : th;
    // No picture (an end-of-stream output): nothing is drawn and the texture keeps the last frame, as the SDK's consumer has no frame to draw. A black frame here flashed at the
    // end of every loop of Big Brain Academy: Brain vs. Brain's activity previews, which read the end-of-stream output's buffer
    if (d->out[i].pic && d->out[i].frm) {
        const uint8_t *src = d->out[i].frm;
        if (bgr) {   // into a copy: the slot's picture stays RGBA for another GetOutputBuffer of the same slot
            size_t n = (size_t)d->w * h * 4;
            if (d->bgra_cap < n) { free(d->bgra); d->bgra = malloc(n); d->bgra_cap = n; }
            for (size_t k = 0; k < n; k += 4) { d->bgra[k] = src[k + 2]; d->bgra[k + 1] = src[k + 1]; d->bgra[k + 2] = src[k]; d->bgra[k + 3] = src[k + 3]; }
            src = d->bgra;
        }
        nvn_host_write_texture(tex, src, w, h, (size_t)d->w * 4, NULL, NULL);
    }
    void *sy = md_g_nvn_sync(buf); if (sy && nvn_host_signal_sync(sy) && !d->red_dec++) LOG("[RED] movie: the buffer's sync object %p is not an NVNsync", sy);
    MD_TRACE(d, 12, "GetOutputBuffer index %d → texture %p (%d×%d format %#x)%s", i, tex, tw, th, f, d->out[i].pic ? "" : " (no picture: the texture keeps its last frame)");
    // The SDK's texture mode returns the output index here: DecoderImpl::GetOutputBuffer calls CopyOutputBufferToClientTextureAndRelease (MediaCodec::renderOutputBufferAndRelease),
    // so a client never has to release it. Super Mario Party Jamboree's player (SDK 17.5.9) never calls ReleaseOutputBufferIndex: holding all 16 video slots, the decoder stopped and
    // the opening movie froze on its 16th picture. Metroid Dread (SDK 11.4.3, which does the same) still releases each index. The host returns the slot later (md_rendered)
    dm_host_mutex_lock(&d->mu);
    int n = md_rendered(d, i), queued = d->npend, drain = d->avc_drain || d->avc_due;
    pthread_mutex_unlock(&d->mu);
    if (n) MD_TRACE(d, 13, "GetOutputBuffer index %d: %d earlier rendered output%s returned (%d packets queued%s)", i, n, n > 1 ? "s" : "", queued, drain ? ", H.264 pictures draining" : "");
    if (n && (queued || drain)) md_pump_async(d);
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder15GetOutputBufferEiPNS_6BufferE", "movie decoder: get a frame", int, h_movie_GetOut, void *self, int i, void *buf) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (!buf || i < 0 || i >= md_out_limit(d)) return 0x100b;
    if (d->mode == MD_MODE_TEX) return md_out_tex(d, i, buf);
    // The decoder writes from the start of the client's buffer. movie::Buffer::Data() is Base() + Offset() and Capacity() the whole buffer (STEINS;GATE RE:BOOT's subsdk0), so a buffer whose
    // read offset the client advanced was written past its end, over the guest heap (from PR #36): the range is reset first. Not in native-texture mode (md_out_tex),
    // where Data() is the texture object the client points it at and nothing is written through it
    md_g_set_range(buf, 0, 0);
    if (MD_AUDIO(d)) {   // PCM16 interleaved; an output without samples (end of stream) is empty
        size_t n = d->out[i].pic ? d->out[i].bytes : 0, cap = md_g_cap(buf); uint8_t *p = md_g_data(buf);
        if (!p || cap < n) { LOG("[RED] movie: client audio output buffer is %zu bytes, this packet needs %zu", cap, n); md_g_set_range(buf, 0, 0); return 0x100b; }
        if (n) memcpy(p, d->out[i].frm, n);
        md_g_set_range(buf, 0, (int)n);
        MD_TRACE(d, 12, "GetOutputBuffer index %d → PCM %zu bytes", i, n);
        return 0;
    }
    int w, h, stride, slice; md_dims(d, &w, &h, &stride, &slice);
    size_t need = (size_t)stride * slice * 3 / 2, cap = md_g_cap(buf);
    uint8_t *p = md_g_data(buf);
    // SDK 3's DecoderImpl::GetOutputBuffer (NintendoSDK_movie 3.7.0 subsdk1+0x2dd2cc) copies the NV12 frame straight into Buffer::Base()
    // without checking Buffer::Capacity(). GO VACATION allocates the full GetOutputBufferSize() buffer (main+0xe80804, flushed whole at main+0xe7ede4)
    // but passes width * height to SetDataAndCapacity (main+0xe7eda8..0xe7edb8); keep the capacity check for SDK 4+ decoders.
    if (!p || (!d->out_align && cap < need)) { LOG("[RED] movie: client output buffer is %zu bytes, a frame needs %zu", cap, need); md_g_set_range(buf, 0, 0); return 0x100b; }
    int s = i;
    if (d->nout_cli) {
        dm_host_mutex_lock(&d->mu);
        s = md_out_slot_locked(d, i, 1);
        pthread_mutex_unlock(&d->mu);
    }
    if (s >= 0 && d->out[s].pic && d->out[s].frm) memcpy(p, d->out[s].frm, need);
    else { memset(p, 16, (size_t)stride * slice); memset(p + (size_t)stride * slice, 128, need - (size_t)stride * slice); }
    md_g_set_range(buf, 0, (int)need);
    MD_TRACE(d, 12, "GetOutputBuffer index %d → %zu bytes%s", i, need, s >= 0 && d->out[s].pic ? "" : " (black frame)");
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder15GetOutputBufferEiPNS_6BufferEPNS_9MediaDataE", "movie decoder: get a frame with its format", int, h_movie_GetOutFmt, void *self, int i, void *buf, void *md) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (md) md_format(d, md);
    return h_movie_GetOut(self, i, buf);
}
// Return output slot i to the decoder, if the client holds it. One it does not hold (released already, or returned by a Flush) is left alone: MediaCodec refuses it (-EACCES),
// and the SDK's texture mode reports that as success (DecoderImpl::ReleaseOutputBufferIndex, SDK 17.5.9 subsdk0+0x123a0c), where a release after GetOutputBuffer meets an index already returned.
// Releasing it anyway freed a slot the decoder may have filled again since. → 1 when released
static int md_rel(mdec_t *d, int i) {
    dm_host_mutex_lock(&d->mu);
    int s = md_out_slot_locked(d, i, 0);
    int held = s >= 0 && d->out[s].cli;
    if (held && d->out[s].rnd) d->tex_rel = 1;   // this client releases what it rendered: md_rendered leaves its slots to it
    int was_full = 0;
    if (held) {
        was_full = d->nout_cli && d->ncli >= d->nout_cli;
        d->out[s].used = 0; d->out[s].pic = 0; d->out[s].cli = 0; d->out[s].rnd = 0;
        if (d->nout_cli) { d->cli_slot[i] = 0; d->cli_last[i] = 0; d->ncli--; }
    }
    // Only a release that frees a slot on a full client-visible output port unblocks a queued output;
    // otherwise md_pump or h_movie_AcqOut already signalled for it, and signalling again fires a duplicate event.
    int queued = d->npend, drain = d->avc_drain || d->avc_due, sig_out = was_full && d->started && md_out_can_signal(d);
    pthread_mutex_unlock(&d->mu);
    MD_TRACE(d, 13, "release output index %d%s (%d packets queued%s)", i, held ? "" : ": not held by the client, nothing to release", queued, drain ? ", H.264 pictures draining" : "");
    if (sig_out) md_pump_ev(d, 1);
    // An H.264 drain waits for a free slot too: AI: THE SOMNIUM FILES (Unity 2017.4) held all 16 video slots when its logo movie's end-of-stream packet came, the drain stopped
    // with no packet queued, the last pictures and the end-of-stream flag never came out, and the game waited for the movie's end for good
    if (held && (queued || drain)) md_pump_async(d);
    return held;
}
HLE_FORCE("_ZN5movie7Decoder24ReleaseOutputBufferIndexEi", "movie decoder: release an output index (decodes queued packets again)", int, h_movie_RelOut, void *self, int i) {
    mdec_t *d = md_of(self); if (!d) return 0x1000;
    if (i < 0 || i >= md_out_limit(d)) return 0x100b;
    md_rel(d, i);
    return 0;
}
HLE_FORCE("_ZN5movie7Decoder12GetLastErrorEv", "movie decoder: last error (none)", int, h_movie_LastErr, void *self) { (void)self; return 0; }
