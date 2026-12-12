// Hardware Opus service (hle_codec.c) on vendored host libopus, without a guest:
// exercises single-stream C/C++, mixed C++/C (Just Dance 2022), multi-stream C/C++, planar Decode,
// SDK 21 decoder manager, Nintendo packet header / error semantics, and type/uninitialized checks.
#include "../hle.h"
#undef HLE_FORCE
#define HLE_FORCE(mangled, why, ret, cname, ...) static ret cname(__VA_ARGS__)
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>

static jmp_buf g_die_jmp;
static int g_die_catch, g_died;
#undef die
#define die(...) do { if (g_die_catch) { g_died = 1; longjmp(g_die_jmp, 1); } abort(); } while (0)

#include "../hle_codec.c"

static struct { const void *k; void *v; } g_om[16];
void *objmap_get(const void *k) { for (int i = 0; i < 16; i++) if (g_om[i].k == k) return g_om[i].v; return NULL; }
void objmap_put(const void *k, void *v) { for (int i = 0; i < 16; i++) if (!g_om[i].k) { g_om[i].k = k; g_om[i].v = v; return; } abort(); }
void *objmap_del(const void *k) { for (int i = 0; i < 16; i++) if (g_om[i].k == k) { void *v = g_om[i].v; g_om[i].k = g_om[i].v = NULL; return v; } return NULL; }
static int g_event_signals;
void hle_bind_system_event(void *e, int a) { (void)e; (void)a; }
uint64_t hle_system_event_binding(void *e) { return (uint64_t)(uintptr_t)e; }
int hle_signal_system_event_binding(uint64_t binding) { (void)binding; g_event_signals++; return 1; }

typedef struct { void *vptr; uint64_t body[7]; } fake_cpp;

static void pack_nn_opus(uint8_t *dst, const uint8_t *payload, uint32_t len) {
    dst[0] = (uint8_t)(len >> 24); dst[1] = (uint8_t)(len >> 16);
    dst[2] = (uint8_t)(len >> 8);  dst[3] = (uint8_t)len;
    dst[4] = dst[5] = dst[6] = dst[7] = 0;
    memcpy(dst + 8, payload, len);
}

static int must_die(int (*fn)(void *, size_t *, int *, int16_t *, size_t, const void *, size_t), void *hw) {
    size_t c = 0; int smp = 0; int16_t out[4]; uint8_t in[16] = {0};
    g_died = 0; g_die_catch = 1;
    if (!setjmp(g_die_jmp)) (void)fn(hw, &c, &smp, out, sizeof out, in, sizeof in);
    g_die_catch = 0;
    return g_died;
}

