// CPU-only frame-generation policy regression tests. No Metal device or game.
// clang -std=c11 -Wall -Wextra -Werror -pthread t_fg_policy.c -o /tmp/t_fg_policy
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include "../nvn/nvn_fg_policy.h"

static int checks, failures;
#define CHECK(c, why) do { checks++; if (!(c)) { failures++; fprintf(stderr, "FAIL line %d: %s\n", __LINE__, why); } } while (0)

static dm_fg_admission good(void) {
    return (dm_fg_admission){
        .now_ns = 1000000000, .target_period_ns = 33333333,
        .display_interval_ns = 16666667, .cadence_tolerance_ns = 1000,
        .sample_end_ns = 980000000, .max_sample_age_ns = 100000000,
        .sample_total_ns = 23000000, .additional_gpu_ns = 8000000,
        .predicted_ready_ns = 1007000000, .deadline_ns = 1008000000,
        .max_queued_real_frames = 1, .capable = 1, .cadence_valid = 1, .deadline_valid = 1
    };
}

static void admission(void) {
    CHECK(dm_fg_sample_due(1,0,100,0), "first scaled opportunity");
    CHECK(!dm_fg_sample_due(15,16,1999999999,1000000000), "cost window still current");
    CHECK(dm_fg_sample_due(15,16,2000000000,1000000000), "refresh after sparse generation");
    CHECK(dm_fg_sample_due(16,16,1500000000,1000000000), "preserve normal sampling interval");
    CHECK(!dm_fg_sample_due(16,16,999,1000), "clock reversal cannot force a sample");
    CHECK(!dm_fg_sample_due(16,UINT64_MAX,3000000000,1), "failed counter heap remains disabled");
    CHECK(dm_fg_base_eligible(30), "30 fps cap survives fine pacing");
    CHECK(!dm_fg_base_eligible(0) && !dm_fg_base_eligible(40) && !dm_fg_base_eligible(60)
           && !dm_fg_base_eligible(120), "uncapped, movie and higher base rates are ineligible");
    dm_fg_admission a = good();
    CHECK(dm_fg_admit(&a) == DM_FG_ADMIT, "fixed 60 Hz with measured headroom and a reserved slot");
    a.display_interval_ns = 8333333;
    CHECK(dm_fg_admit(&a) == DM_FG_ADMIT, "measured 120 Hz opportunity is not rejected because capability is above 60");
    a = good(); a.cadence_valid = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_CADENCE, "a capable GPU and nominal rate do not establish cadence");
    a = good(); a.display_interval_ns = 20000000;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_CADENCE, "50 Hz cannot provide two uniform display slots per 30 Hz frame");
    a = good(); a.capable = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_CAPABILITY, "cadence cannot override missing interpolation support");
    a = good(); a.sample_total_ns = 34670000;
    CHECK(dm_fg_admit(&a) == DM_FG_GPU_BUDGET, "observed overloaded baseline is rejected before expensive work");
    a = good(); a.sample_total_ns = 31000000; a.sample_has_generation = 1;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_BASE_TIMING, "combined GPU cost is not mistaken for baseline");
    a.sample_generation_measured = 1; a.sample_generation_ns = 8000000;
    CHECK(dm_fg_admit(&a) == DM_FG_ADMIT, "measured generated cost is removed exactly once before reserve");
    a.sample_generation_ns = 31000000;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_BASE_TIMING, "invalid subtraction cannot create free GPU budget");
    a = good(); a.sample_has_generation = 1; a.sample_is_same_generated_path = 1;
    a.sample_total_ns = 31000000; a.additional_gpu_ns = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_ADMIT, "same generated path compares measured full cost without a second reserve");
    a.sample_total_ns = 35000000;
    CHECK(dm_fg_admit(&a) == DM_FG_GPU_BUDGET, "measured overloaded generated path is still rejected");
    a.sample_total_ns = 31000000; a.additional_gpu_ns = 8000000;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_BASE_TIMING, "same generated path must not double-reserve the estimate");
    a.additional_gpu_ns = 0; a.sample_has_generation = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_BASE_TIMING, "path annotation cannot silently bypass baseline-only reserve");
    a = good(); a.sample_generation_ns = 10000000;
    CHECK(dm_fg_admit(&a) == DM_FG_ADMIT, "stray generated timing never subtracts from a baseline-only sample");
    a = good(); a.sample_total_ns = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_BASE_TIMING, "missing GPU timing is not zero-cost work");
    a = good(); a.sample_end_ns = a.now_ns + 1;
    CHECK(dm_fg_admit(&a) == DM_FG_STALE_TIMING, "mixed or reversed clocks are rejected");
    a = good(); a.sample_end_ns = 1;
    CHECK(dm_fg_admit(&a) == DM_FG_STALE_TIMING, "stale light scene cannot admit a new heavy scene");
    a = good(); a.queued_real_frames = 2;
    CHECK(dm_fg_admit(&a) == DM_FG_QUEUE_BUSY, "generation does not add work ahead of queued genuine frames");
    a = good(); a.deadline_valid = 0;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_DEADLINE, "recent FPS alone does not establish a presentation opportunity");
    a = good(); a.predicted_ready_ns = a.deadline_ns + 1;
    CHECK(dm_fg_admit(&a) == DM_FG_MISSED_DEADLINE, "work predicted after the slot is rejected");
    a = good(); a.deadline_ns = a.now_ns;
    CHECK(dm_fg_admit(&a) == DM_FG_MISSED_DEADLINE, "expired presentation cannot be recovered by enqueueing");
    a = good(); a.additional_gpu_ns = UINT64_MAX;
    CHECK(dm_fg_admit(&a) == DM_FG_GPU_BUDGET, "cost overflow cannot admit impossible work");
    a = good(); a.display_interval_ns = UINT64_MAX;
    CHECK(dm_fg_admit(&a) == DM_FG_NO_CADENCE, "interval overflow cannot admit impossible cadence");
}

