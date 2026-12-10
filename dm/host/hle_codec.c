// nn::codec::HardwareOpusDecoder, HardwareOpusMultiStreamDecoder and HardwareOpusDecoderManager:
// On the Switch, all hardware Opus interfaces talk over IPC to the hwopus sysmodule in its own address space, isolated from the game's modules.
// Host: implemented directly on our vendored host libopus (dm/third_party/opus), mirroring that isolation. Previously these calls were forwarded to sdk's in-process software
// nn::codec::OpusDecoder; when main exports its own libopus with default visibility (e.g. Hogwarts Legacy's floating-point libopus in main over sdk's fixed-point libopus), Horizon-faithful
// load-order symbol interposition in loader.c bound sdk's unprefixed internal symbols (eMeans, silk_NLSF_CB_*, _celt_autocorr, _celt_lpc) to main's incompatible definitions and corrupted
// every decoded frame.
// C++ classes: sdk's own constructors (C1/C2) write _ZTVN2nn5codec19HardwareOpusDecoderE + 0x10 (or MultiStream's) and zero the body without calling any service; D1/D2 is a bare ret and D0
// calls operator delete. Every virtual slot in those vtables is relocated by symbol name, so hooking the C++ members below with HLE_FORCE routes both direct and virtual calls to host libopus,
// and stores the host decoder under (char *)this + 8 (the embedded HardwareOpusDecoderType / HardwareOpusMultiStreamDecoderType) so games that mix C++ Initialize with C DecodeInterleavedWithHardware
// (Just Dance 2022) share the exact same objmap entry.
#include "hle.h"
#include <limits.h>
#include <opus.h>
#include <opus_multistream.h>

enum {
    OPUS_RES_OK = 0,
    OPUS_RES_INTERNAL_ERROR = 4,
    OPUS_RES_UNIMPLEMENTED = 5,
    OPUS_RES_INVALID_DATA = 6,
    OPUS_RES_INSUFFICIENT_BUFFER = 7,
    OPUS_RES_INVALID_WORK_BUFFER = 8,
    OPUS_RES_BROKEN_DATA = 9,
    OPUS_RES_INVALID_CHANNEL_MAPPING = 11,
};

enum {
    HW_OPUS_MAGIC_SINGLE = 0x4f505531u,
    HW_OPUS_MAGIC_MS = 0x4f505532u,
};

typedef struct {
    uint32_t magic;
    OpusDecoder *dec;
    int rate, ch;
} hw_opus_single;

typedef struct {
    uint32_t magic;
    OpusMSDecoder *dec;
    int rate, ch, streams, stereo;
} hw_opus_ms;

static int opus_valid_rate(int rate) {
    return rate == 8000 || rate == 12000 || rate == 16000 || rate == 24000 || rate == 48000;
}

static uint32_t read_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static int opus_map_err(int err) {
    if (err == OPUS_INTERNAL_ERROR) return OPUS_RES_BROKEN_DATA;
    if (err == OPUS_UNIMPLEMENTED) return OPUS_RES_UNIMPLEMENTED;
    if (err == OPUS_INVALID_PACKET) return OPUS_RES_INVALID_DATA;
    return OPUS_RES_INTERNAL_ERROR;
}

static size_t hw_opus_single_work_size(int rate, int ch) {
    if (!opus_valid_rate(rate) || (ch != 1 && ch != 2)) return 0;
    int sz = opus_decoder_get_size(ch);
    return sz > 0 ? (size_t)sz : 0;
}

static hw_opus_single *hw_opus_single_create(int rate, int ch) {
    size_t sz = hw_opus_single_work_size(rate, ch);
    if (!sz) return NULL;
    hw_opus_single *d = calloc(1, sizeof *d);
    OpusDecoder *dec = calloc(1, sz);
    if (!d || !dec) die("Opus decoder calloc");
    if (opus_decoder_init(dec, rate, ch) != OPUS_OK) { free(dec); free(d); return NULL; }
    d->magic = HW_OPUS_MAGIC_SINGLE; d->dec = dec; d->rate = rate; d->ch = ch;
    return d;
}

static void hw_opus_single_destroy(hw_opus_single *d) {
    if (!d) return;
    free(d->dec);
    free(d);
}

static void hw_opus_single_reset(hw_opus_single *d) {
    opus_decoder_ctl(d->dec, OPUS_RESET_STATE);
}

// Nintendo's hardware Opus packet format: 8-byte header (big-endian payload size, big-endian final range) followed by one raw Opus packet.
static int hw_opus_parse_packet(const void *in, size_t in_size, int rate, int ch, size_t out_size,
                                const uint8_t **payload_out, uint32_t *payload_size_out, int *max_frame_out) {
    if (!in || in_size < 8) return OPUS_RES_INVALID_DATA;
    const uint8_t *p = (const uint8_t *)in;
    uint32_t psz = read_be32(p);
    if (!psz || psz > (uint32_t)INT_MAX || (uint64_t)psz + 8 > in_size) return OPUS_RES_INVALID_DATA;
    int pkt_samples = opus_packet_get_nb_samples(p + 8, (opus_int32)psz, rate);
    if (pkt_samples <= 0) return OPUS_RES_INVALID_DATA;
    size_t need = (size_t)pkt_samples * (size_t)ch * sizeof(int16_t);
    if (out_size < need) return OPUS_RES_INSUFFICIENT_BUFFER;
    size_t cap = out_size / (sizeof(int16_t) * (size_t)ch);
    *payload_out = p + 8;
    *payload_size_out = psz;
    *max_frame_out = cap > (size_t)INT_MAX ? INT_MAX : (int)cap;
    return OPUS_RES_OK;
}