int main(void) {
    // Valid 20 ms CELT stereo packet (TOC 0xfc = CELT FB 20 ms stereo, 1 frame) and 20 ms SILK WB mono packet (TOC 0x48 = SILK WB 20 ms mono, 1 frame).
    const uint8_t celt_stereo[] = {0xfc, 0xff, 0xfe};
    const uint8_t silk_mono[] = {0x48, 0x00, 0x00};
    uint8_t pkt_celt[8 + sizeof celt_stereo], pkt_silk[8 + sizeof silk_mono];
    pack_nn_opus(pkt_celt, celt_stereo, sizeof celt_stereo);
    pack_nn_opus(pkt_silk, silk_mono, sizeof silk_mono);

    // 1. Single-stream C API: sizing, validation, decode, reset, error codes, finalize.
    size_t ws2 = h_codec_HwOpusWorkSize(48000, 2, 0);
    assert(ws2 > 0 && ws2 == h_codec_HwOpusWorkSize2(48000, 2));
    assert(h_codec_HwOpusWorkSize(44100, 2, 0) == 0 && h_codec_HwOpusWorkSize(48000, 3, 0) == 0);
    uint8_t *work = calloc(1, ws2);
    uint64_t c_obj[8] = {0};
    assert(h_codec_HwOpusInit(c_obj, 48000, 2, work, ws2 - 1, 0) == OPUS_RES_INVALID_WORK_BUFFER);
    assert(h_codec_HwOpusInit(c_obj, 48000, 2, work, ws2, 0) == OPUS_RES_OK);
    assert(c_obj[0] != 0 && h_codec_HwOpusRate(c_obj) == 48000 && h_codec_HwOpusCh(c_obj) == 2);

    size_t consumed = 0; int samples = 0;
    int16_t pcm[960 * 6];
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_celt, sizeof pkt_celt) == OPUS_RES_OK);
    assert(consumed == sizeof pkt_celt && samples == 960);

    // Back-to-back packets in one input buffer advance by consumed.
    uint8_t two[2 * sizeof pkt_celt];
    memcpy(two, pkt_celt, sizeof pkt_celt);
    memcpy(two + sizeof pkt_celt, pkt_celt, sizeof pkt_celt);
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, two, sizeof two) == OPUS_RES_OK);
    assert(consumed == sizeof pkt_celt && samples == 960);

    // Error paths: short input, truncated payload, insufficient output buffer.
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_celt, 4) == OPUS_RES_INVALID_DATA);
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_celt, sizeof pkt_celt - 1) == OPUS_RES_INVALID_DATA);
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, 960 * 2 * 2 - 2, pkt_celt, sizeof pkt_celt) == OPUS_RES_INSUFFICIENT_BUFFER);

    h_codec_HwOpusReset(c_obj);
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_celt, sizeof pkt_celt) == OPUS_RES_OK && samples == 960);
    assert(h_codec_HwOpusTime(c_obj) == 0);
    h_codec_HwOpusFini(c_obj);
    assert(c_obj[0] == 0 && objmap_get(c_obj) == NULL);

    // SILK mono decode at 16 kHz (320 samples per 20 ms frame).
    size_t ws1 = h_codec_HwOpusWorkSize(16000, 1, 0);
    assert(ws1 > 0 && ws1 <= ws2);
    assert(h_codec_HwOpusInit(c_obj, 16000, 1, work, ws1, 0) == OPUS_RES_OK);
    assert(h_codec_HwOpusDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_silk, sizeof pkt_silk) == OPUS_RES_OK);
    assert(consumed == sizeof pkt_silk && samples == 320);
    h_codec_HwOpusFini(c_obj);

    // 2. C++ HardwareOpusDecoder + mixed C++ Initialize / C Decode (Just Dance 2022) + planar Decode.
    fake_cpp cpp = {0};
    assert(!h_codec_HwOpusCppIsInit(&cpp));
    assert(h_codec_HwOpusCppWorkSize(&cpp, 48000, 2) == ws2);
    assert(h_codec_HwOpusCppInit(&cpp, 48000, 2, work, ws2) == OPUS_RES_OK);
    assert(h_codec_HwOpusCppIsInit(&cpp) && cpp.body[0] != 0);
    assert(h_codec_HwOpusCppRate(&cpp) == 48000 && h_codec_HwOpusCppCh(&cpp) == 2);
    assert(h_codec_HwOpusDecode(cpp.body, &consumed, &samples, pcm, sizeof pcm, pkt_celt, sizeof pkt_celt) == OPUS_RES_OK && samples == 960);
    assert(h_codec_HwOpusCppDecodeInterleaved(&cpp, &consumed, &samples, pcm, sizeof pcm, pkt_celt, sizeof pkt_celt) == OPUS_RES_OK && samples == 960);
    int16_t p0[960], p1[960];
    int16_t *planes[2] = {p0, p1};
    assert(h_codec_HwOpusCppDecodePlanar(&cpp, &consumed, &samples, planes, 2, sizeof p0, pkt_celt, sizeof pkt_celt) == OPUS_RES_OK && samples == 960);
    h_codec_HwOpusCppReset(&cpp);
    h_codec_HwOpusCppFini(&cpp);
    assert(!h_codec_HwOpusCppIsInit(&cpp) && cpp.body[0] == 0);

    // 3. Multi-stream C and C++ API (4 channels = 2 stereo streams: self-delimiting first stream + normal last stream).
    // Self-delimiting frame (TOC 0xfd = CELT FB 20 ms stereo code 1? Use code 0: 0xfc, self-delimited length byte 2, 2 payload bytes) + final stream (0xfc, 0xff, 0xfe).
    const uint8_t ms_payload[] = {0xfc, 0x02, 0xff, 0xfe, 0xfc, 0xff, 0xfe};
    uint8_t pkt_ms[8 + sizeof ms_payload];
    pack_nn_opus(pkt_ms, ms_payload, sizeof ms_payload);
    const uint8_t good_map[4] = {0, 1, 2, 3}, bad_map[4] = {0, 1, 2, 4};
    size_t mws = h_codec_HwOpusMsWorkSize(48000, 4, 2, 2);
    assert(mws > 0 && mws == h_codec_HwOpusMsWorkSize5(48000, 4, 2, 2, 0));
    uint8_t *mwork = calloc(1, mws);
    assert(h_codec_HwOpusMsInit(c_obj, 48000, 4, 2, 2, bad_map, mwork, mws, 0) == OPUS_RES_INVALID_CHANNEL_MAPPING);
    assert(h_codec_HwOpusMsInit(c_obj, 48000, 4, 2, 2, good_map, mwork, mws, 0) == OPUS_RES_OK);
    assert(h_codec_HwOpusMsRate(c_obj) == 48000 && h_codec_HwOpusMsCh(c_obj) == 4 &&
           h_codec_HwOpusMsTotal(c_obj) == 2 && h_codec_HwOpusMsStereo(c_obj) == 2);
    assert(h_codec_HwOpusMsDecode(c_obj, &consumed, &samples, pcm, sizeof pcm, pkt_ms, sizeof pkt_ms) == OPUS_RES_OK);
    assert(consumed == sizeof pkt_ms && samples == 960);
    // Cross-kind check: passing multi-stream decoder to single-stream decode must die.
    assert(must_die(h_codec_HwOpusDecode, c_obj));
    h_codec_HwOpusMsReset(c_obj);
    h_codec_HwOpusMsFini(c_obj);
    assert(c_obj[0] == 0 && objmap_get(c_obj) == NULL);

    fake_cpp ms_cpp = {0};
    assert(h_codec_HwOpusMsCppInit(&ms_cpp, 48000, 4, 2, 2, good_map, mwork, mws) == OPUS_RES_OK);
    assert(h_codec_HwOpusMsCppIsInit(&ms_cpp) && h_codec_HwOpusMsCppTotal(&ms_cpp) == 2 && h_codec_HwOpusMsCppStereo(&ms_cpp) == 2);
    assert(h_codec_HwOpusMsDecode(ms_cpp.body, &consumed, &samples, pcm, sizeof pcm, pkt_ms, sizeof pkt_ms) == OPUS_RES_OK && samples == 960);
    int16_t mp0[960], mp1[960], mp2[960], mp3[960];
    int16_t *mplanes[4] = {mp0, mp1, mp2, mp3};
    assert(h_codec_HwOpusMsCppDecodePlanar(&ms_cpp, &consumed, &samples, mplanes, 4, sizeof mp0, pkt_ms, sizeof pkt_ms) == OPUS_RES_OK && samples == 960);
    h_codec_HwOpusMsCppFini(&ms_cpp);
    assert(!h_codec_HwOpusMsCppIsInit(&ms_cpp));

    // Cross-kind check the other way + uninitialized decoders.
    assert(h_codec_HwOpusInit(c_obj, 48000, 2, work, ws2, 0) == OPUS_RES_OK);
    assert(must_die(h_codec_HwOpusMsDecode, c_obj));
    h_codec_HwOpusFini(c_obj);
    assert(must_die(h_codec_HwOpusDecode, c_obj) && must_die(h_codec_HwOpusMsDecode, c_obj));

    // 4. SDK 21 HardwareOpusDecoderManager.
    uint64_t mgr_obj[3] = {0}, mgr_dec[6] = {0}; int dummy_ev = 0;
    size_t mgr_ws = h_codec_HwOpusMgrWorkSize(48000, 2, 20000000, 2, 4);
    assert(mgr_ws >= 0x1000);
    assert(h_codec_HwOpusMgrInit(mgr_obj, &dummy_ev, 48000, 2, 20000000, 2, 4, work, mgr_ws) == 0);
    assert(h_codec_HwOpusMgrTotalIo(mgr_obj) == 4 && h_codec_HwOpusMgrFreeIo(mgr_obj) == 4 && h_codec_HwOpusMgrUsingIo(mgr_obj) == 0);
    assert(h_codec_HwOpusMgrTotalDec(mgr_obj) == 2 && h_codec_HwOpusMgrFreeDec(mgr_obj) == 2 && h_codec_HwOpusMgrUsingDec(mgr_obj) == 0);
    assert(h_codec_HwOpusMgrDecInit(mgr_dec, 48000, 2, 20000000, mgr_obj) == 0);
    assert(h_codec_HwOpusMgrFreeDec(mgr_obj) == 1 && h_codec_HwOpusMgrUsingDec(mgr_obj) == 1);
    assert(h_codec_HwOpusEnqueue(mgr_dec, &consumed, pkt_celt, sizeof pkt_celt) == 0 && consumed == sizeof pkt_celt);
    assert(h_codec_HwOpusWaiting(mgr_dec) == 1 && h_codec_HwOpusExecuting(mgr_dec) == 0 && h_codec_HwOpusCompleted(mgr_dec) == 0);
    assert(h_codec_HwOpusMgrFreeIo(mgr_obj) == 3 && h_codec_HwOpusMgrUsingIo(mgr_obj) == 1);
    int sig_before = g_event_signals;
    assert(h_codec_HwOpusExecute(mgr_obj) == 0 && g_event_signals == sig_before + 1);
    assert(h_codec_HwOpusWaiting(mgr_dec) == 0 && h_codec_HwOpusCompleted(mgr_dec) == 1);
    assert(h_codec_HwOpusDequeue(mgr_dec, &samples, pcm, sizeof pcm) == 0 && samples == 960);
    assert(h_codec_HwOpusCompleted(mgr_dec) == 0 && h_codec_HwOpusMgrFreeIo(mgr_obj) == 4 && h_codec_HwOpusMgrUsingIo(mgr_obj) == 0);
    h_codec_HwOpusReset(mgr_dec);
    h_codec_HwOpusFini(mgr_dec);
    assert(h_codec_HwOpusMgrFreeDec(mgr_obj) == 2 && h_codec_HwOpusMgrUsingDec(mgr_obj) == 0);
    h_codec_HwOpusMgrFini(mgr_obj);

    free(mwork);
    free(work);
    puts("t_codec_opus: all checks passed");
    return 0;
}
