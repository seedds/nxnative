// H.264 (AVC) decoding for the movie decoder (hle_movie.c), on Apple's VideoToolbox; see hle_movie_avc.c
#pragma once
#include <stdint.h>
#include <stddef.h>

typedef struct mavc mavc;
struct movie_vt_control;
mavc *mavc_new(struct movie_vt_control *control);
void mavc_free(mavc *a);
void mavc_param_sets(mavc *a, const uint8_t *p, size_t n);   // SPS / PPS (Configure's csd-0 / csd-1) with Annex B start codes
void mavc_avcc(mavc *a, const uint8_t *p, size_t n);         // SPS / PPS from an AVCDecoderConfigurationRecord (the MP4 avcC box)
int mavc_decode(mavc *a, const uint8_t *p, int n, int64_t pts_us);   // one access unit with Annex B start codes; 0 = decoded (or nothing to decode), -1 = error (no start code)
// the next picture in presentation order, as NV12 (Y stride w, then interleaved UV at w*h, stride w; a smaller picture is padded with black, a larger one cropped):
// 1 = a picture was written (its time in *pts_us), 0 = none yet; with flush every queued picture comes out (end of stream)
int mavc_take(mavc *a, int flush, uint8_t *nv12, int w, int h, int64_t *pts_us);
// One decoded picture in VideoToolbox's locked NV12 buffer (valid until the next mavc_take_picture, mavc_take, mavc_decode, mavc_drop or mavc_free).
// matrix uses vpx_color_space_t's values (BT.601 = 1, BT.709 = 2, BT.2020 = 5), as mav1_picture does.
typedef struct { const uint8_t *y, *uv; size_t ystride, uvstride; int w, h, matrix; int64_t pts_us; } mavc_picture;
// the next picture in presentation order as NV12 planes without an intermediate buffer copy (NV12 mode only; 0 when none is ready or RGBA mode is set)
int mavc_take_picture(mavc *a, int flush, mavc_picture *out);
int mavc_queued(const mavc *a);
int mavc_ready(const mavc *a);   // a picture would come out without flush: codec DPB output, bounded lookahead, or an earlier coded sequence
int mavc_bt709(const mavc *a, int h);   // the stream's colour matrix is BT.709: as its SPS declares; undeclared (or no SPS yet), from 720 lines up
void mavc_set_rgba(mavc *a);   // pictures come out as 4-byte RGBA (stride w * 4) instead of NV12: the native texture mode
void mavc_drop(mavc *a);   // a flush / seek: queued pictures are discarded