static void ownership(void) {
    dm_fg_slot s = {0};
    CHECK(dm_fg_slot_reusable(&s), "unused slot is available");
    s.composition_submitted = 10; s.queued = 1;
    CHECK(!dm_fg_slot_reusable(&s), "composing a queued candidate owns its allocator");
    s.queued = 0; // A failed genuine present or queue discard must not imply GPU completion.
    CHECK(!dm_fg_slot_reusable(&s), "real-frame failure cannot retire unfinished composition");
    s.composition_done = 10; s.queued = 1;
    CHECK(!dm_fg_slot_reusable(&s), "completed composition remains owned by its queued candidate");
    s.queued = 0; s.reader_submitted = 12;
    CHECK(!dm_fg_slot_reusable(&s), "generated display reader still owns the slot");
    s.reader_done = 11;
    CHECK(!dm_fg_slot_reusable(&s), "an older completion cannot retire this reader");
    s.reader_done = 12;
    CHECK(dm_fg_slot_reusable(&s), "both GPU uses completed and queue ownership released");
    s.composition_submitted = 13;
    CHECK(!dm_fg_slot_reusable(&s), "next composition must wait for its own completion");
}

static _Atomic uint64_t outcome_state;
static _Atomic unsigned winners;
static _Atomic int start;
static void *finish_thread(void *arg) {
    dm_fg_outcome result = *(dm_fg_outcome *)arg;
    while (!atomic_load(&start)) sched_yield();
    if (dm_fg_finish_once(&outcome_state, 42, result)) atomic_fetch_add(&winners, 1);
    return NULL;
}

static void outcomes(void) {
    CHECK(!dm_fg_finish_once(&outcome_state, 0, DM_FG_REJECTED_LATE), "ordinary late genuine frame has no candidate outcome");
    CHECK(dm_fg_attempt_begin(&outcome_state, 41), "candidate token initialized");
    CHECK(dm_fg_finish_once(&outcome_state, 41, DM_FG_DROPPED), "dropped presentation has one terminal outcome");
    CHECK(!dm_fg_finish_once(&outcome_state, 41, DM_FG_PRESENTED), "duplicate callback cannot change a terminal result");
    CHECK(dm_fg_attempt_begin(&outcome_state, 42), "slot reused with a fresh identity");
    CHECK(!dm_fg_attempt_begin(&outcome_state, 43), "unresolved candidate cannot be overwritten");
    CHECK(!dm_fg_finish_once(&outcome_state, 41, DM_FG_PRESENTED), "old callback cannot finish new candidate");
    CHECK(!dm_fg_finish_once(&outcome_state, 42, DM_FG_PENDING), "pending is not a terminal outcome");
    pthread_t threads[8]; dm_fg_outcome terminal[8]; int made = 0;
    for (int i = 0; i < 8; i++) {
        terminal[i] = i & 1 ? DM_FG_PRESENTED : DM_FG_FAILED;
        if (pthread_create(&threads[i], NULL, finish_thread, &terminal[i])) break;
        made++;
    }
    atomic_store(&start, 1);
    for (int i = 0; i < made; i++) pthread_join(threads[i], NULL);
    CHECK(made == 8 && atomic_load(&winners) == 1, "concurrent completion paths count exactly one terminal outcome");
    CHECK(!dm_fg_attempt_begin(&outcome_state, 42), "old identity cannot be reused after completion");
    CHECK(!dm_fg_attempt_begin(&outcome_state, DM_FG_ATTEMPT_MAX + 1), "identity overflow is rejected");
}

