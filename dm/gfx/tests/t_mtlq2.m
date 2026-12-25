// Unit tests for DM_NVN_MTLQ2 cross-queue correctness, qf[2] tracking,
// out-of-order rc_gpu_fence completion, g_rp_wrote_buf save/restore,
// SUB_MERGE=1 preservation on Q0 + deferred RO_NOTE, compact op classification,
// Q1->Q0 full-barrier enforcement, rec_publish() in mtl_q2_wait_q0,
// and the CPU side of the other queue's work a completed fence waited for.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#define P(name) ((NVNT_##name)nvn_lookup(#name))

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, fails;
#define CHECK(c, label) do { int ok = !!(c); checks++; fails += !ok; printf("%s: %s\n", ok ? "PASS" : "FAIL", label); fflush(stdout); } while (0)

// Helper: install synthetic fence queue assignments & completion state for unit tests.
static void synth_reset(uint64_t top, uint64_t done_all, uint64_t q0_done, uint64_t q1_done) {
    atomic_store(&g_fence, top);
    atomic_store(&g_done, done_all);
    atomic_store(&g_fb_done, done_all);
    atomic_store(&g_qdone[0], q0_done);
    atomic_store(&g_qdone[1], q1_done);
    atomic_store(&g_rc_complete, done_all);
    atomic_store(&g_rc_qcomplete[0], q0_done);
    atomic_store(&g_rc_qcomplete[1], q1_done);
    atomic_store(&g_rx_need_fence, 0);
    memset((void *)g_fmq, 0, sizeof g_fmq);
    memset((void *)g_fdone, 0, sizeof g_fdone);
    memset((void *)g_fb_fdone, 0, sizeof g_fb_fdone);
}
static void synth_set_mq(uint64_t f, uint8_t mq) {
    atomic_store_explicit(&g_fmq[f % POST_RING], mq, memory_order_release);
}

// A shared event's value never goes down (Metal ignores a lower one), so an event raised to a synthetic fence would pass every later wait for the real fences below it, and the
// feedback of the work behind such a wait would race the test's own bookkeeping: go on with new events
static void synth_events(uint64_t f) {
    static NSMutableArray *old; if (!old) old = [NSMutableArray array];
    for (int q = 0; q < 2; q++) { [old addObject:g_evq[q]]; g_evq[q] = [g_dev newSharedEvent]; g_evq[q].signaledValue = f; }
}

static void *delayed_q0_complete(void *arg) {
    uint64_t target = (uint64_t)(uintptr_t)arg;
    usleep(30000);
    atomic_store_explicit(&g_qdone[0], target, memory_order_release);
    if (g_evq[0] && g_evq[0].signaledValue < target) g_evq[0].signaledValue = target;
    pthread_mutex_lock(&g_done_mu);
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_done_mu);
    return NULL;
}

static void test_qf2_and_sync(void) {
    printf("=== test_qf2_and_sync ===\n");
    uint64_t saved_f = atomic_load(&g_fence);
    uint64_t base = saved_f + 100;
    uint64_t f_q0 = base + 10;
    uint64_t f_q1 = base + 12;
    synth_reset(f_q1, base, base, f_q1);
    synth_set_mq(f_q0, 0);
    synth_set_mq(f_q1, 1);

    // 1. nvn_queue_fence with empty tail preserves qf[0] when unfinished
    queue_t q_pub = {.serial = 9001};
    pthread_mutex_lock(&nq_mu);
    nq_queue *q = nq_get(&q_pub);
    q->tail = NULL;
    q->physical = f_q1;
    q->lmq = 1;
    q->qf[0] = f_q0;
    q->qf[1] = f_q1;
    q->q2_need[0] = q->q2_need[1] = 0;
    pthread_mutex_unlock(&nq_mu);

    sync_t s = {0};
    nvn_queue_fence(&q_pub, &s);
    uint64_t eqf[2] = {0, 0};
    pthread_mutex_lock(&nq_mu);
    int enc = nq_sync_encoded2(&s, eqf);
    pthread_mutex_unlock(&nq_mu);
    CHECK(enc && s.fenced == 3 && eqf[0] == f_q0 && eqf[1] == f_q1, "nvn_queue_fence(empty tail) wraps unfinished qf[0] in receipt");
    CHECK(nvn_sync_wait(&s, 0) == 0, "nvn_sync_wait polls false while qf[0] on Q0 is unfinished");

    // 2. nvn_sync_gpu_point folds max(fence, qf[0], qf[1]) and handles fenced==2
    uint64_t serial = 0; int from_nvn = 0;
    CHECK(nvn_sync_gpu_point(&s, &serial, &from_nvn) == 1 && from_nvn == 1 && serial == f_q1, "nvn_sync_gpu_point returns max(qf) when q1 > q0");

    nq_receipt *r_swap = nq_new();
    r_swap->published = 1; r_swap->fence = f_q0; r_swap->qf[0] = f_q0; r_swap->qf[1] = f_q1;
    sync_t s2 = {0}; s2.magic = MAGIC('S', 'Y', 'N', 'C');
    pthread_mutex_lock(&nq_mu); nq_set_sync(&s2, r_swap); nq_put(r_swap); pthread_mutex_unlock(&nq_mu);
    serial = 0;
    CHECK(nvn_sync_gpu_point(&s2, &serial, &from_nvn) == 1 && serial == f_q1, "nvn_sync_gpu_point returns max(qf) when qf[1] > fence");
    nvn_sync_release(&s2);

    sync_t s_acq = {0}; s_acq.magic = MAGIC('S', 'Y', 'N', 'C');
    nvn_sync_set_acq_fence(&s_acq, f_q1);
    serial = 0;
    CHECK(nvn_sync_gpu_point(&s_acq, &serial, &from_nvn) == 1 && from_nvn == 1 && serial == f_q1, "nvn_sync_gpu_point handles fenced==2");
    nvn_sync_release(&s_acq);

    // 3. nvn_queue_present_gpu_ready and nvn_queue_present_gpu_wait_timeout check qf[2]
    nq_receipt *pr = nq_new();
    pr->published = 1; pr->fence = f_q1; pr->qf[0] = f_q0; pr->qf[1] = f_q1;
    uint64_t ticket = (uint64_t)(uintptr_t)pr;
    CHECK(nvn_queue_present_gpu_ready(ticket, 0) == 0, "nvn_queue_present_gpu_ready is false while qf[0] is unfinished");
    CHECK(nvn_queue_present_gpu_wait_timeout(ticket, 5000000ull, 0) == 0, "nvn_queue_present_gpu_wait_timeout times out while qf[0] is unfinished");

    // 4. nvn_queue_wait_range & nq_writes_prune_locked respect qf[2]
    nq_receipt *wr = nq_new();
    wr->published = 1; wr->fence = f_q1; wr->qf[0] = f_q0; wr->qf[1] = f_q1;
    uint64_t test_addr = 0x10000000ull;
    pthread_mutex_lock(&nq_mu);
    nq_writes_cap = nq_writes_cap ? nq_writes_cap : 32;
    if (!nq_writes) nq_writes = calloc(nq_writes_cap, sizeof *nq_writes);
    wr->refs++;
    nq_writes[nq_writes_len++] = (nq_write){test_addr, test_addr + 64, wr};
    atomic_store_explicit(&nq_writes_n, nq_writes_len, memory_order_release);
    nq_writes_prune_locked(base);
    unsigned len_before = nq_writes_len;
    pthread_mutex_unlock(&nq_mu);
    CHECK(len_before >= 1, "nq_writes_prune_locked retains receipt while qf[0] > done");

    // Spawn helper to complete Q0 fence after 30 ms and confirm wait_range actually waits for it
    pthread_t th;
    pthread_create(&th, NULL, delayed_q0_complete, (void *)(uintptr_t)f_q0);
    uint64_t t0 = now_ns();
    nvn_queue_wait_range(test_addr, test_addr + 64);
    uint64_t dt_ms = (now_ns() - t0) / 1000000ull;
    pthread_join(th, NULL);
    CHECK(dt_ms >= 15 && mtl_fence_done(f_q0), "nvn_queue_wait_range waits for unfinished qf[0] on Q0");

    // Now that f_q0 is done, present_gpu_ready, present_gpu_wait_timeout, and sync_wait succeed
    CHECK(nvn_queue_present_gpu_ready(ticket, 0) == 1, "nvn_queue_present_gpu_ready succeeds after qf[0] completes");
    CHECK(nvn_queue_present_gpu_wait_timeout(ticket, 5000000ull, 0) == 1, "nvn_queue_present_gpu_wait_timeout succeeds after qf[0] completes");
    CHECK(nvn_sync_wait(&s, 0) == 1, "nvn_sync_wait succeeds after qf[0] completes");
    nvn_sync_release(&s);
    nq_put(pr);
    nq_put(wr);

    // Fast path: nvn_queue_fence with empty tail and already-done qf[0] uses scalar fenced=1
    sync_t s_fast = {0};
    nvn_queue_fence(&q_pub, &s_fast);
    CHECK(s_fast.fenced == 1 && s_fast.fence == f_q1, "nvn_queue_fence(empty tail) uses scalar path when other queue is done");
    nvn_sync_release(&s_fast);

    // Test (d): NQ_PRESENT with done Q0 + in-flight Q1 w1 retains qf[1] on receipt
    uint64_t f_p0 = f_q1 + 1, f_p1 = f_q1 + 2;
    synth_reset(f_p1, f_q1, f_p0, f_q1);
    synth_set_mq(f_p0, 0);
    synth_set_mq(f_p1, 1);
    pthread_mutex_lock(&nq_mu);
    q->physical = f_p0;
    q->qf[0] = f_p0;
    q->qf[1] = f_p1;
    q->q2_need[0] = q->q2_need[1] = 0;
    nq_receipt *pres_r = nq_new();
    // Simulate NQ_PRESENT retaining q->qf[1] (not zeroing it) before publishing j->receipt
    nq_publish_q(pres_r, q);
    pthread_mutex_unlock(&nq_mu);
    uint64_t pres_tk = (uint64_t)(uintptr_t)pres_r;
    CHECK(pres_r->qf[1] == f_p1 && nvn_queue_present_gpu_ready(pres_tk, 0) == 0,
          "NQ_PRESENT with done Q0 + in-flight Q1 keeps qf[1] and reports gpu_ready==0");
    atomic_store_explicit(&g_qdone[1], f_p1, memory_order_release);
    CHECK(nvn_queue_present_gpu_ready(pres_tk, 0) == 1,
          "NQ_PRESENT receipt reports gpu_ready==1 once Q1 completes");
    nq_put(pres_r);

    // Clean up nq_writes and restore real fence state
    pthread_mutex_lock(&nq_mu);
    nq_writes_prune_locked(f_p1);
    pthread_mutex_unlock(&nq_mu);
    synth_reset(saved_f, saved_f, saved_f, saved_f);
    synth_events(saved_f);
}

static void test_rc_gpu_fence_ooo(void) {
    printf("=== test_rc_gpu_fence_ooo ===\n");
    rc_forget();
    uint64_t saved_f = atomic_load(&g_fence);
    uint64_t base = saved_f + 100;
    uint64_t f_q0 = base + 1;
    uint64_t f_q1 = base + 2;
    synth_reset(f_q1, base, base, base);
    synth_set_mq(f_q0, 0);
    synth_set_mq(f_q1, 1);

    uint64_t dummy_word = 0x12345678ull;
    uint64_t addr = (uint64_t)(uintptr_t)&dummy_word;
    rc_report *r = rc_ensure(addr);
    r->gpu_domain = 1;
    r->reported = 0;

    rc_gpu_write(0, 0);
    rc_commit(f_q0);
    rc_gpu_write(0, 0);
    rc_commit(f_q1);

    // Q1 finishes out-of-order BEFORE Q0
    atomic_store_explicit(&g_rc_qcomplete[1], f_q1, memory_order_release);
    CHECK(rc_gpu_unknown(r) == 1, "rc_gpu_unknown stays unknown when Q1 finishes ahead of Q0");

    // Now Q0 finishes
    atomic_store_explicit(&g_rc_qcomplete[0], f_q0, memory_order_release);
    CHECK(rc_gpu_unknown(r) == 0, "rc_gpu_unknown clears once both Q0 and Q1 writers finish");
    rc_forget();
    synth_reset(saved_f, saved_f, saved_f, saved_f);
}