static int hw_opus_single_decode(hw_opus_single *d, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    const uint8_t *payload = NULL; uint32_t psz = 0; int max_frame = 0;
    int pr = hw_opus_parse_packet(in, in_size, d->rate, d->ch, out ? out_size : 0, &payload, &psz, &max_frame);
    if (pr) return pr;
    if (!out) return OPUS_RES_INSUFFICIENT_BUFFER;
    int n = opus_decode(d->dec, payload, (opus_int32)psz, out, max_frame, 0);
    if (n < 0) return opus_map_err(n);
    if (consumed) *consumed = (size_t)psz + 8;
    if (samples) *samples = n;
    return OPUS_RES_OK;
}

static size_t hw_opus_ms_work_size(int rate, int ch, int streams, int stereo) {
    if (!opus_valid_rate(rate) || ch < 1 || ch > 255 || streams < 1 || stereo < 0 || stereo > streams || streams + stereo > 255) return 0;
    int sz = opus_multistream_decoder_get_size(streams, stereo);
    return sz > 0 ? (size_t)sz : 0;
}

static int hw_opus_ms_create(int rate, int ch, int streams, int stereo, const uint8_t *mapping, hw_opus_ms **out) {
    size_t sz = hw_opus_ms_work_size(rate, ch, streams, stereo);
    if (!sz) return OPUS_RES_INVALID_WORK_BUFFER;
    if (!mapping) return OPUS_RES_INVALID_CHANNEL_MAPPING;
    int max_idx = streams + stereo;
    for (int i = 0; i < ch; i++)
        if (mapping[i] != 255 && mapping[i] >= max_idx) return OPUS_RES_INVALID_CHANNEL_MAPPING;
    hw_opus_ms *d = calloc(1, sizeof *d);
    OpusMSDecoder *dec = calloc(1, sz);
    if (!d || !dec) die("Opus multi-stream decoder calloc");
    if (opus_multistream_decoder_init(dec, rate, ch, streams, stereo, mapping) != OPUS_OK) { free(dec); free(d); return OPUS_RES_INVALID_WORK_BUFFER; }
    d->magic = HW_OPUS_MAGIC_MS; d->dec = dec; d->rate = rate; d->ch = ch; d->streams = streams; d->stereo = stereo;
    *out = d;
    return OPUS_RES_OK;
}

static void hw_opus_ms_destroy(hw_opus_ms *d) {
    if (!d) return;
    free(d->dec);
    free(d);
}

static void hw_opus_destroy_any(void *p) {
    if (!p) return;
    uint32_t magic = *(const uint32_t *)p;
    if (magic == HW_OPUS_MAGIC_SINGLE) hw_opus_single_destroy((hw_opus_single *)p);
    else if (magic == HW_OPUS_MAGIC_MS) hw_opus_ms_destroy((hw_opus_ms *)p);
    else die("Opus decoder %p has unknown kind %#x", p, magic);
}

static void hw_opus_ms_reset(hw_opus_ms *d) {
    opus_multistream_decoder_ctl(d->dec, OPUS_RESET_STATE);
}

static int hw_opus_ms_decode(hw_opus_ms *d, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    const uint8_t *payload = NULL; uint32_t psz = 0; int max_frame = 0;
    int pr = hw_opus_parse_packet(in, in_size, d->rate, d->ch, out ? out_size : 0, &payload, &psz, &max_frame);
    if (pr) return pr;
    if (!out) return OPUS_RES_INSUFFICIENT_BUFFER;
    int n = opus_multistream_decode(d->dec, payload, (opus_int32)psz, out, max_frame, 0);
    if (n < 0) return opus_map_err(n);
    if (consumed) *consumed = (size_t)psz + 8;
    if (samples) *samples = n;
    return OPUS_RES_OK;
}

static int hw_opus_deinterleave(int16_t *const *planes, int ch, int samples, const int16_t *interleaved) {
    if (!planes) return OPUS_RES_INSUFFICIENT_BUFFER;
    for (int c = 0; c < ch; c++) if (!planes[c]) return OPUS_RES_INSUFFICIENT_BUFFER;
    for (int i = 0; i < samples; i++)
        for (int c = 0; c < ch; c++) planes[c][i] = interleaved[i * ch + c];
    return OPUS_RES_OK;
}