static void latency(void) {
    uint64_t ns = 123;
    CHECK(!dm_fg_latency_ns(0, 100, &ns) && ns == 123, "missing enqueue timestamp remains unmeasured");
    CHECK(!dm_fg_latency_ns(100, 0, &ns) && ns == 123, "unpresented/dropped drawable has no latency sample");
    CHECK(!dm_fg_latency_ns(100, 99, &ns) && ns == 123, "out-of-order timestamps are not negative latency");
    CHECK(dm_fg_latency_ns(100, 150, &ns) && ns == 50, "enqueue-to-screen duration is measured without claiming input latency");
}

static void pair_timing(void) {
    const uint64_t now=1000000000, frame=33333333, tol=1000;
    dm_fg_cadence c={7,1008000000,16666667}; dm_fg_pair p={0};
    CHECK(dm_fg_pair_plan(&c,now,now+frame,0,frame,tol,&p),"60 Hz pair can be reserved on observed ticks");
    CHECK(p.generated_ns==1024666667 && p.real_ns==1041333334,"60 Hz pair uses consecutive ticks in temporal order");
    CHECK(dm_fg_pair_valid(&p,&c,now,tol),"unchanged epoch and phase validate the reservation");
    dm_fg_cadence later=c; later.next_tick_ns+=c.interval_ns;
    CHECK(dm_fg_pair_valid(&p,&later,1010000000,tol),"a newer observation of the same phase does not retarget the pair");
    CHECK(!dm_fg_pair_valid(&p,&later,p.generated_ns,tol),"expired generated target is rejected rather than moved later");
    CHECK(dm_fg_pair_real_target(&p,0,now)==0,"rejected generation keeps ordinary real-frame fallback");
    CHECK(dm_fg_pair_real_target(&p,1,now)==p.real_ns,"accepted pair retains its absolute genuine target");
    CHECK(dm_fg_pair_real_target(&p,1,p.real_ns)==0,"late genuine frame falls back immediately instead of being dropped");
    later=c; later.epoch++;
    CHECK(!dm_fg_pair_valid(&p,&later,now,tol),"same-Hz display change invalidates the old epoch");
    later=c; later.next_tick_ns+=c.interval_ns/2;
    CHECK(!dm_fg_pair_valid(&p,&later,now,tol),"phase shift invalidates a pair even if refresh is unchanged");
    later=c; later.interval_ns=8333333;
    CHECK(!dm_fg_pair_valid(&p,&later,now,tol),"refresh transition invalidates old targets");
    c=(dm_fg_cadence){8,1004000000,8333333};
    CHECK(dm_fg_pair_plan(&c,now,now+frame,0,frame,tol,&p),"120 Hz pair can be reserved on observed ticks");
    CHECK(p.real_ns-p.generated_ns==2*c.interval_ns,"30-to-60 pair on120 Hz separates by two ticks, not one");
    uint64_t previous=p.real_ns;
    c.next_tick_ns+=4*c.interval_ns;
    CHECK(dm_fg_pair_plan(&c,now+frame,now+2*frame,previous,frame,tol,&p)&&p.generated_ns>previous,"next pair follows the preceding real frame chronologically");
    CHECK(!dm_fg_pair_plan(&c,now+frame,now+2*frame,p.real_ns,frame,tol,&p),"overlapping pair cannot overtake the previous real frame");
    c=(dm_fg_cadence){9,1006000000,11111111};
    CHECK(!dm_fg_pair_plan(&c,now,now+frame,0,frame,tol,&p),"90 Hz has no uniform16.67 ms pair spacing");
    c=(dm_fg_cadence){9,1006000000,20000000};
    CHECK(!dm_fg_pair_plan(&c,now,now+frame,0,frame,tol,&p),"50 Hz has no uniform30-to-60 opportunity");
    c=(dm_fg_cadence){9,UINT64_MAX-10,10};
    CHECK(!dm_fg_pair_plan(&c,UINT64_MAX-20,UINT64_MAX-1,0,40,1,&p),"pair-target overflow is rejected");
}