static void test_compact_ops_and_chain(void) {
    printf("=== test_compact_ops_and_chain ===\n");
    // Test (a): compact OPC_BARRIER + OPC_DRAW_IDX + OP_DISPATCH classification in nq_flatten
    NVNdevice dev = {0}; NVNmemoryPool pool = {0}; NVNcommandBuffer cb = {0};
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    P(nvnDeviceInitialize)(&dev, &db);
    void *mem = NULL;
    if (posix_memalign(&mem, 4096, 65536) != 0 || !mem) abort();
    memset(mem, 0, 65536);
    NVNmemoryPoolBuilder pb = {0};
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, 65536);
    P(nvnMemoryPoolInitialize)(&pool, &pb);
    P(nvnCommandBufferInitialize)(&cb, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, (uint8_t *)mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferDrawElements)(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, 3, (NVNbufferAddress)(uintptr_t)mem);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferDispatchCompute)(&cb, 1, 1, 1);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_INDIRECT_DATA_BIT);
    NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&cb);

    nq_job *j = calloc(1, sizeof *j);
    j->receipt = nq_new();
    nq_flatten(j, (const uint8_t *)(uintptr_t)h);
    nq_node *n = j->staged_first;
    CHECK(n != NULL && n->kind == NQ_COMMANDS, "nq_flatten produced NQ_COMMANDS node for compact draw+barrier+dispatch");
    CHECK(n && (n->cls_any & (1u << NQC_RENDER)) && (n->cls_any & (1u << NQC_COMPUTE)),
          "compact OPC_DRAW_IDX + OP_DISPATCH sets both NQC_RENDER and NQC_COMPUTE");
    CHECK(n && n->bar_any == 1 && n->bar_tail == 1,
          "compact OPC_BARRIER sets bar_any=1 and trailing bar_tail=1");
    CHECK(nq_op_class(OP_DLSS) == NQC_RENDER, "OP_DLSS is classified as NQC_RENDER (never routes to Q1)");
    CHECK(nq_op_class(OP_TF_STATE) == NQC_RENDER, "OP_TF_STATE is classified as NQC_RENDER (never routes to Q1)");
    CHECK(nq_op_class(OP_COPY_STRIDE) == NQC_NONE && !nq_op_works(OP_COPY_STRIDE),
          "legacy state-only OP_COPY_STRIDE is NQC_NONE and not GPU-producing");
    CHECK(nq_op_class(OP_UPDATE_UB) == NQC_NONE && nq_op_works(OP_UPDATE_UB),
          "OP_UPDATE_UB is tracked as GPU-producing without changing queue-routing class");

    // Verify OP_UPDATE_UB + OP_BARRIER sets worked=1 and bar_tail=1 while keeping cls_any=0
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, (uint8_t *)mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    uint32_t ub_val = 0x12345678u;
    P(nvnCommandBufferUpdateUniformBuffer)(&cb, (NVNbufferAddress)(uintptr_t)mem, 4, 0, 4, &ub_val);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    NVNcommandHandle h_ub = P(nvnCommandBufferEndRecording)(&cb);
    nq_job *j_ub = calloc(1, sizeof *j_ub);
    j_ub->receipt = nq_new();
    nq_flatten(j_ub, (const uint8_t *)(uintptr_t)h_ub);
    nq_node *n_ub = j_ub->staged_first;
    CHECK(n_ub && n_ub->cls_any == 0 && n_ub->worked == 1 && n_ub->bar_any == 1 && n_ub->bar_tail == 1,
          "OP_UPDATE_UB + OP_BARRIER sets worked=1 and bar_tail=1 while leaving cls_any=0");
    if (n_ub) {
        if (n_ub->wreceipt) { nq_publish(n_ub->wreceipt, 0); nq_put(n_ub->wreceipt); }
        free(n_ub->bytes); free(n_ub);
    }
    for (unsigned wi = 0; wi < j_ub->nwrites; wi++) nq_put(j_ub->writes[wi].r);
    free(j_ub->writes);
    nq_put(j_ub->receipt); free(j_ub);

    // Verify Q2S_CHAIN increments when chaining from Q1 -> Q0
    uint64_t chain_before = atomic_load(&g_q2_stat[Q2S_CHAIN]);
    uint64_t zero_need[2] = {0, 0};
    mtl_sub_begin();
    mtl_q2_chain(1u << 1);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_CHAIN]) == chain_before + 1, "Q2S_CHAIN increments on Q1->Q0 chain");

    if (n) { free(n->bytes); free(n); }
    nq_put(j->receipt); free(j);
    P(nvnCommandBufferFinalize)(&cb);
    P(nvnMemoryPoolFinalize)(&pool);
    P(nvnDeviceFinalize)(&dev);
    free(mem);
}

static void test_q1_state_and_sub_merge_and_wait_publish(void) {
    printf("=== test_q1_state_and_sub_merge_and_wait_publish ===\n");
    // Drain prior real submissions (e.g. test_compact_ops_and_chain) before resetting synthetic state
    if (rec_on()) rec_drain();
    mtl_finish_gpu();
    uint64_t real_f = atomic_load(&g_fence);
    if (real_f) mtl_wait_at(real_f, UINT64_MAX, WS_ALLOC);
    synth_reset(real_f, real_f, real_f, real_f);
    if (g_evq[0]) g_evq[0].signaledValue = real_f;
    if (g_evq[1]) g_evq[1].signaledValue = real_f;
    g_q2_waited[0] = g_q2_waited[1] = 0;

    // 1. g_rp_wrote_buf and g_rpw save/restore across a real Q1 compute submission
    g_cur_serial = 100;
    g_m0_serial = 100;
    g_m0_rel = 1;
    g_m0_gb = NVN_BARRIER_ORDER_PRIMITIVES_BIT;
    g_m0_wb = 1;
    rpw_clear();
    rpw_add((void *)(uintptr_t)0x1234);
    mtl_sub_begin();
    id<MTL4ComputeCommandEncoder> ce = [g_cb computeCommandEncoder];
    m4_end(ce);
    CHECK(g_rp_wrote_buf == 0 && g_rpw_n == 0 && g_rpw_all == 0, "m4_end cleared g_rp_wrote_buf and g_rpw inside Q1 piece");
    uint64_t zero_need[2] = {0, 0};
    mtl_sub_route(1, zero_need);
    uint64_t f_q1 = mtl_sub_commit();
    CHECK(f_q1 > 0 && mtl_sub_mq() == 1, "submission routed to Q1");
    CHECK(g_last_end_relaxed == 1 && g_game_barrier == NVN_BARRIER_ORDER_PRIMITIVES_BIT && g_rp_wrote_buf == 1 && g_rpw_all == 1,
          "Q1 piece restored g_last_end_relaxed, g_game_barrier, g_rp_wrote_buf, and marked g_rpw_all");

    // Test (c): Q0 relaxed draw -> Q1 compute + handoff -> Q0 draw forces g_last_end_relaxed == 0
    rpw_clear();
    mtl_q2_force_full_barrier();
    mtl_sub_begin();
    CHECK(g_last_end_relaxed == 0, "Q1->Q0 handoff forces g_last_end_relaxed==0 (full barrier, not skipped)");
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(g_rpw_all == 0, "Q0 commit does not set g_rpw_all");

    // 2. mtl_q2_wait_q0 publishes RO_Q2_WAIT + RO_NOTE even when deduplicated
    mtl_finish_gpu();
    uint64_t f_cur = atomic_load(&g_fence);
    uint64_t fake_q1 = f_cur + 1;
    atomic_store_explicit(&g_fmq[fake_q1 % POST_RING], 1, memory_order_release);
    atomic_store(&g_fence, fake_q1);
    uint64_t seq0 = g_q2_wait_seq;
    mtl_q2_wait_q0(fake_q1);
    if (rec_on()) CHECK(g_q2_wait_seq == seq0 + 1, "mtl_q2_wait_q0 incremented g_q2_wait_seq on first call");
    // Second call with same fence is deduplicated by q2_wait_claim but MUST still emit RO_NOTE + rec_publish()
    mtl_q2_wait_q0(fake_q1);
    if (rec_on()) CHECK(g_q2_wait_seq == seq0 + 2, "mtl_q2_wait_q0 still emits RO_NOTE when wait is deduplicated");
    if (rec_on() && g_rb_started) {
        rec_note_wait(&g_q2_wait_cmt, g_q2_wait_seq);
        CHECK(atomic_load(&g_q2_wait_cmt) >= g_q2_wait_seq, "mtl_q2_wait_q0 called rec_publish() and encode thread reached RO_NOTE");
    }
    // Cleanly complete fake_q1 BEFORE mtl_finish_gpu() and reset g_q2_waited[0]
    q2_ev_raise(1, fake_q1);
    atomic_store_explicit(&g_fdone[fake_q1 % POST_RING], fake_q1, memory_order_release);
    synth_reset(fake_q1, fake_q1, fake_q1, fake_q1);
    g_q2_waited[0] = 0;
    mtl_finish_gpu();

    // 3. Test (b) + SUB_MERGE=1 preservation on Q0 (both on arm and off arm)
    if (rec_on() && rx_merge_on()) {
        // Held Q0 SUB_MERGE=1 (F0) + Q1 wait_v=0 (F1) must keep g_sub_cmt < F0 until flushed
        atomic_store(&g_rx_busy_hold, 4);
        mtl_sub_begin();
        mtl_sub_route(0, zero_need);
        uint64_t f0 = mtl_sub_commit();
        mtl_sub_alloc_q(1);
        mtl_sub_begin();
        mtl_sub_route(1, zero_need);
        uint64_t f1 = mtl_sub_commit();
        // Wait until the encode thread finishes processing RO_COMMIT(f0) + RO_Q2_COMMIT(f1) + RO_NOTE(f1) while f0 stays held
        for (int w = 0; w < 2000; w++) {
            pthread_mutex_lock(&g_rb_mu);
            int empty = !g_rb_head && !g_rb_busy;
            pthread_mutex_unlock(&g_rb_mu);
            if (empty && atomic_load(&g_rx_held)) break;
            usleep(5);
        }
        CHECK(atomic_load(&g_rx_held) == 1 && atomic_load(&g_sub_cmt) < f0, "held Q0 (F0) + Q1 wait_v=0 (F1) keeps g_sub_cmt < F0 until flush");
        // sub_commit_wait must wake the held Q0 batch via rec_wake_for_fence even while g_rx_busy_hold > 0
        sub_commit_wait(f1);
        atomic_store(&g_rx_busy_hold, 0);
        CHECK(atomic_load(&g_sub_cmt) >= f1, "sub_commit_wait wakes held Q0 batch and advances g_sub_cmt >= F1");

        // Verify Q0 merging in on arm (wait for encode thread to hold the burst before dropping busy_hold/draining)
        atomic_store(&g_rx_busy_hold, 4);
        uint64_t merged_before = g_rx_merged;
        for (int i = 0; i < 3; i++) {
            mtl_sub_begin();
            mtl_sub_route(0, zero_need);
            mtl_sub_commit();
        }
        for (int w = 0; w < 2000; w++) {
            pthread_mutex_lock(&g_rb_mu);
            int empty = !g_rb_head && !g_rb_busy;
            pthread_mutex_unlock(&g_rb_mu);
            if (empty && atomic_load(&g_rx_held)) break;
            usleep(5);
        }
        atomic_store(&g_rx_busy_hold, 0);
        rec_drain();
        CHECK(g_rx_merged > merged_before, "SUB_MERGE=1 merges Q0 submissions in DM_NVN_MTLQ2=on arm");

        // Verify Q0 merging in off arm (g_q2_mode = 0 while g_q4b exists)
        int saved_mode = g_q2_mode;
        g_q2_mode = 0;
        atomic_store(&g_rx_busy_hold, 4);
        merged_before = g_rx_merged;
        for (int i = 0; i < 3; i++) {
            mtl_sub_begin();
            mtl_sub_route(0, zero_need);
            mtl_sub_commit();
        }
        for (int w = 0; w < 2000; w++) {
            pthread_mutex_lock(&g_rb_mu);
            int empty = !g_rb_head && !g_rb_busy;
            pthread_mutex_unlock(&g_rb_mu);
            if (empty && atomic_load(&g_rx_held)) break;
            usleep(5);
        }
        atomic_store(&g_rx_busy_hold, 0);
        rec_drain();
        g_q2_mode = saved_mode;
        CHECK(g_rx_merged > merged_before, "SUB_MERGE=1 merges Q0 submissions in DM_NVN_MTLQ2=ab off arm");
    }
    mtl_finish_gpu();
}

