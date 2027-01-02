// The NVN resource owner (nvn_owner.m) on its own: linked without the replay layer, whose four hooks are recorded or set here instead (what is dropped and whether it stays resident,
// which object's last count went, which serial changed, the submission being encoded). What it holds to, as the tables behaved before they moved out of nvn_mtl.m:
// a live serial's registration, replacement and removal; where tex_put sends a serial (live table for a live texture object or an external texture from 2^62 up, ghost table for a
// finalized one); a finalize, and a copy's finalize that ends nothing; ghost replacement in place; the ghost table kept by use (past NGHOST the least recently used entry goes once
// idle, by frames or, with the frame standing still, by submissions; a working set larger than NGHOST stays while used and drains GHOST_TRIM a commit once idle); texture pins and
// program pins; a view's entry counting its parent; renaming an object everywhere; and after every step the held counts against the tables (own_check_locked). The owner releases
// nothing itself: everything it lets go goes to own_hook_drop, which nvn_mtl.m releases once the submission in flight completes, so what a lookup returned outlives the change that
// dropped it. Each ghost serial has one place in the list of use.
// sRGB / linear views (tex_mtl_'s twins): the old sequence, publish then serial_del when the parent turned out gone, left a finalized serial resolving to the stale view (the evidence,
// kept as a case); own_view_put publishes only while the parent is shared, and own_view_drop_stale takes a stale view's live or ghost entry (with its place in the list) only while it still
// names the view, in each order of finalize, publish, the parent leaving and resolution.
// The sharing table (own_alias_*): a lookup publishes in its own hold, a registration takes the storage over, goes in and publishes in one hold (and a second registration under the
// key takes the first), the takeover spares entries a live entry or pin holds or a lookup found within ALIAS_IDLE frames (and ALIAS_IDLE_SUBS submissions) and takes the rest (dropping finalized ghost entries naming them), a pool drop takes that pool's entries, an upgrade renames the sharing table with the serial tables and publishes the asking serial's view in the same hold; a pool drop
// or an upgrade between a twin's lookup and its publication refuses it; own_check_locked also checks the sharing table's index, set and last lookups
#import <Metal/Metal.h>
#include "../nvn/nvn_owner.h"
#include <stdio.h>

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

int dm_guest_file_active(void) { return 0; }

@interface TestPkg : NSObject <NvOwnComposite> { @public id part; int retired; } @end
@implementation TestPkg
- (void)nvnOwnAddParts:(void (^)(id p))add { if (part) add(part); }
- (void)nvnOwnMarkRetired { retired = 1; }
@end

static int g_nested_dealloc_ran;
static uint64_t g_nested_dealloc_fence;
@interface TestNestedDealloc : NSObject @end
@implementation TestNestedDealloc
- (void)dealloc { g_nested_dealloc_ran++; g_nested_dealloc_fence = defer_fence_now(); }
@end

static uint64_t g_custom_fence_val;
static uint64_t test_custom_fence(void) { return g_custom_fence_val; }
static int g_post_drain_calls;
static void test_post_drain(void) { g_post_drain_calls++; }

// The replay layer's drop seam, recorded
static NSMutableArray *g_dropped;   // what the owner let go, kept alive here as the deferred release keeps it until the submission completes
static NSMutableArray<NSNumber *> *g_dropped_keep;
// The owner's change generation and its last note, read as the replay layer's caches read them
static uint64_t last_note(void) { uint64_t s = ~0ull; own_note_at(atomic_load(&g_ser_gen), &s); return s; }
#define g_changed_n ((int)atomic_load(&g_ser_gen))
#define g_changed_last (last_note())
static inline uint64_t sub_now(void) { return atomic_load(&g_fence) + 1; }
static void test_drop_hook(id o, int keep_resident) { [g_dropped addObject:o]; [g_dropped_keep addObject:@(keep_resident)]; }
static int dropped(id o, int keep) { for (NSUInteger i = 0; i < g_dropped.count; i++) if (g_dropped[i] == o && g_dropped_keep[i].intValue == keep) return 1; return 0; }
static int ndropped(id o, int keep) { int n = 0; for (NSUInteger i = 0; i < g_dropped.count; i++) n += g_dropped[i] == o && g_dropped_keep[i].intValue == keep; return n; }
static int retire(id o) { os_unfair_lock_lock(&g_smu); int r = own_retire_locked(o); os_unfair_lock_unlock(&g_smu); return r; }   // the drain's question, once the fence has passed
static uint32_t waiting(void) { os_unfair_lock_lock(&g_smu); uint32_t n = own_stats_locked().retire_wait; os_unfair_lock_unlock(&g_smu); return n; }

static int live(uint64_t k) { return serial_get(k) != nil; }
static int ghost(uint64_t k) { __block int r = 0; os_unfair_lock_lock(&g_smu); own_each_locked(^(uint64_t s, id o, int g) { (void)o; if (s == k && g) r = 1; }); os_unfair_lock_unlock(&g_smu); return r; }
static uint32_t ghost_n(void) { os_unfair_lock_lock(&g_smu); uint32_t n = own_stats_locked().ghost; os_unfair_lock_unlock(&g_smu); return n; }
static uint64_t ghost_puts(void) { os_unfair_lock_lock(&g_smu); uint64_t n = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu); return n; }
static void idle(void) { atomic_fetch_add(&g_cur_frame, GHOST_IDLE); }   // every ghost entry unused for GHOST_IDLE frames
static void trim_all(void) { for (int i = 0; i < 4096 && ghost_n() > NGHOST; i++) own_ghost_trim(); }   // commits until the idle entries past NGHOST have gone
static int holds(id o) { os_unfair_lock_lock(&g_smu); int r = entry_holds((__bridge void *)o); os_unfair_lock_unlock(&g_smu); return r; }
static int live_holds(id o) { os_unfair_lock_lock(&g_smu); int r = serial_table_holds((__bridge void *)o); os_unfair_lock_unlock(&g_smu); return r; }
static void step(const char *label) {
    char why[256] = ""; os_unfair_lock_lock(&g_smu); int ok = own_check_locked(why, sizeof why); os_unfair_lock_unlock(&g_smu);
    checks++; if (!ok) { failed++; fprintf(stderr, "FAIL: held counts against the tables after %s: %s\n", label, why); }
}
static tex_t texture(uint64_t serial) { return (tex_t){.magic = MAGIC('T','E','X',0), .serial = serial}; }
static void tex_live(tex_t *t) { os_unfair_lock_lock(&g_smu); own_tex_live_put_locked(t); os_unfair_lock_unlock(&g_smu); }   // mtl_tex_init's part
static int tex_end(tex_t *t) { os_unfair_lock_lock(&g_smu); int r = own_tex_end_locked(t); os_unfair_lock_unlock(&g_smu); if (r >= 0) serial_del(t->serial); return r; }   // mtl_tex_release's part
// Sharing-table keys: a 4x4 texture of a format at an offset of a (fake) pool, padding zeroed
static alias_key akey(uint64_t pool, int64_t off, NVNformat f) {
    alias_key k; memset(&k, 0, sizeof k); k.pool = pool; k.off = off;
    k.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = f, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1}; return k;
}
static NSMapTable *g_keys;   // object → the key share() put it under (each object its own 64 KB cell of pool 0x5000)
static alias_key key_of(id o) {
    NSNumber *n = [g_keys objectForKey:o]; if (!n) { n = @(g_keys.count); [g_keys setObject:n forKey:o]; }
    return akey(0x5000, (int64_t)n.intValue << ALIAS_CELL, NVN_FORMAT_RGBA8);
}
static void share(id o, int on) { alias_key k = key_of(o); os_unfair_lock_lock(&g_smu); if (on) own_alias_put_locked(&k, o, 0); else own_alias_del_locked(&k); os_unfair_lock_unlock(&g_smu); }   // as a registration / a pool drop would
static int shared(id o) { os_unfair_lock_lock(&g_smu); int r = own_shared_locked(o); os_unfair_lock_unlock(&g_smu); return r; }
static int has(const alias_key *k) { os_unfair_lock_lock(&g_smu); int r = own_alias_get_locked(k) != nil; os_unfair_lock_unlock(&g_smu); return r; }
static own_alias_stats ast(void) { os_unfair_lock_lock(&g_smu); own_alias_stats s = own_alias_stats_locked(); os_unfair_lock_unlock(&g_smu); return s; }