static void history_and_cost(void) {
    CHECK(dm_fg_history_reset(2,1,0,1),"captured previous colour without previous encode requires reset");
    CHECK(!dm_fg_history_reset(3,2,2,1),"consecutive capture and interpolation preserve SDK history");
    CHECK(dm_fg_history_reset(4,2,2,1),"skipped source frame invalidates temporal correspondence");
    CHECK(dm_fg_history_reset(5,4,3,1),"budget skip cannot claim the last capture was the last interpolation");
    CHECK(dm_fg_history_reset(5,4,4,0),"invalid depth/camera history requires reset");
    CHECK(dm_fg_history_reset(0,UINT64_MAX,UINT64_MAX,1),"frame-number wrap does not create valid history");
    dm_fg_cost c={0};
    CHECK(!dm_fg_cost_fresh(&c,1000,100),"absent GPU phase timing remains unknown");
    CHECK(!dm_fg_cost_record(&c,1,0,20),"missing GPU start is not a cost measurement");
    CHECK(!dm_fg_cost_record(&c,1,30,20),"reversed GPU timestamps are rejected");
    CHECK(dm_fg_cost_record(&c,1,900,950)&&c.duration_ns==50,"actual completed scope records its own duration");
    CHECK(dm_fg_cost_fresh(&c,1000,100),"recent completed scope is measurable");
    CHECK(!dm_fg_cost_fresh(&c,1100,100),"old phase timing is explicitly stale");
    CHECK(!dm_fg_cost_fresh(&c,940,100),"future completion cannot be fresh");
    CHECK(!dm_fg_cost_record(&c,2,800,900)&&c.attempt==1,"out-of-order feedback does not replace a newer sample");
    uint64_t ready=123;
    CHECK(!dm_fg_remaining_ready(1000,1100,50,0,&ready)&&ready==123,"an unmeasured remainder cannot masquerade as predicted readiness");
    CHECK(dm_fg_remaining_ready(1000,1100,50,1,&ready)&&ready==1150,"backlogged queue frontier precedes measured remaining work");
    CHECK(dm_fg_remaining_ready(1000,900,50,1,&ready)&&ready==1050,"completed upstream GPU work is not charged again");
    CHECK(!dm_fg_remaining_ready(1000,UINT64_MAX-10,50,1,&ready),"readiness overflow remains unknown");
}

static void camera_shape(void) {
    uint64_t laptop = ((uint64_t)1200 << 32) | 1920;
    float ar, angle;
    CHECK(dm_fg_expanded_camera(laptop,1440,900,1920,1200,1,-1.6f,&ar,&angle)
          && fabsf(ar-1.6f)<1e-5f && fabsf(angle-1.1171986f)<1e-5f,"16:10 projection and vertical angle");
    CHECK(dm_fg_expanded_camera(laptop,953,596,1920,1200,1,1.6f,&ar,&angle),"rounded scene");
    CHECK(!dm_fg_expanded_camera(laptop,1440,900,1920,1200,1,1.77778f,&ar,&angle),"stale projection");
    CHECK(!dm_fg_expanded_camera(laptop,1440,900,1920,1080,1,1.6f,&ar,&angle),"wrong output");
    CHECK(!dm_fg_expanded_camera(laptop,1280,720,1920,1200,1,1.6f,&ar,&angle),"wrong input");
    CHECK(!dm_fg_expanded_camera(laptop,1440,900,1920,1200,0,NAN,&ar,&angle),"invalid projection");
    CHECK(dm_fg_camera_shape_verified(1920,1080),"original 16:9 scene keeps frame-generation eligibility");
    CHECK(dm_fg_camera_shape_verified(2560,1440),"original 16:9 reconstructed canvas keeps eligibility");
    CHECK(dm_fg_camera_shape_verified(683,384),"DRS integer rounding does not disable the original aspect");
    CHECK(dm_fg_camera_shape_verified(953,536),"captured rounded DRS scene remains eligible");
    CHECK(!dm_fg_camera_shape_verified(1920,1200),"16:10 requires verified camera metadata before frame generation");
    CHECK(!dm_fg_camera_shape_verified(1920,1344),"rounded taller canvas is not treated as the original camera");
    CHECK(!dm_fg_camera_shape_verified(1920,1440),"4:3 requires verified camera metadata");
    CHECK(!dm_fg_camera_shape_verified(1920,1104),"nearest supported taller output is outside pixel-rounding tolerance");
    CHECK(!dm_fg_camera_shape_verified(0,1080) && !dm_fg_camera_shape_verified(1920,0),"missing scene dimensions fail closed");
    CHECK(dm_fg_camera_shape_verified(UINT64_MAX,UINT64_MAX/16*9),"shape comparison does not overflow integer dimensions");
}