static void test_guard1a_up_flush_cpu_path(void) {
    printf("=== test_guard1a_up_flush_cpu_path ===\n");
    uint64_t real_f = atomic_load(&g_fence);
    synth_reset(real_f, real_f, real_f, real_f);
    if (g_evq[0]) g_evq[0].signaledValue = real_f;
    if (g_evq[1]) g_evq[1].signaledValue = real_f;
    g_q2_waited[0] = g_q2_waited[1] = 0;
    mtl_finish_gpu();

    // Synthesize an unfinished Q1 fence while g_up_gpu_read == 0 (CPU-path re-upload)
    uint64_t f_q1 = atomic_load(&g_fence) + 1;
    atomic_store_explicit(&g_fmq[f_q1 % POST_RING], 1, memory_order_release);
    atomic_store(&g_fence, f_q1);
    atomic_store_explicit(&g_q2_sig[1], f_q1, memory_order_release);

    // 1. Fresh texture allocation (g_up_gpu_read == 0 && g_up_reuse == 0) must NOT stall Q0 on Q1
    g_up_gpu_read = 0; g_up_reuse = 0;
    uint64_t upw0 = atomic_load(&g_q2_stat[Q2S_UPWAIT]);
    uint64_t q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    up_begin();
    up_flush();
    CHECK(atomic_load(&g_q2_stat[Q2S_UPWAIT]) == upw0 && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0,
          "Guard #1a: fresh upload (g_up_gpu_read==0 && g_up_reuse==0) does not stall Q0 on Q1");

    // 2. CPU-path texture reuse (g_up_gpu_read == 0 && g_up_reuse == 1) MUST wait on Q1 and clear g_up_reuse
    g_up_gpu_read = 0; g_up_reuse = 1;
    up_begin();
    up_flush();
    CHECK(atomic_load(&g_q2_stat[Q2S_UPWAIT]) == upw0 + 1 && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1 && g_up_reuse == 0,
          "Guard #1a: reused upload (g_up_reuse==1) waits on Q1 even when g_up_gpu_read==0");

    // Release synthetic Q1 fence so the flushed upload CB completes cleanly
    q2_ev_raise(1, f_q1);
    atomic_store_explicit(&g_fdone[f_q1 % POST_RING], f_q1, memory_order_release);
    synth_reset(f_q1, f_q1, f_q1, f_q1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    g_q2_upl_dirty = 0;
    mtl_finish_gpu();
}

static void test_guard1b_fast_freed_event_write(void) {
    printf("=== test_guard1b_fast_freed_event_write ===\n");
    g_q2_upl_dirty = 0;
    mtl_finish_gpu();
    uint64_t zero_need[2] = {0, 0};

    // Run a real Q1 piece so g_q2_sig[1] holds a real completed Q1 fence
    mtl_sub_begin();
    mtl_sub_route(1, zero_need);
    uint64_t f_q1 = mtl_sub_commit();
    mtl_finish_gpu();
    CHECK(f_q1 > 0 && mtl_sub_mq() == 1 && mtl_q2_last(1) >= f_q1, "Guard #1b setup: real Q1 piece committed");

    // Simulate Q1 signaling an event and nvn_queue_gpu_progress() freeing nq_event_write before Q0 reaches NQ_EVENT
    volatile uint32_t ev_word = 1;
    uint64_t qf[2] = {0, f_q1};
    pthread_mutex_lock(&nq_mu);
    nq_event_issued(&ev_word, f_q1, qf, 0, 1);
    pthread_mutex_unlock(&nq_mu);
    nvn_queue_gpu_progress();
    pthread_mutex_lock(&nq_mu);
    int freed = (nq_event_write_of(&ev_word) == NULL);
    pthread_mutex_unlock(&nq_mu);
    CHECK(freed, "Guard #1b setup: nvn_queue_gpu_progress freed landed nq_event_write");

    // Submit NQ_EVENT(ev_word==1) + NQ_COMMANDS(OP_END) on a queue whose prior Q0 CB ended relaxed (g_m0_rel==1)
    queue_t q_pub = {.serial = 9012};
    pthread_mutex_lock(&nq_mu);
    nq_queue *q = nq_get(&q_pub);
    q->q1_seen_q0 = 0;
    q->q1_handoff = 0;
    q->lmq = 0;
    q->qf[0] = q->qf[1] = 0;
    q->q2_need[0] = q->q2_need[1] = 0;
    pthread_mutex_unlock(&nq_mu);
    g_m0_serial = q_pub.serial;
    g_m0_rel = 1;

    uint8_t cmd[8];
    op_hdr end = {OP_END, 8};
    memcpy(cmd, &end, 8);
    nq_job *j = calloc(1, sizeof *j);
    j->receipt = nq_new();
    nq_node *ne = nq_append(j, NQ_EVENT);
    ne->event = &ev_word; ne->mode = 0; ne->value = 1;
    nq_node *nc = nq_append(j, NQ_COMMANDS);
    nq_bytes(nc, cmd, sizeof cmd);
    nc->closed = 1;
    pthread_once(&nq_once, nq_start);
    pthread_mutex_lock(&nq_mu);
    nq_publish_staged(j);
    if (q->last) q->last->next = j; else q->first = j;
    q->last = j;
    if (q->tail) nq_put(q->tail);
    q->tail = j->receipt; q->tail->refs++;
    pthread_cond_broadcast(&nq_cv);
    pthread_mutex_unlock(&nq_mu);

    nvn_queue_finish(&q_pub);
    pthread_mutex_lock(&nq_mu);
    uint64_t seen_q0 = q->q1_seen_q0;
    pthread_mutex_unlock(&nq_mu);
    CHECK(g_m0_rel == 0 && seen_q0 >= f_q1,
          "Guard #1b: fast-freed nq_event_write still forces full barrier (g_m0_rel==0) on Q0");
    mtl_finish_gpu();
}

static void test_guard2_ub_snap_um_overlay(void) {
    printf("=== test_guard2_ub_snap_um_overlay ===\n");
    mtl_finish_gpu();

    NVNdevice dev = {0}; NVNmemoryPool pool = {0};
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    P(nvnDeviceInitialize)(&dev, &db);
    void *mem = NULL;
    if (posix_memalign(&mem, 4096, 4096) != 0 || !mem) abort();
    memset(mem, 0x11, 4096);
    NVNmemoryPoolBuilder pb = {0};
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, 4096);
    P(nvnMemoryPoolInitialize)(&pool, &pb);
    uint64_t addr = (uint64_t)(uintptr_t)mem;
    void *mb = NULL; uint64_t mo = 0, direct_gpu = 0;
    CHECK(mtl_gpu_addr(addr, 64, &mb, &mo, &direct_gpu) != 0, "Guard #2 setup: pool buffer mapped");

    mtl_sub_begin();
    uint64_t saved_f = atomic_load(&g_fence);
    uint64_t f_q0 = saved_f + 1;
    synth_reset(f_q0, saved_f, saved_f, saved_f);
    synth_set_mq(f_q0, 0);

    uint8_t upd[16];
    memset(upd, 0xAA, sizeof upd);
    um_put(addr, addr + 16, upd, f_q0, saved_f);
    CHECK(um_page_live(addr, addr + 64, saved_f) == 1 && gw_live_in(g_gwx, GW_BITS, addr, addr + 64) == 0,
          "Guard #2 setup: page live only via g_um");

    __unsafe_unretained id<MTLBuffer> use_buf = nil;
    uint64_t snap_gpu = ub_snap(addr, 64, 64, direct_gpu, &use_buf);
    int got_snap = (snap_gpu != direct_gpu && use_buf != nil);
    int bytes_ok = 0;
    if (got_snap) {
        const uint8_t *p = (const uint8_t *)use_buf.contents + (snap_gpu - use_buf.gpuAddress);
        uint8_t expect[64];
        memset(expect, 0xAA, 16);
        memset(expect + 16, 0x11, 48);
        bytes_ok = (memcmp(p, expect, 64) == 0);
        // Mutating guest memory must not alter the immutable arena snapshot
        memset(mem, 0x55, 64);
        bytes_ok &= (memcmp(p, expect, 64) == 0);
    }
    CHECK(got_snap && bytes_ok, "Guard #2: ub_snap returns immutable arena snapshot with g_um overlay instead of direct");

    // OOO check: Q0 finishes f_q0 while g_done stays < f_q0 (lagging Q1); newer CPU write must NOT be overwritten by stale g_um
    atomic_store_explicit(&g_qdone[0], f_q0, memory_order_release);
    memset(mem, 0x77, 16);
    g_ubs_gen++;
    use_buf = nil;
    uint64_t snap2_gpu = ub_snap(addr, 64, 64, direct_gpu, &use_buf);
    int ooo_ok = 0;
    if (snap2_gpu != direct_gpu && use_buf != nil) {
        const uint8_t *p = (const uint8_t *)use_buf.contents + (snap2_gpu - use_buf.gpuAddress);
        uint8_t expect2[64];
        memset(expect2, 0x77, 16);
        memset(expect2 + 16, 0x55, 48);
        ooo_ok = (memcmp(p, expect2, 64) == 0);
    }
    CHECK(ooo_ok, "Guard #2: completed Q0 g_um entry does not overwrite newer CPU bytes while Q1 lags");

    // Same OOO check for ubp_get(): completed Q0 g_um entry must NOT clobber newer CPU bytes while Q1 lags behind g_done
    memset(mem, 0x88, 16);
    memset((uint8_t *)mem + 16, 0x33, 48);
    memset(g_ubpc, 0, sizeof g_ubpc);
    uint64_t ubp_gpu = 0; const uint8_t *ubp_cpu = NULL;
    int ubp_ok = ubp_get(addr, addr + 64, &ubp_gpu, &ubp_cpu);
    int ubp_bytes_ok = 0;
    if (ubp_ok && ubp_cpu) {
        ubc_wait(g_ubp_ready);
        uint8_t expect3[64];
        memset(expect3, 0x88, 16);
        memset(expect3 + 16, 0x33, 48);
        ubp_bytes_ok = (memcmp(ubp_cpu, expect3, 64) == 0);
    }
    CHECK(ubp_ok && ubp_bytes_ok, "Guard #2: ubp_get skips completed Q0 g_um overlay when Q1 lags behind g_done");

    // Restore real fence state and clean up
    synth_reset(saved_f, saved_f, saved_f, saved_f);
    uint64_t zero_need[2] = {0, 0};
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    mtl_finish_gpu();
    P(nvnMemoryPoolFinalize)(&pool);
    P(nvnDeviceFinalize)(&dev);
    free(mem);
}

