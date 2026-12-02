// Record-time program identity (nvn_owner.m own_prog_record, hle_nvn.c nvnCommandBufferBindProgram):
// OP_BIND_PROGRAM stores an immutable host prog_t pointer keyed by serial (keeping the 24-byte record size),
// so queue submission never rereads guest memory, same-address reuse never aliases a newer program onto an
// older recording, >4096 programs never evict, and a program finalized before a delayed submit reconstructs
// on demand and releases its rebuilt g_by_serial entry once its last pin drops.
// CPU only: no Metal device is needed, so CI runs it.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static void *alloc_pages(size_t n) {
    void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (p == MAP_FAILED) { perror("mmap"); exit(2); }
    return p;
}
static void unmap_pages(void *p, size_t n) {
    if (munmap(p, n)) { perror("munmap"); exit(2); }
}

static nq_job *flatten_handle(NVNcommandHandle handle, int open_mode) {
    nq_job *j = calloc(1, sizeof *j);
    if (!j) abort();
    j->objects.klen = 16;
    j->open = open_mode;
    nq_flatten(j, (const uint8_t *)(uintptr_t)handle);
    nq_end(j);
    return j;
}

static unsigned collect_bound_serials(const nq_job *j, uint64_t *out, unsigned cap) {
    unsigned n = 0;
    for (const nq_node *node = j->staged_first; node; node = node->next) {
        if (node->kind != NQ_COMMANDS || !node->bytes) continue;
        for (size_t off = 0; off < node->length; ) {
            op_hdr h; memcpy(&h, node->bytes + off, sizeof h);
            if (h.op == OP_END) break;
            if (h.op == OP_BIND_PROGRAM) {
                const p_bind_program *bp = (const void *)(node->bytes + off + 8);
                if (n < cap) out[n] = bp->prog ? bp->prog->serial : 0;
                n++;
            }
            off += h.size;
        }
    }
    return n;
}

static void free_job_and_nodes(nq_job *j) {
    for (nq_node *n = j->staged_first, *next; n; n = next) {
        next = n->next;
        free(n->signals);
        free(n->bytes);
        free(n);
    }
    pthread_mutex_lock(&g_sub_mu);
    nq_job_free(j);
    pthread_mutex_unlock(&g_sub_mu);
}

typedef struct {
    const prog_t *progs;
    unsigned count;
    int ok;
} thr_arg;

static void *concurrent_record_worker(void *arg) {
    thr_arg *t = arg;
    int ok = 1;
    for (unsigned round = 0; round < 4; round++) {
        for (unsigned i = 0; i < t->count; i++) {
            const prog_t *h = own_prog_record(&t->progs[i]);
            if (!h || h == &t->progs[i] || h->serial != t->progs[i].serial || h->nstage != t->progs[i].nstage) ok = 0;
        }
    }
    t->ok = ok;
    return NULL;
}