static void classic_pairs(void) {
    dm_fg_slot slots[3] = {0};
    CHECK(dm_fg_find_slot(slots,3,1)==1,"begin at selected ring position");
    slots[1].queued=1; slots[2].reader_submitted=42;
    CHECK(dm_fg_find_slot(slots,3,1)==0,"wrap past queued and GPU-owned slots");
    slots[0].composition_submitted=1;
    CHECK(dm_fg_find_slot(slots,3,1)<0,"never overwrite in-flight composition");
    slots[2].reader_done=42;
    CHECK(dm_fg_find_slot(slots,3,1)==2,"reader completion releases only the finished slot");
    CHECK(dm_fg_find_slot(NULL,3,1)<0 && dm_fg_find_slot(slots,0,0)<0,"missing ring");
    CHECK(dm_fg_schedule_real(0,1.016,1),"honor scheduled classic real frame");
    CHECK(!dm_fg_schedule_real(1,1.016,1),"display link owns supplied drawable timing");
    CHECK(!dm_fg_schedule_real(0,1,1.001) && !dm_fg_schedule_real(0,0,1),"late or absent reservation");
    CHECK(!dm_fg_schedule_real(0,INFINITY,1),"invalid timestamp");
    CHECK(dm_fg_capture_contiguous(1,33333334,2,2),"normal capture interval");
    CHECK(!dm_fg_capture_contiguous(1,100000001,2,2),"long gap requires fresh history");
    CHECK(!dm_fg_capture_contiguous(1,33333334,2,3),"route change requires fresh history");
    CHECK(!dm_fg_capture_contiguous(1,1,2,2) && !dm_fg_capture_contiguous(0,1,2,2),"invalid capture interval");
    _Atomic uint64_t token=0;
    CHECK(dm_fg_attempt_begin(&token,1) && dm_fg_finish_once(&token,1,DM_FG_REJECTED_QUEUE)
          && dm_fg_attempt_begin(&token,129),"suspended candidate releases token on wrap");
}

