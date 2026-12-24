// Other GPU writes of a submission (sbw_note / sbw_hits): a storage buffer bound with size 0 counts as the rest of its Metal buffer, kept as an interval,
// so a uniform block in another buffer can still be read from memory (GitHub issue #534: Breath of the Wild's shrines)
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label,c) do {checks++;if(!(c)){failed++;fprintf(stderr,"FAIL: %s\n",label);}}while(0)
int main(void){@autoreleasepool{
    id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
    id<MTLBuffer> pool=[dev newBufferWithLength:0xa04000 options:MTLResourceStorageModeShared];   // BotW's particle pool: 10 MB at 0x70c5d50000
    void *mb=(__bridge void*)pool;const uint64_t base=0x70c5d50000ull,ub=0x70c38c0000ull;
    CHECK("a sized binding writes its size",sbw_len(64,mb,0x40d80)==64);
    CHECK("a size-0 binding writes the rest of its buffer",sbw_len(0,mb,0x40d80)==0xa04000-0x40d80);
    CHECK("an offset past the buffer writes nothing",sbw_len(0,mb,0xa04000)==0);
    pend_reset();
    for(int s=0;s<3;s++){uint64_t o=0x40d80+0x400*s;sbw_note(base+o,sbw_len(0,mb,o),SBW_GPU);}   // the three outputs of cs_effect var3 (9f8116baffddaf81)
    CHECK("size-0 bindings do not stop the tracking",!g_sbw_over);
    CHECK("nested wide writes merge into one interval",g_nsbw_w==1);
    CHECK("the uniform block in another buffer is not hit",!sbw_hits(ub,ub+0x100));
    CHECK("the particle outputs are hit",sbw_hits(base+0x41000,base+0x41010));
    CHECK("the rest of their buffer is hit",sbw_hits(base+0xa03ff0,base+0xa04000));
    CHECK("bytes before the first output are not hit",!sbw_hits(base,base+0x40d80));
    sbw_note(ub+0x2000,16,SBW_GPU);
    CHECK("a small write is still kept by page",sbw_hits(ub+0x2f00,ub+0x2f10)&&!sbw_hits(ub,ub+0x100));
    sbw_note(ub,0,SBW_GPU);
    CHECK("a write of no known size stops the tracking",g_sbw_over);
    pend_reset();
    CHECK("a new submission starts empty",!g_sbw_over&&!g_nsbw_w&&!sbw_hits(base+0x41000,base+0x41010));
    for(int i=0;i<SBW_WN;i++)sbw_note(base+(uint64_t)i*0x100000,0x80000,SBW_GPU);
    CHECK("disjoint wide writes each take an interval",!g_sbw_over&&g_nsbw_w==SBW_WN);
    sbw_note(base+(uint64_t)SBW_WN*0x100000,0x80000,SBW_GPU);
    CHECK("one more than the list holds stops the tracking",g_sbw_over);
    pend_reset();sbw_note(base+0x40d80,sbw_len(0,mb,0x40d80),SBW_GPU);
    uint64_t done=g_done;gw_commit(done+1000);
    CHECK("a running submission's wide write is seen by the next",gw_live(base+0x41000,base+0x41010));
    CHECK("and not elsewhere",!gw_live(ub,ub+0x100));
    // The commit reads the pages this submission noted, not the whole page set (Ocarina of Time commits about 30 submissions a frame): a GPU page goes into the running writes,
    // a page only a report wrote does not (the report counts by its own 16 bytes), and a page of an earlier submission is not met again
    pend_reset();{const uint64_t a=0x7300000000ull,b=0x7300100000ull,r=0x7300200000ull;
    sbw_note(a,16,SBW_GPU);sbw_note(b+0x10,0x1800,SBW_GPU);sbw_note(r,16,SBW_REPORT);sbw_note(a+8,8,SBW_GPU);
    CHECK("the submission lists each page it noted once",g_nsbw==4&&g_sbwp[g_sbw_list[0]].page==a>>12&&g_sbwp[g_sbw_list[1]].page==b>>12&&g_sbwp[g_sbw_list[2]].page==(b>>12)+1&&g_sbwp[g_sbw_list[3]].page==r>>12);
    gw_commit(done+900);
    CHECK("its GPU pages are running writes",gw_live(a+0x800,a+0x810)&&gw_live(b+0x1000,b+0x1010));
    CHECK("a page only a report wrote is not",!gw_live_in(g_gwx,GW_BITS,r+0x100,r+0x110));
    pend_reset();sbw_note(ub+0x3000,16,SBW_GPU);
    CHECK("the next submission lists only its own pages",g_nsbw==1&&g_sbwp[g_sbw_list[0]].page==(ub+0x3000)>>12);}
    // A write of 16 MB or more is kept whole: a uniform block elsewhere stays readable, and the same range coming back takes no new slot
    pend_reset();uint64_t wide=0x7100000000ull,big=0x2000000;
    sbw_note(wide,big,SBW_GPU);gw_commit(done+1001);
    CHECK("a running 32 MB write is seen inside",gw_live(wide+0x1000000,wide+0x1000010));
    CHECK("and not outside",!gw_live(wide+big,wide+big+16)&&!gw_live(ub,ub+0x100));
    CHECK("and is not a write anywhere",g_gw_all<=done);
    pend_reset();for(int i=0;i<GWW_N*2;i++){sbw_note(wide,big,SBW_GPU);gw_commit(done+1002+i);pend_reset();}
    CHECK("the same range every submission stays one write",g_gw_all<=done&&!gw_live(ub,ub+0x100));
    for(int i=0;i<GWW_N;i++){sbw_note(wide+(uint64_t)(i+1)*0x10000000,big,SBW_GPU);gw_commit(done+2000);pend_reset();}
    CHECK("more live wide writes than the list holds count as a write anywhere",gw_live(ub,ub+0x100));
    // Conditional rendering: however many query reports come first, a timestamp report is remembered, and a condition on a query stays unknown
    {static uint64_t rec[2]={1,0},q[4];uint64_t x=~0ull;
    for(uint64_t i=0;i<9000;i++)rc_note(0x7100000000ull+i*16,2);
    rc_note((uint64_t)&rec[0],1);
    CHECK("a timestamp report after 9000 query reports counts as 0",rc_value((uint64_t)&rec[0],&x)&&x==0);
    CHECK("a record with no report is unknown while a GPU write anywhere still runs (above)",!rc_value((uint64_t)&rec[1],&x));
    uint64_t was=g_done;g_done=done+100000;   // every write above has landed
    CHECK("once nothing that could write it runs, a record with no report reads memory",rc_value((uint64_t)&rec[1],&x)&&x==0);
    g_done=was;
    CHECK("a query's report stays unknown",!rc_value(0x7100000000ull+8999*16,&x)&&!rc_value(0x7100000000ull,&x));
    (void)q;for(uint64_t i=0;i<300;i++)rc_note((uint64_t)&big+0x1000+i,1);
    CHECK("more timestamp reports than the first table held",rc_value((uint64_t)&big+0x1000,&x)&&x==0);
    rc_forget();}
    // Sparse report pages arrive out of address order. A large write must visit
    // just its intersections, including an unaligned counter on the prior page.
    {const uint64_t start=0x7200100000ull, span=0x800000, addresses[]={start+span,start-3,start+0x700000,start-16,start+32,start+0x100000};
    const uint8_t fill=0xab;uint64_t x=0;
    for(unsigned i=0;i<sizeof addresses/sizeof *addresses;i++)rc_note(addresses[i],1);
    rc_write(start,span,&fill,1);
    CHECK("wide write excludes the counter at its end",rc_value(addresses[0],&x)&&x==0);
    CHECK("wide write forwards partial counter bytes across a page",rc_value(addresses[1],&x)&&x==0xababababab000000ull);
    CHECK("wide write reaches distant intersecting report pages",rc_value(addresses[2],&x)&&x==0xababababababababull);
    CHECK("wide write excludes counters before its start",rc_value(addresses[3],&x)&&x==0);
    CHECK("wide write reaches another counter on its first page",rc_value(addresses[4],&x)&&x==0xababababababababull);
    CHECK("wide write reaches a page inserted last",rc_value(addresses[5],&x)&&x==0xababababababababull);
    rc_forget();rc_note(start+32,1);rc_write(start,span,&fill,1);
    CHECK("report page index resets before address reuse",rc_value(start+32,&x)&&x==0xababababababababull);
    rc_forget();}
    // An unbounded shader store may replace a completed report before the word
    // becomes a query operand. Copy forwarding must not read its stale CPU bytes.
    {static uint64_t rec[2];uint8_t bytes[8];int unreliable=0;uint64_t x=1;
    uint64_t completed=atomic_load(&g_rc_complete);rc_note((uint64_t)rec,1);rc_commit(completed+1);atomic_store(&g_rc_complete,completed+1);
    sbw_note(0,0,SBW_GPU);
    CHECK("a copy after an unbounded writer cannot forward completed timestamp bytes",!rc_source((uint64_t)rec,8,bytes,&unreliable)&&unreliable);
    rc_note((uint64_t)rec,1);
    CHECK("a later timestamp restores known zero after the opaque writer",rc_value((uint64_t)rec,&x)&&x==0);
    rc_forget();atomic_store(&g_rc_complete,completed);}
    pend_reset();
    // Set-associative running-write table: up to GW_WAYS distinct pages hashing to the same set must not falsely taint another page in that set,
    // and an overflow (> GW_WAYS live pages in one set) must expire once its own fence completes rather than latching forever onto later single-page writes.
    {static uint64_t victim[2]={1,0};
    uint64_t vaddr=(uint64_t)(uintptr_t)&victim[1], vpg=vaddr>>12; unsigned vslot=gw_slot(vpg);
    uint64_t coll[GW_WAYS+1]; int nc=0;
    for(uint64_t pg=0x7400000ull; nc<GW_WAYS+1; pg++) if(pg!=vpg && gw_slot(pg)==vslot) coll[nc++]=pg;
    uint64_t was_done=g_done, was_all=g_gw_all; g_gw_all=0; memset(g_gwx,0,sizeof g_gwx);
    uint64_t f0=was_done+100;
    for(int i=0;i<GW_WAYS;i++) gw_put(coll[i]<<12,(coll[i]<<12)+64,f0,was_done);
    int all_coll_live=1; for(int i=0;i<GW_WAYS;i++) all_coll_live&=gw_live(coll[i]<<12,(coll[i]<<12)+64);
    uint64_t x=~0ull;
    CHECK("GW_WAYS colliding live pages are all tracked",all_coll_live);
    CHECK("an unrelated page in the same set is not tainted by GW_WAYS collisions",!gw_live(vaddr,vaddr+8)&&rc_value(vaddr,&x)&&x==0);
    // Overflow the set with an (GW_WAYS+1)-th live page at f0, then keep writing one page at f0+1 before f0 completes.
    gw_put(coll[GW_WAYS]<<12,(coll[GW_WAYS]<<12)+64,f0,was_done);
    CHECK("more than GW_WAYS live pages in one set conservatively taint the set",gw_live(vaddr,vaddr+8));
    gw_put(coll[0]<<12,(coll[0]<<12)+64,f0+1,was_done);
    g_done=f0;
    CHECK("overflow fence expires once f0 completes even while one page stays live at f0+1",!gw_live(vaddr,vaddr+8)&&gw_live(coll[0]<<12,(coll[0]<<12)+64)&&rc_value(vaddr,&x)&&x==0);
    g_done=was_done; g_gw_all=was_all; memset(g_gwx,0,sizeof g_gwx);}
    pend_reset();
    // An inline update remembered in g_um is live for gw_live (including rc_source) without entering g_gwx (which would refuse partial uniform shadows).
    {static uint64_t rec[2]={1,0}; uint8_t payload[8]={9,8,7,6,5,4,3,2};
    uint64_t addr=(uint64_t)(uintptr_t)&rec[1], was_done=g_done, was_all=g_gw_all, x=~0ull;
    g_gw_all=0; memset(g_gwx,0,sizeof g_gwx);
    um_put(addr,addr+8,payload,was_done+150,was_done);
    CHECK("an inline update in g_um is live for gw_live and rc_value",gw_live(addr,addr+8)&&!rc_value(addr,&x));
    CHECK("an inline update in g_um does not taint g_gwx",!gw_live_in(g_gwx,GW_BITS,addr,addr+8));
    g_done=was_done+150;
    CHECK("once its fence completes, the g_um page is no longer live",!gw_live(addr,addr+8)&&rc_value(addr,&x)&&x==0);
    g_done=was_done; g_gw_all=was_all; memset(g_gwx,0,sizeof g_gwx); if(g_um) memset(g_um,0,UM_N*sizeof *g_um);}
    pend_reset();
    // Large scenes with thousands of small writable SSBOs (e.g. ~7,500 15 KB terrain chunks in Donkey Kong Bananza's 3D overview map) touch >16,384 unique 4 KB pages in one submission.
    // g_sbwp grows dynamically while keeping load <= 50% and preserves g_sbw_list for gw_commit.
    {uint64_t arena=0x8140000000ull, other=0x8021f3e100ull, was_done=g_done, was_all=g_gw_all;
    g_gw_all=0; memset(g_gwx,0,sizeof g_gwx);
    for(int i=0;i<6000;i++) sbw_note(arena+(uint64_t)i*0x4000ull,0x3a98,SBW_GPU);   // 24,000 distinct 4 KB pages
    CHECK("24,000 distinct written pages in one submission grow g_sbwp without overflow",!g_sbw_over&&g_nsbw==24000&&g_sbw_cap>=48000);
    CHECK("written chunk pages are tracked while an unrelated uniform block is clean",sbw_hits(arena,arena+64)&&sbw_hits(arena+5999ull*0x4000ull,arena+5999ull*0x4000ull+64)&&!sbw_hits(other,other+0x70));
    gw_commit(was_done+200);
    CHECK("committing 24,000 written pages does not taint g_gw_all",g_gw_all==0&&gw_live(arena,arena+64)&&gw_live(arena+5999ull*0x4000ull,arena+5999ull*0x4000ull+64));
    g_done=was_done; g_gw_all=was_all; memset(g_gwx,0,sizeof g_gwx);}
    pend_reset();
    // Overflowed SBW_GPU early-out skips wide-list / page-table work while still notifying rc_gpu_write and ubd_dirty.
    {static uint64_t rec[2]={1,0}; uint64_t x=0;
    for(int i=0;i<=SBW_WN;i++) sbw_note(base+(uint64_t)i*0x100000,0x80000,SBW_GPU);
    CHECK("overflowed wide list set g_sbw_over at SBW_WN",g_sbw_over&&g_nsbw_w==SBW_WN);
    rc_note((uint64_t)rec,2);
    state_bind_ubo(&(p_bind_buf){.stage=1,.index=2,.addr=ub,.size=256});
    uint64_t ug0=g_ubo_sgen[1][2];
    sbw_note((uint64_t)rec,64,SBW_GPU);
    sbw_note(ub,256,SBW_GPU);
    CHECK("SBW_GPU after g_sbw_over skips page/wide insertion but still invalidates UBO and rc",g_nsbw_w==SBW_WN&&g_nsbw==0&&g_ubo_sgen[1][2]>ug0&&!rc_value((uint64_t)rec,&x));
    state_bind_ubo(&(p_bind_buf){.stage=1,.index=2}); S.ubo_set[1]&=~(uint16_t)(1u<<2); rc_forget();}
    // Sorted disjoint range helpers (rc_gpu_write_ranges / ubd_dirty_ranges): hit boundaries, skip gaps, and catch cross-page 8-byte reports.
    {const uint64_t los[3]={0x7500000000ull,0x7500200000ull,0x7500400000ull};
    const uint64_t his[3]={0x7500010000ull,0x7500210000ull,0x7500410000ull};
    state_bind_ubo(&(p_bind_buf){.stage=0,.index=0,.addr=los[0]-256,.size=256});      // just before range 0 -> miss
    state_bind_ubo(&(p_bind_buf){.stage=0,.index=1,.addr=los[1]+0x2000,.size=256});   // inside range 1 -> hit
    state_bind_ubo(&(p_bind_buf){.stage=0,.index=2,.addr=his[1],.size=256});          // gap after range 1 -> miss
    state_bind_ubo(&(p_bind_buf){.stage=0,.index=3,.addr=his[2]-16,.size=256});       // tail of range 2 -> hit
    uint64_t g0=g_ubo_sgen[0][0],g1=g_ubo_sgen[0][1],g2=g_ubo_sgen[0][2],g3=g_ubo_sgen[0][3];
    ubd_dirty_ranges(los,his,3);
    CHECK("ubd_dirty_ranges hits only overlapping UBO slots",g_ubo_sgen[0][0]==g0&&g_ubo_sgen[0][1]>g1&&g_ubo_sgen[0][2]==g2&&g_ubo_sgen[0][3]>g3);
    for(int r=0;r<4;r++) state_bind_ubo(&(p_bind_buf){.stage=0,.index=r}); S.ubo_set[0]&=~(uint16_t)0xfu;
    // Cross-page report starting 3 bytes before los[1] (on page (los[1]>>12)-1) overlaps [los[1], his[1])!
    uint64_t x=0;
    rc_note(los[1]-3,1);
    rc_note(los[1]-16,1);
    rc_note(his[1],1);
    rc_query_operand(rc_find(los[1]-3));
    rc_query_operand(rc_find(los[1]-16));
    rc_query_operand(rc_find(his[1]));
    rc_gpu_write_ranges(los,his,3);
    CHECK("rc_gpu_write_ranges invalidates cross-page overlapping report and leaves non-overlapping ones",!rc_value(los[1]-3,&x)&&rc_value(los[1]-16,&x)&&rc_value(his[1],&x));
    rc_forget();}
    pend_reset();
    // Wide-interval cutoff (GW_PAGES = 64), done-pruning, span coalescing, and boundary cases.
    {uint64_t was_done=g_done, was_all=g_gw_all, was_ubwp_all=g_ubwp_all;
    uint64_t wbase=0x9000000000ull, d0=was_done+50000;
    g_done=d0; g_gw_all=0; g_ubwp_all=0; g_ngww=0; g_ubwp_nwide=0; memset(g_gwx,0,sizeof g_gwx);
    // 1. Boundary: 64 aligned pages stays per-page; 65 aligned pages (and unaligned 64-page write spanning 65 pages) enter g_gww + g_ubwp_wide.
    pend_reset();
    pend_add(wbase, (uint64_t)GW_PAGES<<12, 2);
    gw_commit(d0+1);
    CHECK("64 aligned pages stay in per-page tables", g_ngww==0 && g_ubwp_nwide==0 && gw_live_in(g_gwx,GW_BITS,wbase,wbase+16) && ubwp_since(wbase,wbase+16,d0));
    pend_reset();
    uint64_t w65=wbase+0x1000000ull;
    pend_add(w65, (uint64_t)(GW_PAGES+1)<<12, 2);
    gw_commit(d0+2);
    CHECK("65 aligned pages enter wide rings without g_gw_all overflow", g_ngww==1 && g_ubwp_nwide==1 && g_gw_all==0 && g_ubwp_all==0 && gw_live_in(g_gwx,GW_BITS,w65+0x20000,w65+0x20010) && ubwp_since(w65+0x20000,w65+0x20010,d0) && ubwp_since_exact(w65+0x20000,w65+0x20010,d0));
    CHECK("wide ring misses outside and handles partial overlap and empty range", !gw_live_in(g_gwx,GW_BITS,w65-16,w65) && !gw_live_in(g_gwx,GW_BITS,w65+((uint64_t)(GW_PAGES+1)<<12),w65+((uint64_t)(GW_PAGES+1)<<12)+16) && gw_live_in(g_gwx,GW_BITS,w65-16,w65+1) && gw_live_in(g_gwx,GW_BITS,w65+((uint64_t)(GW_PAGES+1)<<12)-1,w65+((uint64_t)(GW_PAGES+1)<<12)+16) && !gw_live_in(g_gwx,GW_BITS,w65,w65) && !ubwp_since_exact(w65,w65,d0));
    pend_reset();
    uint64_t wun=wbase+0x2000000ull+0x800;
    pend_add(wun, (uint64_t)GW_PAGES<<12, 2);   // spans 65 pages -> wide, exact [wun, wun+256KB)
    gw_commit(d0+3);
    CHECK("unaligned 64-page write spanning 65 pages enters wide ring with exact byte bounds", g_ngww==2 && g_ubwp_nwide==2 && gw_live_in(g_gwx,GW_BITS,wun,wun+1) && !gw_live_in(g_gwx,GW_BITS,wun-1,wun) && !ubwp_since_exact(wun-1,wun,d0) && !ubwp_since_exact(wun+((uint64_t)GW_PAGES<<12),wun+((uint64_t)GW_PAGES<<12)+1,d0));
    // 2. Wide ring sizing (>=128 entries) and done-pruning of retired entries.
    g_done=d0+10; pend_reset(); gw_commit(d0+11);   // prune earlier entries
    CHECK("done-pruning clears retired wide entries on commit", g_ngww==0 && g_ubwp_nwide==0);
    for(int i=0;i<160;i++){ pend_reset(); sbw_note(wbase+0x10000000ull+(uint64_t)i*0x400000ull, 0x80000, SBW_GPU); gw_commit(d0+20); }   // 160 distinct 512 KB writes
    CHECK("160 distinct live 512 KB writes fit in wide rings without overflowing g_gw_all", g_ngww==160 && g_ubwp_nwide==160 && g_gw_all==0 && g_ubwp_all==0 && gw_live_in(g_gwx,GW_BITS,wbase+0x10000000ull+159ull*0x400000ull,wbase+0x10000000ull+159ull*0x400000ull+16) && ubwp_since(wbase+0x10000000ull+159ull*0x400000ull,wbase+0x10000000ull+159ull*0x400000ull+16,d0+10));
    g_done=d0+20; pend_reset();
    sbw_note(wbase+0x80000000ull, 0x400000, SBW_GPU);   // 4 MB write after retiring the 160 entries
    gw_commit(d0+21);
    CHECK("retired 160 wide entries are pruned before new 4 MB write", g_ngww==1 && g_ubwp_nwide==1 && g_gw_all==0 && !gw_live_in(g_gwx,GW_BITS,wbase+0x10000000ull,wbase+0x10000010ull) && gw_live_in(g_gwx,GW_BITS,wbase+0x80000000ull+0x200000,wbase+0x80000000ull+0x200010));
    // 3. Coalescing adjacent, duplicate, and overlapping g_pend + g_sbw_list + g_sbw_w spans.
    g_done=d0+21; pend_reset();
    uint64_t coal=wbase+0xa0000000ull;
    // Out-of-order + duplicate + overlapping 4 KB pend copies spanning 80 pages (320 KB), plus an adjacent 512 KB sbw_w write -> single merged 832 KB wide entry.
    for(int i=79;i>=0;i--) pend_add(coal+(uint64_t)i*0x1000ull, 0x1000, 2);
    pend_add(coal+0x2000, 0x4000, 2);   // duplicate/overlap
    sbw_note(coal+80ull*0x1000ull, 0x80000, SBW_GPU);   // adjacent wide write
    gw_commit(d0+22);
    CHECK("out-of-order/duplicate pend copies + adjacent sbw_w coalesce into one wide entry", g_ngww==1 && g_ubwp_nwide==1 && g_gww[0].lo==coal && g_gww[0].hi==coal+80ull*0x1000ull+0x80000);
    // 80 contiguous 1-page sbw_note writes (recorded in g_sbw_list) coalesce into one wide entry.
    g_done=d0+22; pend_reset();
    uint64_t sbwc=wbase+0xb0000000ull;
    for(int i=0;i<80;i++) sbw_note(sbwc+(uint64_t)i*0x1000ull, 0x1000, SBW_GPU);
    gw_commit(d0+23);
    CHECK("80 contiguous 1-page sbw_list writes coalesce into one wide entry", g_ngww==1 && g_ubwp_nwide==1 && g_gww[0].lo==sbwc && g_gww[0].hi==sbwc+80ull*0x1000ull);
    // Partial-page sbw_note writes keep sub-page precision in ubwp_since_exact.
    g_done=d0+23; pend_reset();
    uint64_t sbwp=wbase+0xc0000000ull;
    sbw_note(sbwp, 64, SBW_GPU);
    gw_commit(d0+24);
    CHECK("partial-page sbw_list write keeps sub-page precision in ubwp_since_exact", g_ngww==0 && ubwp_since_exact(sbwp,sbwp+64,d0+23) && !ubwp_since_exact(sbwp+256,sbwp+320,d0+23));
    // 4. Wraparound guards: lo + size past UINT64_MAX sets overflow cleanly without wrapping hi.
    pend_reset();
    sbw_note(UINT64_MAX-0x100, 0x200, SBW_GPU);
    CHECK("sbw_note wraparound sets g_sbw_over cleanly", g_sbw_over && g_nsbw==0 && g_nsbw_w==0);
    pend_reset();
    CHECK("pend_add exact 2^64 wraparound sets g_pend_over cleanly", pend_add(UINT64_MAX-15, 16, 2)==-1 && g_pend_over);
    g_done=was_done; g_gw_all=was_all; g_ubwp_all=was_ubwp_all; g_ngww=0; g_ubwp_nwide=0; memset(g_gwx,0,sizeof g_gwx);}
    pend_reset();
    printf("t_sbw: %d checks, %d failed\n",checks,failed);return failed!=0;
}}