static void test_symmetric_hazard_tracker(void) {
    printf("=== test_symmetric_hazard_tracker ===\n");
    mtl_finish_gpu();
    q2_haz_reset_all();

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];
    id<MTLTexture> view = [tex newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
    id<MTLTexture> tex2 = [g_dev newTextureWithDescriptor:td];
    id<MTLBuffer> scratch = [g_dev newBufferWithLength:256 options:MTLResourceStorageModePrivate];
    CHECK(tex != nil && view != nil && tex2 != nil && scratch != nil, "Hazard tracker setup: created test textures and scratch buffer");
    if (!tex || !view || !tex2 || !scratch) return;

    uint64_t zero_need[2] = {0, 0};
    // 1. Q0 writes tex -> stamps w[0] = f0
    mtl_sub_begin();
    q2_haz_note_write(tex);
    mtl_sub_route(0, zero_need);
    uint64_t f0 = mtl_sub_commit();
    CHECK(q2_haz_get_w(q2_haz_root(tex), 0) == f0, "Q0 commit stamps w[0] on written texture");

    // 2. Q0 write -> Q1 read (RAW): Q1 reading view unwraps to tex, waits on Q0, stamps r[1]
    mtl_finish_gpu();
    uint64_t f_base = atomic_load(&g_fence);
    uint64_t fake_f0 = f_base + 1;
    synth_reset(fake_f0, f_base, f_base, f_base);
    synth_set_mq(fake_f0, 0);
    q2_haz_stamp(q2_haz_root(tex), 0, 1, fake_f0);
    g_q2_waited[0] = g_q2_waited[1] = 0;

    uint64_t q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_haz_note_read(view);
    mtl_sub_route(1, zero_need);
    uint64_t f1 = mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1 && q2_haz_get_r(q2_haz_root(tex), 1) == f1,
          "RAW Q0->Q1: Q1 reading view of Q0-written texture waits on Q0 and stamps r[1]");

    atomic_store_explicit(&g_fdone[fake_f0 % POST_RING], fake_f0, memory_order_release);
    q2_ev_raise(0, fake_f0);
    mtl_finish_gpu();

    // 3. Q1 read -> Q0 write (WAR): Q0 writing tex raises g_q2_pre[1] and waits on Q1
    uint64_t f_base2 = atomic_load(&g_fence);
    uint64_t fake_f1 = f_base2 + 1;
    synth_reset(fake_f1, f_base2, f_base2, f_base2);
    synth_set_mq(fake_f1, 1);
    q2_haz_stamp(q2_haz_root(tex), 1, 0, fake_f1);
    g_q2_waited[0] = g_q2_waited[1] = 0;

    uint64_t q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_haz_note_write(tex);
    int pre_raised = (g_q2_pre[1] >= fake_f1);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(pre_raised && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "WAR Q1->Q0: Q0 writing Q1-read texture raises g_q2_pre[1] and waits on Q1");

    atomic_store_explicit(&g_fdone[fake_f1 % POST_RING], fake_f1, memory_order_release);
    q2_ev_raise(1, fake_f1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    mtl_finish_gpu();

    // 4. Q1 write -> Q0 read (RAW): Q1 stamps w[1], then Q0 reading view raises g_q2_pre[1] and waits on Q1
    mtl_sub_begin();
    q2_haz_note_write(tex);
    mtl_sub_route(1, zero_need);
    uint64_t fw1_real = mtl_sub_commit();
    CHECK(q2_haz_get_w(q2_haz_root(tex), 1) == fw1_real, "Q1 commit stamps w[1] on written texture");
    mtl_finish_gpu();

    uint64_t fb3 = atomic_load(&g_fence), fake_w1 = fb3 + 1;
    synth_reset(fake_w1, fb3, fb3, fb3);
    synth_set_mq(fake_w1, 1);
    q2_haz_stamp(q2_haz_root(tex), 1, 1, fake_w1);
    g_q2_waited[0] = g_q2_waited[1] = 0;

    q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_haz_note_read(view);
    int pre_raw = (g_q2_pre[1] >= fake_w1);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(pre_raw && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "RAW Q1->Q0: Q0 reading view of Q1-written texture raises g_q2_pre[1] and waits on Q1");
    atomic_store_explicit(&g_fdone[fake_w1 % POST_RING], fake_w1, memory_order_release);
    q2_ev_raise(1, fake_w1);
    mtl_finish_gpu();

    // 5. Q0 read -> Q1 write (WAR) and Q0 write -> Q1 write (WAW)
    uint64_t fb4 = atomic_load(&g_fence), fake_r0 = fb4 + 1;
    synth_reset(fake_r0, fb4, fb4, fb4);
    synth_set_mq(fake_r0, 0);
    q2_haz_stamp(q2_haz_root(tex2), 0, 0, fake_r0);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_haz_note_write(tex2);
    mtl_sub_route(1, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1, "WAR Q0->Q1: Q1 writing Q0-read texture waits on Q0");
    atomic_store_explicit(&g_fdone[fake_r0 % POST_RING], fake_r0, memory_order_release);
    q2_ev_raise(0, fake_r0);
    mtl_finish_gpu();

    uint64_t fb5 = atomic_load(&g_fence), fake_w0 = fb5 + 1;
    synth_reset(fake_w0, fb5, fb5, fb5);
    synth_set_mq(fake_w0, 0);
    q2_haz_stamp(q2_haz_root(tex2), 0, 1, fake_w0);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_haz_note_write(tex2);
    mtl_sub_route(1, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1, "WAW Q0->Q1: Q1 writing Q0-written texture waits on Q0");
    atomic_store_explicit(&g_fdone[fake_w0 % POST_RING], fake_w0, memory_order_release);
    q2_ev_raise(0, fake_w0);
    mtl_finish_gpu();

    // 6. Writable NVN_RB_IMGP (q2_haz_note_pool_write) synchronizes both incoming WAR/WAW and outgoing RAW
    uint64_t fb6 = atomic_load(&g_fence), fake_pr0 = fb6 + 1;
    synth_reset(fake_pr0, fb6, fb6, fb6);
    synth_set_mq(fake_pr0, 0);
    q2_haz_stamp(q2_haz_root(tex), 0, 0, fake_pr0);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_haz_note_pool_write();
    mtl_sub_route(1, zero_need);
    uint64_t f_pw = mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1 && g_q2_haz_over_w[1] == f_pw,
          "Writable NVN_RB_IMGP: waits on unfinished Q0 resource and advances over_w[1]");
    atomic_store_explicit(&g_fdone[fake_pr0 % POST_RING], fake_pr0, memory_order_release);
    q2_ev_raise(0, fake_pr0);
    mtl_finish_gpu();

    uint64_t fb7 = atomic_load(&g_fence), fake_pw1 = fb7 + 1;
    synth_reset(fake_pw1, fb7, fb7, fb7);
    synth_set_mq(fake_pw1, 1);
    g_q2_any_w[1] = g_q2_haz_over_w[1] = fake_pw1;
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_haz_note_read(tex2);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "Writable NVN_RB_IMGP: Q0 reading any texture waits on unfinished Q1 pool write");
    atomic_store_explicit(&g_fdone[fake_pw1 % POST_RING], fake_pw1, memory_order_release);
    q2_ev_raise(1, fake_pw1);
    mtl_finish_gpu();

    // 7. Shared scratch buffer serialization (bcp_blocks st / copy_t2t plane)
    uintptr_t s_key = (uintptr_t)(__bridge void *)scratch;
    uint64_t fb8 = atomic_load(&g_fence), fake_s0 = fb8 + 1;
    synth_reset(fake_s0, fb8, fb8, fb8);
    synth_set_mq(fake_s0, 0);
    q2_haz_stamp(s_key, 0, 1, fake_s0);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_haz_note_write_key(s_key);
    mtl_sub_route(1, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1,
          "Shared scratch buffer key: Q1 reuse waits on unfinished Q0 scratch write");
    atomic_store_explicit(&g_fdone[fake_s0 % POST_RING], fake_s0, memory_order_release);
    q2_ev_raise(0, fake_s0);
    mtl_finish_gpu();

    // 8. UBO direct-fallback <-> OP_UPDATE_UB page-key RAW and WAR
    uint64_t ubo_addr = 0x20004000ull;
    uintptr_t pg_key = q2_haz_page_key(ubo_addr >> 12);
    uint64_t fb9 = atomic_load(&g_fence), fake_u0 = fb9 + 1;
    synth_reset(fake_u0, fb9, fb9, fb9);
    synth_set_mq(fake_u0, 0);
    q2_haz_stamp(pg_key, 0, 1, fake_u0);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    __unsafe_unretained id<MTLBuffer> dummy_use = nil;
    uint64_t direct_ret = ub_snap(ubo_addr, UBS_MAX + 256, UBS_MAX + 256, 0xDEAD0000ull, &dummy_use);
    mtl_sub_route(1, zero_need);
    uint64_t f_udir = mtl_sub_commit();
    CHECK(direct_ret == 0xDEAD0000ull && atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1 && q2_haz_get_r(pg_key, 1) == f_udir,
          "UBO direct fallback (RAW): Q1 ub_snap direct return waits on Q0 OP_UPDATE_UB page write and stamps r[1]");
    atomic_store_explicit(&g_fdone[fake_u0 % POST_RING], fake_u0, memory_order_release);
    q2_ev_raise(0, fake_u0);
    mtl_finish_gpu();

    uint64_t fb10 = atomic_load(&g_fence), fake_u1 = fb10 + 1;
    synth_reset(fake_u1, fb10, fb10, fb10);
    synth_set_mq(fake_u1, 1);
    q2_haz_stamp(pg_key, 1, 0, fake_u1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_haz_note_write_pages(ubo_addr, 64);
    int pre_ubo = (g_q2_pre[1] >= fake_u1);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(pre_ubo && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "UBO direct fallback (WAR): Q0 page write waits on Q1 direct-UBO read and raises g_q2_pre[1]");
    atomic_store_explicit(&g_fdone[fake_u1 % POST_RING], fake_u1, memory_order_release);
    q2_ev_raise(1, fake_u1);
    mtl_finish_gpu();

    // 9. Structural render-pass exclusion: any enc_r_begin keeps submission on Q0 (Q2S_KEPT_REND)
    uint64_t kr0 = atomic_load(&g_q2_stat[Q2S_KEPT_REND]);
    mtl_sub_begin();
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.colorAttachments[0].texture = tex;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    enc_r_end(enc_r_begin(rp));
    mtl_sub_route(1, zero_need);
    mtl_sub_commit();
    CHECK(mtl_sub_mq() == 0 && atomic_load(&g_q2_stat[Q2S_KEPT_REND]) == kr0 + 1,
          "Structural render-pass exclusion: submission with enc_r_begin stays on Q0 and increments Q2S_KEPT_REND");
    mtl_finish_gpu();

    // 10. Placement-heap aliasing (NvImageHeap / NvStoragePair / NvRecycledHeap) vs automatic heap (STAND_HEAP)
    MTLTextureDescriptor *pd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    pd.storageMode = MTLStorageModePrivate;
    pd.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget;
    MTLSizeAndAlign psz = [g_dev heapTextureSizeAndAlignWithDescriptor:pd];
    MTLHeapDescriptor *phd = [MTLHeapDescriptor new];
    phd.type = MTLHeapTypePlacement;
    phd.storageMode = MTLStorageModePrivate;
    phd.size = psz.size;
    id<MTLHeap> pheap = [g_dev newHeapWithDescriptor:phd];
    id<MTLTexture> sib_a = [pheap newTextureWithDescriptor:pd offset:0];
    MTLTextureDescriptor *pd2 = [pd copy]; pd2.width = 32; pd2.height = 32;
    id<MTLTexture> sib_b = [pheap newTextureWithDescriptor:pd2 offset:0];
    if (!pheap || !sib_a || !sib_b) return;
    res_add(pheap); res_add(sib_a); res_add(sib_b);
    CHECK(sib_a != sib_b && q2_haz_root(sib_a) == (uintptr_t)(__bridge void *)pheap && q2_haz_root(sib_b) == q2_haz_root(sib_a),
          "Placement-heap siblings share one q2_haz_root key (the MTLHeap pointer)");

    MTLTextureDescriptor *ad = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
    ad.storageMode = MTLStorageModeShared;
    MTLSizeAndAlign asz = [g_dev heapTextureSizeAndAlignWithDescriptor:ad];
    MTLHeapDescriptor *ahd = [MTLHeapDescriptor new];
    ahd.type = MTLHeapTypeAutomatic;
    ahd.storageMode = MTLStorageModeShared;
    ahd.size = MAX(asz.size * 4, (NSUInteger)65536);
    id<MTLHeap> aheap = [g_dev newHeapWithDescriptor:ahd];
    id<MTLTexture> auto_a = [aheap newTextureWithDescriptor:ad];
    id<MTLTexture> auto_b = [aheap newTextureWithDescriptor:ad];
    CHECK(auto_a != auto_b && q2_haz_root(auto_a) != q2_haz_root(auto_b),
          "Automatic-heap textures (STAND_HEAP) keep distinct per-texture q2_haz_root keys");

    uint64_t fb11 = atomic_load(&g_fence), fake_p1 = fb11 + 1;
    synth_reset(fake_p1, fb11, fb11, fb11);
    synth_set_mq(fake_p1, 1);
    q2_haz_stamp(q2_haz_root(sib_a), 1, 0, fake_p1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_haz_note_write(sib_b);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "Placement-heap aliasing: Q0 write to sibling B waits on unfinished Q1 read of sibling A");
    atomic_store_explicit(&g_fdone[fake_p1 % POST_RING], fake_p1, memory_order_release);
    q2_ev_raise(1, fake_p1);
    mtl_finish_gpu();

    // 11. Pending g_up_cb seals BEFORE q2_route() so a Q1-candidate submission stays on Q0 behind its upload/zero-fill batch
    uint64_t ku0 = atomic_load(&g_q2_stat[Q2S_KEPT_UP]);
    mtl_sub_begin();
    up_begin();
    [g_up_texs addObject:tex2];
    mtl_sub_route(1, zero_need);
    uint64_t f_up = mtl_sub_commit();
    CHECK(mtl_sub_mq() == 0 && atomic_load(&g_q2_stat[Q2S_KEPT_UP]) == ku0 + 1 && g_q2_up_fence0 == f_up,
          "Pending g_up_cb seals before q2_route(): Q1-candidate submission stays on Q0 and stamps g_q2_up_fence0");
    mtl_finish_gpu();

    // 12. up_flush() waits on Q1 when a destination's placement-heap sibling has an unfinished Q1 read/write
    uint64_t fb12 = atomic_load(&g_fence), fake_up1 = fb12 + 1;
    synth_reset(fake_up1, fb12, fb12, fb12);
    synth_set_mq(fake_up1, 1);
    q2_haz_stamp(q2_haz_root(sib_a), 1, 0, fake_up1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    g_up_gpu_read = 0; g_up_reuse = 0;
    uint64_t upw0 = atomic_load(&g_q2_stat[Q2S_UPWAIT]);
    q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    up_begin();
    [g_up_texs addObject:sib_b];
    up_flush();
    CHECK(atomic_load(&g_q2_stat[Q2S_UPWAIT]) == upw0 + 1 && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "up_flush() waits on unfinished Q1 work targeting a destination texture's placement-heap sibling");
    atomic_store_explicit(&g_fdone[fake_up1 % POST_RING], fake_up1, memory_order_release);
    q2_ev_raise(1, fake_up1);
    synth_reset(fake_up1, fake_up1, fake_up1, fake_up1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    g_q2_upl_dirty = 0;
    mtl_finish_gpu();
    res_remove(sib_b); res_remove(sib_a); res_remove(pheap); res_commit();
}

static void test_treg_hazard_key_cache(void) {
    printf("=== test_treg_hazard_key_cache ===\n");
    mtl_finish_gpu();
    q2_haz_reset_all();
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView;
    id<MTLTexture> base = [g_dev newTextureWithDescriptor:td];
    id<MTLTexture> view = [base newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
    id<MTLTexture> alt_v = [base newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm textureType:MTLTextureType2DArray levels:NSMakeRange(0, 1) slices:NSMakeRange(0, 1)];
    id<MTLTexture> im_v = [base newTextureViewWithPixelFormat:MTLPixelFormatR32Uint];
    id<MTLTexture> snap = [g_dev newTextureWithDescriptor:td];
    MTLSizeAndAlign psz = [g_dev heapTextureSizeAndAlignWithDescriptor:td];
    MTLHeapDescriptor *phd = [MTLHeapDescriptor new];
    phd.type = MTLHeapTypePlacement; phd.storageMode = MTLStorageModePrivate; phd.size = psz.size;
    id<MTLHeap> pheap = [g_dev newHeapWithDescriptor:phd];
    id<MTLTexture> placed = [pheap newTextureWithDescriptor:td offset:0];
    // Synthetic buffer-backed textures to verify tbuf_format_view im exclusion
    id<MTLBuffer> tbuf_mem = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *tbd = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:MTLPixelFormatR32Float width:64 resourceOptions:MTLResourceStorageModeShared usage:MTLTextureUsageShaderRead];
    id<MTLTexture> tb_base = [tbuf_mem newTextureWithDescriptor:tbd offset:0 bytesPerRow:256];
    MTLTextureDescriptor *tbd_u = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:MTLPixelFormatR32Uint width:64 resourceOptions:MTLResourceStorageModeShared usage:MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite];
    id<MTLTexture> tb_sib = [tbuf_mem newTextureWithDescriptor:tbd_u offset:0 bytesPerRow:256];

    tex_t dummy_t = {0};
    enum { TID_VIEW = 1, TID_PLACED = 2, TID_TBUF = 3 };
    mtl_reg_tex(TID_VIEW, &dummy_t, NULL);
    mtl_reg_tex(TID_PLACED, &dummy_t, NULL);
    mtl_reg_tex(TID_TBUF, &dummy_t, NULL);
    os_unfair_lock_lock(&g_rmu);
    treg_t *rv = &g_treg[TID_VIEW];
    rv->view = (void *)CFBridgingRetain(view); rv->view_tt = (uint8_t)view.textureType;
    rv->alt = (void *)CFBridgingRetain(alt_v); rv->alt_of = rv->view;
    rv->im = (void *)CFBridgingRetain(im_v); rv->im_of = rv->view;
    treg_t *rp = &g_treg[TID_PLACED];
    rp->view = (void *)CFBridgingRetain(placed); rp->view_tt = (uint8_t)placed.textureType;
    treg_t *rtb = &g_treg[TID_TBUF];
    rtb->view = (void *)CFBridgingRetain(tb_base); rtb->view_tt = (uint8_t)MTLTextureTypeTextureBuffer;
    rtb->im = (void *)CFBridgingRetain(tb_sib); rtb->im_of = rtb->view;
    os_unfair_lock_unlock(&g_rmu);

    uint64_t zero_need[2] = {0, 0};
    uintptr_t base_key = (uintptr_t)(__bridge void *)base;
    uintptr_t heap_key = (uintptr_t)(__bridge void *)pheap;
    uintptr_t snap_key = (uintptr_t)(__bridge void *)snap;
    uintptr_t tb_sib_key = (uintptr_t)(__bridge void *)tb_sib;

    // 1. Lazy key population, per-submission read dedup across view/alt/im, and fallback for non-matching texture
    mtl_sub_begin();
    os_unfair_lock_lock(&g_rmu);
    int lazy_zero = (rv->view_haz_key == 0 && rp->view_haz_key == 0);
    q2_haz_note_treg_read(TID_VIEW, view);
    int first_ok = (rv->view_haz_key == base_key && rv->view_haz_rgen == g_q2_sub_gen && g_q2_nhr == 1);
    // Repeat reads via view, alt, and non-buffer im skip q2_haz_note_read_key (verified by clearing hr table check via nhr)
    q2_haz_note_treg_read(TID_VIEW, view);
    q2_haz_note_treg_read(TID_VIEW, alt_v);
    q2_haz_note_treg_read(TID_VIEW, im_v);
    int dedup_ok = (g_q2_nhr == 1);
    // Non-matching texture (e.g. feedback snapshot) falls back to q2_haz_root(snap) without disturbing treg cache
    q2_haz_note_treg_read(TID_VIEW, snap);
    int fb_ok = (g_q2_nhr == 2 && rv->view_haz_key == base_key);
    // Placement-heap texture caches its MTLHeap pointer
    q2_haz_note_treg_read(TID_PLACED, placed);
    int placed_ok = (rp->view_haz_key == heap_key && g_q2_nhr == 3);
    // Buffer-texture im (tbuf_format_view sibling) is NOT matched to view_haz_key; it records tb_sib's own key
    q2_haz_note_treg_read(TID_TBUF, tb_base);
    int tbuf_base_ok = (rtb->view_haz_key == (uintptr_t)(__bridge void *)tb_base && g_q2_nhr == 4);
    q2_haz_note_treg_read(TID_TBUF, tb_sib);
    int tbuf_sib_ok = (g_q2_nhr == 5 && rtb->view_haz_key == (uintptr_t)(__bridge void *)tb_base);
    // q2_haz_note_treg_rw records write using cached key while keeping read dedup
    q2_haz_note_treg_rw(TID_VIEW, im_v, 1);
    int rw_ok = (g_q2_nhr == 5 && g_q2_nhw == 1 && g_q2_hw[0] == base_key);
    os_unfair_lock_unlock(&g_rmu);
    mtl_sub_route(0, zero_need);
    uint64_t f1 = mtl_sub_commit();
    CHECK(lazy_zero && first_ok && dedup_ok && fb_ok && placed_ok && tbuf_base_ok && tbuf_sib_ok && rw_ok,
          "treg_t lazily caches Q2 hazard keys, dedups repeat reads across view/alt/im, excludes tbuf im siblings, and falls back on mismatch");
    CHECK(q2_haz_get_r(base_key, 0) == f1 && q2_haz_get_w(base_key, 0) == f1 && q2_haz_get_r(heap_key, 0) == f1 && q2_haz_get_r(snap_key, 0) == f1 && q2_haz_get_r(tb_sib_key, 0) == f1,
          "All cached and fallback keys are stamped into g_q2_haz at commit");

    // 2. Next submission records again using the cached key; treg_drop_views clears key and rgen
    mtl_sub_begin();
    os_unfair_lock_lock(&g_rmu);
    q2_haz_note_treg_read(TID_VIEW, view);
    int next_gen_ok = (g_q2_nhr == 1 && rv->view_haz_rgen == g_q2_sub_gen);
    treg_drop_views(rv);
    int cleared_ok = (rv->view_haz_key == 0 && rv->view_haz_rgen == 0);
    // Re-attach a different texture to TID_VIEW within the same submission: must compute new key and record fresh
    rv->view = (void *)CFBridgingRetain(snap); rv->view_tt = (uint8_t)snap.textureType;
    q2_haz_note_treg_read(TID_VIEW, snap);
    int replaced_ok = (rv->view_haz_key == snap_key && rv->view_haz_rgen == g_q2_sub_gen && g_q2_nhr == 2);
    os_unfair_lock_unlock(&g_rmu);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(next_gen_ok && cleared_ok && replaced_ok,
          "Next generation records again; treg_drop_views clears cached key and generation for replacement views");

    // 3. 32-bit g_q2_sub_gen wraparound clears treg view_haz_rgen so the next submission still records
    mtl_sub_begin();
    os_unfair_lock_lock(&g_rmu);
    q2_haz_note_treg_read(TID_PLACED, placed);
    os_unfair_lock_unlock(&g_rmu);
    g_q2_sub_gen = UINT32_MAX;
    q2_haz_sub_reset();
    os_unfair_lock_lock(&g_rmu);
    int wrap_cleared = (g_q2_sub_gen == 1 && rp->view_haz_rgen == 0);
    q2_haz_note_treg_read(TID_PLACED, placed);
    int wrap_re_rec = (g_q2_nhr == 1 && rp->view_haz_rgen == 1);
    treg_drop_views(rv); treg_drop_views(rp); treg_drop_views(rtb);
    os_unfair_lock_unlock(&g_rmu);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    mtl_reg_tex(TID_VIEW, NULL, NULL);
    mtl_reg_tex(TID_PLACED, NULL, NULL);
    mtl_reg_tex(TID_TBUF, NULL, NULL);
    CHECK(wrap_cleared && wrap_re_rec,
          "g_q2_sub_gen 32-bit wraparound clears treg view_haz_rgen so subsequent reads record");
    mtl_finish_gpu();
}

static void test_gpu_lost_release_events(void) {
    printf("=== test_gpu_lost_release_events ===\n");
    mtl_finish_gpu();
    uint64_t top = atomic_load(&g_fence) + 5;
    atomic_store(&g_fence, top);
    q2_gpu_lost_release();
    CHECK(g_ev.signaledValue >= top && g_evq[0].signaledValue >= top && g_evq[1].signaledValue >= top,
          "q2_gpu_lost_release advances g_ev as well as g_evq[0] and g_evq[1]");
}

static int sync_landed(NVNsync *s, uint64_t timeout_ns) {
    NVNsyncWaitResult r = P(nvnSyncWait)(s, timeout_ns);
    return r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED;
}

static void test_waitsync_intervening_q0_and_barrier(void) {
    printf("=== test_waitsync_intervening_q0_and_barrier ===\n");
    mtl_finish_gpu();
    NVNdevice dev = {0}; NVNmemoryPool pool = {0};
    NVNqueue q_prod = {0}, q_async = {0}, q_async2 = {0};
    NVNcommandBuffer cb = {0};
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    CHECK(P(nvnDeviceInitialize)(&dev, &db), "public NVN device initializes for WaitSync/MTLQ2 test");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &dev);
    CHECK(P(nvnQueueInitialize)(&q_prod, &qb) && P(nvnQueueInitialize)(&q_async, &qb) && P(nvnQueueInitialize)(&q_async2, &qb),
          "producer and async-compute NVN queues initialize");
    uint8_t *mem = NULL;
    if (posix_memalign((void **)&mem, 4096, 131072) != 0 || !mem) abort();
    memset(mem, 0, 131072);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, 131072);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "memory pool initializes");
    NVNbuffer buf = {0}; NVNbufferBuilder bb = {0}; P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &dev);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 65536, 128);
    CHECK(P(nvnBufferInitialize)(&buf, &bb), "data buffer initializes");
    NVNbufferAddress base_addr = P(nvnBufferGetAddress)(&buf);
    volatile uint32_t *w_src = (volatile uint32_t *)(mem + 65536);
    volatile uint32_t *w_dst = (volatile uint32_t *)(mem + 65540);
    volatile uint32_t *w_after = (volatile uint32_t *)(mem + 65544);
    NVNbufferAddress a_src = base_addr, a_dst = base_addr + 4, a_after = base_addr + 8, a_scr0 = base_addr + 12, a_scr1 = base_addr + 16, a_cnt = base_addr + 32;
    *w_after = 0xa1b2c3d4u;
    P(nvnCommandBufferInitialize)(&cb, &dev);

    // Warm q_async and q_async2 with 33 compute-only submissions so nq_q2_async()==1 routes their copies to Q1.
    uint64_t q1_before = mtl_q2_last(1);
    for (int i = 0; i < 33; i++) {
        P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
        P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
        P(nvnCommandBufferBeginRecording)(&cb);
        P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_scr0, a_scr1, 4, 0);
        NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&cb);
        P(nvnQueueSubmitCommands)(&q_async, 1, &h);
        P(nvnQueueSubmitCommands)(&q_async2, 1, &h);
        P(nvnQueueFinish)(&q_async);
        P(nvnQueueFinish)(&q_async2);
    }
    CHECK(mtl_q2_last(1) > q1_before, "warmed async-compute queues route CopyBufferToBuffer to Q1");

    // 1. P1 repro: WaitSync(Q0) -> SetScissors (Q0, state-only) -> FenceSync -> CopyBufferToBuffer (Q1)
    const uint32_t sentinel = 0x13579bdfu, stale = 0x01020304u, expected = 0xa1b2c3d4u;
    *w_src = stale; *w_dst = sentinel;
    id<MTLSharedEvent> gate0 = [g_dev newSharedEvent];
    if (!gate0) abort();
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4 waitForEvent:gate0 value:1]; pthread_mutex_unlock(&g_sub_mu);

    NVNsync prod_s = {0}, mid_s = {0}, done_s = {0};
    P(nvnSyncInitialize)(&prod_s, &dev); P(nvnSyncInitialize)(&mid_s, &dev); P(nvnSyncInitialize)(&done_s, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    uint32_t payload = expected;
    P(nvnCommandBufferUpdateUniformBuffer)(&cb, a_src, 4, 0, 4, &payload);
    P(nvnCommandBufferFenceSync)(&cb, &prod_s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle h_prod = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_prod, 1, &h_prod);

    P(nvnQueueWaitSync)(&q_async, &prod_s);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    int scissor[4] = {0, 0, 16, 16};
    P(nvnCommandBufferSetScissors)(&cb, 0, 1, scissor);
    P(nvnCommandBufferFenceSync)(&cb, &mid_s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle h_sc = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &h_sc);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &done_s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle h_cp = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &h_cp);

    int early_done = sync_landed(&done_s, 100000000ull);
    uint32_t early_val = *w_dst;
    gate0.signaledValue = 1;
    int all_done = sync_landed(&prod_s, 5000000000ull) && sync_landed(&mid_s, 5000000000ull) && sync_landed(&done_s, 5000000000ull);
    CHECK(!early_done && early_val == sentinel && all_done && *w_dst == expected,
          "WaitSync(Q0) -> SetScissors -> FenceSync -> Copy(Q1) preserves Q0 dependency and reads 0xa1b2c3d4");
    P(nvnSyncFinalize)(&prod_s); P(nvnSyncFinalize)(&mid_s); P(nvnSyncFinalize)(&done_s);

    // 2. Symmetric direction: WaitSync(Q1) -> Copy(Q1) -> FenceSync -> Q0-kept Copy (with SAMPLES_PASSED hostpost)
    *w_src = stale; *w_dst = sentinel;
    id<MTLSharedEvent> gate1 = [g_dev newSharedEvent];
    if (!gate1) abort();
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4b waitForEvent:gate1 value:1]; pthread_mutex_unlock(&g_sub_mu);

    NVNsync p1 = {0}, m1 = {0}, d1 = {0};
    P(nvnSyncInitialize)(&p1, &dev); P(nvnSyncInitialize)(&m1, &dev); P(nvnSyncInitialize)(&d1, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_after, a_src, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &p1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hp1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hp1);

    P(nvnQueueWaitSync)(&q_async2, &p1);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_scr0, a_scr1, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &m1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hm1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async2, 1, &hm1);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferReportCounter)(&cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, a_cnt);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &d1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hd1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async2, 1, &hd1);

    int early1 = sync_landed(&d1, 100000000ull);
    uint32_t early_val1 = *w_dst;
    gate1.signaledValue = 1;
    int all1 = sync_landed(&p1, 5000000000ull) && sync_landed(&m1, 5000000000ull) && sync_landed(&d1, 5000000000ull);
    CHECK(!early1 && early_val1 == sentinel && all1 && *w_dst == expected,
          "WaitSync(Q1) -> Copy(Q1) -> FenceSync -> Copy(Q0) preserves Q1 dependency and reads 0xa1b2c3d4");
    P(nvnSyncFinalize)(&p1); P(nvnSyncFinalize)(&m1); P(nvnSyncFinalize)(&d1);

    // 3. Barrier on Q0 survives intervening state-only SetScissors + FenceSync before Q1 Copy
    *w_src = stale; *w_dst = sentinel;
    id<MTLSharedEvent> gate2 = [g_dev newSharedEvent];
    if (!gate2) abort();
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4 waitForEvent:gate2 value:1]; pthread_mutex_unlock(&g_sub_mu);

    NVNsync b1 = {0}, b2 = {0}, b3 = {0};
    P(nvnSyncInitialize)(&b1, &dev); P(nvnSyncInitialize)(&b2, &dev); P(nvnSyncInitialize)(&b3, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferReportCounter)(&cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, a_cnt);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_after, a_src, 4, 0);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferFenceSync)(&cb, &b1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hb1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hb1);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferSetScissors)(&cb, 0, 1, scissor);
    P(nvnCommandBufferFenceSync)(&cb, &b2, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hb2 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hb2);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &b3, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hb3 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hb3);

    int early2 = sync_landed(&b3, 100000000ull);
    uint32_t early_val2 = *w_dst;
    gate2.signaledValue = 1;
    int all2 = sync_landed(&b1, 5000000000ull) && sync_landed(&b2, 5000000000ull) && sync_landed(&b3, 5000000000ull);
    CHECK(!early2 && early_val2 == sentinel && all2 && *w_dst == expected,
          "Q0 Copy + Barrier -> SetScissors -> FenceSync -> Q1 Copy preserves Q0 barrier dependency");
    P(nvnSyncFinalize)(&b1); P(nvnSyncFinalize)(&b2); P(nvnSyncFinalize)(&b3);

    // 3b. OP_UPDATE_UB + Barrier (Q0) -> FenceSync -> Q1 Copy preserves Q0 uniform-update fence
    *w_src = stale; *w_dst = sentinel;
    id<MTLSharedEvent> gate3 = [g_dev newSharedEvent];
    if (!gate3) abort();
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4 waitForEvent:gate3 value:1]; pthread_mutex_unlock(&g_sub_mu);

    uint64_t q1_u_before = atomic_load(&g_q2_stat[Q2S_Q1]);
    NVNsync u1 = {0}, u2 = {0};
    P(nvnSyncInitialize)(&u1, &dev); P(nvnSyncInitialize)(&u2, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    uint32_t ub_payload = expected;
    P(nvnCommandBufferUpdateUniformBuffer)(&cb, a_src, 4, 0, 4, &ub_payload);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferFenceSync)(&cb, &u1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hu1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hu1);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &u2, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hu2 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hu2);

    int early3 = sync_landed(&u2, 100000000ull);
    uint32_t early_val3 = *w_dst;
    gate3.signaledValue = 1;
    int all3 = sync_landed(&u1, 5000000000ull) && sync_landed(&u2, 5000000000ull);
    CHECK(atomic_load(&g_q2_stat[Q2S_Q1]) == q1_u_before + 1 && !early3 && early_val3 == sentinel && all3 && *w_dst == expected,
          "Q0 UpdateUniformBuffer + Barrier -> FenceSync -> Q1 Copy preserves Q0 fence and reads 0xa1b2c3d4");
    P(nvnSyncFinalize)(&u1); P(nvnSyncFinalize)(&u2);

    // 3c. Coalesced OP_UPDATE_UB (node 1) + Barrier (node 2) on Q0 -> FenceSync -> Q1 Copy preserves Q0 fence
    *w_src = stale; *w_dst = sentinel;
    id<MTLSharedEvent> gate4 = [g_dev newSharedEvent];
    if (!gate4) abort();
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4 waitForEvent:gate4 value:1]; pthread_mutex_unlock(&g_sub_mu);

    uint64_t q1_coal_before = atomic_load(&g_q2_stat[Q2S_Q1]);
    uint64_t q0_coal_before = atomic_load(&g_q2_stat[Q2S_ALL]) - q1_coal_before;
    NVNsync c1 = {0}, c2 = {0};
    P(nvnSyncInitialize)(&c1, &dev); P(nvnSyncInitialize)(&c2, &dev);
    nvn_queue_test_hold(1);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferUpdateUniformBuffer)(&cb, a_src, 4, 0, 4, &ub_payload);
    NVNcommandHandle hc1 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hc1);
    // Clear invalidate_wait's wreceipt so the deferred OP_UPDATE_UB node coalesces as on default invalidate_wait=0 games.
    pthread_mutex_lock(&nq_mu);
    nq_queue *qa_coal = nq_get((queue_t *)&q_async);
    nq_node *upd_n = qa_coal->last ? qa_coal->last->first : NULL;
    if (upd_n && upd_n->wreceipt) { nq_publish(upd_n->wreceipt, 0); nq_put(upd_n->wreceipt); upd_n->wreceipt = NULL; }
    pthread_mutex_unlock(&nq_mu);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferBarrier)(&cb, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferFenceSync)(&cb, &c1, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hc2 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hc2);
    nvn_queue_test_hold(0);

    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &c2, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle hc3 = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &hc3);

    int early4 = sync_landed(&c2, 100000000ull);
    uint32_t early_val4 = *w_dst;
    gate4.signaledValue = 1;
    int all4 = sync_landed(&c1, 5000000000ull) && sync_landed(&c2, 5000000000ull);
    uint64_t q1_coal_after = atomic_load(&g_q2_stat[Q2S_Q1]);
    uint64_t q0_coal_after = atomic_load(&g_q2_stat[Q2S_ALL]) - q1_coal_after;
    CHECK(q0_coal_after == q0_coal_before + 1 && q1_coal_after == q1_coal_before + 1 && !early4 && early_val4 == sentinel && all4 && *w_dst == expected,
          "Coalesced Q0 UpdateUniformBuffer + Barrier -> FenceSync -> Q1 Copy preserves Q0 fence and reads 0xa1b2c3d4");
    P(nvnSyncFinalize)(&c1); P(nvnSyncFinalize)(&c2);

    // 4. Active Q2 (Q1 producer): double GPU SignalEvent (1 then 7) latches parked EQUAL 1 waiter
    NVNevent ev = {0}; NVNeventBuilder eb = {0};
    P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, 65600);
    CHECK(P(nvnEventInitialize)(&ev, &eb), "event initializes for Q1 double-signal latch test");
    *w_src = stale; *w_dst = sentinel;
    P(nvnEventSignal)(&ev, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
    NVNsync ev_prod = {0}, ev_cons = {0};
    P(nvnSyncInitialize)(&ev_prod, &dev); P(nvnSyncInitialize)(&ev_cons, &dev);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferWaitEvent)(&cb, &ev, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_src, a_dst, 4, 0);
    P(nvnCommandBufferFenceSync)(&cb, &ev_cons, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle h_ec = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_prod, 1, &h_ec);
    CHECK(!sync_landed(&ev_cons, 50000000ull) && *w_dst == sentinel, "consumer parks on EQUAL 1 before Q1 producer");
    uint64_t q1_ev_before = mtl_q2_last(1);
    P(nvnCommandBufferAddCommandMemory)(&cb, &pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&cb, mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&cb);
    P(nvnCommandBufferCopyBufferToBuffer)(&cb, a_after, a_src, 4, 0);
    P(nvnCommandBufferSignalEvent)(&cb, &ev, NVN_EVENT_SIGNAL_MODE_WRITE, NVN_EVENT_SIGNAL_LOCATION_BOTTOM, 0, 1);
    P(nvnCommandBufferSignalEvent)(&cb, &ev, NVN_EVENT_SIGNAL_MODE_WRITE, NVN_EVENT_SIGNAL_LOCATION_BOTTOM, 0, 7);
    P(nvnCommandBufferFenceSync)(&cb, &ev_prod, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNcommandHandle h_ep = P(nvnCommandBufferEndRecording)(&cb);
    P(nvnQueueSubmitCommands)(&q_async, 1, &h_ep);
    int ep_done = sync_landed(&ev_prod, 5000000000ull);
    int ec_done = sync_landed(&ev_cons, 2000000000ull);
    CHECK(ep_done && ec_done && mtl_q2_last(1) > q1_ev_before && *w_dst == expected && P(nvnEventGetValue)(&ev) == 7,
          "Q1 producer double SignalEvent (1 then 7) latches EQUAL 1 consumer and reads 0xa1b2c3d4");
    if (!ec_done) { P(nvnEventSignal)(&ev, NVN_EVENT_SIGNAL_MODE_WRITE, 1); sync_landed(&ev_cons, 5000000000ull); }
    P(nvnSyncFinalize)(&ev_prod); P(nvnSyncFinalize)(&ev_cons); P(nvnEventFinalize)(&ev);

    P(nvnCommandBufferFinalize)(&cb);
    P(nvnBufferFinalize)(&buf);
    P(nvnQueueFinalize)(&q_prod);
    P(nvnQueueFinalize)(&q_async);
    P(nvnQueueFinalize)(&q_async2);
    P(nvnMemoryPoolFinalize)(&pool);
    P(nvnDeviceFinalize)(&dev);
    free(mem);
}