static void phase_timing(void) {
    CHECK(dm_fg_gpu_bound(42,100,130)==30,"overlap cannot count beyond the enclosing GPU interval");
    CHECK(dm_fg_gpu_bound(20,100,130)==20,"GPU idle gaps do not increase the tagged sum");
    CHECK(!dm_fg_gpu_bound(20,0,130) && !dm_fg_gpu_bound(20,130,100),"invalid spans give no timing");
    CHECK(dm_fg_phase_credit(12,10,30,8)==10,"only completed current work is credited");
    CHECK(dm_fg_phase_credit(5,15,30,8)==5,"larger current prefix cannot consume the estimated tail");
    CHECK(dm_fg_phase_credit(27,25,30,8)==22,"protect the full downstream reserve");
    CHECK(!dm_fg_phase_credit(27,25,8,10) && !dm_fg_phase_credit(0,25,30,8),"unknown phase or insufficient sample has zero credit");
    uint64_t duration=0;
    CHECK(dm_fg_phase_ns(500,216500,24000000,&duration) && duration==9000000,"combined MetalFX counter window");
    CHECK(!dm_fg_phase_ns(0,200,24000000,&duration) && !dm_fg_phase_ns(100,UINT64_MAX,24000000,&duration),"invalidated counters");
    CHECK(!dm_fg_phase_ns(300,200,24000000,&duration) && !dm_fg_phase_ns(100,200,0,&duration),"invalid order or frequency");
    CHECK(dm_fg_work_deadline(125,100,33,0)==133 && dm_fg_work_deadline(125,100,33,1)==133,"non-presenting history fits the real period");
    CHECK(dm_fg_work_deadline(125,100,33,2)==125 && dm_fg_work_deadline(125,100,33,4)==125,"all visible candidates must meet their immutable tick");
    CHECK(!dm_fg_work_deadline(90,100,33,0) && !dm_fg_work_deadline(0,100,33,0) && !dm_fg_work_deadline(UINT64_MAX,UINT64_MAX-5,33,0),"warmup never revives invalid timing");
    dm_fg_admission m = good();
    m.excluded_gpu_ns=1500000;
    CHECK(dm_fg_admit(&m)==DM_FG_ADMIT,"separate tail commands fit once");
    m.excluded_gpu_ns=2500000;
    CHECK(dm_fg_admit(&m)==DM_FG_GPU_BUDGET,"separate tail commands must fit baseline budget");
    m.sample_total_ns=32000000; m.additional_gpu_ns=0; m.sample_has_generation=m.sample_is_same_generated_path=1;
    CHECK(dm_fg_admit(&m)==DM_FG_GPU_BUDGET,"combined tags exclude composition and display");
    m.excluded_gpu_ns=1000000;
    CHECK(dm_fg_admit(&m)==DM_FG_ADMIT,"generated path pays its actual tail without another interpolation reserve");
    m.excluded_gpu_ns=UINT64_MAX;
    CHECK(dm_fg_admit(&m)==DM_FG_GPU_BUDGET,"tail cost overflow cannot admit a candidate");
}

static void capture_only(void) {
    dm_fg_admission a = good();
    a.sample_has_generation = a.sample_is_same_generated_path = 1;
    a.sample_total_ns = 32000000;
    a.additional_gpu_ns = 0;
    a.excluded_gpu_ns = 1800000;
    a.deadline_ns = a.now_ns + 32000000;
    a.predicted_ready_ns = a.now_ns + 33200000;
    CHECK(dm_fg_admit(&a)==DM_FG_GPU_BUDGET,"copy must not admit a full generation pass");
    CHECK(dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"narrow GPU miss keeps genuine colour and depth only");
    CHECK(dm_fg_history_reset(301,300,299,1),"capture-only recovery must reset MetalFX");
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,1),"no repeated capture during initial warmup");
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,293,3),"copy rate limit");
    CHECK(dm_fg_capture_only(&a,dm_fg_admit(&a),300,292,3),"copy cooldown expires");
    a.queued_real_frames = 2;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"budget miss cannot hide a queue backlog");
    a.queued_real_frames = 0;
    a.sample_total_ns = 32500000;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"native margin protected");
    a.sample_total_ns = 32000000; a.excluded_gpu_ns = 2500000;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"large GPU misses fail closed");
    a.excluded_gpu_ns = UINT64_MAX;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"malformed tail cannot buy headroom");
    a.excluded_gpu_ns = 1000000;
    CHECK(dm_fg_admit(&a)==DM_FG_MISSED_DEADLINE && dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),
          "copy only on a small deadline miss");
    a.deadline_ns -= 1000000;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"large deadline miss");
    a.deadline_ns = a.now_ns;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"expired deadline");
    a.deadline_ns = a.now_ns + 32000000;
    a.sample_end_ns = 1;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"stale timing");
    a.sample_end_ns = a.now_ns; a.cadence_valid = 0;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"cadence loss");
    a.cadence_valid = 1; a.sample_has_generation = a.sample_is_same_generated_path = 0;
    CHECK(!dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,2),"baseline timing is insufficient");
}