// A decoder of a manager (SDK 21's form, below) is kept in objmap under gd + 1, the older interface's decoder under gd.
#define OPUS_MGR_KEY(gd) ((const char *)(gd) + 1)
static hw_opus_single *opus_mgr_dec_single(const void *gd);
static int opus_mgr_dec_fini(void *gd);
static int opus_mgr_dec_reset(void *gd);

static hw_opus_single *hw_opus_single_of(const void *hw) {
    hw_opus_single *d = opus_mgr_dec_single(hw);
    if (!d) d = objmap_get(hw);
    if (!d || d->magic != HW_OPUS_MAGIC_SINGLE) die("Opus decoder %p was not initialized by the host", hw);
    return d;
}

static hw_opus_ms *hw_opus_ms_of(const void *hw) {
    hw_opus_ms *d = objmap_get(hw);
    if (!d || d->magic != HW_OPUS_MAGIC_MS) die("Opus multi-stream decoder %p was not initialized by the host", hw);
    return d;
}

// ---------- Single-stream C interface ----------

HLE_FORCE("_ZN2nn5codec36GetHardwareOpusDecoderWorkBufferSizeEiii", "hwopus service; host libopus decoder work buffer size", size_t, h_codec_HwOpusWorkSize, int rate, int ch, int option) {
    (void)option;
    return hw_opus_single_work_size(rate, ch);
}
// SDK 11's form without the option (Big Brain Academy: Brain vs. Brain sizes its decoders with it early in nnMain, main+0x31f8e8)
HLE_FORCE("_ZN2nn5codec36GetHardwareOpusDecoderWorkBufferSizeEii", "hwopus service; host libopus decoder work buffer size (SDK 11 two-argument version)", size_t, h_codec_HwOpusWorkSize2,
          int rate, int ch) {
    return hw_opus_single_work_size(rate, ch);
}
HLE_FORCE("_ZN2nn5codec29InitializeHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeEiiPvmi", "hwopus service; host libopus single-stream decoder", int, h_codec_HwOpusInit,
          void *hw, int rate, int ch, void *buf, size_t size, int option) {
    (void)option;
    size_t need = hw_opus_single_work_size(rate, ch);
    if (!hw || !buf || !need || size < need) return OPUS_RES_INVALID_WORK_BUFFER;
    hw_opus_single *d = hw_opus_single_create(rate, ch);
    if (!d) return OPUS_RES_INVALID_WORK_BUFFER;
    void *old = objmap_del(hw);
    if (old) hw_opus_destroy_any(old);
    objmap_put(hw, d);
    *(uint64_t *)hw = 1;   // non-zero so any inlined HardwareOpusDecoder::IsInitialized() check reads true
    return OPUS_RES_OK;
}
HLE_FORCE("_ZN2nn5codec27FinalizeHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeE", "hwopus service; host libopus single-stream decoder", void, h_codec_HwOpusFini, void *hw) {
    if (opus_mgr_dec_fini(hw)) return;
    hw_opus_single *d = objmap_del(hw);
    if (d) {
        if (d->magic != HW_OPUS_MAGIC_SINGLE) die("Opus decoder %p has wrong kind", hw);
        hw_opus_single_destroy(d);
        *(uint64_t *)hw = 0;
    }
}
HLE_FORCE("_ZN2nn5codec32GetHardwareOpusDecoderSampleRateEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; host libopus single-stream decoder", int, h_codec_HwOpusRate, const void *hw) {
    return hw_opus_single_of(hw)->rate;
}
HLE_FORCE("_ZN2nn5codec34GetHardwareOpusDecoderChannelCountEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; host libopus single-stream decoder", int, h_codec_HwOpusCh, const void *hw) {
    return hw_opus_single_of(hw)->ch;
}
HLE_FORCE("_ZN2nn5codec24ResetHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeE", "hwopus service; host libopus single-stream decoder", void, h_codec_HwOpusReset, void *hw) {
    if (opus_mgr_dec_reset(hw)) return;
    hw_opus_single_reset(hw_opus_single_of(hw));
}
HLE_FORCE("_ZN2nn5codec33DecodeOpusInterleavedWithHardwareEPNS0_23HardwareOpusDecoderTypeEPmPiPsmPKvm", "hwopus service; host libopus single-stream decoder", int, h_codec_HwOpusDecode,
          void *hw, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    return hw_opus_single_decode(hw_opus_single_of(hw), consumed, samples, out, out_size, in, in_size);
}
HLE_FORCE("_ZN2nn5codec36GetHardwareOpusDecoderProcessingTimeEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; no hardware decode time", int64_t, h_codec_HwOpusTime, const void *hw) {
    (void)hw; return 0;
}

// ---------- Multi-stream C interface ----------