// Completing a fence of one Metal queue publishes the CPU side (events, reports) of the submissions of the other queue it waited for on the GPU, in fence order, and of no others.
// The feedback queue is held as t_res_commit.m holds it, so a SyncWait completes its fence on the GPU's signal and nothing else runs a record: the checks do not depend on timing.
// With DM_NVN_MTLQ2=0 the same calls run on the one queue and must give the same results.
static NVNdevice xq_dev; static NVNmemoryPool xq_pool; static NVNbuffer xq_buf; static NVNcommandBuffer xq_cb; static uint8_t *xq_mem; static NVNbufferAddress xq_base;
static NVNqueue xq_gfx, xq_as1, xq_as2;   // xq_gfx's work stays on Q0; the warmed xq_as1 and xq_as2 run copies on Q1
static NVNevent xq_e1, xq_e2;
enum { XQ_SRC = 0, XQ_DST = 4, XQ_SCR = 8, XQ_OTHER = 12, XQ_CNT = 32 };   // offsets in xq_buf; XQ_CNT: an NVNcounterData
static volatile uint32_t *xq_word(int off) { return (volatile uint32_t *)(xq_mem + 65536 + off); }
static void xq_rec(void) {
    P(nvnCommandBufferAddCommandMemory)(&xq_cb, &xq_pool, 0, 32768);
    P(nvnCommandBufferAddControlMemory)(&xq_cb, xq_mem + 32768, 16384);
    P(nvnCommandBufferBeginRecording)(&xq_cb);
}
static void xq_copy(int src, int dst) { P(nvnCommandBufferCopyBufferToBuffer)(&xq_cb, xq_base + (unsigned)src, xq_base + (unsigned)dst, 4, 0); }
static void xq_signal(NVNevent *e, uint32_t v) { P(nvnCommandBufferSignalEvent)(&xq_cb, e, NVN_EVENT_SIGNAL_MODE_WRITE, NVN_EVENT_SIGNAL_LOCATION_BOTTOM, 0, v); }
static void xq_wait(NVNevent *e, uint32_t v) { P(nvnCommandBufferWaitEvent)(&xq_cb, e, NVN_EVENT_WAIT_MODE_EQUAL, v); }
static void xq_set(NVNevent *e, uint32_t v) { P(nvnEventSignal)(e, NVN_EVENT_SIGNAL_MODE_WRITE, v); }
static uint32_t xq_get(NVNevent *e) { return P(nvnEventGetValue)(e); }
static void xq_submit(NVNqueue *q, NVNsync *s) {
    if (s) { P(nvnSyncInitialize)(s, &xq_dev); P(nvnCommandBufferFenceSync)(&xq_cb, s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0); }
    NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&xq_cb);
    P(nvnQueueSubmitCommands)(q, 1, &h);
}
static uint64_t xq_fence(NVNsync *s) { uint64_t f = 0; int nvn = 0; return nvn_sync_gpu_point((const sync_t *)s, &f, &nvn) ? f : 0; }   // once its submission is committed
static int xq_on(uint64_t f, int mq) { return f && mtl_fence_mq(f) == (q2_active() ? mq : 0); }
static dispatch_semaphore_t xq_hold(void) {   // no feedback handler of either queue runs until the returned semaphore is signalled (the second queue's feedback queue targets this one)
    dispatch_semaphore_t gate = dispatch_semaphore_create(0), in = dispatch_semaphore_create(0);
    dispatch_async(g_feedback_q, ^{ dispatch_semaphore_signal(in); dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); });
    dispatch_semaphore_wait(in, DISPATCH_TIME_FOREVER);
    return gate;
}
static void xq_reset(void) {
    mtl_finish_gpu(); xq_set(&xq_e1, 0); xq_set(&xq_e2, 0);
    *xq_word(XQ_SRC) = 0xa1b2c3d4u; *xq_word(XQ_DST) = *xq_word(XQ_SCR) = *xq_word(XQ_OTHER) = 0x13579bdfu;
    memset((void *)xq_word(XQ_CNT), 0x5a, 8); memset((void *)xq_word(XQ_CNT + 8), 0, 8);
}
static uint64_t xq_counter(int half) { return *(volatile uint64_t *)(void *)xq_word(XQ_CNT + 8 * half); }
#define XQ_LONG 5000000000ull