static void continuity(void) {
    dm_fg_admission a = good();
    a.sample_has_generation = a.sample_is_same_generated_path = 1;
    a.sample_total_ns = 32000000; a.additional_gpu_ns = 0; a.excluded_gpu_ns = 1500000;
    a.deadline_ns = a.now_ns + 32000000; a.predicted_ready_ns = a.now_ns + 33000000;
    int recovery = dm_fg_capture_only(&a,dm_fg_admit(&a),300,0,3);
    uint64_t latest = 5u<<8, shown = latest | DM_FG_PRESENTED;
    uint64_t prior = (4u<<8) | DM_FG_PRESENTED;
    CHECK(recovery && dm_fg_keep_history(&a,recovery,1,3,5,shown,0),"isolated narrow measured miss after display");
    CHECK(!dm_fg_keep_history(&a,0,1,4,5,shown,prior),"recovery checks and cooldown are mandatory");
    CHECK(!dm_fg_keep_history(&a,1,0,4,5,shown,prior),"previous unscaled warmup cannot sponsor history");
    CHECK(!dm_fg_keep_history(&a,1,1,2,5,shown,prior),"no hidden interpolation during reset");
    CHECK(!dm_fg_keep_history(&a,1,1,3,5,latest,prior),"earlier display must belong to this sequence");
    CHECK(dm_fg_keep_history(&a,1,1,4,5,latest,prior),"allow pending callback following confirmed display");
    CHECK(!dm_fg_keep_history(&a,1,1,4,5,latest|DM_FG_DROPPED,prior),"no continuity after dropped candidate");
    CHECK(!dm_fg_keep_history(&a,1,1,4,6,shown,prior),"stale outcome ID");
    a.queued_real_frames=1;
    CHECK(!dm_fg_keep_history(&a,1,1,4,5,shown,prior),"no queue backlog allowed");
    a.queued_real_frames=0; a.sample_end_ns=a.now_ns-a.target_period_ns-1;
    CHECK(!dm_fg_keep_history(&a,1,1,4,5,shown,prior),"no extrapolation across slow frames");
    a.sample_end_ns=a.now_ns; a.predicted_ready_ns=a.now_ns+a.target_period_ns+a.excluded_gpu_ns-999999;
    CHECK(!dm_fg_keep_history(&a,1,1,4,5,shown,prior),"protect the native deadline margin");

    dm_fg_draw_wait w = {0};
    dm_fg_note_draw_wait(&w,7,100000000,106000000,105000000);
    CHECK(!dm_fg_draw_paused(&w,7,106000000),"one wait does not suppress work");
    dm_fg_note_draw_wait(&w,7,130000000,134000000,134000000);
    CHECK(dm_fg_draw_paused(&w,7,134000000),"second blocking expiry pauses generation");
    CHECK(!dm_fg_draw_paused(&w,8,134000000),"pause cannot cross route change");
    CHECK(!dm_fg_draw_paused(&w,7,133999999),"out-of-order clock");
    CHECK(!dm_fg_draw_paused(&w,7,234000000),"pause expires after 100 ms");
    dm_fg_note_draw_wait(&w,7,250000000,255000000,256000000);
    dm_fg_note_draw_wait(&w,7,260000000,265000000,264000000);
    CHECK(!dm_fg_draw_paused(&w,7,265000000),"timely request breaks streak");
    dm_fg_note_draw_wait(&w,7,520000000,525000000,524000000);
    CHECK(!dm_fg_draw_paused(&w,7,525000000),"isolated misses do not accumulate");
    dm_fg_note_draw_wait(&w,7,530000000,533999999,533000000);
    CHECK(!dm_fg_draw_paused(&w,7,533999999),"short lapse does not imply blocking");
    dm_fg_note_draw_wait(&w,7,540000000,545000000,544000000);
    dm_fg_note_draw_wait(&w,8,550000000,555000000,554000000);
    CHECK(!dm_fg_draw_paused(&w,8,555000000),"streak cannot cross route change");
}

static void drawable_handoff(void) {
    CHECK(dm_fg_drawable_reusable(7,7,1,1,1,2560,1600,2560,1600),"same live display route and dimensions");
    CHECK(!dm_fg_drawable_reusable(7,8,1,1,1,2560,1600,2560,1600),"display epoch changed");
    CHECK(!dm_fg_drawable_reusable(0,0,1,1,1,2560,1600,2560,1600),"no confirmed epoch");
    CHECK(!dm_fg_drawable_reusable(7,7,0,1,1,2560,1600,2560,1600),"inactive or display-link presentation");
    CHECK(!dm_fg_drawable_reusable(7,7,1,0,1,2560,1600,2560,1600),"different layer or GPU");
    CHECK(!dm_fg_drawable_reusable(7,7,1,1,0,2560,1600,2560,1600),"HDR or source route changed");
    CHECK(!dm_fg_drawable_reusable(7,7,1,1,1,2560,1600,1920,1600),"width changed");
    CHECK(!dm_fg_drawable_reusable(7,7,1,1,1,2560,1600,2560,1440),"height changed");
    CHECK(!dm_fg_drawable_reusable(7,7,1,1,1,0,0,0,0),"empty drawable");
    CHECK(!dm_fg_drawable_reusable(7,7,1,1,1,2560,1600,2560,NAN),"invalid layer size");
}

