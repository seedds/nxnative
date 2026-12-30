// The v0 T3GFX platform buffer owns three consecutive 0x38-byte NVN handles.
// CreateBuffer initializes those in order; UpdateBuffer rotates them. Track
// object lifetime, not order of draws or the recycled vertex addresses.
enum { MC_RINGS = 4096 };
typedef struct { uintptr_t handle, address; size_t bytes; } mc_buffer;
typedef struct { mc_buffer b[3]; uint64_t generation; } mc_ring;
static pthread_mutex_t mc_ring_lock=PTHREAD_MUTEX_INITIALIZER;
static mc_ring mc_rings[MC_RINGS];
static uint64_t mc_next_generation;
static unsigned mc_nrings;
static _Thread_local mc_buffer mc_init[3];
static _Thread_local unsigned mc_init_count;
static int mc_ring_title(void) {
    return !strcmp(dm_game_cur()->id,"010059C002AC2000");
}
static void mc_ring_add(const NVNbuffer *handle, uintptr_t address, size_t size) {
    if (!mc_ring_title()) return;
    unsigned i=mc_init_count;
    if (i && (mc_init[i-1].handle+0x38!=(uintptr_t)handle || mc_init[i-1].bytes!=size)) i=0;
    mc_init[i]=(mc_buffer){(uintptr_t)handle,address,size};
    mc_init_count=(i+1)%3;
    if (i!=2 || !size || size>4*1024*1024) return;
    pthread_mutex_lock(&mc_ring_lock);
    if (mc_nrings<MC_RINGS) {
        mc_ring *r=mc_rings+mc_nrings++;
        memcpy(r->b,mc_init,sizeof mc_init);
        r->generation=++mc_next_generation;
    }
    pthread_mutex_unlock(&mc_ring_lock);
}
static void mc_ring_remove(const NVNbuffer *handle) {
    if (!mc_ring_title()) return;
    mc_init_count=0;
    pthread_mutex_lock(&mc_ring_lock);
    for (unsigned i=0;i<mc_nrings;i++) {
        mc_ring *r=mc_rings+i;
        if (r->b[0].handle==(uintptr_t)handle || r->b[1].handle==(uintptr_t)handle || r->b[2].handle==(uintptr_t)handle) {
            *r=mc_rings[--mc_nrings]; break;
        }
    }
    pthread_mutex_unlock(&mc_ring_lock);
}
uint64_t mc_ring_id(uintptr_t address,size_t bytes) {
    uint64_t id=0;
    pthread_mutex_lock(&mc_ring_lock);
    for (unsigned i=0;i<mc_nrings;i++) {
        mc_ring *r=mc_rings+i;
        if (r->b[0].bytes<bytes) continue;
        if (r->b[0].address==address || r->b[1].address==address || r->b[2].address==address) {
            if (id) { id=0; break; }
            id=r->generation;
        }
    }
    pthread_mutex_unlock(&mc_ring_lock);
    return id;
}