int main(void) { @autoreleasepool {
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    NVNcommandBuffer cb;
    CHECK(h_nvnCommandBufferInitialize(&cb, NULL), "command buffer initializes");
    static uint8_t cmd_mem[256u << 10] __attribute__((aligned(16)));
    static uint8_t ctl_mem[64u << 10] __attribute__((aligned(16)));
    pool_t cmd_pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = cmd_mem, .size = sizeof cmd_mem};
    h_nvnCommandBufferAddCommandMemory(&cb, (const NVNmemoryPool *)&cmd_pool, 0, sizeof cmd_mem);
    h_nvnCommandBufferAddControlMemory(&cb, ctl_mem, sizeof ctl_mem);

    // 1. Record size stays 24 bytes and unmapped guest memory before submit does not fault
    prog_t *pa = alloc_pages(page);
    memset(pa, 0, sizeof *pa);
    pa->magic = MAGIC('P', 'R', 'O', 'G'); pa->nstage = 1; pa->serial = nvn_new_serial();
    uint64_t ser_a = pa->serial;
    NvProg *obj_a = [NvProg new]; serial_put(ser_a, obj_a);

    h_nvnCommandBufferBeginRecording(&cb);
    size_t used0 = h_nvnCommandBufferGetCommandMemoryUsed(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)pa, 3);
    size_t used1 = h_nvnCommandBufferGetCommandMemoryUsed(&cb);
    NVNcommandHandle h_a = h_nvnCommandBufferEndRecording(&cb);
    CHECK(used1 - used0 == 24, "OP_BIND_PROGRAM keeps its 24-byte command-memory footprint");

    unmap_pages(pa, page);
    for (int open_mode = 0; open_mode < 2; open_mode++) {
        nq_job *j = flatten_handle(h_a, open_mode);
        uint64_t got[4] = {0};
        unsigned n = collect_bound_serials(j, got, 4);
        CHECK(n == 1 && got[0] == ser_a, open_mode ? "streamed submit reads host program copy after guest page is unmapped" : "non-streamed submit reads host program copy after guest page is unmapped");
        free_job_and_nodes(j);
    }
    { prog_t rel = {.serial = ser_a}; pthread_mutex_lock(&g_sub_mu); mtl_prog_release(&rel); pthread_mutex_unlock(&g_sub_mu); }

    // 2. Same guest address reused for a newer program before submit (both across handles and inside one recording)
    prog_t *reused = alloc_pages(page);
    NvProg *obj_1 = [NvProg new], *obj_2 = [NvProg new];
    memset(reused, 0, sizeof *reused);
    reused->magic = MAGIC('P', 'R', 'O', 'G'); reused->nstage = 1; reused->serial = nvn_new_serial();
    uint64_t ser_1 = reused->serial; serial_put(ser_1, obj_1);

    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)reused, 3);
    NVNcommandHandle h_first = h_nvnCommandBufferEndRecording(&cb);

    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)reused, 3);
    // Overwrite the exact same guest NVNprogram struct with a second program before finishing this recording
    reused->serial = nvn_new_serial();
    uint64_t ser_2 = reused->serial; serial_put(ser_2, obj_2);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)reused, 3);
    NVNcommandHandle h_both = h_nvnCommandBufferEndRecording(&cb);

    unmap_pages(reused, page);
    nq_job *j1 = flatten_handle(h_first, 1);
    uint64_t got1[2] = {0};
    CHECK(collect_bound_serials(j1, got1, 2) == 1 && got1[0] == ser_1, "earlier recording keeps original program after same address is reused");
    free_job_and_nodes(j1);

    nq_job *j2 = flatten_handle(h_both, 1);
    uint64_t got2[4] = {0};
    CHECK(collect_bound_serials(j2, got2, 4) == 2 && got2[0] == ser_1 && got2[1] == ser_2,
          "one recording binding two programs at the same guest address keeps both distinct serials");
    free_job_and_nodes(j2);
    { prog_t r1 = {.serial = ser_1}, r2 = {.serial = ser_2}; pthread_mutex_lock(&g_sub_mu); mtl_prog_release(&r1); mtl_prog_release(&r2); pthread_mutex_unlock(&g_sub_mu); }

    // 3. More than 4,096 distinct programs bound before submit: zero cache eviction
    enum { MANY = 5000 };
    size_t many_bytes = ((size_t)MANY * sizeof(prog_t) + page - 1) & ~(page - 1);
    prog_t *many = alloc_pages(many_bytes);
    uint64_t *many_ser = calloc(MANY, sizeof *many_ser);
    NvProg *shared_obj = [NvProg new];
    h_nvnCommandBufferBeginRecording(&cb);
    for (unsigned i = 0; i < MANY; i++) {
        memset(&many[i], 0, sizeof many[i]);
        many[i].magic = MAGIC('P', 'R', 'O', 'G'); many[i].nstage = 1; many[i].serial = nvn_new_serial();
        many_ser[i] = many[i].serial;
        serial_put(many_ser[i], shared_obj);
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)&many[i], 3);
    }
    NVNcommandHandle h_many = h_nvnCommandBufferEndRecording(&cb);
    unmap_pages(many, many_bytes);
    nq_job *jm = flatten_handle(h_many, 1);
    uint64_t *got_many = calloc(MANY, sizeof *got_many);
    unsigned n_many = collect_bound_serials(jm, got_many, MANY);
    int all_match = (n_many == MANY);
    for (unsigned i = 0; i < MANY && all_match; i++) if (got_many[i] != many_ser[i]) all_match = 0;
    CHECK(all_match, "5,000 distinct programs bound before submit all preserve exact identity with zero eviction");
    free_job_and_nodes(jm);
    pthread_mutex_lock(&g_sub_mu);
    for (unsigned i = 0; i < MANY; i++) { prog_t r = {.serial = many_ser[i]}; mtl_prog_release(&r); }
    pthread_mutex_unlock(&g_sub_mu);
    free(got_many); free(many_ser);

    // 4. Finalized + unmapped + freed control section before a delayed submit: reconstructs on demand and leaves zero g_by_serial leak
    uint8_t *ctl_page = alloc_pages(page);
    uint8_t *code_page = alloc_pages(page);
    memset(ctl_page, 0, page); memset(code_page, 0x5a, page);
    uint32_t magic = 0x98761234u, ver = 0xc9u, code_len = 128u;
    memcpy(ctl_page + 0x00, &magic, 4);
    memcpy(ctl_page + 0x04, &ver, 4);
    memcpy(ctl_page + 0x44, &code_len, 4);
    // Register code_page in g_big without calling mtl_init (CPU-only test) so SetShaders takes the mapped fast path without copying sd.control
    g_big[g_nbig++] = (big_pool){.lo = (uint64_t)(uintptr_t)code_page, .hi = (uint64_t)(uintptr_t)code_page + page};

    prog_t *pf = alloc_pages(page);
    CHECK(h_nvnProgramInitialize((NVNprogram *)pf, NULL), "SetShaders program initializes");
    NVNshaderData sd = {.data = (uint64_t)(uintptr_t)code_page, .control = ctl_page};
    CHECK(h_nvnProgramSetShaders((NVNprogram *)pf, 1, &sd), "SetShaders populates keys, code length and host descriptor");
    uint64_t ser_f = pf->serial;
    uint8_t key_bytes[8] = {0};
    CHECK(prog_key(pf, 0, key_bytes), "SetShaders computed stage 0 shader key");
    char hx[17]; for (int i = 0; i < 8; i++) snprintf(hx + 2 * i, 3, "%02x", key_bytes[i]);

    // Seed g_shmap and g_shcache with a synthetic NvShader for this key so prog_get reconstructs without a Metal device
    NSMutableDictionary *shmap = [NSMutableDictionary dictionaryWithDictionary:g_shmap ?: @{}];
    shmap[@(hx)] = @"vertex";
    g_shmap = shmap;
    if (!g_shcache) g_shcache = [NSMutableDictionary dictionary];
    NvShader *fake_vs = [NvShader new]; fake_vs->stage = 0;
    NSString *ck = shcache_key([@(hx) stringByAppendingString:@"_b"], 0, atomic_load(&g_depth_zero));
    g_shcache[ck] = fake_vs;

    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)pf, 3);
    NVNcommandHandle h_fin = h_nvnCommandBufferEndRecording(&cb);

    h_nvnProgramFinalize((NVNprogram *)pf);
    CHECK(serial_get(ser_f) == nil, "finalizing an unsubmitted program releases g_by_serial immediately (no timer)");
    unmap_pages(pf, page);
    unmap_pages(ctl_page, page);

    for (int rep = 0; rep < 2; rep++) {
        nq_job *jf = flatten_handle(h_fin, 1);
        const prog_t *snap = (const prog_t *)jf->owned->data;
        CHECK(snap && snap->serial == ser_f && prog_code_len(snap, 0) == code_len,
              "prog_code_len reads saved length after guest program and control pages are unmapped");
        pthread_mutex_lock(&g_sub_mu);
        NvProg *rebuilt = prog_get(snap);
        CHECK(rebuilt != nil && rebuilt->sh[0] == fake_vs && serial_get(ser_f) == rebuilt,
              "delayed submit after finalize reconstructs NvProg from host descriptor and keys");
        pthread_mutex_unlock(&g_sub_mu);
        free_job_and_nodes(jf);
        CHECK(serial_get(ser_f) == nil, "dropping the delayed submit's last pin removes the rebuilt g_by_serial entry");
    }
    g_nbig--;
    unmap_pages(code_page, page);

    // 5. Multi-threaded stress on own_prog_record lock-free cache and slab allocation
    enum { NTHR = 4, NCONC = 600 };
    prog_t *conc = calloc(NCONC, sizeof *conc);
    for (unsigned i = 0; i < NCONC; i++) {
        conc[i].magic = MAGIC('P', 'R', 'O', 'G'); conc[i].nstage = 1; conc[i].serial = nvn_new_serial();
    }
    pthread_t thrs[NTHR]; thr_arg args[NTHR];
    for (int t = 0; t < NTHR; t++) { args[t] = (thr_arg){conc, NCONC, 0}; pthread_create(&thrs[t], NULL, concurrent_record_worker, &args[t]); }
    int conc_ok = 1;
    for (int t = 0; t < NTHR; t++) { pthread_join(thrs[t], NULL); conc_ok &= args[t].ok; }
    CHECK(conc_ok, "concurrent own_prog_record across threads preserves exact immutable descriptors");
    free(conc);

    // Padding in a guest program is irrelevant to descriptor identity.
    prog_t empty = {.magic = MAGIC('P', 'R', 'O', 'G')}, padded = empty;
    size_t padding = offsetof(prog_t, depth) + sizeof padded.depth;
    memset((unsigned char *)&padded + padding, 0xa5, offsetof(prog_t, sd) - padding);
    CHECK(own_prog_record(&empty) == own_prog_record(&padded), "empty program descriptors ignore guest padding");

    h_nvnCommandBufferFinalize(&cb);
    printf("t_prog_bind_identity: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