static void gpu_budget(void) {
    // Independent discrete reference for overlapping, nested, reversed
    // submission order and idle gaps. Shuffle the interval lengths as well.
    unsigned seed=17;
    int correct=1;
    for (int j=0; j<4096; j++) {
        unsigned n=1+j%DM_FG_SPANS;
        unsigned char used[512]={0};
        dm_fg_span v[DM_FG_SPANS];
        for (unsigned i=0;i<n;i++) {
            seed=1664525u*seed+1013904223u;
            unsigned a=1+(seed>>9)%480, b=a+1+(seed%31);
            v[i]=(dm_fg_span){a,b};
            for (;a<b;a++) used[a]=1;
        }
        unsigned u=0;
        for (unsigned i=0;i<512;i++) u+=used[i];
        if (dm_fg_union_ns(v,n)!=u) correct=0;
    }
    CHECK(correct,"4096 interval sets match the discrete union reference");
    dm_fg_span v[2]={{1,10},{5,5}};
    CHECK(!dm_fg_union_ns(v,2),"zero-duration interval invalidates a mixed frame");
    CHECK(!dm_fg_union_ns(v,DM_FG_SPANS+1),"overfull union rejected before reading");
    CHECK(dm_fg_union_bound(27000000,26000000)==26125000,"keep union timing margin");
    CHECK(dm_fg_union_bound(27000000,22000000)==25500000,"cap reduction at 1.5 ms");
    CHECK(dm_fg_union_bound(27000000,0)==27000000,"missing union");
    CHECK(dm_fg_union_bound(27000000,27001000)==27000000,"rounding cannot reduce the estimate");
    dm_fg_probe p[3]={{3500000000,6810000},{3000000000,6602000},{2400000000,6912000}};
    int used=0;
    CHECK(dm_fg_reserve_ns(p,4000000000,8000000,&used)==7310000 && !used,"fresh cost unchanged");
    CHECK(dm_fg_reserve_ns(p,5000000000,8000000,&used)==7662000 && used,"slowest of three with extra margin");
    CHECK(dm_fg_reserve_ns(p,5000000000,11500000,&used)==11500000 && !used,"no extrapolation to 1080p");
    CHECK(dm_fg_reserve_ns(p,7500000001,8000000,&used)==8000000 && !used,"stale probes");
    CHECK(dm_fg_reserve_ns(NULL,5000000000,8000000,&used)==8000000 && !used,"route or size changed");
    CHECK(dm_fg_reserve_ns(p,2000000000,8000000,&used)==8000000 && !used,"future timestamp");
    p[2].ns=7700000;
    CHECK(dm_fg_reserve_ns(p,5000000000,8000000,&used)==8000000 && !used,"unstable sample set");
    p[2].ns=6810000; p[2].end=0;
    CHECK(dm_fg_reserve_ns(p,5000000000,8000000,&used)==8000000 && !used,"two samples insufficient");
    p[2].end=400000000;
    CHECK(dm_fg_reserve_ns(p,5000000000,8000000,&used)==8000000 && !used,"widely spaced samples");
    p[2].end=2000000000;
    for (int i=0;i<3;i++) p[i].ns=4000000;
    CHECK(dm_fg_reserve_ns(p,5000000000,8000000,&used)==7250000 && used,"lower limit on extrapolation");
}

int main(void) {
    gpu_budget();
    drawable_handoff();
    continuity(); capture_only(); phase_timing(); classic_pairs();
    admission(); ownership(); outcomes(); latency(); pair_timing(); history_and_cost(); camera_shape();
    printf("frame-generation policy: %d checks, %d failed\n", checks, failures);
    return failures != 0;
}
