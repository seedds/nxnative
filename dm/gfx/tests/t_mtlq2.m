// Unit tests for DM_NVN_MTLQ2 cross-queue correctness, qf[2] tracking,
// out-of-order rc_gpu_fence completion, g_rp_wrote_buf save/restore,
// SUB_MERGE=1 preservation on Q0 + deferred RO_NOTE, compact op classification,
// Q1->Q0 full-barrier enforcement, and rec_publish() in mtl_q2_wait_q0.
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
    atomic_store(&g_qdone[0], q0_done);
    atomic_store(&g_qdone[1], q1_done);
    atomic_store(&g_rc_complete, done_all);
    atomic_store(&g_rc_qcomplete[0], q0_done);
    atomic_store(&g_rc_qcomplete[1], q1_done);
    memset((void *)g_fmq, 0, sizeof g_fmq);
    memset((void *)g_fdone, 0, sizeof g_fdone);
}
static void synth_set_mq(uint64_t f, uint8_t mq) {
    atomic_store_explicit(&g_fmq[f % POST_RING], mq, memory_order_release);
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
    // Reset synthetic state BEFORE mtl_finish_gpu() so g_fence matches real GPU work
    uint64_t real_f = atomic_load(&g_fence);
    synth_reset(real_f, real_f, real_f, real_f);
    if (g_evq[0]) g_evq[0].signaledValue = real_f;
    if (g_evq[1]) g_evq[1].signaledValue = real_f;
    g_q2_waited[0] = g_q2_waited[1] = 0;
    mtl_finish_gpu();

    // 1. g_rp_wrote_buf save/restore across a real Q1 compute submission
    g_cur_serial = 100;
    g_m0_serial = 100;
    g_m0_rel = 1;
    g_m0_gb = NVN_BARRIER_ORDER_PRIMITIVES_BIT;
    g_m0_wb = 1;
    mtl_sub_begin();
    id<MTL4ComputeCommandEncoder> ce = [g_cb computeCommandEncoder];
    m4_end(ce);
    CHECK(g_rp_wrote_buf == 0, "m4_end cleared g_rp_wrote_buf inside Q1 piece");
    uint64_t zero_need[2] = {0, 0};
    mtl_sub_route(1, zero_need);
    uint64_t f_q1 = mtl_sub_commit();
    CHECK(f_q1 > 0 && mtl_sub_mq() == 1, "submission routed to Q1");
    CHECK(g_last_end_relaxed == 1 && g_game_barrier == NVN_BARRIER_ORDER_PRIMITIVES_BIT && g_rp_wrote_buf == 1,
          "Q1 piece restored g_last_end_relaxed, g_game_barrier, and g_rp_wrote_buf");

    // Test (c): Q0 relaxed draw -> Q1 compute + handoff -> Q0 draw forces g_last_end_relaxed == 0
    mtl_q2_force_full_barrier();
    mtl_sub_begin();
    CHECK(g_last_end_relaxed == 0, "Q1->Q0 handoff forces g_last_end_relaxed==0 (full barrier, not skipped)");
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();

    // 2. mtl_q2_wait_q0 publishes RO_Q2_WAIT + RO_NOTE even when deduplicated
    mtl_finish_gpu();
    uint64_t f_cur = atomic_load(&g_fence);
    uint64_t fake_q1 = f_cur + 1;
    atomic_store_explicit(&g_fmq[fake_q1 % POST_RING], 1, memory_order_release);
    atomic_store(&g_fence, fake_q1);
    uint64_t seq0 = g_q2_wait_seq;
    mtl_q2_wait_q0(fake_q1);
    CHECK(g_q2_wait_seq == seq0 + 1, "mtl_q2_wait_q0 incremented g_q2_wait_seq on first call");
    // Second call with same fence is deduplicated by q2_wait_claim but MUST still emit RO_NOTE + rec_publish()
    mtl_q2_wait_q0(fake_q1);
    CHECK(g_q2_wait_seq == seq0 + 2, "mtl_q2_wait_q0 still emits RO_NOTE when wait is deduplicated");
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
        mtl_sub_begin();
        mtl_sub_route(1, zero_need);
        uint64_t f1 = mtl_sub_commit();
        // Wait briefly for encode thread to process RO_COMMIT(f0) + RO_Q2_COMMIT(f1) + RO_NOTE(f1) while f0 stays held
        for (int i = 0; i < 100 && (!atomic_load(&g_rx_held) || atomic_load(&g_rx_queued) > 1); i++) usleep(2);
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

static void test_guard3_per_texture_fences(void) {
    printf("=== test_guard3_per_texture_fences ===\n");
    mtl_finish_gpu();
    memset(g_q2_tex, 0, sizeof g_q2_tex);
    g_q2_tex_over_q0 = g_q2_tex_over_q1 = 0;

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];
    id<MTLTexture> view = [tex newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
    CHECK(tex != nil && view != nil, "Guard #3 setup: created test texture and view");

    uint64_t zero_need[2] = {0, 0};
    // 1. Q0 writes tex -> stamps q0_write_fence = f0
    mtl_sub_begin();
    q2_tex_note_write(tex);
    mtl_sub_route(0, zero_need);
    uint64_t f0 = mtl_sub_commit();
    CHECK(q2_tex_get_q0_write(q2_tex_root(tex)) == f0, "Guard #3: Q0 commit stamps q0_write_fence on written texture");

    // 2. Hold fake_f0 = f_base + 1 unfinished synthetically; Q1 reads view (unwraps to tex) -> Q1 must wait on Q0
    mtl_finish_gpu();
    uint64_t f_base = atomic_load(&g_fence);
    uint64_t fake_f0 = f_base + 1;
    synth_reset(fake_f0, f_base, f_base, f_base);
    synth_set_mq(fake_f0, 0);
    q2_tex_stamp(q2_tex_root(tex), 0, fake_f0);
    g_q2_waited[0] = g_q2_waited[1] = 0;

    uint64_t q1w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q1]);
    mtl_sub_begin();
    q2_tex_note_read(view);
    mtl_sub_route(1, zero_need);
    uint64_t f1 = mtl_sub_commit();
    CHECK(atomic_load(&g_q2_stat[Q2S_WAIT_Q1]) == q1w0 + 1 && q2_tex_get_q1_read(q2_tex_root(tex)) == f1,
          "Guard #3: Q1 reading view of Q0-written texture waits on Q0 and stamps q1_read_fence");

    // Release fake_f0 so Q1's CB executes and post_complete advances g_done through fake_f0 and f1
    atomic_store_explicit(&g_fdone[fake_f0 % POST_RING], fake_f0, memory_order_release);
    q2_ev_raise(0, fake_f0);
    mtl_finish_gpu();

    // 3. Hold fake_f1 = f_base2 + 1 unfinished synthetically; Q0 writes tex -> Q0 must wait on Q1 and raise g_q2_pre[1]
    uint64_t f_base2 = atomic_load(&g_fence);
    uint64_t fake_f1 = f_base2 + 1;
    synth_reset(fake_f1, f_base2, f_base2, f_base2);
    synth_set_mq(fake_f1, 1);
    q2_tex_stamp(q2_tex_root(tex), 1, fake_f1);
    g_q2_waited[0] = g_q2_waited[1] = 0;

    uint64_t q0w0 = atomic_load(&g_q2_stat[Q2S_WAIT_Q0]);
    mtl_sub_begin();
    q2_tex_note_write(tex);
    int pre_raised = (g_q2_pre[1] >= fake_f1);
    mtl_sub_route(0, zero_need);
    mtl_sub_commit();
    CHECK(pre_raised && atomic_load(&g_q2_stat[Q2S_WAIT_Q0]) == q0w0 + 1,
          "Guard #3: Q0 writing Q1-read texture raises g_q2_pre[1] and waits on Q1");

    // Release fake_f1 cleanly
    atomic_store_explicit(&g_fdone[fake_f1 % POST_RING], fake_f1, memory_order_release);
    q2_ev_raise(1, fake_f1);
    g_q2_waited[0] = g_q2_waited[1] = 0;
    mtl_finish_gpu();
}

int main(void) {
    setenv("DM_NVN_MTLQ2", "1", 1);
    setenv("DM_NVN_ENC_THREAD", "1", 1);
    setenv("DM_NVN_SUB_MERGE", "1", 1);
    setenv("DM_NVN_INVALIDATE_WAIT", "1", 1);
    mtl_init();
    if (!g_q4b) {
        printf("SKIP: Metal 4 second queue unavailable on this device\n");
        return 0;
    }
    test_qf2_and_sync();
    test_rc_gpu_fence_ooo();
    test_compact_ops_and_chain();
    test_q1_state_and_sub_merge_and_wait_publish();
    test_guard1a_up_flush_cpu_path();
    test_guard1b_fast_freed_event_write();
    test_guard2_ub_snap_um_overlay();
    test_guard3_per_texture_fences();
    printf("t_mtlq2: %d/%d checks passed\n", checks - fails, checks);
    return fails ? 1 : 0;
}
