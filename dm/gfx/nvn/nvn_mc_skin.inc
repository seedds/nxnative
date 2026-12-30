// Two CPU banks. A previous bank is never referenced by asynchronous GPU work:
// each draw copies its history to the existing submission-owned Metal arena.
extern uint64_t mc_ring_id(uintptr_t,size_t) __attribute__((weak_import));
enum { MC_MESH_LIMIT=1024, MC_POS_BYTES=8*1024*1024 };
typedef struct { uint64_t mesh_id; size_t offset, count; } mc_mesh;
typedef struct {
    uint64_t frame;
    unsigned n;
    size_t used;
    mc_mesh meshes[MC_MESH_LIMIT];
    uint8_t *positions;
} mc_bank;
static mc_bank mc_banks[2];
static uint64_t mc_skin_draws,mc_skin_pairs,mc_skin_changes,mc_skin_misses;
static mc_mesh *mc_find(mc_bank *bank,uint64_t mesh_id) {
    for(unsigned i=0;i<bank->n;i++) if(bank->meshes[i].mesh_id==mesh_id) return &bank->meshes[i];
    return NULL;
}
static void mc_skin_clear(void) {
    for(int i=0;i<2;i++){free(mc_banks[i].positions);mc_banks[i]=(mc_bank){0};}
    mc_skin_draws=mc_skin_pairs=mc_skin_changes=mc_skin_misses=0;
}
static uint64_t mc_skin_bind(const p_draw_idx *di,uint32_t bias) {
    uint64_t zero=vertex_constants().gpuAddress;
    if (!di || di->ind || di->instances!=1 || bias || di->base_vertex || !S.nattr ||
        S.attr[0].stream || S.attr[0].offset || S.attr[0].fmt!=NVN_FORMAT_RGB32F ||
        S.stream[0].stride!=20 || S.stream[0].divisor || !mc_ring_id) return zero;
    uintptr_t addr=S.vbuf[0].address; size_t bytes=S.vbuf[0].size;
    if (!addr || !bytes || bytes%20 || bytes>4*1024*1024) return zero;
    uint64_t mesh_id=mc_ring_id(addr,bytes);
    uint64_t frame=atomic_load(&g_cur_frame);
    mc_bank *cur=&mc_banks[frame&1], *prev=&mc_banks[1-(frame&1)];
    if (++mc_skin_draws==1 || !(mc_skin_draws%12000))
        MLOG("MCSM skin: frame %llu, %llu candidate draws, %llu paired, %llu deformed, %llu unmatched, last ring %llu",
             (unsigned long long)frame,(unsigned long long)mc_skin_draws,(unsigned long long)mc_skin_pairs,
             (unsigned long long)mc_skin_changes,(unsigned long long)mc_skin_misses,(unsigned long long)mesh_id);
    if (!mesh_id) {mc_skin_misses++;return zero;}
    if (cur->frame!=frame) {cur->frame=frame;cur->n=0;cur->used=0;}
    size_t count=bytes/20, length=count*12;
    mc_mesh *m=mc_find(cur,mesh_id);
    if (!m) {
        if (cur->n==MC_MESH_LIMIT || length>MC_POS_BYTES-cur->used || pend_hits(addr,bytes)) return zero;
        void *mb=NULL; uint64_t offset;
        if (!mtl_addr(addr,bytes,&mb,&offset)) return zero;
        id<MTLBuffer> buffer=(__bridge id<MTLBuffer>)mb;
        if (buffer.storageMode!=MTLStorageModeShared || offset>buffer.length || bytes>buffer.length-offset || !buffer.contents) return zero;
        if (!cur->positions) cur->positions=malloc(MC_POS_BYTES);
        if (!cur->positions) return zero;
        m=&cur->meshes[cur->n++]; *m=(mc_mesh){mesh_id,cur->used,count};
        const uint8_t *src=(const uint8_t*)buffer.contents+offset;
        for(size_t i=0;i<count;i++) memcpy(cur->positions+cur->used+12*i,src+i*20,12);
        cur->used+=length;
    }
    if (m->count!=count || prev->frame+1!=frame) return zero;
    mc_mesh *last=mc_find(prev,mesh_id);
    if (!last || last->count!=count) return zero;
    mc_skin_pairs++;
    const uint8_t *p=prev->positions+last->offset;
    if (!memcmp(p,cur->positions+m->offset,length)) return zero;
    mc_skin_changes++;
    id<MTLBuffer> b; size_t off=arena_alloc(length+16,&b);
    uint8_t *out=(uint8_t*)b.contents+off;
    *(uint32_t*)out=(uint32_t)count; memcpy(out+16,p,length);
    return b.gpuAddress+off;
}