static void xq_event_after_syncwait(void) {
    xq_reset(); dispatch_semaphore_t gate = xq_hold(); NVNsync p = {0}, c = {0}, n = {0};
    xq_rec(); xq_copy(XQ_SRC, XQ_SCR); xq_signal(&xq_e1, 1); xq_submit(&xq_as1, &p);
    xq_rec(); xq_wait(&xq_e1, 1); xq_copy(XQ_SCR, XQ_DST); xq_submit(&xq_gfx, &c);
    uint64_t fp = xq_fence(&p), fc = xq_fence(&c);
    CHECK(xq_on(fp, 1) && xq_on(fc, 0) && fp < fc, "Q1 producer, then the Q0 work that waits for its event");
    int in = sync_landed(&c, XQ_LONG);
    CHECK(in && *xq_word(XQ_DST) == 0xa1b2c3d4u && xq_get(&xq_e1) == 1, "SyncWait on the Q0 consumer: the Q1 producer's event value is in guest memory");
    CHECK(mtl_fence_done(fp) && g_done >= fc, "and every submission up to the consumer is complete");
    // The game takes the event back for its next use
    xq_set(&xq_e1, 0); *xq_word(XQ_DST) = 0x13579bdfu;
    xq_rec(); xq_wait(&xq_e1, 1); xq_copy(XQ_SCR, XQ_DST); xq_submit(&xq_gfx, &n);
    CHECK(!sync_landed(&n, 50000000ull) && *xq_word(XQ_DST) == 0x13579bdfu, "a wait submitted after the CPU's reset does not pass on the finished signal");
    dispatch_semaphore_signal(gate); mtl_finish_gpu();
    CHECK(xq_get(&xq_e1) == 0, "the producer's feedback does not write the old value over the CPU's reset");
    xq_set(&xq_e1, 1); in = sync_landed(&n, XQ_LONG);
    CHECK(in && *xq_word(XQ_DST) == 0xa1b2c3d4u, "that wait passes on the next signal");
    P(nvnSyncFinalize)(&p); P(nvnSyncFinalize)(&c); P(nvnSyncFinalize)(&n);
}
static void xq_report_after_syncwait(void) {
    xq_reset(); dispatch_semaphore_t gate = xq_hold(); NVNsync p = {0}, c = {0};
    xq_rec(); P(nvnCommandBufferReportCounter)(&xq_cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, xq_base + XQ_CNT); xq_copy(XQ_SRC, XQ_SCR); xq_signal(&xq_e1, 1); xq_submit(&xq_gfx, &p);
    xq_rec(); xq_wait(&xq_e1, 1); xq_copy(XQ_SCR, XQ_DST); xq_submit(&xq_as1, &c);
    uint64_t fp = xq_fence(&p), fc = xq_fence(&c);
    CHECK(xq_on(fp, 0) && xq_on(fc, 1) && fp < fc, "Q0 producer with a counter report, then the Q1 work that waits for its event");
    int in = sync_landed(&c, XQ_LONG);
    CHECK(in && *xq_word(XQ_DST) == 0xa1b2c3d4u && xq_get(&xq_e1) == 1 && xq_counter(0) != 0x5a5a5a5a5a5a5a5aull && xq_counter(1) != 0,
          "SyncWait on the Q1 consumer: the Q0 producer's report and event value are in guest memory");
    dispatch_semaphore_signal(gate); mtl_finish_gpu();
    P(nvnSyncFinalize)(&p); P(nvnSyncFinalize)(&c);
}
static void xq_parked_waiter(void) {
    xq_reset(); NVNsync p0 = {0}, p1 = {0}, c = {0};
    xq_rec(); xq_wait(&xq_e1, 1); xq_copy(XQ_SCR, XQ_DST); xq_submit(&xq_gfx, &c);
    CHECK(!sync_landed(&c, 50000000ull), "a consumer parks on EQUAL 1");
    dispatch_semaphore_t gate = xq_hold();
    xq_rec(); P(nvnCommandBufferReportCounter)(&xq_cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, xq_base + XQ_CNT); xq_copy(XQ_SRC, XQ_SCR); xq_submit(&xq_as1, &p0);
    xq_rec(); xq_copy(XQ_SRC, XQ_OTHER); xq_signal(&xq_e1, 1); xq_signal(&xq_e1, 7); xq_submit(&xq_as1, &p1);
    CHECK(xq_on(xq_fence(&p0), 0) && xq_on(xq_fence(&p1), 1), "one NVN queue: a piece on Q0, then a piece on Q1 that signals 1 and 7");
    int in = sync_landed(&p1, XQ_LONG);
    dispatch_semaphore_signal(gate);
    int released = sync_landed(&c, 2000000000ull);
    CHECK(in && released && *xq_word(XQ_DST) == 0xa1b2c3d4u && xq_get(&xq_e1) == 7, "the signal of 1 releases the parked consumer before 7 replaces it, its Q0 predecessor published with it");
    if (!released) { xq_set(&xq_e1, 1); sync_landed(&c, XQ_LONG); }
    P(nvnSyncFinalize)(&p0); P(nvnSyncFinalize)(&p1); P(nvnSyncFinalize)(&c);
}
static void xq_chain(void) {
    xq_reset(); dispatch_semaphore_t gate = xq_hold(); NVNsync a = {0}, b = {0}, c = {0};
    xq_rec(); xq_copy(XQ_SRC, XQ_SCR); xq_signal(&xq_e1, 1); xq_submit(&xq_as1, &a);
    xq_rec(); xq_wait(&xq_e1, 1); P(nvnCommandBufferReportCounter)(&xq_cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, xq_base + XQ_CNT); xq_copy(XQ_SCR, XQ_OTHER); xq_signal(&xq_e2, 1); xq_submit(&xq_gfx, &b);
    xq_rec(); xq_wait(&xq_e2, 1); xq_copy(XQ_OTHER, XQ_DST); xq_submit(&xq_as2, &c);
    uint64_t fa = xq_fence(&a), fb = xq_fence(&b), fc = xq_fence(&c);
    CHECK(xq_on(fa, 1) && xq_on(fb, 0) && xq_on(fc, 1) && fa < fb && fb < fc, "a chain of event waits Q1 -> Q0 -> Q1");
    int in = sync_landed(&c, XQ_LONG);
    CHECK(in && *xq_word(XQ_DST) == 0xa1b2c3d4u && xq_get(&xq_e1) == 1 && xq_get(&xq_e2) == 1 && xq_counter(1) != 0 && g_done >= fc, "SyncWait on its end publishes every link");
    dispatch_semaphore_signal(gate); mtl_finish_gpu();
    P(nvnSyncFinalize)(&a); P(nvnSyncFinalize)(&b); P(nvnSyncFinalize)(&c);
}
// Submitted between the producer and its consumer, on the producer's Metal queue, held on the GPU: no wait names it
static void xq_independent_unfinished(void) {
    xq_reset(); dispatch_semaphore_t gate = xq_hold(); NVNsync p = {0}, i = {0}, c = {0}, d = {0};
    id<MTLSharedEvent> hold = [g_dev newSharedEvent]; if (!hold) abort();
    xq_rec(); xq_copy(XQ_SRC, XQ_SCR); xq_signal(&xq_e1, 1); xq_submit(&xq_as1, &p);
    uint64_t fp = xq_fence(&p);
    pthread_mutex_lock(&g_sub_mu); rec_drain(); [g_q4b waitForEvent:hold value:1]; pthread_mutex_unlock(&g_sub_mu);
    xq_rec(); xq_copy(XQ_SRC, XQ_OTHER); xq_signal(&xq_e2, 1); xq_submit(&xq_as2, &i);
    uint64_t fi = xq_fence(&i);
    xq_rec(); xq_wait(&xq_e1, 1); xq_copy(XQ_SCR, XQ_DST); xq_submit(&xq_gfx, &c);
    uint64_t fc = xq_fence(&c);
    CHECK(xq_on(fp, 1) && xq_on(fi, 1) && xq_on(fc, 0) && fp < fi && fi < fc, "unfinished independent Q1 work between a Q1 producer and its Q0 consumer");
    int in = sync_landed(&c, XQ_LONG);
    CHECK(in && *xq_word(XQ_DST) == 0xa1b2c3d4u && xq_get(&xq_e1) == 1 && g_done == fi - 1, "SyncWait on the consumer publishes the producer and completes the fences up to the independent work");
    CHECK(xq_get(&xq_e2) == 0 && *xq_word(XQ_OTHER) == 0x13579bdfu && !mtl_fence_done(fi) && !sync_landed(&i, 0), "and does not publish the independent work");
    xq_rec(); xq_copy(XQ_SRC, XQ_SCR); xq_submit(&xq_gfx, &d);
    uint64_t fd = xq_fence(&d); in = sync_landed(&d, XQ_LONG);
    CHECK(in && xq_on(fd, 0) && mtl_fence_done(fd) && xq_get(&xq_e2) == 0 && !mtl_fence_done(fi) && g_done == fi - 1, "nor does later Q0 work that waited for nothing new");
    hold.signaledValue = 1; in = sync_landed(&i, XQ_LONG);
    CHECK(in && xq_get(&xq_e2) == 1 && *xq_word(XQ_OTHER) == 0xa1b2c3d4u && g_done >= fd, "it is published once the GPU has run it, and the fences behind it complete");
    dispatch_semaphore_signal(gate); mtl_finish_gpu();
    P(nvnSyncFinalize)(&p); P(nvnSyncFinalize)(&i); P(nvnSyncFinalize)(&c); P(nvnSyncFinalize)(&d);
}
// Two waiters and the feedback handlers complete the same records at once
enum { XQ_ROUNDS = 200 };
static NVNsync xq_race_s[2]; static _Atomic int xq_race_bad;
static void *xq_race_wait(void *arg) {
    int k = (int)(uintptr_t)arg; uint32_t v = (uint32_t)atomic_load(&xq_race_bad) >> 16;
    if (!sync_landed(&xq_race_s[k], XQ_LONG) || xq_get(&xq_e1) != v || (k && xq_get(&xq_e2) != v)) atomic_fetch_add(&xq_race_bad, 1);
    return NULL;
}
static void xq_race(void) {
    xq_reset(); int bad = 0;
    for (uint32_t v = 1; v <= XQ_ROUNDS; v++) {
        xq_rec(); xq_copy(XQ_SRC, XQ_SCR); xq_signal(&xq_e1, v); xq_submit(&xq_as1, NULL);
        xq_rec(); xq_wait(&xq_e1, v); P(nvnCommandBufferReportCounter)(&xq_cb, NVN_COUNTER_TYPE_SAMPLES_PASSED, xq_base + XQ_CNT); xq_copy(XQ_SCR, XQ_OTHER); xq_signal(&xq_e2, v); xq_submit(&xq_gfx, &xq_race_s[0]);
        xq_rec(); xq_wait(&xq_e2, v); xq_copy(XQ_OTHER, XQ_DST); xq_submit(&xq_as2, &xq_race_s[1]);
        atomic_store(&xq_race_bad, (int)(v << 16)); pthread_t t[2];
        for (int k = 0; k < 2; k++) if (pthread_create(&t[k], NULL, xq_race_wait, (void *)(uintptr_t)k)) abort();
        for (int k = 0; k < 2; k++) pthread_join(t[k], NULL);
        bad += atomic_load(&xq_race_bad) & 0xffff;
        for (int k = 0; k < 2; k++) P(nvnSyncFinalize)(&xq_race_s[k]);
    }
    mtl_finish_gpu();
    CHECK(!bad && g_done == atomic_load(&g_fence) && xq_get(&xq_e1) == XQ_ROUNDS && xq_get(&xq_e2) == XQ_ROUNDS, "200 rounds of two waiters racing the feedback handlers: each sees what its fence waited for");
    if (bad) printf("  %d of %d waits returned before a value they depend on\n", bad, 2 * XQ_ROUNDS);
}
static void test_cross_queue_completion(void) {
    printf("=== test_cross_queue_completion (%s, %s) ===\n", q2_active() ? "two Metal queues" : "DM_NVN_MTLQ2=0", rec_on() ? "encode thread" : "direct encoding");
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db); P(nvnDeviceInitialize)(&xq_dev, &db);
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &xq_dev);
    CHECK(P(nvnQueueInitialize)(&xq_gfx, &qb) && P(nvnQueueInitialize)(&xq_as1, &qb) && P(nvnQueueInitialize)(&xq_as2, &qb), "graphics and two async-compute NVN queues initialize");
    void *mem = NULL; if (posix_memalign(&mem, 4096, 131072) != 0 || !mem) abort();
    memset(mem, 0, 131072); xq_mem = mem;
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &xq_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, xq_mem, 131072); P(nvnMemoryPoolInitialize)(&xq_pool, &pb);
    NVNbufferBuilder bb = {0}; P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &xq_dev);
    P(nvnBufferBuilderSetStorage)(&bb, &xq_pool, 65536, 128); P(nvnBufferInitialize)(&xq_buf, &bb); xq_base = P(nvnBufferGetAddress)(&xq_buf);
    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb);
    P(nvnEventBuilderSetStorage)(&eb, &xq_pool, 69632); int ev = P(nvnEventInitialize)(&xq_e1, &eb) != 0;
    P(nvnEventBuilderSetStorage)(&eb, &xq_pool, 69696); ev &= P(nvnEventInitialize)(&xq_e2, &eb) != 0;
    CHECK(ev, "two events initialize");
    P(nvnCommandBufferInitialize)(&xq_cb, &xq_dev);
    for (int i = 0; i < 33; i++) {   // compute-only queues: nq_q2_async() routes their copies to Q1 from here on
        xq_rec(); xq_copy(XQ_SCR, XQ_OTHER); xq_submit(&xq_as1, NULL); P(nvnQueueFinish)(&xq_as1);
        xq_rec(); xq_copy(XQ_SCR, XQ_OTHER); xq_submit(&xq_as2, NULL); P(nvnQueueFinish)(&xq_as2);
    }
    xq_event_after_syncwait();
    xq_report_after_syncwait();
    xq_parked_waiter();
    xq_chain();
    if (q2_active()) xq_independent_unfinished();
    xq_race();
    mtl_finish_gpu();
    P(nvnCommandBufferFinalize)(&xq_cb); P(nvnEventFinalize)(&xq_e1); P(nvnEventFinalize)(&xq_e2); P(nvnBufferFinalize)(&xq_buf);
    P(nvnQueueFinalize)(&xq_gfx); P(nvnQueueFinalize)(&xq_as1); P(nvnQueueFinalize)(&xq_as2);
    P(nvnMemoryPoolFinalize)(&xq_pool); P(nvnDeviceFinalize)(&xq_dev); free(xq_mem);
}