HLE_FORCE("_ZN2nn5codec47GetHardwareOpusMultiStreamDecoderWorkBufferSizeEiiii", "hwopus service; host libopus multi-stream work buffer size", size_t, h_codec_HwOpusMsWorkSize,
          int rate, int ch, int streams, int stereo) {
    return hw_opus_ms_work_size(rate, ch, streams, stereo);
}
HLE_FORCE("_ZN2nn5codec47GetHardwareOpusMultiStreamDecoderWorkBufferSizeEiiiii", "hwopus service; host libopus multi-stream work buffer size (SDK 12+ with option)", size_t, h_codec_HwOpusMsWorkSize5,
          int rate, int ch, int streams, int stereo, int option) {
    (void)option;
    return hw_opus_ms_work_size(rate, ch, streams, stereo);
}
HLE_FORCE("_ZN2nn5codec40InitializeHardwareOpusMultiStreamDecoderEPNS0_34HardwareOpusMultiStreamDecoderTypeEiiiiPKhPvmi", "hwopus service; host libopus multi-stream decoder",
          int, h_codec_HwOpusMsInit, void *hw, int rate, int ch, int streams, int stereo, const uint8_t *mapping, void *buf, size_t size, int option) {
    (void)option;
    size_t need = hw_opus_ms_work_size(rate, ch, streams, stereo);
    if (!hw || !buf || !need || size < need) return OPUS_RES_INVALID_WORK_BUFFER;
    hw_opus_ms *d = NULL;
    int r = hw_opus_ms_create(rate, ch, streams, stereo, mapping, &d);
    if (r) return r;
    void *old = objmap_del(hw);
    if (old) hw_opus_destroy_any(old);
    objmap_put(hw, d);
    *(uint64_t *)hw = 1;
    return OPUS_RES_OK;
}
HLE_FORCE("_ZN2nn5codec38FinalizeHardwareOpusMultiStreamDecoderEPNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", void, h_codec_HwOpusMsFini, void *hw) {
    hw_opus_ms *d = objmap_del(hw);
    if (d) {
        if (d->magic != HW_OPUS_MAGIC_MS) die("Opus multi-stream decoder %p has wrong kind", hw);
        hw_opus_ms_destroy(d);
        *(uint64_t *)hw = 0;
    }
}
HLE_FORCE("_ZN2nn5codec43GetHardwareOpusMultiStreamDecoderSampleRateEPKNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", int, h_codec_HwOpusMsRate, const void *hw) {
    return hw_opus_ms_of(hw)->rate;
}
HLE_FORCE("_ZN2nn5codec45GetHardwareOpusMultiStreamDecoderChannelCountEPKNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", int, h_codec_HwOpusMsCh, const void *hw) {
    return hw_opus_ms_of(hw)->ch;
}
HLE_FORCE("_ZN2nn5codec49GetHardwareOpusMultiStreamDecoderTotalStreamCountEPKNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", int, h_codec_HwOpusMsTotal, const void *hw) {
    return hw_opus_ms_of(hw)->streams;
}
HLE_FORCE("_ZN2nn5codec50GetHardwareOpusMultiStreamDecoderStereoStreamCountEPKNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", int, h_codec_HwOpusMsStereo, const void *hw) {
    return hw_opus_ms_of(hw)->stereo;
}
HLE_FORCE("_ZN2nn5codec35ResetHardwareOpusMultiStreamDecoderEPNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; host libopus multi-stream decoder", void, h_codec_HwOpusMsReset, void *hw) {
    hw_opus_ms_reset(hw_opus_ms_of(hw));
}
HLE_FORCE("_ZN2nn5codec44DecodeOpusMultiStreamInterleavedWithHardwareEPNS0_34HardwareOpusMultiStreamDecoderTypeEPmPiPsmPKvm", "hwopus service; host libopus multi-stream decoder", int, h_codec_HwOpusMsDecode,
          void *hw, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    return hw_opus_ms_decode(hw_opus_ms_of(hw), consumed, samples, out, out_size, in, in_size);
}
HLE_FORCE("_ZN2nn5codec47GetHardwareOpusMultiStreamDecoderProcessingTimeEPKNS0_34HardwareOpusMultiStreamDecoderTypeE", "hwopus service; no hardware decode time", int64_t, h_codec_HwOpusMsTime, const void *hw) {
    (void)hw; return 0;
}

// ---------- C++ HardwareOpusDecoder & HardwareOpusMultiStreamDecoder members ----------
// In both classes the embedded C decoder struct sits at (char *)this + 8 right behind the vtable pointer.
#define HW_CPP_BASE(self) ((char *)(self) + 8)
#define HW_CPP_CBASE(self) ((const char *)(self) + 8)