int main(void) { @autoreleasepool {
    atomic_store(&g_fence, 0);
    atomic_store(&g_cur_frame, 1);
    own_set_drop_hook(test_drop_hook);
    g_dropped = [NSMutableArray array]; g_dropped_keep = [NSMutableArray array];
    g_keys = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsObjectPointerPersonality valueOptions:NSPointerFunctionsStrongMemory];
    step("start");

    {   // a live serial: registration, lookup, replacement, removal
        uint64_t k = 93001; id a = [NSObject new], b = [NSObject new];
        int notes = g_changed_n;
        serial_put(k, a);
        CHECK(live(k) && serial_get(k) == a && tex_get(k) == a && live_holds(a), "serial_put: the serial resolves to its object, which is held");
        CHECK(g_changed_n == notes + 1 && g_changed_last == k, "serial_put reports the serial's change");
        step("serial_put");
        __weak id wa = a; a = nil;
        serial_put(k, b);
        CHECK(serial_get(k) == b && live_holds(b) && !live_holds(wa), "replacement: the new object is held, the old one no longer");
        CHECK(dropped(wa, 0) && wa != nil, "replacement: the old object goes to the replay layer's deferred release, not released by the owner");
        CHECK(retire(wa) == 1 && !waiting(), "replacement: nothing holds the old object, so its retirement may take it out of the residency set");
        step("replacement");
        serial_del(k);
        CHECK(!live(k) && !tex_get(k) && !live_holds(b) && dropped(b, 0), "serial_del: nothing resolves the serial, its object is dropped and not held");
        step("serial_del");
        notes = g_changed_n; serial_del(k);
        CHECK(g_changed_n == notes, "serial_del of a serial with no entry changes and reports nothing");
        step("serial_del again");
        id s = [NSObject new]; share(s, 1);
        serial_put(k, s); serial_del(k);
        CHECK(dropped(s, 1), "an object the sharing table holds stays resident when its entry goes");
        share(s, 0);
        CHECK(dropped(s, 0) && !shared(s), "and is retired when the sharing table lets it go");
        step("shared object");
    }

    {   // one object under two serials: held until both go; dropping the first keeps residency, dropping the last retires once (no duplicate drop)
        id o = [NSObject new]; uint64_t s1 = (1ull << 62) + 93011, s2 = s1 + 1;
        tex_put(s1, o); tex_put(s2, o);
        int keep0_before = ndropped(o, 0), keep1_before = ndropped(o, 1);
        serial_del(s1);
        CHECK(live_holds(o) && ndropped(o, 0) == keep0_before && ndropped(o, 1) == keep1_before + 1, "dropping one of two live serials keeps the object resident (no residency drop)");
        CHECK(retire(o) == 0 && waiting() == 1, "an external retirement while a serial still holds the object waits in the owner");
        CHECK(retire(o) == 0 && waiting() == 1, "asked again, it waits once");
        int before = ndropped(o, 0);
        serial_del(s2);
        CHECK(!holds(o) && !waiting() && ndropped(o, 0) == before + 1, "once the last holder goes, the object is retired once (consuming the pending retirement without a duplicate drop)");
        step("two serials");
    }

    {   // where tex_put sends a texture serial, finalizing, and a copy's finalize
        uint64_t ext = (1ull << 62) + 93021, fk = 93023; tex_t lt = texture(93022); tex_live(&lt);
        id e = [NSObject new], l = [NSObject new], f = [NSObject new];
        tex_put(ext, e); tex_put(lt.serial, l); tex_put(fk, f);
        CHECK(live(ext) && !ghost(ext), "an external texture (2^62 and up) goes to the live table");
        CHECK(live(lt.serial) && !ghost(lt.serial) && own_tex_live(lt.serial), "a live texture object's serial goes to the live table");
        CHECK(!live(fk) && ghost(fk) && tex_get(fk) == f && !serial_get(fk), "a finalized serial goes to the ghost table: tex_get resolves it, serial_get (live only) does not");
        CHECK(holds(f) && !live_holds(f), "a ghost entry holds its object, counted apart from the live table");
        step("tex_put");
        os_unfair_lock_lock(&g_smu); uint64_t puts = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        id f2 = [NSObject new]; tex_put(fk, f2);
        os_unfair_lock_lock(&g_smu); uint64_t puts2 = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        CHECK(tex_get(fk) == f2 && !holds(f) && dropped(f, 0) && puts2 == puts, "a ghost serial put again replaces its object in place, counted as no new put");
        step("ghost replacement");
        tex_t copy = lt;
        CHECK(tex_end(&copy) == -1 && own_tex_live(lt.serial) && live(lt.serial), "a copy's finalize ends nothing while the object the texture was initialized in holds it");
        CHECK(tex_end(&lt) == 1 && !own_tex_live(lt.serial) && !live(lt.serial) && !ghost(lt.serial) && !holds(l), "the object's own finalize ends the texture; it does not move to the ghost table");
        step("finalize");
        tex_t own = texture(93024), moved; tex_live(&own); moved = own; own.magic = 0;   // the object the texture was initialized in no longer holds it (the game moved or freed it)
        CHECK(tex_end(&moved) == 1 && !own_tex_live(moved.serial), "a copy outliving the object it was initialized in ends the texture");
        tex_put(lt.serial, l);
        CHECK(ghost(lt.serial) && tex_get(lt.serial) == l, "the finalized serial put again (a replayed record) goes to the ghost table");
        step("tex_put after finalize");
        serial_del(ext);
    }

    {   // the ghost table: past NGHOST, the least recently used entry goes once it is idle; one in use stays
        enum { BASE = 940000 };
        idle();   // the earlier cases' entries go first
        NSMutableArray *objs = [NSMutableArray array];
        for (int i = 0; i <= NGHOST; i++) { id o = [NSObject new]; [objs addObject:o]; tex_put(BASE + (uint64_t)i, o); }
        CHECK(ghost_n() == NGHOST + 1 && ghost(BASE) && holds(objs[0]), "past NGHOST, entries used within GHOST_IDLE frames stay: the NGHOST + 1st evicts none of them");
        step("ghost table past NGHOST");
        int notes = g_changed_n;
        idle(); CHECK(own_peek_ref(BASE) == (__bridge void *)objs[0], "own_peek_ref resolves an idle ghost entry without marking it used");
        tex_get(BASE + 1);   // one of them used again
        tex_put(BASE + NGHOST + 1, [NSObject new]);
        CHECK(!ghost(BASE) && !holds(objs[0]) && dropped(objs[0], 0), "once idle, the least recently used goes at the next put even after own_peek_ref: dropped, no longer held");
        CHECK(ghost(BASE + 1) && !ghost(BASE + 2) && ghost(BASE + 3), "one used again lately is passed over for the next least recently used");
        CHECK(ghost_n() == NGHOST && g_changed_n == notes + 3, "the table is back at NGHOST, with a note for the put and each eviction (their serials resolve anew)");
        own_ghost_trim();
        CHECK(ghost_n() == NGHOST, "a commit evicts nothing at NGHOST");
        step("ghost eviction");
    }
    {   // more finalized serials than NGHOST resolved every frame (Ocarina of Time streaming an area in): none goes while in use and none is put again; once idle they go,
        // GHOST_TRIM a commit at most, until the table is back at NGHOST
        enum { BASE = 941000, N = 4 * NGHOST };
        for (int i = 0; i < N; i++) tex_put(BASE + (uint64_t)i, [NSObject new]);
        uint64_t puts = ghost_puts(); int found = 0;
        for (int f = 0; f < 2 * GHOST_IDLE; f++) {
            atomic_fetch_add(&g_cur_frame, 1); atomic_fetch_add(&g_fence, 25); own_ghost_trim();   // 25 submissions a frame, each commit trimming
            for (int i = 0; i < N; i++) found += tex_get(BASE + (uint64_t)i) != nil;
        }
        CHECK(found == N * 2 * GHOST_IDLE && ghost_puts() == puts, "finalized serials resolved every frame stay past NGHOST: every lookup found, no put");
        CHECK(ghost_n() == N, "and only they: the earlier entries went as they idled");
        step("ghost working set");
        idle(); uint32_t n0 = ghost_n(); int notes = g_changed_n; own_ghost_trim();
        CHECK(n0 - ghost_n() == GHOST_TRIM && g_changed_n - notes == GHOST_TRIM, "once idle, a commit evicts GHOST_TRIM of them and notes as many, no more");
        trim_all();
        CHECK(ghost_n() == NGHOST && ghost(BASE + N - 1) && !ghost(BASE), "commits take the table back to NGHOST, least recently used first");
        step("ghost working set idle");
    }
    {   // with the frame standing still (no present), GHOST_IDLE_SUBS submissions without a use make an entry idle
        enum { BASE = 946000, EXTRA = 64 };
        for (int i = 0; i < NGHOST + EXTRA; i++) tex_put(BASE + (uint64_t)i, [NSObject new]);   // the last case's entries, idle, go as these come
        CHECK(ghost_n() == NGHOST + EXTRA && ghost(BASE), "entries put in this frame and submission all stay");
        atomic_fetch_add(&g_fence, GHOST_IDLE_SUBS - 1); own_ghost_trim();
        CHECK(ghost_n() == NGHOST + EXTRA, "not idle one submission short of GHOST_IDLE_SUBS");
        atomic_fetch_add(&g_fence, 1); own_ghost_trim(); own_ghost_trim();
        CHECK(ghost_n() == NGHOST && !ghost(BASE) && ghost(BASE + NGHOST + EXTRA - 1), "idle after GHOST_IDLE_SUBS submissions, the frame unchanged: the table is back at NGHOST");
        step("ghost idle by submissions");
    }

    {   // texture pins
        uint64_t k = (1ull << 62) + 93031; id o = [NSObject new], o2 = [NSObject new];
        tex_put(k, o);
        mtl_tex_pin(k); mtl_tex_pin(k);
        os_unfair_lock_lock(&g_smu); int pinned = tex_object_pinned(o); os_unfair_lock_unlock(&g_smu);
        CHECK(pinned && live_holds(o), "a pinned object is held and marked pinned (no takeover or retirement drops it)");
        step("pin");
        serial_del(k);
        CHECK(!live(k) && tex_get(k) == o && live_holds(o) && dropped(o, 1), "after its entry goes, the pinned serial still resolves to its object, which stays resident");
        step("pinned serial_del");
        tex_put(k, o2);
        os_unfair_lock_lock(&g_smu); int moved = tex_object_pinned(o2) && !tex_object_pinned(o); os_unfair_lock_unlock(&g_smu);
        CHECK(tex_get(k) == o2 && moved && !live_holds(o), "tex_put moves the pin to the new object");
        step("pin follows tex_put");
        mtl_tex_unpin(k);
        CHECK(tex_get(k) == o2, "one of two pins goes: the pin stays");
        serial_del(k); mtl_tex_unpin(k);
        CHECK(!tex_get(k) && !holds(o2), "the last unpin of a serial with no entry: it resolves to nothing, its object is not held");
        step("unpin");
        uint64_t k2 = (1ull << 62) + 93032; id p = [NSObject new];
        mtl_tex_pin(k2);
        CHECK(!tex_get(k2), "a pin on a serial with no object yet resolves to nothing");
        tex_put(k2, p); serial_del(k2);
        CHECK(tex_get(k2) == p, "and takes the object tex_put gives the serial later");
        mtl_tex_unpin(k2);
        step("pin before the object");
    }

    {   // program pins (the caller holds the submission lock; this test has one thread)
        uint64_t ps = 93041; id pr = [NSObject new]; prog_t p = {.serial = ps};
        serial_put(ps, pr); mtl_prog_release(&p);
        CHECK(!live(ps), "an unpinned program's release removes its entry at once");
        serial_put(ps, pr); own_prog_pin(ps); own_prog_pin(ps);
        mtl_prog_release(&p);
        CHECK(serial_get(ps) == pr, "a pinned program's release keeps its entry");
        mtl_prog_unpin(&p);
        CHECK(live(ps), "while one pin remains");
        mtl_prog_unpin(&p);
        CHECK(!live(ps), "the last unpin of a released program removes its entry");
        serial_put(ps, pr); own_prog_pin(ps); mtl_prog_unpin(&p);
        CHECK(live(ps), "an unpin of a program never released leaves its entry");
        serial_del(ps);
        // Released before a delayed submit pins and rebuilds it: last unpin drops the rebuilt entry, across repeated delayed submits
        uint64_t ps2 = 93042; prog_t p2 = {.magic = MAGIC('P', 'R', 'O', 'G'), .nstage = 1, .serial = ps2};
        const prog_t *h2 = own_prog_record(&p2);
        CHECK(h2 && h2 != &p2 && h2->serial == ps2 && own_prog_find(ps2) == h2, "own_prog_record keeps an immutable host copy keyed by serial");
        serial_put(ps2, pr); mtl_prog_release(&p2);
        CHECK(!live(ps2), "releasing an unpinned program drops it immediately");
        for (int rep = 0; rep < 2; rep++) {
            own_prog_pin(ps2); serial_put(ps2, pr);
            CHECK(serial_get(ps2) == pr, "a delayed submit can rebuild a retired serial while pinned");
            mtl_prog_unpin(&p2);
            CHECK(!live(ps2), "and its last unpin drops the rebuilt entry again with no leak");
        }
        step("program pins");
    }

    {   // a view counts its parent; renaming an object moves every name and count
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
        id<MTLTexture> base = [dev newTextureWithDescriptor:d], base2 = [dev newTextureWithDescriptor:d];
        id<MTLTexture> view = [base newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
        CHECK(dev && base && base2 && view, "two textures and an sRGB view of the first");
        if (view && base2) {
            uint64_t k = (1ull << 62) + 93051;
            tex_put(k, view);
            CHECK(live_holds(view) && live_holds(base), "an entry holding a view holds its parent too");
            step("view");
            serial_del(k);
            CHECK(!holds(view) && !holds(base), "and lets both go with it");
            step("view removed");
            uint64_t a = (1ull << 62) + 93052, b = 93053, c = (1ull << 62) + 93054;
            tex_put(a, base); tex_put(b, base); mtl_tex_pin(c); tex_put(c, base); serial_del(c);   // a live name, a ghost name and a pin
            os_unfair_lock_lock(&g_smu); int named = own_rename_locked(base, base2, b); os_unfair_lock_unlock(&g_smu);
            CHECK(named && tex_get(a) == base2 && tex_get(b) == base2 && tex_get(c) == base2, "a rename moves the live name, the ghost name and the pin");
            CHECK(!holds(base) && live_holds(base2) && holds(base2), "and the counts with them");
            step("rename");
            serial_del(a); mtl_tex_unpin(c);
        }
    }

    {   // sRGB / linear views of a shared texture (tex_mtl_'s twins); share() puts the parent in the sharing table and takes it out, as a registration and a pool drop do
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
        id<MTLTexture> b = [dev newTextureWithDescriptor:d], b2 = [dev newTextureWithDescriptor:d];
        id<MTLTexture> (^view_of)(id<MTLTexture>) = ^(id<MTLTexture> p) { return [p newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB]; };
        CHECK(b && b2 && view_of(b), "two shared textures and a view of one");
        if (b && b2) {
            alias_key kb = key_of(b);   // the parent's key
            {   // the evidence: the old sequence (publish, find the parent gone, serial_del) on a finalized serial leaves the stale view reachable, as serial_del ends a live entry only
                uint64_t k = 93061; id<MTLTexture> v = view_of(b);
                share(b, 1); tex_put(k, v); share(b, 0);   // the parent leaves on another thread between the lookup and the check
                CHECK(tex_get(k) == v, "old sequence: a reader between the publish and the check resolves the view of a parent already gone");
                serial_del(k);
                CHECK(tex_get(k) == v && ghost(k) && holds(v) && holds(b), "old sequence: after serial_del the finalized serial still resolves to the stale view, which holds its parent");
                step("old twin sequence");
                CHECK(own_view_drop_stale(k, v) == 1 && !tex_get(k) && !ghost(k) && !holds(v) && !holds(b) && dropped(v, 0), "own_view_drop_stale takes the stale view's ghost entry");
                step("old twin sequence cleared");
            }
            {   // own_view_put: published only while the parent is shared
                uint64_t fk = 93062; tex_t lt = texture(93063); tex_live(&lt);
                id<MTLTexture> v = view_of(b);
                int notes = g_changed_n;
                CHECK(own_view_put(fk, &kb, v) == 0 && !tex_get(fk) && !holds(v) && !holds(b) && g_changed_n == notes, "a parent not shared: the view is not published, nothing is held or reported");
                id x = [NSObject new]; tex_put(fk, x);
                CHECK(own_view_put(fk, &kb, v) == 0 && tex_get(fk) == x, "and an entry the serial has stays as it was");
                step("view refused");
                share(b, 1);
                CHECK(own_view_put(fk, &kb, v) == 1 && tex_get(fk) == v && ghost(fk) && holds(b) && !holds(x) && dropped(x, 0), "a shared parent: a finalized serial's view goes to the ghost table in place of its old entry, holding its parent");
                id<MTLTexture> lv = view_of(b);
                CHECK(own_view_put(lt.serial, &kb, lv) == 1 && serial_get(lt.serial) == lv && live_holds(b), "a live texture object's view goes to the live table");
                step("view published");
                CHECK(own_view_drop_stale(fk, v) == 0 && own_view_drop_stale(lt.serial, lv) == 0 && tex_get(fk) == v && tex_get(lt.serial) == lv, "a view whose parent is shared is valid: its entries stay");
                share(b, 0); mtl_tex_pin(fk);
                CHECK(own_view_drop_stale(fk, v) == 0 && tex_get(fk) == v, "a pinned view stays valid after its parent leaves the sharing table");
                mtl_tex_unpin(fk);
                uint64_t pk = (1ull << 62) + 93064; tex_put(pk, b); mtl_tex_pin(pk); serial_del(pk);
                CHECK(own_view_drop_stale(fk, v) == 0, "and so does a view whose parent is pinned");
                mtl_tex_unpin(pk);
                step("valid views");
                // stale-entry rejection: the view a caller resolved is stale, but the serial's entry changed meanwhile: the new entry stays
                id y = [NSObject new]; tex_put(lt.serial, y);
                CHECK(own_view_drop_stale(lt.serial, lv) == 1 && serial_get(lt.serial) == y && live_holds(y), "a stale view whose live entry was replaced meanwhile: the replacement stays");
                tex_t again = texture(fk); tex_live(&again); tex_put(fk, y);   // the serial is live again, and its live entry is another object
                CHECK(own_view_drop_stale(fk, v) == 1 && serial_get(fk) == y && ghost(fk) && tex_get(fk) == y, "with a live entry that is not the view, the ghost entry is not touched (the live one resolves)");
                CHECK(tex_end(&again) == 1, "the serial's object finalizes again");
                CHECK(own_view_drop_stale(fk, v) == 1 && !ghost(fk) && !tex_get(fk) && !holds(v), "then the stale view's ghost entry goes");
                step("stale views");
                CHECK(own_view_drop_stale(lt.serial, y) == 0, "an object that is no view is never stale");
                tex_end(&lt);
                step("views removed");
            }
            {   // orders of finalize, publish, the parent leaving and resolution
                tex_t t = texture(93065); tex_live(&t);
                id<MTLTexture> v = view_of(b);
                share(b, 1);
                CHECK(own_view_put(t.serial, &kb, v) == 1 && serial_get(t.serial) == v, "published live");
                tex_end(&t);
                CHECK(!tex_get(t.serial) && !holds(v) && !holds(b), "finalized: the live entry goes (a finalize, not an invalidation)");
                CHECK(own_view_put(t.serial, &kb, v) == 1 && ghost(t.serial) && tex_get(t.serial) == v, "a replayed record publishes it again: ghost table");
                share(b, 0);
                CHECK(tex_get(t.serial) == v, "the parent leaves after the publish: the entry still names the view until a resolution finds it stale");
                CHECK(own_view_drop_stale(t.serial, v) == 1 && !tex_get(t.serial) && !holds(b), "that resolution takes it");
                CHECK(own_view_put(t.serial, &kb, view_of(b)) == 0 && !tex_get(t.serial), "the parent gone before the publish: nothing is published");
                step("orders");
                // parent replacement (an upgrade): every name of the parent moves to the upgraded texture, child views are rebuilt onto it, and replaced views go to deferred unref
                share(b, 1); tex_t u = texture(93066); tex_live(&u); id<MTLTexture> uv = view_of(b); uint64_t pn = (1ull << 62) + 93067;
                tex_put(pn, b); CHECK(own_view_put(u.serial, &kb, uv) == 1, "a view and its parent's own name");
                os_unfair_lock_lock(&g_smu); own_rename_locked(b, b2, pn); id under = own_alias_get_locked(&kb); os_unfair_lock_unlock(&g_smu);
                id<MTLTexture> uv2 = serial_get(u.serial);
                CHECK(tex_get(pn) == b2 && uv2 != uv && uv2.parentTexture == b2 && !holds(b) && live_holds(b2) && dropped(uv, 1),
                      "after the upgrade the parent's name moves and child views rebuild onto the new texture while the old view is deferred");
                CHECK(under == b2 && shared(b2) && !shared(b), "the rename moves the parent's place in the sharing table: its key names the new texture");
                step("parent upgraded");
                CHECK(own_view_drop_stale(u.serial, uv) == 1 && serial_get(u.serial) == uv2 && own_view_drop_stale(u.serial, uv2) == 0,
                      "the old view reports stale without dropping the rebuilt view on the new parent");
                CHECK(own_view_put(u.serial, &kb, view_of(b)) == 0, "a view of the old parent made after the rename is refused (its key names the new texture)");
                CHECK(own_view_put(u.serial, &kb, view_of(b2)) == 1 && [(id<MTLTexture>)serial_get(u.serial) parentTexture] == b2, "made again on the upgraded parent");
                tex_end(&u); serial_del(pn); share(b, 0);   // b's key, which names b2 now
                CHECK(!shared(b2) && !has(&kb), "the upgraded parent leaves with its key");
                step("parent upgraded, view made again");
            }
            {   // a ghost entry taken away leaves no place in the list: the serial put again has one place, as the most recently used, and goes in its turn
                uint64_t k = 93070; id<MTLTexture> v = view_of(b); id x = [NSObject new];
                share(b, 1); own_view_put(k, &kb, v); share(b, 0);
                own_view_drop_stale(k, v); tex_put(k, x);
                step("ghost list after a stale view");
                for (int i = 0; i < NGHOST - 1; i++) tex_put(950000 + (uint64_t)i, [NSObject new]);
                idle(); trim_all();
                CHECK(ghost(k) && ghost_n() == NGHOST, "idle, the serial put again stays among the NGHOST most recently used");
                tex_put(950000 + NGHOST, [NSObject new]);
                CHECK(!ghost(k) && ghost(950000) && ghost_n() == NGHOST, "and is the next to go: its place is where its last put left it");
                step("ghost list after a stale view, evicted");
            }
        }
    }

    {   // the sharing table: lookups, registration, takeover, pool drops, upgrades, and their interleavings with finalize and resolution
        enum { P = 0x7000, Q = 0x8000 };
        alias_key ka = akey(P, 0, NVN_FORMAT_RGBA8), kr = akey(P, 0, NVN_FORMAT_R32F), kg = akey(P, 0, NVN_FORMAT_RG16F), kq = akey(Q, 0, NVN_FORMAT_RGBA8);
        id a = [NSObject new], a2 = [NSObject new], r = [NSObject new];
        tex_t s1 = texture(97001), s2 = texture(97002); tex_live(&s1); tex_live(&s2);
        int notes = g_changed_n;
        CHECK(!own_alias_take(s1.serial, &ka) && !tex_get(s1.serial) && g_changed_n == notes, "a lookup of a key with no shared texture finds nothing and publishes nothing");
        CHECK(own_alias_publish(s1.serial, &ka, a) == a && serial_get(s1.serial) == a && shared(a) && live_holds(a), "a registration shares the texture and publishes it under the serial, in one hold");
        CHECK(own_alias_publish(s2.serial, &ka, a2) == a && serial_get(s2.serial) == a && !shared(a2) && !holds(a2), "a second registration under the key (another thread's) takes the first; the caller's own is shared nowhere");
        step("registration");
        tex_t s3 = texture(97003); tex_live(&s3);
        CHECK(own_alias_take(s3.serial, &ka) == a && serial_get(s3.serial) == a, "a lookup publishes the shared texture under the serial");
        tex_t f = texture(97004);   // finalized: no live texture object
        CHECK(own_alias_take(f.serial, &ka) == a && ghost(f.serial) && tex_get(f.serial) == a, "a finalized serial's lookup goes to the ghost table");
        step("lookups");
        // the takeover: another description over the bytes. a is held by live entries: spared whatever its last lookup
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        tex_t s4 = texture(97005); tex_live(&s4);
        CHECK(own_alias_publish(s4.serial, &kr, r) == r && has(&ka) && has(&kr), "the takeover spares an entry live serials hold");
        step("takeover spares held");
        tex_end(&s1); tex_end(&s2); tex_end(&s3);
        CHECK(!live_holds(a) && holds(a), "its live serials finalized: only the ghost entry holds it");
        id g = [NSObject new]; tex_t s5 = texture(97006), f2 = texture(97012); tex_live(&s5);
        CHECK(own_alias_take(f2.serial, &ka) == a && ghost(f2.serial), "a replayed record looks it up (a finalized serial: ghost table)");
        atomic_fetch_add(&g_fence, 30);   // a multi-submission frame (e.g. Ocarina of Time's ~25 submissions/frame) must still spare ka within ALIAS_IDLE frames
        os_unfair_lock_lock(&g_smu); uint32_t took = own_alias_take_over_locked(&kg); os_unfair_lock_unlock(&g_smu);
        CHECK(took == 0 && has(&ka), "an entry no live serial holds is spared within ALIAS_IDLE frames even past 30 submissions in one frame");
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        uint64_t taken = ast().taken; notes = g_changed_n; [g_dropped removeAllObjects]; [g_dropped_keep removeAllObjects];
        CHECK(own_alias_publish(s5.serial, &kg, g) == g && !has(&ka) && !shared(a) && has(&kg), "past ALIAS_IDLE frames an entry only ghost entries hold is taken over");
        CHECK(dropped(a, 0) && !ghost(f.serial) && !ghost(f2.serial) && !tex_get(f.serial) && !holds(a) && retire(a) == 1 && !waiting(),
              "takeover drops ghost entries naming the evicted texture so it retires cleanly without waiting in g_retire_wait");
        CHECK(ast().taken == taken + 1 + !has(&kr) && g_changed_n > notes, "the takeover is counted and reported");
        CHECK(has(&kr), "the entry s4 holds live stays");
        step("takeover");
        // a lookup refreshes an entry's last lookup; with the frame standing still, ALIAS_IDLE_SUBS submissions still make it idle
        tex_end(&s4); atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        tex_t s6 = texture(97007); tex_live(&s6);
        CHECK(own_alias_take(s6.serial, &kr) == r, "a lookup of the idle entry");
        tex_end(&s6);
        id a3 = [NSObject new]; tex_t s7 = texture(97008); tex_live(&s7);
        CHECK(own_alias_publish(s7.serial, &ka, a3) == a3 && has(&kr), "the lookup's mark spares it from the next takeover");
        atomic_fetch_add(&g_fence, ALIAS_IDLE_SUBS - 1);
        os_unfair_lock_lock(&g_smu); took = own_alias_take_over_locked(&ka); os_unfair_lock_unlock(&g_smu);
        CHECK(took == 0 && has(&kr), "with the frame unchanged, one submission short of ALIAS_IDLE_SUBS still spares it");
        atomic_fetch_add(&g_fence, 1);
        os_unfair_lock_lock(&g_smu); took = own_alias_take_over_locked(&ka); os_unfair_lock_unlock(&g_smu);
        CHECK(took == 1 && !has(&kr) && !shared(r), "at ALIAS_IDLE_SUBS submissions with the frame unchanged, the takeover evicts it");
        step("lookup marks");
        {   // replacement under a key retires the old texture: replaced in the map alone, it stayed in the set of shared textures and was released at once
            alias_key kx = akey(Q, 1 << 20, NVN_FORMAT_RGBA8); id x1 = [NSObject new], x2 = [NSObject new];
            os_unfair_lock_lock(&g_smu); own_alias_put_locked(&kx, x1, sub_now()); own_alias_put_locked(&kx, x2, sub_now()); id now = own_alias_get_locked(&kx); os_unfair_lock_unlock(&g_smu);
            CHECK(now == x2 && shared(x2) && !shared(x1) && dropped(x1, 0), "a texture put over a key's entry replaces it, and the old one is retired");
            step("replacement");
            os_unfair_lock_lock(&g_smu); int del = own_alias_del_locked(&kx), again = own_alias_del_locked(&kx); os_unfair_lock_unlock(&g_smu);
            CHECK(del && !again && !shared(x2), "removal: once");
            step("removal");
        }
        // a pool drop: that pool's entries go, another pool's stay, and so do the serial entries that named their textures (each a note; the pool's memory is gone on NVN, so a
        // texture object finalized after its pool keeps nothing: Ocarina of Time's shadow target, docs/reference/memory.md); a lookup after it finds nothing
        id q = [NSObject new]; tex_t s8 = texture(97009); tex_live(&s8);
        own_alias_publish(s8.serial, &kq, q);
        own_alias_stats before = ast();
        uint64_t g0 = atomic_load(&g_ser_gen), noted = 0;
        os_unfair_lock_lock(&g_smu); uint32_t gone = own_pool_finalize_locked((const void *)(uintptr_t)P, NULL); os_unfair_lock_unlock(&g_smu);
        uint64_t g1 = atomic_load(&g_ser_gen); int s7_noted = 0, all_noted = 1;
        for (uint64_t g = g0 + 1; g <= g1; g++) {
            if (!own_note_at(g, &noted)) all_noted = 0;
            else if (noted == s7.serial) s7_noted = 1;
        }
        CHECK(g1 >= g0 + 1 && s7_noted && all_noted, "a pool drop notes each serial whose entry went with a texture of the pool without forcing an epoch reset");
        own_alias_stats after = ast();
        CHECK(gone == before.n - 1 && after.n == 1 && has(&kq) && after.evicted == before.evicted + gone, "a pool drop takes the pool's entries, counted, and leaves another pool's");
        CHECK(!own_alias_take(s7.serial + 100, &ka) && !serial_get(s7.serial) && !live_holds(a3) && !shared(a3) && after.pool_entries > before.pool_entries, "after it a lookup finds nothing, and the serial that held a texture of the pool holds it no more");
        step("pool drop");
        {   // a pool's live texture objects: their entries go whatever they hold (here a packaged texture, which the sharing table never names), and so does a finalized serial's entry
            // that holds the package's texture (the GPU's first write over its storage hands it to the package's serials, own_hook_parts); another pool's texture keeps its entry, and
            // the object's own Finalize, later, finds nothing to end
            const uint64_t R = 0x7000, S = 0x8000;
            id ptex = [NSObject new], other = [NSObject new];
            TestPkg *pkg = [TestPkg new]; pkg->part = ptex;
            tex_t l = texture(97020), o2 = texture(97021), f = texture(97022);
            l.pool = (void *)(uintptr_t)R; o2.pool = (void *)(uintptr_t)S; f.pool = (void *)(uintptr_t)R;
            tex_live(&l); tex_live(&o2); tex_live(&f);
            tex_put(l.serial, pkg); tex_put(o2.serial, other);
            tex_end(&f); tex_put(f.serial, ptex);   // finalized before its pool, and resolved since: a ghost entry
            CHECK(live(l.serial) && live(o2.serial) && ghost(f.serial) && !pkg->retired, "the pool's live object, another pool's, and a finalized one");
            step("pool index");
            own_alias_stats b0 = ast(); uint64_t g0 = atomic_load(&g_ser_gen);
            os_unfair_lock_lock(&g_smu); uint32_t shared_gone = own_pool_finalize_locked((const void *)(uintptr_t)R, NULL); os_unfair_lock_unlock(&g_smu);
            int l_noted = 0, f_noted = 0; uint64_t sn = 0;
            for (uint64_t g = g0 + 1; g <= atomic_load(&g_ser_gen); g++) if (own_note_at(g, &sn)) { l_noted |= sn == l.serial; f_noted |= sn == f.serial; }
            CHECK(!shared_gone && !live(l.serial) && !ghost(f.serial) && !holds(pkg) && !holds(ptex) && dropped(pkg, 0) && dropped(ptex, 0) && pkg->retired == 1 && l_noted && f_noted,
                  "a pool's Finalize ends its live object's entry and the finalized serial's entry that holds a part of it, marks composite retired, each noted");
            CHECK(serial_get(o2.serial) == other && ast().pool_entries == b0.pool_entries + 2, "another pool's texture keeps its entry; the entries that went are counted");
            step("pool finalize: its live objects");
            CHECK(tex_end(&l) == 1 && !live(l.serial), "the object's own Finalize, later: it was live, and there is nothing left to end");
            os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)S, NULL); os_unfair_lock_unlock(&g_smu);
            CHECK(!live(o2.serial) && tex_end(&o2) == 1, "the other pool's Finalize ends its texture's entry in turn");
            step("pool finalize: the index emptied");
        }
        // a twin's lookup (peek), then its parent's pool goes, then the publication: refused
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
        id<MTLTexture> pt = [dev newTextureWithDescriptor:d], up = [dev newTextureWithDescriptor:d];
        if (pt && up) {
            alias_key kt = akey(P, 1 << 20, NVN_FORMAT_RGBA8); tex_t base = texture(97010), twin = texture(97011); tex_live(&base); tex_live(&twin);
            own_alias_publish(base.serial, &kt, pt);
            id<MTLTexture> b = own_alias_peek(&kt), v = [b newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)P, NULL); os_unfair_lock_unlock(&g_smu);
            CHECK(b == pt && own_view_put(twin.serial, &kt, v) == 0 && !tex_get(twin.serial), "a twin whose parent's pool went between its lookup and its publication is not published");
            own_alias_publish(base.serial, &kt, pt);
            v = [pt newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            os_unfair_lock_lock(&g_smu); own_rename_locked(pt, up, base.serial); os_unfair_lock_unlock(&g_smu);
            CHECK(own_view_put(twin.serial, &kt, v) == 0, "nor one whose parent was upgraded in between");
            os_unfair_lock_lock(&g_smu); own_rename_locked(up, pt, base.serial); os_unfair_lock_unlock(&g_smu);
            CHECK(own_view_put(twin.serial, &kt, v) == 1 && serial_get(twin.serial) == v && live_holds(pt), "a twin of the shared parent is published");
            step("twin interleavings");
            // own_upgrade: the rename and the twin's view made again, in one hold
            id<MTLTexture> nv = [up newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            uint64_t u0 = atomic_load(&g_ser_gen), us = 0;
            int named = own_upgrade(pt, up, twin.serial, nv);
            CHECK(atomic_load(&g_ser_gen) == u0 + 2 && own_note_at(u0 + 1, &us) && us == base.serial && own_note_at(u0 + 2, &us) && us == twin.serial, "an upgrade emits targeted serial notes for renamed serials, then the twin's note");
            CHECK(named == 0 && serial_get(twin.serial) == nv && serial_get(base.serial) == up && shared(up) && !shared(pt) && !holds(pt),
                  "an upgrade through the twin: every name of the parent moves, the twin's serial gets its new view, the old parent is held by nothing");
            CHECK(own_view_drop_stale(twin.serial, nv) == 0, "and the new view is valid");
            id<MTLTexture> up2 = [dev newTextureWithDescriptor:d];
            CHECK(own_upgrade(up, up2, base.serial, up2) == 1 && serial_get(base.serial) == up2 && shared(up2), "an upgrade through the parent's own serial: renamed, nothing more to publish");
            id<MTLTexture> nv2 = serial_get(twin.serial);
            CHECK(nv2 != nv && nv2.parentTexture == up2 && dropped(nv, 1) && own_view_drop_stale(twin.serial, nv2) == 0 && own_view_drop_stale(twin.serial, nv) == 1 && serial_get(twin.serial) == nv2,
                  "an upgrade through the parent rebuilds the twin's view onto the new parent and defers the old view");
            step("upgrade");
            // a finalized sRGB twin view in g_ghost whose parent is taken over leaves g_ghost too, so the parent retires without waiting in g_retire_wait
            tex_end(&base); tex_end(&twin);
            id<MTLTexture> gv = [up2 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            CHECK(own_view_put(twin.serial, &kt, gv) == 1 && ghost(twin.serial) && holds(up2) && !live_holds(up2), "a finalized twin view in g_ghost holds its shared parent");
            atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
            alias_key kt2 = akey(P, 1 << 20, NVN_FORMAT_R32F);
            id<MTLTexture> rep_p = [dev newTextureWithDescriptor:d];
            tex_t rep_s = texture(97015); tex_live(&rep_s);
            CHECK(own_alias_publish(rep_s.serial, &kt2, rep_p) == rep_p && !shared(up2) && !ghost(twin.serial) && !holds(up2) && retire(up2) == 1 && !waiting(),
                  "takeover drops a finalized twin view from g_ghost so its parent retires without waiting in g_retire_wait");
            tex_end(&rep_s);
            step("takeover drops finalized twin view");
            os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)P, NULL); os_unfair_lock_unlock(&g_smu);
        }
        os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)Q, NULL); os_unfair_lock_unlock(&g_smu);
        tex_end(&s5); tex_end(&s7); tex_end(&s8);
        os_unfair_lock_lock(&g_smu); int keeps = own_keeps_locked(a3); os_unfair_lock_unlock(&g_smu);
        CHECK(!keeps && !has(&kq) && !has(&kg), "the pools gone, nothing is shared");
        step("sharing table torn down");
    }

    {   // retirement eligibility: the queue's fence has passed (completion); the owner says whether the object may leave the residency set (no entry, pin or view's entry holds it)
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
        id<MTLTexture> p = [dev newTextureWithDescriptor:d];
        if (p) {
            uint64_t lk = (1ull << 62) + 98001, gk = 98002, pk = (1ull << 62) + 98003; [g_dropped removeAllObjects]; [g_dropped_keep removeAllObjects];
            id<MTLTexture> v = [p newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            tex_put(lk, v);   // a live entry holds a view of p
            CHECK(retire(p) == 0 && waiting() == 1, "a parent a live view's entry holds waits");
            step("retire: a view's parent waits");
            serial_del(lk);
            CHECK(!waiting() && ndropped(p, 0) == 1 && retire(p) == 1, "the view's entry gone, the parent is handed back to retirement (behind the submission then in flight) and is eligible");
            step("retire: handed back");
            tex_put(gk, p);   // a ghost entry
            CHECK(retire(p) == 0, "a ghost entry keeps it too");
            mtl_tex_pin(pk); tex_put(pk, p); serial_del(pk);   // and a pin, after its entry went
            idle(); for (int i = 0; i < NGHOST; i++) tex_put(990000 + (uint64_t)i, [NSObject new]);   // idle, the ghost entry goes as newer ones come
            trim_all();
            CHECK(!ghost(gk) && waiting() == 1 && retire(p) == 0, "with the ghost entry evicted, the pin still holds it: it keeps waiting");
            int before = ndropped(p, 0);
            mtl_tex_unpin(pk);
            CHECK(!waiting() && ndropped(p, 0) == before + 1, "the last unpin retires it once and clears the pending retirement");
            step("retire: ghost and pin");
            // a shared texture: g_alias owns its residency directly, so an external retirement returns 0 without waiting, and alias_del retires it once when g_alias lets it go
            share(p, 1); tex_put(lk, p);
            CHECK(retire(p) == 0 && !waiting(), "a shared texture refuses external retirement without parking a duplicate wait");
            before = ndropped(p, 0); serial_del(lk);
            CHECK(!waiting() && ndropped(p, 0) == before, "its entry gone, the sharing table still keeps it: not retired");
            share(p, 0);
            CHECK(ndropped(p, 0) == before + 1 && retire(p) == 1, "the sharing table lets it go and retires it; then it is eligible");
            step("retire: shared");
            // multi-key alias refcount: one object under two alias keys stays shared and resident until the last key leaves
            alias_key mk1 = akey(0x5100, 0, NVN_FORMAT_RGBA8), mk2 = akey(0x5100, 1ll << ALIAS_CELL, NVN_FORMAT_RGBA8);
            os_unfair_lock_lock(&g_smu); own_alias_put_locked(&mk1, p, sub_now()); own_alias_put_locked(&mk2, p, sub_now()); os_unfair_lock_unlock(&g_smu);
            before = ndropped(p, 0); int k1_before = ndropped(p, 1);
            os_unfair_lock_lock(&g_smu); own_alias_del_locked(&mk1); os_unfair_lock_unlock(&g_smu);
            CHECK(shared(p) && ndropped(p, 0) == before && ndropped(p, 1) == k1_before + 1 && retire(p) == 0, "deleting one of two alias keys keeps the texture shared and resident");
            os_unfair_lock_lock(&g_smu); own_alias_del_locked(&mk2); os_unfair_lock_unlock(&g_smu);
            CHECK(!shared(p) && ndropped(p, 0) == before + 1 && retire(p) == 1, "deleting the last alias key retires the texture once");
            step("retire: multi-key alias");
            // shared parent dropped while a child view still holds it: keeps residency until the last view goes, then retires once
            alias_key vp_key = key_of(p);
            share(p, 1); CHECK(own_view_put(lk, &vp_key, v) == 1, "publish child view on shared parent");
            before = ndropped(p, 0); k1_before = ndropped(p, 1);
            share(p, 0);
            CHECK(!shared(p) && holds(p) && ndropped(p, 0) == before && ndropped(p, 1) == k1_before + 1 && waiting() == 1,
                  "removing shared parent while child view holds it keeps parent resident and parks retirement");
            CHECK(own_view_drop_stale(lk, v) == 1 && !holds(p) && !waiting() && ndropped(p, 0) == before + 1,
                  "dropping the last child view retires the parent once");
            step("retire: shared parent outlived by view");
            // replacing one view of p with another view of p never transiently drops p's count to 0
            id<MTLTexture> v2 = [p newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            tex_put(lk, v);
            CHECK(retire(p) == 0 && waiting() == 1, "parent p held by view v waits for retirement");
            before = ndropped(p, 0);
            tex_put(lk, v2);
            CHECK(holds(p) && waiting() == 1 && ndropped(p, 0) == before, "replacing view v with view v2 of the same parent does not prematurely retire p");
            serial_del(lk);
            CHECK(!holds(p) && !waiting() && ndropped(p, 0) == before + 1, "removing the replacement view retires p once");
            step("retire: view replacement on same parent");
            CHECK(own_object_free(p), "nothing holds it: the replay layer may write it over");
            tex_put(lk, v);
            CHECK(!own_object_free(p), "a view's entry holding it: it may not");
            serial_del(lk);
            step("retire: free");
        }
    }

    {   // teardown: every ghost serial, idle, evicted as NGHOST new ones come, then those taken away as stale views; nothing is held, every count is gone
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        id<MTLTexture> p = [dev newTextureWithDescriptor:[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO]];
        NSMutableArray *views = [NSMutableArray array];
        if (p) {
            share(p, 1); alias_key kp = key_of(p);
            idle();
            for (int i = 0; i < NGHOST; i++) { id<MTLTexture> v = [p newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm]; [views addObject:v]; own_view_put(960000 + (uint64_t)i, &kp, v); }
            trim_all();
            share(p, 0);
            for (int i = 0; i < NGHOST; i++) own_view_drop_stale(960000 + (uint64_t)i, views[i]);
            os_unfair_lock_lock(&g_smu); own_stats st = own_stats_locked(); os_unfair_lock_unlock(&g_smu);
            own_alias_stats as = ast();
            CHECK(st.ghost == 0 && st.live == 0 && !holds(p), "after teardown no serial resolves and nothing is held");
            CHECK(as.n == 0 && as.cells == 0 && !shared(p) && st.retire_wait == 0, "and the sharing table, its index and the retired objects waiting are empty");
            step("teardown");
        }
    }

    {   // The memory report's count of what only the sharing table keeps (issue #2629): each texture's bytes once, however many keys name it; the part made to be drawn into;
        // the longest any has gone without a lookup; textures a serial, a view's serial or a pin holds are left out
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (dev) {
            MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
            d.usage = MTLTextureUsageShaderRead; id<MTLTexture> rd = [dev newTextureWithDescriptor:d], held = [dev newTextureWithDescriptor:d], parent = [dev newTextureWithDescriptor:d];
            d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget; id<MTLTexture> rt = [dev newTextureWithDescriptor:d];
            id<MTLTexture> view = [parent newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            alias_key k1 = akey(0x7000, 0, NVN_FORMAT_RGBA8), k2 = akey(0x7000, 1ll << ALIAS_CELL, NVN_FORMAT_RGBA8), k3 = akey(0x7000, 2ll << ALIAS_CELL, NVN_FORMAT_RGBA8),
                      k4 = akey(0x7000, 3ll << ALIAS_CELL, NVN_FORMAT_RGBA8), k5 = akey(0x7000, 4ll << ALIAS_CELL, NVN_FORMAT_RGBA8);
            uint64_t t0 = sub_now();
            os_unfair_lock_lock(&g_smu);
            own_alias_put_locked(&k1, rd, t0); own_alias_put_locked(&k2, rd, t0 + 50); own_alias_put_locked(&k3, rt, t0 + 70);
            own_alias_put_locked(&k4, held, t0); own_alias_put_locked(&k5, parent, t0);
            os_unfair_lock_unlock(&g_smu);
            serial_put(970001, held); serial_put(970002, view);
            atomic_store(&g_fence, t0 + 99);   // sub_now() == t0 + 100
            os_unfair_lock_lock(&g_smu); own_alias_unheld u = own_alias_unheld_locked(); os_unfair_lock_unlock(&g_smu);
            CHECK(u.entries == 3, "the unheld count takes the sharing table's entries no serial, view or pin holds (two keys of one texture, a render target)");
            CHECK(u.bytes == rd.allocatedSize + rt.allocatedSize, "their bytes count each texture once, leaving out the serial-held one and the parent of a held view");
            CHECK(u.writable_bytes == rt.allocatedSize, "the part made to be drawn into is the render target's");
            CHECK(u.oldest_idle == 100, "the oldest idle age is the longest since any unheld entry's last lookup");
            serial_del(970001); serial_del(970002);
            os_unfair_lock_lock(&g_smu); u = own_alias_unheld_locked(); os_unfair_lock_unlock(&g_smu);
            CHECK(u.entries == 5 && u.bytes == rd.allocatedSize + rt.allocatedSize + held.allocatedSize + parent.allocatedSize, "once their serials go, the held texture and the view's parent count too");
            os_unfair_lock_lock(&g_smu); own_alias_del_locked(&k1); own_alias_del_locked(&k2); own_alias_del_locked(&k3); own_alias_del_locked(&k4); own_alias_del_locked(&k5); os_unfair_lock_unlock(&g_smu);
            os_unfair_lock_lock(&g_smu); u = own_alias_unheld_locked(); os_unfair_lock_unlock(&g_smu);
            CHECK(u.entries == 0 && u.bytes == 0 && u.oldest_idle == 0, "an empty sharing table reports nothing unheld");
            step("unheld report");
        }
    }

    {   // Buffer-backed textures and views count their backing MTLBuffer too (issue #3229): a replaced sparse-pool run buffer waits in g_retire_wait until every live/ghost/pinned
        // texture or view over it is upgraded or dropped, then retire_resume hands the buffer back to own_hook_drop
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (dev) {
            NSUInteger row = MAX((NSUInteger)64, [dev minimumLinearTextureAlignmentForPixelFormat:MTLPixelFormatRGBA8Unorm]);
            id<MTLBuffer> buf1 = [dev newBufferWithLength:row * 4 options:MTLResourceStorageModeShared];
            id<MTLBuffer> buf2 = [dev newBufferWithLength:row * 4 options:MTLResourceStorageModeShared];
            MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
            d.resourceOptions = buf1.resourceOptions; d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
            id<MTLTexture> t1 = [buf1 newTextureWithDescriptor:d offset:0 bytesPerRow:row];
            id<MTLTexture> t2 = [buf2 newTextureWithDescriptor:d offset:0 bytesPerRow:row];
            id<MTLTexture> v1 = [t1 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
            CHECK(buf1 && buf2 && t1 && t2 && v1 && t1.buffer == buf1 && v1.parentTexture == t1, "two buffer-backed textures and an sRGB view");
            if (t1 && t2 && v1) {
                uint64_t s1 = (1ull << 62) + 98001, s2 = 98002, s3 = (1ull << 62) + 98003;
                share(t1, 1); tex_put(s1, t1); tex_put(s2, v1);   // s1 live on t1, s2 ghost on view v1 of t1
                CHECK(live_holds(t1) && live_holds(buf1) && holds(buf1), "a buffer-backed texture holds its backing buffer");
                CHECK(retire(buf1) == 0 && waiting() == 1, "retiring a held backing buffer defers it in g_retire_wait");
                step("buffer-backed texture held");
                int before = ndropped(buf1, 0);
                own_upgrade(t1, t2, s1, t2);
                id<MTLTexture> v1_rebuilt = tex_get(s2);
                CHECK(tex_get(s1) == t2 && v1_rebuilt != v1 && v1_rebuilt.parentTexture == t2 && live_holds(buf2) && !holds(buf1) && !waiting(),
                      "upgrading s1 moves it and ghost view s2 to t2/buf2 and releases buf1 from g_retire_wait");
                CHECK(ndropped(buf1, 0) == before + 1 && dropped(v1, 1), "buf1 is handed back once s2 migrates to t2, and old view v1 is deferred");
                step("buffer-backed upgrade migrates ghost view");
                CHECK(own_view_drop_stale(s2, v1) == 1 && tex_get(s2) == v1_rebuilt, "stale v1 check leaves migrated ghost view s2 intact");
                // A non-renamed parent leaving the sharing table still leaves a stale ghost view holding buf1 in g_retire_wait until own_view_drop_stale drops it
                uint64_t s1b = (1ull << 62) + 98004, s2b = 98005;
                share(t1, 1); tex_put(s1b, t1); tex_put(s2b, v1);
                CHECK(retire(buf1) == 0 && waiting() == 1, "retiring buf1 while live t1 and ghost v1 hold it defers buf1 in g_retire_wait");
                before = ndropped(buf1, 0);
                int before_t1 = ndropped(t1, 0);
                serial_del(s1b); share(t1, 0);
                CHECK(holds(buf1) && holds(t1) && waiting() == 2 && ndropped(buf1, 0) == before && ndropped(t1, 0) == before_t1,
                      "both t1 and buf1 stay waiting while stale ghost view s2b still holds v1");
                CHECK(own_view_drop_stale(s2b, v1) == 1 && !holds(buf1) && !holds(t1) && !waiting() && ndropped(buf1, 0) == before + 1 && ndropped(t1, 0) == before_t1 + 1,
                      "dropping the last stale view retires both t1 and buf1 once");
                step("buffer-backed view dropped");
                // own_drop_object drops live, ghost, and sharing-table entries naming t2 (or views of it) and releases buf2
                id<MTLTexture> v2 = [t2 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
                tex_put(s2, v2); tex_put(s3, t2);
                CHECK(retire(buf2) == 0 && waiting() == 1, "buf2 waits while t2 and v2 hold it");
                before = ndropped(buf2, 0);
                int before_t2 = ndropped(t2, 0);
                own_drop_object(t2);
                CHECK(!tex_get(s1) && !tex_get(s2) && !tex_get(s3) && !shared(t2), "own_drop_object removes live, ghost, view, and sharing-table entries");
                CHECK(!holds(t2) && !holds(buf2) && !waiting() && ndropped(buf2, 0) == before + 1 && ndropped(t2, 0) >= before_t2 + 1, "and retires both t2 and its backing buffer buf2");
                step("own_drop_object");
                // Retired buffer texture living in g_alias alone (no live/ghost serial) still keeps its backing MTLBuffer resident until alias_del
                alias_key rbk = akey(0x5200, 0, NVN_FORMAT_RGBA8);
                CHECK(own_alias_publish_retired(&rbk, t1) == t1 && shared(t1) && !holds(buf1), "retired buffer texture lives in g_alias without live/ghost serial");
                CHECK(retire(buf1) == 0 && waiting() == 1, "retiring buf1 while g_alias holds retired buffer texture t1 keeps buf1 resident");
                before = ndropped(buf1, 0);
                os_unfair_lock_lock(&g_smu); own_alias_del_locked(&rbk); os_unfair_lock_unlock(&g_smu);
                CHECK(!shared(t1) && !waiting() && ndropped(buf1, 0) == before + 1 && retire(buf1) == 1,
                      "evicting the retired buffer texture from g_alias retires its backing buffer buf1 once");
                step("retired buffer texture alias protects backing buffer");
            }
        }
    }

    {   // own_alias_has_any and own_alias_overlaps: exact/twin presence and cell-indexed byte-range overlap queries
        enum { P = 0x9000, Q = 0xa000 };
        alias_key ka = akey(P, 0, NVN_FORMAT_RGBA8);
        alias_key ksrgb = akey(P, 0, NVN_FORMAT_RGBA8_SRGB);
        alias_key kother = akey(P, 0, NVN_FORMAT_R32F);
        alias_key kdisjoint = akey(P, 0x40000, NVN_FORMAT_R32F);
        alias_key kother_pool = akey(Q, 0, NVN_FORMAT_R32F);
        const uint8_t rgba8_twins[5] = {NVN_FORMAT_RGBA8, 0};
        const uint8_t srgb_twins[5] = {NVN_FORMAT_RGBA8_SRGB, 0};
        id oa = [NSObject new];
        tex_t sa = texture(98501); tex_live(&sa);
        CHECK(!own_alias_has_any(&ka, srgb_twins) && !own_alias_overlaps(&kother), "empty sharing table reports neither presence nor overlap");
        own_alias_publish(sa.serial, &ka, oa);
        CHECK(own_alias_has_any(&ka, NULL) && own_alias_has_any(&ksrgb, rgba8_twins), "own_alias_has_any finds both exact keys and listed sRGB/linear twins");
        CHECK(!own_alias_has_any(&kother, NULL) && !own_alias_has_any(&kother_pool, rgba8_twins), "own_alias_has_any rejects unrelated format or pool");
        CHECK(!own_alias_overlaps(&ka), "own_alias_overlaps ignores the key's own entry");
        CHECK(own_alias_overlaps(&kother), "own_alias_overlaps detects another description overlapping the same byte range");
        CHECK(!own_alias_overlaps(&kdisjoint) && !own_alias_overlaps(&kother_pool), "own_alias_overlaps ignores disjoint offsets and other pools");
        os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)P, NULL); os_unfair_lock_unlock(&g_smu);
        tex_end(&sa);
        CHECK(!own_alias_has_any(&ka, srgb_twins) && !own_alias_overlaps(&kother), "pool finalize clears both presence and overlap");
        step("own_alias_has_any and own_alias_overlaps");
    }

    {   // Program serial puts/deletes advance g_prog_ser_gen without disturbing texture caches (g_ser_gen)
        id po1 = [NSObject new], po2 = [NSObject new];
        uint64_t ps = 98601, sg0 = atomic_load(&g_ser_gen), pg0 = atomic_load(&g_prog_ser_gen);
        prog_serial_put(ps, po1);
        CHECK(serial_get(ps) == po1 && atomic_load(&g_ser_gen) == sg0 && atomic_load(&g_prog_ser_gen) == pg0 + 1,
              "prog_serial_put publishes the program and advances g_prog_ser_gen without moving g_ser_gen");
        prog_serial_put(ps, po2);
        CHECK(serial_get(ps) == po2 && atomic_load(&g_ser_gen) == sg0 && atomic_load(&g_prog_ser_gen) == pg0 + 2,
              "prog_serial_put replacement advances g_prog_ser_gen without moving g_ser_gen");
        prog_t pt = {.serial = ps};
        mtl_prog_release(&pt);
        CHECK(!serial_get(ps) && atomic_load(&g_ser_gen) == sg0 && atomic_load(&g_prog_ser_gen) == pg0 + 3,
              "mtl_prog_release drops the program and advances g_prog_ser_gen without moving g_ser_gen");
        // Generic serial_put still advances both generations (legacy/test callers)
        serial_put(ps, po1);
        CHECK(atomic_load(&g_ser_gen) == sg0 + 1 && atomic_load(&g_prog_ser_gen) == pg0 + 4,
              "serial_put advances both g_ser_gen and g_prog_ser_gen");
        serial_del(ps);
        CHECK(atomic_load(&g_ser_gen) == sg0 + 2 && atomic_load(&g_prog_ser_gen) == pg0 + 5,
              "serial_del advances both g_ser_gen and g_prog_ser_gen");
        step("prog_serial_put and prog_serial_del");
    }

    {   // Ghost eviction note flag (OWN_NOTE_GHOST_EVICT), lock-free ghost size hints, and own_ghost_touch_batch
        enum { BASE = 987000 };
        idle(); trim_all();
        uint64_t s0 = BASE, s1 = BASE + 1;
        for (int i = 0; i <= NGHOST; i++) tex_put(BASE + (uint64_t)i, [NSObject new]);
        CHECK(own_ghost_any() && own_ghost_over_cap(), "ghost hints report entries past NGHOST");
        idle();
        uint64_t touch_list[1] = {s0};
        own_ghost_touch_batch(touch_list, 1);
        uint64_t g_before = atomic_load(&g_ser_gen);
        own_ghost_trim();
        uint64_t g_after = atomic_load(&g_ser_gen);
        CHECK(ghost(s0) && !ghost(s1), "own_ghost_touch_batch refreshes LRU so s0 stays while idle s1 is evicted");
        int saw_evict_s1 = 0;
        for (uint64_t g = g_before + 1; g <= g_after; g++) {
            uint64_t ser = 0; uint8_t fl = 0;
            if (own_note_info_at(g, &ser, &fl) && ser == s1 && (fl & OWN_NOTE_GHOST_EVICT)) saw_evict_s1 = 1;
        }
        CHECK(saw_evict_s1, "ghost_trim emits OWN_NOTE_GHOST_EVICT for evicted serials");
        step("ghost touch batch and evict note");
    }

    {   // alias_take_over evicts > 16 overlapping idle entries, own_alias_take_over_range evicts idle unheld entries while sparing recent/held ones,
        // and own_alias_unheld_locked deduplicates shared MTLHeaps and counts buffer-backed textures as 0 bytes
        enum { P = 0xb000 };
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        CHECK(dev != nil, "Metal device available for heap/buffer unheld accounting");
        if (dev) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
            td.storageMode = MTLStorageModePrivate;
            td.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            MTLSizeAndAlign sa = [dev heapTextureSizeAndAlignWithDescriptor:td];
            MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
            hd.size = sa.size; hd.storageMode = MTLStorageModePrivate; hd.type = MTLHeapTypePlacement;
            id<MTLHeap> heap = [dev newHeapWithDescriptor:hd];
            id<MTLTexture> ht1 = [heap newTextureWithDescriptor:td offset:0];
            id<MTLTexture> ht2 = [heap newTextureWithDescriptor:td offset:0];
            id<MTLBuffer> buf = [dev newBufferWithLength:256u << 10 options:MTLResourceStorageModeShared];
            MTLTextureDescriptor *bd = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 resourceOptions:MTLResourceStorageModeShared usage:MTLTextureUsageShaderRead];
            id<MTLTexture> bt = [buf newTextureWithDescriptor:bd offset:0 bytesPerRow:256];
            CHECK(heap && ht1 && ht2 && bt && bt.buffer == buf, "heap-placed siblings and buffer-backed texture created");
            if (heap && ht1 && ht2 && bt) {
                alias_key k1 = akey(P, 0, NVN_FORMAT_RGBA8), k2 = akey(P, 0, NVN_FORMAT_R32F), kb = akey(P, 0x100000, NVN_FORMAT_RGBA8);
                kb.d.target = NVN_TEXTURE_TARGET_BUFFER; kb.d.width = 64; kb.d.height = 1;
                os_unfair_lock_lock(&g_smu);
                own_alias_put_locked(&k1, ht1, sub_now());
                own_alias_put_locked(&k2, ht2, sub_now());
                own_alias_put_locked(&kb, bt, sub_now());
                own_alias_unheld au = own_alias_unheld_locked();
                uint64_t hbytes = heap.allocatedSize ? heap.allocatedSize : heap.size;
                own_pool_finalize_locked((const void *)(uintptr_t)P, NULL);
                os_unfair_lock_unlock(&g_smu);
                CHECK(au.heaps >= 1 && au.heap_entries >= 2 && au.buf_entries >= 1, "unheld accounting classifies heap siblings and buffer-backed textures");
                CHECK(au.heap_bytes == hbytes && au.bytes == au.heap_bytes + au.sparse_bytes + au.plain_bytes,
                      "unheld accounting counts a shared MTLHeap once and excludes buffer-backed allocatedSize");
            }
        }
        // > 16 overlapping idle entries in one takeover + range takeover
        enum { NOVER = 24 };
        for (int i = 0; i < NOVER; i++) {
            alias_key k = akey(P + 0x100, (int64_t)i * 64, NVN_FORMAT_RGBA8);
            os_unfair_lock_lock(&g_smu); own_alias_put_locked(&k, [NSObject new], sub_now()); os_unfair_lock_unlock(&g_smu);
        }
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        alias_key big = akey(P + 0x100, 0, NVN_FORMAT_R32F); big.d.width = 64; big.d.height = 64;
        id big_obj = [NSObject new];
        tex_t sbig = texture(98801); tex_live(&sbig);
        own_alias_publish(sbig.serial, &big, big_obj);
        int left = 0;
        for (int i = 0; i < NOVER; i++) {
            alias_key k = akey(P + 0x100, (int64_t)i * 64, NVN_FORMAT_RGBA8);
            if (has(&k)) left++;
        }
        CHECK(left == 0, "alias_take_over evicts more than 16 overlapping idle entries in one pass");
        tex_end(&sbig);
        // own_alias_take_over_range spares recent, then evicts once idle
        CHECK(own_alias_take_over_range((const void *)(uintptr_t)(P + 0x100), 0, 16384) == 0 && has(&big),
              "own_alias_take_over_range spares recently used shared textures");
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        CHECK(own_alias_take_over_range((const void *)(uintptr_t)(P + 0x100), 0, 16384) == 1 && !has(&big),
              "own_alias_take_over_range evicts idle unheld shared textures in the overwritten range");
        step("alias takeover > 16 and range takeover");
    }

    {   // Idle unheld NVN_TEXTURE_TARGET_BUFFER pruning (own_alias_trim_buf_locked) and dense-cell batch removal (alias_del_batch / alias_cell_shrink)
        enum { P = 0xc000 };
        alias_key (^bkey)(int64_t, uint32_t) = ^(int64_t off, uint32_t w) {
            alias_key k; memset(&k, 0, sizeof k); k.pool = P; k.off = off;
            k.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_RGBA8, .width = w, .height = 1, .depth = 1, .levels = 1, .samples = 1};
            return k;
        };
        // Held/pinned/treg/recent/non-buffer entries are all spared by own_alias_trim_buf_locked, while idle unheld buffer textures are pruned up to max without touching g_ser_gen
        tex_t slive = texture(98901); tex_live(&slive);
        alias_key klive = bkey(0, 16), kghost = bkey(64, 16), kpin = bkey(128, 16), ktreg = bkey(192, 16), krec = bkey(256, 16);
        alias_key k2d = akey(P, 4096, NVN_FORMAT_RGBA8);
        id olive = [NSObject new], oghost = [NSObject new], opin = [NSObject new], otreg = [NSObject new], orec = [NSObject new], o2d = [NSObject new];
        own_alias_publish(slive.serial, &klive, olive);
        own_alias_publish(98902, &kghost, oghost);
        own_alias_publish(98903, &kpin, opin); mtl_tex_pin(98903); serial_del(98903);
        own_alias_publish_retired(&ktreg, otreg); own_treg_hold((__bridge const void *)otreg, 1);
        own_alias_publish_retired(&krec, orec);
        os_unfair_lock_lock(&g_smu); own_alias_put_locked(&k2d, o2d, sub_now()); os_unfair_lock_unlock(&g_smu);
        // 12 idle unheld buffer textures (crossing single-cell and multi-cell boundaries to exercise alias_del_batch > 4 and multi-cell compaction)
        enum { NIDLE = 12 };
        alias_key kidle[NIDLE];
        for (int i = 0; i < NIDLE; i++) {
            kidle[i] = bkey(0x10000 + (int64_t)i * 0x4000, i == 0 ? 20000u : 64u);   // i==0 spans 2 cells (80 KB)
            own_alias_publish_retired(&kidle[i], [NSObject new]);
        }
        CHECK(own_alias_buf_any(), "own_alias_buf_any reports buffer textures in g_alias");
        atomic_fetch_add(&g_cur_frame, ALIAS_BUF_IDLE - 1);
        os_unfair_lock_lock(&g_smu); uint32_t t0 = own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, ALIAS_BUF_TRIM); os_unfair_lock_unlock(&g_smu);
        CHECK(t0 == 0, "own_alias_trim_buf_locked spares buffer textures one frame short of ALIAS_BUF_IDLE");
        atomic_fetch_add(&g_cur_frame, 1);
        // Touch krec right before trimming so only krec is recent
        CHECK(own_alias_take_retired(&krec) == orec, "own_alias_take_retired refreshes recent buffer texture");
        int gen_before = g_changed_n;
        os_unfair_lock_lock(&g_smu); uint32_t t1 = own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, 6); os_unfair_lock_unlock(&g_smu);
        CHECK(t1 == 6 && g_changed_n == gen_before, "own_alias_trim_buf_locked respects max budget and emits no serial notes");
        step("buf trim budget");
        os_unfair_lock_lock(&g_smu); uint32_t t2 = own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, ALIAS_BUF_TRIM); os_unfair_lock_unlock(&g_smu);
        CHECK(t2 == NIDLE - 6 && g_changed_n == gen_before, "second pass drains remaining idle unheld buffer textures");
        int idle_left = 0;
        for (int i = 0; i < NIDLE; i++) if (has(&kidle[i])) idle_left++;
        CHECK(idle_left == 0, "all idle unheld buffer textures (including multi-cell) were evicted");
        CHECK(has(&klive) && has(&kghost) && has(&kpin) && has(&ktreg) && has(&krec) && has(&k2d),
              "live, ghost, pinned, treg-held, recent, and non-buffer entries all stay");
        step("buf trim spares held/recent/2d");
        // With frame standing still, ALIAS_BUF_IDLE_SUBS submissions make krec idle too
        atomic_fetch_add(&g_fence, ALIAS_BUF_IDLE_SUBS - 1);
        os_unfair_lock_lock(&g_smu); uint32_t t3 = own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, ALIAS_BUF_TRIM); os_unfair_lock_unlock(&g_smu);
        CHECK(t3 == 0 && has(&krec), "recent buffer texture spared one submission short of ALIAS_BUF_IDLE_SUBS");
        atomic_fetch_add(&g_fence, 1);
        os_unfair_lock_lock(&g_smu); uint32_t t4 = own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, ALIAS_BUF_TRIM); os_unfair_lock_unlock(&g_smu);
        CHECK(t4 == 1 && !has(&krec), "idle unheld buffer texture evicted after ALIAS_BUF_IDLE_SUBS submissions with frame standing still");
        step("buf trim by submissions");
        // Dense cell batch takeover: 200 buffer textures packed in one 64 KB cell (10 treg-held survivors, 190 idle victims), evicted in one takeover
        enum { NDENSE = 200, NSURV = 10 };
        id surv_objs[NSURV];
        for (int i = 0; i < NDENSE; i++) {
            alias_key kd = bkey(0x100000 + (int64_t)i * 64, 16);
            id o = [NSObject new];
            own_alias_publish_retired(&kd, o);
            if (i < NSURV) { surv_objs[i] = o; own_treg_hold((__bridge const void *)o, 1); }
        }
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        alias_key cover = bkey(0x100000, 16384);   // covers the full 64 KB cell
        int gen_take = g_changed_n;
        id ocover = [NSObject new];
        CHECK(own_alias_publish_retired(&cover, ocover) == ocover, "dense cell takeover publishes covering buffer texture");
        CHECK(g_changed_n == gen_take + 1 && g_changed_last == 0, "buffer-only takeover emits own_note(0) without epoch reset");
        int surv_ok = 0, vic_left = 0;
        for (int i = 0; i < NDENSE; i++) {
            alias_key kd = bkey(0x100000 + (int64_t)i * 64, 16);
            if (i < NSURV) surv_ok += has(&kd);
            else vic_left += has(&kd);
        }
        CHECK(surv_ok == NSURV && vic_left == 0, "dense cell batch takeover evicts all 190 idle victims while preserving all 10 treg-held survivors");
        step("dense cell batch takeover");
        // Clean up test pool P
        for (int i = 0; i < NSURV; i++) own_treg_hold((__bridge const void *)surv_objs[i], -1);
        own_treg_hold((__bridge const void *)otreg, -1);
        mtl_tex_unpin(98903);
        os_unfair_lock_lock(&g_smu); own_pool_finalize_locked((const void *)(uintptr_t)P, NULL); os_unfair_lock_unlock(&g_smu);
        tex_end(&slive);
        CHECK(!own_alias_buf_any(), "pool finalize clears own_alias_buf_any when no buffer textures remain");
        step("buf trim cleanup");
    }

    {   // Standalone Layer 1 deferred-release queue and policy seams (without nvn_mtl.m)
        own_set_drop_hook(NULL);
        atomic_store(&g_fence, 500000);
        atomic_store(&g_done, 499999);
        CHECK(defer_fence_now() == 500001, "default defer_fence_now returns g_fence + 1");
        g_custom_fence_val = 500042;
        defer_set_fence_fn(test_custom_fence);
        CHECK(defer_fence_now() == 500042, "defer_set_fence_fn overrides fence policy");
        defer_set_fence_fn(NULL);
        defer_set_post_drain_fn(test_post_drain);

        // Composite retirement marks retired only when last hold drops, and queues directly into g_deferred
        TestPkg *cp = [TestPkg new];
        __weak TestPkg *wcp = cp;
        serial_put(995001, cp);
        serial_put(995002, cp);
        cp = nil;
        serial_del(995001);
        { TestPkg *s = wcp; CHECK(s != nil && !s->retired, "composite not marked retired while another hold remains"); }
        serial_del(995002);
        { TestPkg *s = wcp; CHECK(s != nil && s->retired == 1, "composite marked retired on last hold drop and held in g_deferred until g_done advances"); }
        int posts0 = g_post_drain_calls;
        defer_drain();
        CHECK(wcp != nil && g_post_drain_calls == posts0 + 1, "defer_drain keeps entry before fence and runs post-drain hook");

        // Nested -dealloc inherits the wrapper's completed fence even when g_fence has moved ahead
        g_nested_dealloc_ran = 0; g_nested_dealloc_fence = 0;
        @autoreleasepool {
            TestNestedDealloc *nd = [TestNestedDealloc new];
            defer_obj_at(nd, 1, 500001);
        }
        atomic_store(&g_fence, 500099);
        atomic_store(&g_done, 500001);
        defer_drain_wait();
        CHECK(wcp == nil && g_nested_dealloc_ran == 1 && g_nested_dealloc_fence == 500001,
              "defer_drain_wait releases completed entries and nested -dealloc inherits wrapper's fence");
        defer_set_post_drain_fn(NULL);
        step("standalone deferred release");
    }

    {   // own_note_retire / tex_serial_del separate live vs retire generations, and own_treg_hold_serial inline 1-serial path spills cleanly to CFBag on a 2nd distinct serial
        uint64_t sg0 = atomic_load(&g_ser_gen), slg0 = atomic_load(&g_ser_live_gen), pg0 = atomic_load(&g_prog_ser_gen);
        own_note_retire(996001);
        CHECK(atomic_load(&g_ser_gen) == sg0 + 1 && atomic_load(&g_ser_live_gen) == slg0 && atomic_load(&g_prog_ser_gen) == pg0,
              "own_note_retire advances g_ser_gen without moving g_ser_live_gen or g_prog_ser_gen");
        own_note(996002);
        CHECK(atomic_load(&g_ser_gen) == sg0 + 2 && atomic_load(&g_ser_live_gen) == slg0 + 1,
              "own_note advances both g_ser_gen and g_ser_live_gen");
        id obj = [NSObject new];
        tex_t st_del = texture(996003); tex_live(&st_del);
        tex_put(st_del.serial, obj);
        sg0 = atomic_load(&g_ser_gen); slg0 = atomic_load(&g_ser_live_gen); pg0 = atomic_load(&g_prog_ser_gen);
        tex_serial_del(st_del.serial);
        tex_end(&st_del);
        CHECK(!live(996003) && !serial_get(996003) && atomic_load(&g_ser_gen) == sg0 + 1 && atomic_load(&g_ser_live_gen) == slg0 && atomic_load(&g_prog_ser_gen) == pg0,
              "tex_serial_del drops live texture serial via own_note_retire without bumping g_ser_live_gen or g_prog_ser_gen");
        step("own_note_retire and tex_serial_del");

        id root = [NSObject new];
        const void *rp = (__bridge const void *)root;
        alias_key bk; memset(&bk, 0, sizeof bk); bk.pool = 0xd000; bk.off = 0;
        bk.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        // Single-serial inline path (including duplicate holds on the same serial)
        own_treg_hold_serial(rp, 1, 996101);
        own_treg_hold_serial(rp, 1, 996101);
        step("treg inline same-serial hold");
        // Release one, publish in g_alias as buffer texture, then trigger own_drop_object note emission from inline serial
        own_treg_hold_serial(rp, -1, 996101);
        own_alias_publish_retired(&bk, root);
        uint64_t gn0 = atomic_load(&g_ser_gen);
        own_drop_object(root);
        uint64_t noted_ser = 0;
        CHECK(atomic_load(&g_ser_gen) == gn0 + 1 && own_note_at(gn0 + 1, &noted_ser) && noted_ser == 996101,
              "inline single-serial treg hold emits targeted serial note on own_drop_object");
        // Spill to CFBag on a second distinct serial, verify targeted notes for both, then release back to zero
        own_treg_hold_serial(rp, 1, 996102);
        step("treg spill to CFBag");
        own_alias_publish_retired(&bk, root);
        gn0 = atomic_load(&g_ser_gen);
        own_drop_object(root);
        int saw1 = 0, saw2 = 0;
        for (uint64_t g = gn0 + 1; g <= atomic_load(&g_ser_gen); g++) {
            uint64_t s = 0;
            if (own_note_at(g, &s)) { if (s == 996101) saw1 = 1; if (s == 996102) saw2 = 1; }
        }
        CHECK(saw1 && saw2, "spilled CFBag treg hold emits targeted notes for both distinct serials");
        own_treg_hold_serial(rp, -1, 996101);
        own_treg_hold_serial(rp, -1, 996102);
        step("treg spill release cleanup");
    }

    printf("serial owner: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