static void test_segment_cut_q1_waits(void) {
    printf("=== test_segment_cut_q1_waits (%s) ===\n", rec_on() ? "encode thread" : "direct encoding");
    mtl_finish_gpu();
    id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    CHECK(b != nil, "segment-cut test buffer allocates");
    if (!b) return;
    res_add(b); res_commit();
    volatile uint32_t *w_after = (volatile uint32_t *)((uint8_t *)b.contents + 0);
    volatile uint32_t *w_src   = (volatile uint32_t *)((uint8_t *)b.contents + 64);
    volatile uint32_t *w_dst   = (volatile uint32_t *)((uint8_t *)b.contents + 128);
    const uint32_t expected = 0xa1b2c3d4u, stale = 0xdeadbeefu, sentinel = 0x13579bdfu;
    *w_after = expected;
    uint64_t zero[2] = {0, 0};

    // 1. REC_CMT_SEG (both immediate and held in g_rx_held_cb) must run q2_seg_waits() and increment g_sub_segs
    for (int hold = 0; hold <= (rec_on() ? 1 : 0); hold++) {
        mtl_finish_gpu();
        *w_src = stale; *w_dst = sentinel;
        id<MTLSharedEvent> gate = [g_dev newSharedEvent];
        if (!gate) abort();
        rec_drain();
        os_unfair_lock_lock(&g_res_commit_mu);
        [g_q4b waitForEvent:gate value:1];
        os_unfair_lock_unlock(&g_res_commit_mu);

        mtl_sub_begin();
        enc_b_copy_buffer(blit(), b, 0, b, 64, 4);
        mtl_sub_route(1, zero);
        uint64_t f_q1 = mtl_sub_commit();
        CHECK(mtl_fence_mq(f_q1) == 1 && !mtl_fence_done(f_q1), "Q1 gated producer commits on Q1 and stays unfinished");

        if (hold) atomic_store(&g_rx_busy_hold, 1);
        uint64_t segw0 = atomic_load(&g_q2_stat[Q2S_SEGWAIT]);
        mtl_sub_begin();
        uint64_t pre[2] = {0, f_q1};
        mtl_sub_preneed(pre);
        enc_b_copy_buffer(blit(), b, 64, b, 128, 4);
        if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
        g_stat_draw += 64;
        sub_cut();
        uint32_t segs_after = g_sub_segs;
        uint64_t segw_after = atomic_load(&g_q2_stat[Q2S_SEGWAIT]);
        mtl_sub_route(0, pre);
        mtl_sub_commit();
        if (hold) atomic_store(&g_rx_busy_hold, 0);
        rec_drain();
        usleep(50000);
        uint32_t early_dst = *w_dst;
        gate.signaledValue = 1;
        mtl_finish_gpu();
        CHECK(segs_after == 1 && segw_after == segw0 + 1 && early_dst == sentinel && *w_dst == expected,
              hold ? "held REC_CMT_SEG segment waits on g_q2_pre[1] before flushing onto Q0 and reads 0xa1b2c3d4"
                   : "REC_CMT_SEG segment waits on g_q2_pre[1] before committing onto Q0 and reads 0xa1b2c3d4");
    }

    // 2. First Q0 segment after present must consume g_q2_pp and wait for previous frame's Q1 work
    {
        mtl_finish_gpu();
        *w_src = stale; *w_dst = sentinel;
        id<MTLSharedEvent> gate = [g_dev newSharedEvent];
        if (!gate) abort();
        rec_drain();
        os_unfair_lock_lock(&g_res_commit_mu);
        [g_q4b waitForEvent:gate value:1];
        os_unfair_lock_unlock(&g_res_commit_mu);

        mtl_sub_begin();
        enc_b_copy_buffer(blit(), b, 0, b, 64, 4);
        mtl_sub_route(1, zero);
        uint64_t f_q1 = mtl_sub_commit();
        mtl_q2_present_mark();
        CHECK(mtl_fence_mq(f_q1) == 1 && g_q2_pp == f_q1, "mtl_q2_present_mark latches unfinished Q1 fence into g_q2_pp");

        uint64_t segw0 = atomic_load(&g_q2_stat[Q2S_SEGWAIT]);
        uint64_t ppw0 = atomic_load(&g_q2_stat[Q2S_PRESENTQ1]);
        mtl_sub_begin();
        enc_b_copy_buffer(blit(), b, 64, b, 128, 4);
        if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
        g_stat_draw += 64;
        sub_cut();
        uint64_t pp_after = g_q2_pp;
        uint64_t segw_after = atomic_load(&g_q2_stat[Q2S_SEGWAIT]);
        uint64_t ppw_after = atomic_load(&g_q2_stat[Q2S_PRESENTQ1]);
        mtl_sub_route(0, zero);
        mtl_sub_commit();
        rec_drain();
        usleep(50000);
        uint32_t early_dst = *w_dst;
        gate.signaledValue = 1;
        mtl_finish_gpu();
        CHECK(pp_after == 0 && segw_after == segw0 + 1 && ppw_after == ppw0 + 1 && early_dst == sentinel && *w_dst == expected,
              "first Q0 segment after present consumes g_q2_pp, blocks before Q1 completes, and reads 0xa1b2c3d4");
    }

    // 3. mtl_sub_preneed is monotonic within a submission and reset at mtl_sub_begin
    {
        mtl_sub_begin();
        int cleared = (g_q2_pre[0] == 0 && g_q2_pre[1] == 0);
        uint64_t hi[2] = {10, 100}, lo[2] = {5, 50};
        mtl_sub_preneed(hi);
        mtl_sub_preneed(lo);
        int kept = (g_q2_pre[0] == 10 && g_q2_pre[1] == 100);
        g_q2_pre[0] = g_q2_pre[1] = 0;
        mtl_sub_route(0, zero);
        mtl_sub_commit();
        CHECK(cleared && kept, "mtl_sub_preneed resets on mtl_sub_begin and preserves higher q2_haz/preneed fences");
    }

    mtl_finish_gpu();
    res_remove(b); res_commit();
}