HLE_FORCE("_ZNK2nn5codec19HardwareOpusDecoder17GetWorkBufferSizeEii", "hwopus service; host libopus C++ member", size_t, h_codec_HwOpusCppWorkSize,
          const void *self, int rate, int ch) {
    (void)self; return hw_opus_single_work_size(rate, ch);
}
HLE_FORCE("_ZNK2nn5codec19HardwareOpusDecoder13IsInitializedEv", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppIsInit, const void *self) {
    hw_opus_single *d = self ? objmap_get(HW_CPP_CBASE(self)) : NULL;
    return d && d->magic == HW_OPUS_MAGIC_SINGLE;
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder10InitializeEiiPvm", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppInit,
          void *self, int rate, int ch, void *buf, size_t size) {
    return h_codec_HwOpusInit(self ? HW_CPP_BASE(self) : NULL, rate, ch, buf, size, 0);
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder8FinalizeEv", "hwopus service; host libopus C++ member", void, h_codec_HwOpusCppFini, void *self) {
    if (self) h_codec_HwOpusFini(HW_CPP_BASE(self));
}
HLE_FORCE("_ZNK2nn5codec19HardwareOpusDecoder13GetSampleRateEv", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppRate, const void *self) {
    return h_codec_HwOpusRate(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZNK2nn5codec19HardwareOpusDecoder15GetChannelCountEv", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppCh, const void *self) {
    return h_codec_HwOpusCh(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder5ResetEv", "hwopus service; host libopus C++ member", void, h_codec_HwOpusCppReset, void *self) {
    h_codec_HwOpusReset(HW_CPP_BASE(self));
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder17DecodeInterleavedEPmPiPsmPKvm", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppDecodeInterleaved,
          void *self, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    return h_codec_HwOpusDecode(HW_CPP_BASE(self), consumed, samples, out, out_size, in, in_size);
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder6DecodeEPmPiPPsimPKvm", "hwopus service; host libopus C++ planar decode", int, h_codec_HwOpusCppDecodePlanar,
          void *self, size_t *consumed, int *samples, int16_t **out_planes, int out_ch, size_t plane_bytes, const void *in, size_t in_size) {
    hw_opus_single *d = hw_opus_single_of(HW_CPP_BASE(self));
    if (!out_planes || out_ch < d->ch || !plane_bytes) return OPUS_RES_INSUFFICIENT_BUFFER;
    size_t max_plane = 5760 * sizeof(int16_t);
    size_t clamped = plane_bytes < max_plane ? plane_bytes : max_plane;
    size_t total = clamped * (size_t)d->ch;
    int16_t *tmp = malloc(total);
    if (!tmp) die("Opus planar decode malloc");
    int ns = 0;
    int r = hw_opus_single_decode(d, consumed, &ns, tmp, total, in, in_size);
    if (!r) r = hw_opus_deinterleave(out_planes, d->ch, ns, tmp);
    free(tmp);
    if (!r && samples) *samples = ns;
    return r;
}
HLE_FORCE("_ZN2nn5codec19HardwareOpusDecoder10SetContextEPKvm", "hwopus service; host libopus C++ member", int, h_codec_HwOpusCppSetContext,
          void *self, const void *ctx, size_t size) {
    (void)ctx; (void)size;
    static int warned;
    if (!warned++) LOG("[RED] codec: HardwareOpusDecoder::SetContext called (%zu bytes); resetting host decoder state", size);
    if (self && objmap_get(HW_CPP_BASE(self))) hw_opus_single_reset(hw_opus_single_of(HW_CPP_BASE(self)));
    return OPUS_RES_OK;
}

HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder17GetWorkBufferSizeEiiii", "hwopus service; host libopus multi-stream C++ member", size_t, h_codec_HwOpusMsCppWorkSize,
          const void *self, int rate, int ch, int streams, int stereo) {
    (void)self; return hw_opus_ms_work_size(rate, ch, streams, stereo);
}
HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder13IsInitializedEv", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppIsInit, const void *self) {
    hw_opus_ms *d = self ? objmap_get(HW_CPP_CBASE(self)) : NULL;
    return d && d->magic == HW_OPUS_MAGIC_MS;
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder10InitializeEiiiiPKhPvm", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppInit,
          void *self, int rate, int ch, int streams, int stereo, const uint8_t *mapping, void *buf, size_t size) {
    return h_codec_HwOpusMsInit(self ? HW_CPP_BASE(self) : NULL, rate, ch, streams, stereo, mapping, buf, size, 0);
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder8FinalizeEv", "hwopus service; host libopus multi-stream C++ member", void, h_codec_HwOpusMsCppFini, void *self) {
    if (self) h_codec_HwOpusMsFini(HW_CPP_BASE(self));
}
HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder13GetSampleRateEv", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppRate, const void *self) {
    return h_codec_HwOpusMsRate(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder15GetChannelCountEv", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppCh, const void *self) {
    return h_codec_HwOpusMsCh(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder19GetTotalStreamCountEv", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppTotal, const void *self) {
    return h_codec_HwOpusMsTotal(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZNK2nn5codec30HardwareOpusMultiStreamDecoder20GetStereoStreamCountEv", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppStereo, const void *self) {
    return h_codec_HwOpusMsStereo(HW_CPP_CBASE(self));
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder5ResetEv", "hwopus service; host libopus multi-stream C++ member", void, h_codec_HwOpusMsCppReset, void *self) {
    h_codec_HwOpusMsReset(HW_CPP_BASE(self));
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder17DecodeInterleavedEPmPiPsmPKvm", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppDecodeInterleaved,
          void *self, size_t *consumed, int *samples, int16_t *out, size_t out_size, const void *in, size_t in_size) {
    return h_codec_HwOpusMsDecode(HW_CPP_BASE(self), consumed, samples, out, out_size, in, in_size);
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder6DecodeEPmPiPPsimPKvm", "hwopus service; host libopus multi-stream C++ planar decode", int, h_codec_HwOpusMsCppDecodePlanar,
          void *self, size_t *consumed, int *samples, int16_t **out_planes, int out_ch, size_t plane_bytes, const void *in, size_t in_size) {
    hw_opus_ms *d = hw_opus_ms_of(HW_CPP_BASE(self));
    if (!out_planes || out_ch < d->ch || !plane_bytes) return OPUS_RES_INSUFFICIENT_BUFFER;
    size_t max_plane = 5760 * sizeof(int16_t);
    size_t clamped = plane_bytes < max_plane ? plane_bytes : max_plane;
    size_t total = clamped * (size_t)d->ch;
    int16_t *tmp = malloc(total);
    if (!tmp) die("Opus multi-stream planar decode malloc");
    int ns = 0;
    int r = hw_opus_ms_decode(d, consumed, &ns, tmp, total, in, in_size);
    if (!r) r = hw_opus_deinterleave(out_planes, d->ch, ns, tmp);
    free(tmp);
    if (!r && samples) *samples = ns;
    return r;
}
HLE_FORCE("_ZN2nn5codec30HardwareOpusMultiStreamDecoder10SetContextEPKvm", "hwopus service; host libopus multi-stream C++ member", int, h_codec_HwOpusMsCppSetContext,
          void *self, const void *ctx, size_t size) {
    (void)ctx; (void)size;
    static int warned;
    if (!warned++) LOG("[RED] codec: HardwareOpusMultiStreamDecoder::SetContext called (%zu bytes); resetting host decoder state", size);
    if (self && objmap_get(HW_CPP_BASE(self))) hw_opus_ms_reset(hw_opus_ms_of(HW_CPP_BASE(self)));
    return OPUS_RES_OK;
}

// ---------- SDK 21's hardware Opus decoder manager (Xenoblade Chronicles 2's Switch 2 Edition, SDK 21.4.4) ----------
// Asynchronous interface over hwopus: a manager (the game's 0x18-byte HardwareOpusDecoderManagerType, with a system event) owns decoders (0x30-byte HardwareOpusDecoderType each)
// and a pool of I/O buffers. Execute decodes every waiting packet with host libopus on the caller's thread and signals the event.
#define OPUS_MAX_PACKET 0x1800                 // header + packet: a 20 ms frame of at most 6 streams' bytes is far below it
#define OPUS_MAX_PCM (960 * 2 * 2 * 3)         // a frame of up to 60 ms, stereo, 16-bit
typedef struct opus_req { struct opus_req *next; size_t n; int samples; uint8_t data[]; } opus_req;   // a waiting packet, then (decoded) its PCM
typedef struct opus_mgr opus_mgr;
typedef struct { opus_mgr *m; hw_opus_single *dec; opus_req *wait, *wait_tail, *done, *done_tail; int nwait, ndone; } opus_dec;
struct opus_mgr { pthread_mutex_t lock; void *event; int io_total, io_used, dec_total, ndec, cap; opus_dec **dec; };
static opus_mgr *opus_mgr_of(const void *gm) { opus_mgr *m = *(opus_mgr *const *)gm; if (!m) die("Opus decoder manager %p was not initialized by the host", gm); return m; }
static opus_dec *opus_dec_of(const void *gd) { opus_dec *d = objmap_get(OPUS_MGR_KEY(gd)); if (!d) die("Opus decoder %p was not initialized by the host", gd); return d; }
static hw_opus_single *opus_mgr_dec_single(const void *gd) { opus_dec *d = objmap_get(OPUS_MGR_KEY(gd)); return d ? d->dec : NULL; }
static void opus_free_list(opus_req *r) { while (r) { opus_req *n = r->next; free(r); r = n; } }

HLE_FORCE("_ZN2nn5codec43GetHardwareOpusDecoderManagerWorkBufferSizeEiiNS_8TimeSpanEii", "hwopus service; the host keeps the manager's state, the work buffer is not used",
          size_t, h_codec_HwOpusMgrWorkSize, int rate, int ch, int64_t frame, int decoders, int io) {
    (void)rate; (void)ch; (void)frame; (void)decoders; (void)io; return 0x1000;
}
HLE_FORCE("_ZN2nn5codec36InitializeHardwareOpusDecoderManagerEPNS0_30HardwareOpusDecoderManagerTypeEPNS_2os15SystemEventTypeEiiNS_8TimeSpanEiiPvm",
          "hwopus service; decoded by host libopus in ExecuteHardwareOpusDecoderDecoding", int, h_codec_HwOpusMgrInit,
          void *gm, void *event, int rate, int ch, int64_t frame, int decoders, int io, void *buf, size_t size) {
    (void)rate; (void)ch; (void)frame; (void)buf; (void)size;
    opus_mgr *m = calloc(1, sizeof *m); if (!m) die("Opus manager calloc");
    pthread_mutex_init(&m->lock, NULL); m->event = event; m->io_total = io; m->dec_total = decoders > 0 ? decoders : 1; m->cap = m->dec_total;
    if (!(m->dec = calloc((size_t)m->cap, sizeof *m->dec))) die("Opus manager calloc");
    hle_bind_system_event(event, 1);   // the SDK creates it; the game destroys it after FinalizeHardwareOpusDecoderManager (main+0xad27c4)
    *(opus_mgr **)gm = m;
    return 0;
}
HLE_FORCE("_ZN2nn5codec34FinalizeHardwareOpusDecoderManagerEPNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", void, h_codec_HwOpusMgrFini, void *gm) {
    opus_mgr *m = *(opus_mgr **)gm; if (!m) return;
    for (int i = 0; i < m->ndec; i++) if (m->dec[i]) m->dec[i]->m = NULL;
    *(opus_mgr **)gm = NULL; pthread_mutex_destroy(&m->lock); free(m->dec); free(m);
}
HLE_FORCE("_ZN2nn5codec47GetHardwareOpusDecoderManagerTotalIoBufferCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrTotalIo, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->io_total; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec46GetHardwareOpusDecoderManagerFreeIoBufferCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrFreeIo, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->io_total - m->io_used; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec47GetHardwareOpusDecoderManagerUsingIoBufferCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrUsingIo, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->io_used; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec54GetHardwareOpusDecoderManagerTotalDecoderResourceCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrTotalDec, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->dec_total; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec53GetHardwareOpusDecoderManagerFreeDecoderResourceCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrFreeDec, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->dec_total > m->ndec ? m->dec_total - m->ndec : 0; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec54GetHardwareOpusDecoderManagerUsingDecoderResourceCountEPKNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host manager state", int, h_codec_HwOpusMgrUsingDec, const void *gm) {
    opus_mgr *m = opus_mgr_of(gm); pthread_mutex_lock(&m->lock); int n = m->ndec; pthread_mutex_unlock(&m->lock); return n;
}
HLE_FORCE("_ZN2nn5codec29InitializeHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeEiiNS_8TimeSpanEPNS0_30HardwareOpusDecoderManagerTypeE",
          "hwopus service; host libopus decoder (manager form)", int, h_codec_HwOpusMgrDecInit, void *gd, int rate, int ch, int64_t frame, void *gm) {
    (void)frame;
    opus_mgr *m = opus_mgr_of(gm);
    hw_opus_single *single = hw_opus_single_create(rate, ch);
    if (!single) return OPUS_RES_INVALID_WORK_BUFFER;
    opus_dec *d = calloc(1, sizeof *d); if (!d) die("Opus decoder calloc");
    d->m = m; d->dec = single;
    pthread_mutex_lock(&m->lock);
    if (m->ndec == m->cap) { m->cap *= 2; opus_dec **dec = realloc(m->dec, (size_t)m->cap * sizeof *m->dec); if (!dec) die("Opus manager realloc"); m->dec = dec; }
    m->dec[m->ndec++] = d;
    pthread_mutex_unlock(&m->lock);
    objmap_put(OPUS_MGR_KEY(gd), d);
    return 0;
}
static void opus_dec_clear(opus_dec *d) {   // under the manager's lock: every request of the decoder dropped, its I/O buffers back to the pool
    if (d->m) d->m->io_used -= d->nwait + d->ndone;
    opus_free_list(d->wait); opus_free_list(d->done);
    d->wait = d->wait_tail = d->done = d->done_tail = NULL; d->nwait = d->ndone = 0;
}
static int opus_mgr_dec_fini(void *gd) {
    opus_dec *d = objmap_get(OPUS_MGR_KEY(gd)); if (!d) return 0;
    objmap_del(OPUS_MGR_KEY(gd));
    opus_mgr *m = d->m;
    if (m) {
        pthread_mutex_lock(&m->lock); opus_dec_clear(d);
        for (int i = 0; i < m->ndec; i++) if (m->dec[i] == d) { m->dec[i] = m->dec[--m->ndec]; break; }
        pthread_mutex_unlock(&m->lock);
    } else opus_dec_clear(d);
    hw_opus_single_destroy(d->dec); free(d);
    return 1;
}
static int opus_mgr_dec_reset(void *gd) {
    opus_dec *d = objmap_get(OPUS_MGR_KEY(gd)); if (!d) return 0;
    if (d->m) pthread_mutex_lock(&d->m->lock);
    opus_dec_clear(d); hw_opus_single_reset(d->dec);
    if (d->m) pthread_mutex_unlock(&d->m->lock);
    return 1;
}
HLE_FORCE("_ZN2nn5codec36EnqueueOpusDataToHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeEPmPKvm", "hwopus service; queued for ExecuteHardwareOpusDecoderDecoding", int, h_codec_HwOpusEnqueue,
          void *gd, size_t *consumed, const void *in, size_t in_size) {
    opus_dec *d = opus_dec_of(gd); opus_mgr *m = d->m;
    if (consumed) *consumed = 0;
    if (!m) return 0x3a6f;   // the manager was finalized
    if (in_size < 8 || in_size > OPUS_MAX_PACKET) { LOG("[RED] codec: Opus packet of %zu bytes enqueued", in_size); return 0x3a6f; }
    opus_req *r = malloc(sizeof *r + (in_size > OPUS_MAX_PCM ? in_size : OPUS_MAX_PCM)); if (!r) die("Opus request malloc");
    r->next = NULL; r->n = in_size; r->samples = 0; memcpy(r->data, in, in_size);
    pthread_mutex_lock(&m->lock);
    if (m->io_used >= m->io_total) { pthread_mutex_unlock(&m->lock); free(r); return 0x3a6f; }   // no free I/O buffer: the game checks the count first (main+0xad2ec4)
    m->io_used++; d->nwait++;
    if (d->wait_tail) d->wait_tail->next = r; else d->wait = r;
    d->wait_tail = r;
    pthread_mutex_unlock(&m->lock);
    if (consumed) *consumed = in_size;
    return 0;
}
HLE_FORCE("_ZN2nn5codec34ExecuteHardwareOpusDecoderDecodingEPNS0_30HardwareOpusDecoderManagerTypeE", "hwopus service; host libopus decodes the waiting packets here",
          int, h_codec_HwOpusExecute, void *gm) {
    opus_mgr *m = opus_mgr_of(gm);
    int any = 0;
    pthread_mutex_lock(&m->lock);
    for (int i = 0; i < m->ndec; i++) {
        opus_dec *d = m->dec[i];
        while (d->wait) {
            opus_req *r = d->wait; d->wait = r->next; if (!d->wait) d->wait_tail = NULL; d->nwait--;
            uint8_t pkt[OPUS_MAX_PACKET]; size_t n = r->n, used = 0; int samples = 0; memcpy(pkt, r->data, n);
            int res = hw_opus_single_decode(d->dec, &used, &samples, (int16_t *)r->data, OPUS_MAX_PCM, pkt, n);
            if (res || samples <= 0) {   // a frame the decoder refuses still completes, as silence of a 20 ms frame, so the game's stream stays in step
                static int nred; if (nred++ < 4) LOG("[RED] codec: host Opus decode of a %zu-byte packet failed (%#x), silence instead", n, res);
                samples = 960; memset(r->data, 0, (size_t)samples * (size_t)d->dec->ch * 2);
            }
            r->samples = samples; r->n = (size_t)samples * (size_t)d->dec->ch * 2; r->next = NULL;
            if (d->done_tail) d->done_tail->next = r; else d->done = r;
            d->done_tail = r; d->ndone++; any = 1;
        }
    }
    pthread_mutex_unlock(&m->lock);
    if (any) hle_signal_system_event_binding(hle_system_event_binding(m->event));
    return 0;
}
HLE_FORCE("_ZN2nn5codec48DequeuePcmInterleavedDataFromHardwareOpusDecoderEPNS0_23HardwareOpusDecoderTypeEPiPsm", "hwopus service; frames host libopus decoded",
          int, h_codec_HwOpusDequeue, void *gd, int *samples, int16_t *out, size_t out_size) {
    opus_dec *d = opus_dec_of(gd); opus_mgr *m = d->m;
    if (samples) *samples = 0;
    if (!m) return 0x3a6f;
    pthread_mutex_lock(&m->lock);
    opus_req *r = d->done;
    if (!r) { pthread_mutex_unlock(&m->lock); return 0x3a6f; }   // nothing completed: the game dequeues only as many as the completed count (main+0xad31ac)
    if (r->n > out_size) { pthread_mutex_unlock(&m->lock); LOG("[RED] codec: a %zu-byte Opus frame for a %zu-byte buffer", r->n, out_size); return 0x3a6f; }
    d->done = r->next; if (!d->done) d->done_tail = NULL; d->ndone--; m->io_used--;
    pthread_mutex_unlock(&m->lock);
    memcpy(out, r->data, r->n); if (samples) *samples = r->samples;
    free(r);
    return 0;
}
static int opus_count(const void *gd, int which) {
    opus_dec *d = opus_dec_of(gd); if (!d->m) return 0;
    pthread_mutex_lock(&d->m->lock); int n = which == 0 ? d->nwait : which == 2 ? d->ndone : 0; pthread_mutex_unlock(&d->m->lock);
    return n;
}
HLE_FORCE("_ZN2nn5codec47GetHardwareOpusDecoderWaitingDecodeRequestCountEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; packets not yet decoded", int, h_codec_HwOpusWaiting, const void *gd) {
    return opus_count(gd, 0);
}
HLE_FORCE("_ZN2nn5codec49GetHardwareOpusDecoderExecutingDecodeRequestCountEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; Execute decodes synchronously, none run in the background",
          int, h_codec_HwOpusExecuting, const void *gd) {
    return opus_count(gd, 1);
}
HLE_FORCE("_ZN2nn5codec49GetHardwareOpusDecoderCompletedDecodeRequestCountEPKNS0_23HardwareOpusDecoderTypeE", "hwopus service; decoded frames not yet dequeued", int, h_codec_HwOpusCompleted, const void *gd) {
    return opus_count(gd, 2);
}
