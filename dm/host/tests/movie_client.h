// A client of movie::Decoder, for the movie tests: it calls the host's entry points in the order a game does (constructor, Configure, RegisterClientEvents, Start, inputs, outputs,
// Stop, destructor) and answers the SDK functions the host calls (MediaData, Buffer, SignalEvent) with its own. Include it after hle_movie.c.
typedef struct { uint8_t *data; size_t cap, size; } mc_buf;
typedef struct { int w, h, ch, rate; mc_buf csd[2]; } mc_conf;   // Configure's MediaData; 0 or NULL: the key is not there
typedef struct { mc_conf in; int w, h, right, bottom, stride, slice, uv, color, ch, rate; } mc_data;   // the client's MediaData: what it configures with, and what GetOutputFormat puts there
typedef struct { void *self[2]; uint64_t ev[4]; void *evs[4]; } mc;   // ev: how often each event was signalled {input, output, format, error}
typedef struct { mc_data early, format; int size, formats, pictures, refused; int64_t pts; size_t n; uint8_t *px; } mc_movie;   // early: the format before the first packet; refused: GetOutputBuffer calls that failed

static void mc_signal(void *ev) { __atomic_fetch_add((uint64_t *)ev, 1, __ATOMIC_SEQ_CST); }
static uint64_t mc_count(const mc *c, int ev) { return __atomic_load_n(&c->ev[ev], __ATOMIC_SEQ_CST); }
static void mc_set_data(void *b, void *p, size_t cap) { *(mc_buf *)b = (mc_buf){p, cap, cap}; }
static void mc_set_range(void *b, int off, int size) { assert(!off); ((mc_buf *)b)->size = (size_t)size; }
static void *mc_get_data(const void *b) { return ((const mc_buf *)b)->data; }
static size_t mc_cap(const void *b) { return ((const mc_buf *)b)->cap; }
static size_t mc_size(const void *b) { return ((const mc_buf *)b)->size; }
static void mc_set_i32(void *md, const char *k, int v) {
    mc_data *m = md;
    const struct { const char *k; int *p; } keys[] = {{"width", &m->w}, {"height", &m->h}, {"stride", &m->stride}, {"slice-height", &m->slice}, {"nv12-uv-offset", &m->uv},
        {"nv12-colorspace", &m->color}, {"channel-count", &m->ch}, {"sample-rate", &m->rate}};
    for (size_t i = 0; i < sizeof keys / sizeof *keys; i++) if (!strcmp(k, keys[i].k)) *keys[i].p = v;
}
static void mc_set_rect(void *md, const char *k, int l, int t, int r, int b) { mc_data *m = md; assert(!strcmp(k, "crop") && !l && !t); m->right = r; m->bottom = b; }
static int mc_find_i32(const void *md, const char *k, int *v) {
    const mc_conf *m = md; int got = !strcmp(k, "width") ? m->w : !strcmp(k, "height") ? m->h : !strcmp(k, "channel-count") ? m->ch : !strcmp(k, "sample-rate") ? m->rate : 0;
    if (got) *v = got;
    return got != 0;
}
static int mc_find_buf(const void *md, const char *k, void **b) {
    const mc_conf *m = md; int i = !strcmp(k, "csd-0") ? 0 : !strcmp(k, "csd-1") ? 1 : -1;
    if (i < 0 || !m->csd[i].data) return 0;
    *b = (void *)&m->csd[i]; return 1;
}
static void mc_open(mc *c, int type, int fmt, int mode) {
    memset(&G, 0, sizeof G);
    G.signal = mc_signal; G.set_data = mc_set_data; G.set_range = mc_set_range; G.data = mc_get_data; G.cap = mc_cap; G.size = mc_size;
    G.set_i32 = mc_set_i32; G.set_rect = mc_set_rect; G.find_i32 = mc_find_i32; G.find_buf = mc_find_buf;
    memset(c, 0, sizeof *c); for (int i = 0; i < 4; i++) c->evs[i] = &c->ev[i];
    h_movie_Decoder(c->self, type, fmt, mode, 0);
    assert(md_of(c->self) && !h_movie_RegEv(c->self, c->evs));
}
static void mc_close(mc *c) { h_movie_DecD2(c->self); memset(&G, 0, sizeof G); }
static int mc_put(mc *c, const void *packet, size_t n) {   // acquire an input and write a packet into it → its index
    int idx, left; mc_buf in = {0};
    assert(!h_movie_AcqIn(c->self, &idx, &left) && !h_movie_GetIn(c->self, idx, &in) && in.cap >= n);
    memcpy(in.data, packet, n); return idx;
}
static void mc_send(mc *c, int idx, size_t n, int64_t pts) { assert(!h_movie_SendIn(c->self, idx, 0, (int)n, pts, 0)); md_pump(md_of(c->self)); }   // md_pump: every packet sent is decoded when this returns
// The outputs that are ready, each released again: how many carried a picture, the last one's time, format and bytes in a buffer of the size the decoder asks for.
// In native-texture mode the buffer stands for the texture, which the test's nvn_host_write_texture writes to
static void mc_take(mc *c, mc_movie *m, void *texture) {
    int idx, left, mode; int64_t pts; uint32_t flags;
    while (!h_movie_AcqOut(c->self, &idx, &pts, &flags, &left)) {
        assert(!h_movie_OutSize(c->self, &m->size, &mode));
        if (!texture) { free(m->px); m->px = malloc((size_t)m->size); }
        mc_buf out = {texture ? texture : m->px, texture ? 0 : (size_t)m->size, 0};
        if (h_movie_GetOutFmt(c->self, idx, &out, &m->format)) m->refused++;
        m->n = out.size; m->pts = pts; m->pictures++;
        assert(!h_movie_RelOut(c->self, idx));
    }
}
// One movie of n equal packets on the decoder, from Configure (conf NULL: without one) to its last output. The client stops the decoder itself
static mc_movie mc_play(mc *c, const mc_conf *conf, const void *packet, size_t len, int n, void *texture) {
    mc_movie m = {0}; uint64_t formats = mc_count(c, 2);
    if (conf) { mc_data md = {.in = *conf}; assert(!h_movie_Configure(c->self, &md)); }
    assert(!h_movie_Start(c->self) && !h_movie_OutFmt(c->self, &m.early));
    for (int i = 0; i < n; i++) { mc_send(c, mc_put(c, packet, len), len, i * 33333); mc_take(c, &m, texture); }
    m.formats = (int)(mc_count(c, 2) - formats);
    return m;
}
// Whether two movies looked the same to the client; says what differs when they did not
static int mc_same(const char *what, const mc_movie *got, const mc_movie *want) {
    const mc_data *g = &got->format, *w = &want->format;
    int fmt = !memcmp(g, w, sizeof *g), early = !memcmp(&got->early, &want->early, sizeof got->early), px = got->n == want->n && (!want->px || (got->px && !memcmp(got->px, want->px, want->n)));
    if (fmt && early && px && got->size == want->size && got->formats == want->formats && got->pictures == want->pictures && got->refused == want->refused && got->pts == want->pts) return 1;
    #define MC_SAY(tag, m) printf("  " tag "%dx%d stride %d uv %d colours %d (%d before the first packet), %d channels %d Hz, buffer %d, %zu bytes, %d outputs (%d refused), %d format events\n", \
        (m)->format.w, (m)->format.h, (m)->format.stride, (m)->format.uv, (m)->format.color, (m)->early.color, (m)->format.ch, (m)->format.rate, (m)->size, (m)->n, (m)->pictures, (m)->refused, (m)->formats)
    printf("FAIL %s%s\n", what, px || got->n != want->n ? "" : " (other pixels)"); MC_SAY("the game gets   ", got); MC_SAY("a new decoder   ", want);
    #undef MC_SAY
    fflush(stdout);
    return 0;
}