static void test_allocator_fb_gate_and_q1_pool(void) {
    printf("=== test_allocator_fb_gate_and_q1_pool ===\n");
    mtl_finish_gpu();
    uint64_t f_cur = atomic_load(&g_fence);
    if (f_cur) mtl_wait_at(f_cur, UINT64_MAX, WS_ALLOC);
    uint64_t zero[2] = {0, 0};

    // 1. post_early (DM_NVN_FAST_WAKE) must advance g_done without advancing g_fb_done / WS_ALLOC
    {
        uint64_t saved_f = atomic_load(&g_fence);
        uint64_t base = saved_f + 200;
        uint64_t f0 = base + 1, f1 = base + 2;
        synth_reset(f1, base, base, base);
        synth_set_mq(f0, 0);
        synth_set_mq(f1, 1);
        atomic_store_explicit(&g_q2_dep[f0 % POST_RING], 0, memory_order_release);
        atomic_store_explicit(&g_q2_dep[f1 % POST_RING], f0, memory_order_release);
        post_rec *r0 = &g_postr[f0 % POST_RING], *r1 = &g_postr[f1 % POST_RING];
        post_rec s0 = *r0, s1 = *r1;
        *r0 = (post_rec){0}; atomic_store(&r0->fence, f0);
        *r1 = (post_rec){0}; atomic_store(&r1->fence, f1);

        // Early wake on f0 advances g_done, NOT g_fb_done
        post_early(f0);
        CHECK(atomic_load(&g_done) == f0 && atomic_load(&g_fb_done) == base && !wait_done(f0, WS_ALLOC),
              "post_early advances g_done without unlocking WS_ALLOC / g_fb_done");

        // Real feedback on Q1 f1 (with g_q2_dep[f1] = f0) advances g_done to f1, but g_fb_done must wait for Q0 f0's real feedback
        post_complete(f1, 0, 0);
        CHECK(atomic_load(&g_done) == f1 && atomic_load(&g_fb_done) == base && !wait_done(f0, WS_ALLOC) && !wait_done(f1, WS_ALLOC),
              "Q1 feedback via g_q2_dep advances g_done without unlocking g_fb_done before Q0 real feedback");

        // Once Q0 f0's real feedback arrives, g_fb_done catches up through f1
        post_complete(f0, 0, 0);
        CHECK(atomic_load(&g_fb_done) == f1 && wait_done(f0, WS_ALLOC) && wait_done(f1, WS_ALLOC),
              "Q0 real feedback advances g_fb_done through both f0 and f1 and unlocks WS_ALLOC");

        *r0 = s0; *r1 = s1;
        atomic_store_explicit(&g_q2_dep[f1 % POST_RING], 0, memory_order_release);
        synth_reset(saved_f, saved_f, saved_f, saved_f);
        synth_events(saved_f);
    }

    // 2. Real Q0 and Q1 submissions in the same frame use disjoint MTL4CommandAllocator pools, while consecutive Q1 submits share Q1's allocator
    {
        mtl_set_frame(atomic_load(&g_cur_frame) + 1);
        mtl_sub_alloc_q(0);
        mtl_sub_begin();
        id<MTL4CommandAllocator> a0 = cur_alloc4();
        mtl_sub_route(0, zero);
        uint64_t fq0 = mtl_sub_commit();

        mtl_sub_alloc_q(1);
        mtl_sub_begin();
        id<MTL4CommandAllocator> a1 = cur_alloc4();
        int q1_flag = g_alloc_cur_q;
        mtl_sub_route(1, zero);
        uint64_t fq1 = mtl_sub_commit();

        mtl_sub_alloc_q(1);
        mtl_sub_begin();
        id<MTL4CommandAllocator> a1b = cur_alloc4();
        dispatch_semaphore_t fb_gate = xq_hold();
        mtl_sub_route(1, zero);
        uint64_t fq1b = mtl_sub_commit();

        CHECK(a0 != nil && a1 != nil && a0 != a1 && q1_flag == 1 && (allocprof_level() == 2 ? (a1b != a1) : (a1b == a1)),
              "Q0 and Q1 take disjoint MTL4CommandAllocators in the same frame, and consecutive Q1 submits share Q1's allocator");

        // 3. A Q1-hinted submission that falls back to Q0 while sharing Q1's allocator orders Q0 behind
        //    the prior Q1 fence on that allocator and clears g_q1_alloc_used so later Q1 submits do not share it
        mtl_sub_alloc_q(1);
        mtl_sub_begin();
        mtl_sub_route(0, zero);
        uint64_t fkept = mtl_sub_commit();
        int used_after_kept = g_q1_alloc_used;
        uint64_t kept_dep = atomic_load_explicit(&g_q2_dep[fkept % POST_RING], memory_order_acquire);
        dispatch_semaphore_signal(fb_gate);

        CHECK(used_after_kept == 0,
              "Q1-hinted submission routed to Q0 clears g_q1_alloc_used to stop cross-queue allocator sharing");
        CHECK(allocprof_level() == 2 || kept_dep >= fq1b,
              "Q1-hinted fallback sharing Q1's allocator orders Q0 behind the prior Q1 submission on that allocator");
        CHECK(mtl_wait_at(fkept, 5000000000ull, WS_ALLOC) && atomic_load(&g_fb_done) >= fkept && fkept > fq1b && fq1b > fq1 && fq1 > fq0,
              "real feedback advances g_fb_done through interleaved Q0/Q1 submissions");
    }
}

static int feed_queue_window(q2_tuner *s, unsigned waits, unsigned draws, double median, double tail) {
    int action = Q2_STAY;
    for (unsigned i = 0; i < Q2_SETTLE + Q2_SAMPLES; i++)
        action = q2_tune_step(s, 11, waits, waits, draws, 100, i % 5 == 0 ? tail : median);
    return action;
}

static void test_queue_tuning(void) {
    q2_tuner s = {0};
    CHECK(feed_queue_window(&s, 0, 2000, 14, 17) == Q2_STAY && !s.single, "independent compute stays asynchronous");
    CHECK(feed_queue_window(&s, 4, 2000, -1, -1) == Q2_STAY && !s.single, "no trial without GPU timestamps");
    CHECK(feed_queue_window(&s, 4, 2000, 3, 5) == Q2_STAY && !s.single, "light GPU workloads stay asynchronous");
    CHECK(feed_queue_window(&s, 4, 2000, 14, 17) == Q2_TRY_SINGLE && s.single, "test one queue after repeated two-way waits");
    q2_tuner start = s;
    CHECK(feed_queue_window(&s, 0, 2000, 13.8, 14.5) == Q2_KEEP_SINGLE && s.selected, "keep a measured p90 improvement");
    for (int i = 0; i < 180; i++) q2_tune_step(&s, 11, 0, 0, 400, 20, -1);
    CHECK(s.selected && s.single, "camera motion alone does not restart the trial");
    for (int i = 0; i < 59; i++) q2_tune_step(&s, 1, 0, 0, 2000, 100, -1);
    CHECK(s.single && q2_tune_step(&s, 1, 0, 0, 2000, 100, -1) == Q2_NEW_STREAM && !s.single,
          "a different compute workload restores the second queue");
    s = start;
    CHECK(feed_queue_window(&s, 0, 2000, 14.2, 14.5) == Q2_RETURN_MULTI && !s.single, "reject a median regression");
    CHECK(feed_queue_window(&s, 4, 2000, 14, 17) == Q2_STAY && s.cool, "a failed trial does not oscillate");
    s = start;
    CHECK(feed_queue_window(&s, 0, 2000, 13.8, 16.9) == Q2_RETURN_MULTI, "reject noise in slow frames");
    s = start;
    CHECK(feed_queue_window(&s, 0, 1000, 8, 12) == Q2_RETURN_MULTI, "reject an easier scene");
    s = start;
    CHECK(feed_queue_window(&s, 0, 2000, -1, -1) == Q2_RETURN_MULTI, "missing probe samples cannot win");
}

int main(void) {
    test_queue_tuning();
    setenv("DM_NVN_ENC_THREAD", "1", 0);   // the Makefile also runs it with 0 (direct encoding) and with DM_NVN_MTLQ2=0
    setenv("DM_NVN_SUB_MERGE", "1", 1);
    setenv("DM_NVN_INVALIDATE_WAIT", "1", 1);
    mtl_init();
    if (!g_q2_mode) { test_cross_queue_completion(); printf("t_mtlq2: %d/%d checks passed\n", checks - fails, checks); return fails ? 1 : 0; }
    CHECK(g_q2_mode == 1 && !q2_active() && g_q4b == nil,
          "DM_NVN_MTLQ2 defaults on (g_q2_mode==1) but keeps g_q4b lazy/inactive until activation");
    // Run one real Q0 submission before activation so lazy activation exercises draining in-flight Q0 work
    uint64_t zero_need[2] = {0, 0};
    mtl_sub_begin();
    mtl_sub_route(0, zero_need);
    uint64_t f_pre = mtl_sub_commit();
    mtl_q2_activate();
    if (!q2_active()) {
        printf("SKIP: Metal 4 second queue unavailable on this device\n");
        return 0;
    }
    CHECK(q2_active() && g_q4b != nil && g_evq[0].signaledValue >= f_pre && g_evq[1].signaledValue >= f_pre && atomic_load(&g_qdone[0]) >= f_pre && atomic_load(&g_qdone[1]) >= f_pre,
          "mtl_q2_activate drains prior Q0 work and initializes g_evq/g_qdone to pre-activation fence");
    test_waitsync_intervening_q0_and_barrier();
    test_cross_queue_completion();
    test_qf2_and_sync();
    test_rc_gpu_fence_ooo();
    test_compact_ops_and_chain();
    test_q1_state_and_sub_merge_and_wait_publish();
    test_guard1a_up_flush_cpu_path();
    test_guard1b_fast_freed_event_write();
    test_guard2_ub_snap_um_overlay();
    test_symmetric_hazard_tracker();
    test_treg_hazard_key_cache();
    test_segment_cut_q1_waits();
    test_allocator_fb_gate_and_q1_pool();
    test_gpu_lost_release_events();
    printf("t_mtlq2: %d/%d checks passed\n", checks - fails, checks);
    return fails ? 1 : 0;
}
