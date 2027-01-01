// Miscellaneous service layer: add-on content / shop / error applet / profanity filter / server name resolution / parental controls / software keyboard.
// On the real device each goes through IPC or a system applet; the host gives results as single-player offline. Pure-computation SDK parts (hash, util, software Opus) are not taken over, the original implementation is used directly.
#include "hle.h"
#include "net_socket.h"
#include <dirent.h>

// ---------- aoc add-on content (the DLC NSPs in the player's folder) / ec shop (excluded) ----------
// Owned add-on content indices (ascending), fixed at the first query:
//   numeric subdirectories of DM_AOC_DIR: each is one DLC's RomFS, which the packing script extracts only from DLC NSPs really in the player's folder (title ID = base + 0x1000 + index).
//     Engage: F001 → 1 (E0), F002 → 2 (H0); the content itself is in the 2.0.0 update's RomFS and each DLC package holds one empty marker file; the game calls MountAddOnContent for each index ListAddOnContent returns (hle_fs.c).
//   No DM_AOC_DIR: none (on a Switch 2 Mario 1.2.1 uses it to tell whether the upgrade pack is owned, and the user has no Mario add-on content files).
//   DM_AOC_OWNED=0: always none (test switch, for runs without the DLC).
// Room for every index the scan accepts (1..2000): Super Smash Bros. Ultimate has 99 DLC, and a cap below the folder count dropped whichever readdir returned last (fighters among them).
static int g_aoc[2000], g_naoc;
static void aoc_scan(void) {
    const char *e = getenv("DM_AOC_OWNED"), *dir = getenv("DM_AOC_DIR"); const char *why = "no DM_AOC_DIR";
    if (e && !strcmp(e, "0")) why = "DM_AOC_OWNED=0";
    else if (dir && *dir) {
        // A legacy directory and its replacement image (N and N.img) report the same DLC once. Mark a seen-set over 1..2000 as readdir returns entries so >2000 combined entries never drop unique indices, then emit g_aoc in ascending order.
        static unsigned char seen[2001]; memset(seen, 0, sizeof seen);
        why = dir; DIR *d = opendir(dir); struct dirent *ent;
        while (d && (ent = readdir(d))) {
            char *end; long i = strtol(ent->d_name, &end, 10);
            if (ent->d_name[0] >= '1' && ent->d_name[0] <= '9' && (!*end || !strcmp(end, ".img")) && i >= 1 && i <= 2000) seen[i] = 1;
        }
        if (d) closedir(d);
        for (int i = 1; i <= 2000; i++) if (seen[i]) g_aoc[g_naoc++] = i;
    }
    static char list[2000 * 5 + 1]; list[0] = 0; for (int i = 0; i < g_naoc; i++) snprintf(list + strlen(list), sizeof list - strlen(list), "%s%d", i ? "," : "", g_aoc[i]);
    LOG("aoc: reporting %d add-on contents {%s} (%s)", g_naoc, list, why);
}
// Threads that ask while the first query still reads the folder wait for its list: none of them may see it empty or half filled, or read the folder a second time
static void aoc_load(void) { static pthread_once_t once = PTHREAD_ONCE_INIT; pthread_once(&once, aoc_scan); }
// On the big host stack: the first query lists DM_AOC_DIR and logs, a few KB, and Digimon Story Cyber Sleuth asks from a thread with little stack left (SIGBUS in __vfprintf
// under aoc_load, a store right below a page of the guest thread's stack)
HLE_FORCE("_ZN2nn3aoc17CountAddOnContentEv", "add-on content count: length of the owned index list (DM_AOC_DIR)", int, h_aoc_Count, void) { aoc_load(); return g_naoc; }
// ListAddOnContent(out, start index, max count): writes out from the owned index list starting at the start index, returns the number written
HLE_FORCE("_ZN2nn3aoc16ListAddOnContentEPiii", "add-on content list: the owned index list", int, h_aoc_List, int *out, int off, int n) {
    int w = 0; aoc_load();
    for (int i = off < 0 ? 0 : off; i < g_naoc && w < n; i++) out[w++] = g_aoc[i];
    return w;
}
// The event object is created on demand by the nn::os side table (not signaled), the game waiting on it only times out / gets not-signaled
HLE_FORCE("_ZN2nn3aoc31GetAddOnContentListChangedEventEPNS_2os11SystemEventE", "add-on content change event, out of scope; bound to a kernel event, never signalled (the game polls it with TryWait and aborts if it is uninitialized)", void, h_aoc_GetEv, void *ev) { hle_bind_system_event(ev, 0); }
HLE_FORCE("_ZN2nn2ec24ShowShopAddOnContentListEv", "shop applet, out of scope; cut: no-op", void, h_ec_ShowShop, void) { DM_APPLET("shop"); LOG("ec::ShowShopAddOnContentList (cut)"); }
// Super Kirby Clash waits on the purchased-item notification after account selection. The guest SDK's initializer
// uses an AOC service session which the offline host does not open. There are no purchases to enqueue: give every
// watcher the same borrowed, unsignalled SystemEvent for the life of the process, including after reinitialization.
static _Alignas(16) uint8_t purchase_event[0x80];
static pthread_once_t purchase_event_once = PTHREAD_ONCE_INIT;
static void bind_purchase_event(void) { hle_bind_system_event(purchase_event, 0); }
HLE_FORCE("_ZN2nn2ec24InitializePurchasedEventEv", "offline purchased-item queue is empty", void, h_ec_InitPurchased, void) {}
HLE_FORCE("_ZN2nn2ec27InitializeAllPurchasedEventEv", "offline purchased-item queue is empty for every application", void, h_ec_InitAllPurchased, void) {}
HLE_FORCE("_ZN2nn2ec27InitializeAllPurchasedEventERKNS_13ApplicationIdE", "offline purchased-item queue is empty for this application", void, h_ec_InitAppPurchased, const void *app) { (void)app; }
HLE_FORCE("_ZN2nn2ec22FinalizePurchasedEventEv", "offline purchased-item queue has no service session to close", void, h_ec_FinalizePurchased, void) {}
HLE_FORCE("_ZN2nn2ec17GetPurchasedEventEv", "borrow the offline queue's unsignalled event", void *, h_ec_GetPurchased, void) {
    pthread_once(&purchase_event_once, bind_purchase_event);
    return purchase_event;
}
HLE_FORCE("_ZN2nn2ec20PopPurchasedItemInfoEPNS0_17PurchasedItemInfoE", "no offline purchases to pop", unsigned, h_ec_PopPurchased, void *out) { (void)out; return 0; }
HLE_FORCE("_ZN2nn2ec20PopPurchasedItemInfoEPNS0_27PurchasedItemInfoForPrivateE", "no private offline purchases to pop", unsigned, h_ec_PopPurchasedPrivate, void *out) { (void)out; return 0; }
// The other shop entry points (Engage's title menu item "DLC" calls ShowShopAddOnContentList(ApplicationId, UserHandle)): the original starts the shop applet through applet::CreateLibraryApplet,
// the host has no applet proxy (oe initialization is a no-op), and the SDK reads through the null proxy and crashes (sdk+0x38660). All return void: as if the player closed the shop at once, the game goes back to its menu.
HLE_FORCE("_ZN2nn2ec24ShowShopAddOnContentListENS_13ApplicationIdE", "shop applet, out of scope; cut: no-op", void, h_ec_AocList1, void) { DM_APPLET("shop"); LOG("ec::ShowShopAddOnContentList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopAddOnContentListENS_13ApplicationIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_AocList2, void) { DM_APPLET("shop"); LOG("ec::ShowShopAddOnContentList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopAddOnContentListERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_AocList3, void) { DM_APPLET("shop"); LOG("ec::ShowShopAddOnContentList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec30ShowShopApplicationInformationENS_13ApplicationIdE", "shop applet, out of scope; cut: no-op", void, h_ec_AppInfo1, void) { DM_APPLET("shop"); LOG("ec::ShowShopApplicationInformation (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec30ShowShopApplicationInformationENS_13ApplicationIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_AppInfo2, void) { DM_APPLET("shop"); LOG("ec::ShowShopApplicationInformation (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListENS_13ApplicationIdE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub1, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListENS_13ApplicationIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub2, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListENS_13ApplicationIdERKNS0_8CourseIdE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub3, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListENS_13ApplicationIdERKNS0_8CourseIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub4, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec26ShowShopConsumableItemListENS_13ApplicationIdE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsList1, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec26ShowShopConsumableItemListENS_13ApplicationIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsList2, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec28ShowShopConsumableItemDetailENS_13ApplicationIdERKNS0_12ConsumableIdENS0_5NsUidE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsDet1, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemDetail (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec28ShowShopConsumableItemDetailENS_13ApplicationIdERKNS0_12ConsumableIdENS0_5NsUidERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsDet2, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemDetail (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec22ShowShopEnterCodeSceneEv", "shop applet, out of scope; cut: no-op", void, h_ec_Code1, void) { DM_APPLET("shop"); LOG("ec::ShowShopEnterCodeScene (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec22ShowShopEnterCodeSceneERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Code2, void) { DM_APPLET("shop"); LOG("ec::ShowShopEnterCodeScene (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec22ShowShopProductDetailsENS0_5NsUidE", "shop applet, out of scope; cut: no-op", void, h_ec_Prod1, void) { DM_APPLET("shop"); LOG("ec::ShowShopProductDetails (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec22ShowShopProductDetailsENS0_5NsUidERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Prod2, void) { DM_APPLET("shop"); LOG("ec::ShowShopProductDetails (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec19ShowShopProductListEPKNS0_5NsUidEiPKc", "shop applet, out of scope; cut: no-op", void, h_ec_ProdList1, void) { DM_APPLET("shop"); LOG("ec::ShowShopProductList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec19ShowShopProductListEPKNS0_5NsUidEiPKcRKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_ProdList2, void) { DM_APPLET("shop"); LOG("ec::ShowShopProductList (cut): the host has no shop"); }
// The overloads without an ApplicationId (the calling application's own pages; The Great Ace Attorney Chronicles, SDK 10, imports these beside the ones above)
HLE_FORCE("_ZN2nn2ec30ShowShopApplicationInformationEv", "shop applet, out of scope; cut: no-op", void, h_ec_AppInfo3, void) { DM_APPLET("shop"); LOG("ec::ShowShopApplicationInformation (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec30ShowShopApplicationInformationERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_AppInfo4, void) { DM_APPLET("shop"); LOG("ec::ShowShopApplicationInformation (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListEv", "shop applet, out of scope; cut: no-op", void, h_ec_Sub5, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub6, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListERKNS0_8CourseIdE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub7, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec24ShowShopSubscriptionListERKNS0_8CourseIdERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_Sub8, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec26ShowShopConsumableItemListEv", "shop applet, out of scope; cut: no-op", void, h_ec_ConsList3, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec26ShowShopConsumableItemListERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsList4, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemList (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec28ShowShopConsumableItemDetailERKNS0_12ConsumableIdENS0_5NsUidE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsDet3, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemDetail (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec28ShowShopConsumableItemDetailERKNS0_12ConsumableIdENS0_5NsUidERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_ConsDet4, void) { DM_APPLET("shop"); LOG("ec::ShowShopConsumableItemDetail (cut): the host has no shop"); }
HLE_FORCE("_ZN2nn2ec27ShowShopSubscriptionDetailsERKNS0_8CourseIdENS0_5NsUidERKNS_7account10UserHandleE", "shop applet, out of scope; cut: no-op", void, h_ec_SubDet, void) { DM_APPLET("shop"); LOG("ec::ShowShopSubscriptionDetails (cut): the host has no shop"); }
// The shop service accessor (Unreal's online subsystem, DRAGON QUEST XI S: FOnlineSubsystemSwitch::Init calls InitializeForShopServiceAccessors, whose SDK version connects to nim:eca:
// an abort in sm::Initialize at the start of nnMain). On Horizon OS, both library init and ShopServiceAccessor::Initialize only open local IPC handles on nim:eca and succeed offline
// (Minecraft Dungeons II 1.2.2.0 SpicewoodNintendoStore.cpp aborts fatally if Initialize fails). Network access is checked only in Request, where the SDK returns ResultInternetRequestNotAccepted
// (0x70a4: module 164, description 56) when no internet request is accepted. The accessor and async response are stubbed whole (off-struct availability tracking; SDK destructors and Finalize
// expect initialized internal mutexes and handles), and an unattached async response is complete at once and returns module 164 description 200 (0x190a4) on GetSize / Get.
enum {
    EC_RES_INTERNET_REQUEST_NOT_ACCEPTED = 0x70a4u,   // nn::ec::ResultInternetRequestNotAccepted (module 164, desc 56)
    EC_RES_ASYNC_INVALID_STATE = 0x190a4u,            // nn::ec unattached AsyncResponse result (module 164, desc 200)
};
static pthread_mutex_t g_ssa_mu = PTHREAD_MUTEX_INITIALIZER;
static const void **g_ssa_live;
static size_t g_ssa_n, g_ssa_cap;
static void ssa_set(const void *self, int on) {
    if (!self) return;
    pthread_mutex_lock(&g_ssa_mu);
    for (size_t i = 0; i < g_ssa_n; i++) if (g_ssa_live[i] == self) {
        if (!on) g_ssa_live[i] = g_ssa_live[--g_ssa_n];
        pthread_mutex_unlock(&g_ssa_mu); return;
    }
    if (on) {
        if (g_ssa_n == g_ssa_cap) {
            size_t nc = g_ssa_cap ? g_ssa_cap * 2 : 16;
            const void **p = realloc(g_ssa_live, nc * sizeof *p);
            if (p) { g_ssa_live = p; g_ssa_cap = nc; }
        }
        if (g_ssa_n < g_ssa_cap) g_ssa_live[g_ssa_n++] = self;
    }
    pthread_mutex_unlock(&g_ssa_mu);
}
static unsigned ssa_has(const void *self) {
    if (!self) return 0;
    pthread_mutex_lock(&g_ssa_mu);
    unsigned ok = 0;
    for (size_t i = 0; i < g_ssa_n; i++) if (g_ssa_live[i] == self) { ok = 1; break; }
    pthread_mutex_unlock(&g_ssa_mu);
    return ok;
}
static void ssa_clear_all(void) {
    pthread_mutex_lock(&g_ssa_mu);
    g_ssa_n = 0;
    pthread_mutex_unlock(&g_ssa_mu);
}
static _Alignas(16) uint8_t g_ec_ar_event[0x80];
HLE_FORCE("_ZN2nn2ec33InitializeForShopServiceAccessorsEPvm", "shop service accessors' library init (nim:eca); succeeds offline", Result, h_ec_InitSsa, void *mem, size_t n) { (void)mem; (void)n; return RES_OK; }
HLE_FORCE("_ZN2nn2ec31FinalizeForShopServiceAccessorsEv", "shop service accessors' library finalize: clears live accessors", void, h_ec_FinSsa, void) { ssa_clear_all(); }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessorC1Ev", "shop service accessor constructor: tracks availability off-struct", void, h_ec_SsaCtor, void *self) { ssa_set(self, 0); }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessorD1Ev", "shop service accessor destructor: clears availability", void, h_ec_SsaDtor, void *self) { ssa_set(self, 0); }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor10InitializeERKNS0_11ShopServiceE", "shop service accessor init: local nim:eca handle creation succeeds offline", Result, h_ec_SsaInit, void *self, const void *svc) {
    (void)svc;
    if (!self) return RES_FAIL;
    ssa_set(self, 1);
    return RES_OK;
}
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor8FinalizeEv", "shop service accessor finalize: clears availability", Result, h_ec_SsaFini, void *self) { ssa_set(self, 0); return RES_OK; }
HLE_FORCE("_ZNK2nn2ec19ShopServiceAccessor11IsAvailableEv", "shop service accessor availability: true between Initialize and Finalize", unsigned, h_ec_SsaIsAvail, const void *self) { return ssa_has(self); }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor7RequestEPNS1_13AsyncResponseERKNS_7account3UidENS0_11ShopService6MethodEPKcRKNS1_8PostDataENS_8TimeSpanE", "shop request: offline (ResultInternetRequestNotAccepted)",
          Result, h_ec_SsaRequest, void *self, void *resp, const void *uid, int method, const char *path, const void *post, int64_t timeout) {
    (void)self; (void)resp; (void)uid; (void)method; (void)path; (void)post; (void)timeout;
    return EC_RES_INTERNET_REQUEST_NOT_ACCEPTED;
}
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponseC1Ev", "shop async response: no request (cut)", void, h_ec_ArCtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponseD1Ev", "shop async response: nothing to detach (cut)", void, h_ec_ArDtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse8FinalizeEv", "shop async response: nothing to finalize (cut)", void, h_ec_ArFini, void *self) { (void)self; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse4WaitEv", "shop async response: already complete (cut)", void, h_ec_ArWait, void *self) { (void)self; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse7TryWaitEv", "shop async response: complete at once (cut)", unsigned, h_ec_ArTryWait, void *self) { (void)self; return 1; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse8GetEventEv", "shop async response: completion event already signalled (cut)", void *, h_ec_ArGetEvent, void *self) {
    (void)self;
    hle_signal_system_event(g_ec_ar_event);
    return g_ec_ar_event;
}
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse7GetSizeEPm", "shop async response: no attached request (cut)", Result, h_ec_ArGetSize, void *self, size_t *n) { (void)self; if (n) *n = 0; return EC_RES_ASYNC_INVALID_STATE; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse3GetEPvm", "shop async response: no attached request (cut)", Result, h_ec_ArGet, void *self, void *buf, size_t n) { (void)self; (void)buf; (void)n; return EC_RES_ASYNC_INVALID_STATE; }
HLE_FORCE("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse6CancelEv", "shop async response: nothing to cancel (cut)", void, h_ec_ArCancel, void *self) { (void)self; }
HLE_FORCE("_ZNK2nn2ec19ShopServiceAccessor13AsyncResponse12GetErrorCodeEv", "shop async response: no error code (cut)", uint64_t, h_ec_ArErr, const void *self) { (void)self; return 0; }
// The "add-on content lost" error screen is an applet too: logged only
HLE_FORCE("_ZN2nn3aoc25ShowAddOnContentLostErrorEPKii", "add-on content lost error applet; the host only logs it", void, h_aoc_LostErr, const int *idx, int n) { DM_APPLET("error"); (void)idx; LOG("aoc::ShowAddOnContentLostError (%d entries) (cut)", n); }

// ---------- ngc profanity filter: the word list is in a system data save (mounted via IPC); single-player has no text visible to others, always judged as no profanity ----------
// The class is polymorphic, and games call it through its vtable too: Monster Hunter Rise checks the hunter's name with slot 8, MaskProfanityWordsInText(int *, char16_t *, uint32_t)
// (main+0x6bca160). The constructor used to do nothing, the object kept what the heap held there, and that call jumped into the heap. It now gets a host vtable: each slot of the SDK's
// (_ZTVN2nn3ngc15ProfanityFilterE) is matched by address with the class's methods and given the host's version (no word list: nothing is profanity, nothing is masked); others return 0
static Result ngc_v_zero(void) { return RES_OK; }
static void ngc_v_none(void *self) { (void)self; }
static Result ngc_v_check(void *self, uint32_t *masks, uint32_t pat, const void **words, uint64_t n) { (void)self; (void)pat; (void)words; for (uint64_t i = 0; masks && i < n; i++) masks[i] = 0; return RES_OK; }
static Result ngc_v_mask(void *self, int *masked, void *text, uint32_t region) { (void)self; (void)text; (void)region; if (masked) *masked = 0; return RES_OK; }
// Zero means the filter is unavailable. Grand Bazaar rejects every name when its successfully initialized offline filter reports zero.
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter17GetContentVersionEv", "offline word list version is nonzero", uint32_t, h_ngc_Ver, void *self) { (void)self; return 1; }
static void *ngc_vtable(void) {
    enum { NV = 40 }; static void *vt[NV + 2]; static int built;
    if (built) return built > 0 ? &vt[2] : NULL;
    void **sdk = guest_sym("_ZTVN2nn3ngc15ProfanityFilterE");
    if (!sdk) { built = -1; LOG("[RED] ProfanityFilter: the SDK has no vtable symbol; objects keep none"); return NULL; }
    static const struct { const char *name; void *fn; } M[] = {
        {"_ZN2nn3ngc15ProfanityFilterD1Ev", (void *)ngc_v_none}, {"_ZN2nn3ngc15ProfanityFilterD0Ev", (void *)ngc_v_none}, {"_ZN2nn3ngc15ProfanityFilter8FinalizeEv", (void *)ngc_v_none},
        {"_ZN2nn3ngc15ProfanityFilter17GetContentVersionEv", (void *)h_ngc_Ver},
        {"_ZN2nn3ngc15ProfanityFilter19CheckProfanityWordsEPjjPPKcm", (void *)ngc_v_check}, {"_ZN2nn3ngc15ProfanityFilter19CheckProfanityWordsEPjjPPKDsm", (void *)ngc_v_check},
        {"_ZN2nn3ngc15ProfanityFilter19CheckProfanityWordsEPjjPPKtm", (void *)ngc_v_check},
        {"_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPcj", (void *)ngc_v_mask}, {"_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPDsj", (void *)ngc_v_mask},
        {"_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPtj", (void *)ngc_v_mask},
    };
    void *addr[sizeof M / sizeof *M]; for (unsigned k = 0; k < sizeof M / sizeof *M; k++) addr[k] = guest_sym(M[k].name);
    module_t *mod = module_of(sdk); int n = 0, named = 0;
    vt[0] = sdk[0]; vt[1] = sdk[1];   // offset to top, type info
    // A slot holds SDK code, or the host's version where the loader bound the slot by name to a forced take-over (Initialize, GetContentVersion, CheckProfanityWords): those stay.
    // The table ends at the first value that is neither (Monster Hunter Rise's SDK: 9 slots, then a 1)
    for (; n < NV && (uintptr_t)sdk[2 + n] >= 0x10000; n++) {
        if (module_of(sdk[2 + n]) != mod) { if (module_of(sdk[2 + n])) break; vt[2 + n] = sdk[2 + n]; continue; }   // another guest module: not this class's table
        vt[2 + n] = (void *)ngc_v_zero;
        for (unsigned k = 0; k < sizeof M / sizeof *M; k++) if (addr[k] && sdk[2 + n] == addr[k]) { vt[2 + n] = M[k].fn; named++; break; }
    }
    built = 1; LOG("ngc: ProfanityFilter host vtable of %d slots (%d matched to the class's methods)", n, named);
    return &vt[2];
}
HLE_FORCE("_ZN2nn3ngc15ProfanityFilterC1Ev", "profanity filter, the word list is in a system save; the host builds none and gives the object a host vtable", void, h_ngc_Ctor, void *self) {
    void *vt = ngc_vtable(); if (vt && self) memcpy(self, &vt, sizeof vt);
}
HLE_FORCE("_ZN2nn3ngc15ProfanityFilterD1Ev", "profanity filter", void, h_ngc_Dtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter10InitializeEPvm", "profanity filter init; the host has no word list", Result, h_ngc_Init, void *self, void *work, uint64_t sz) { (void)self; (void)work; (void)sz; return RES_OK; }
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter19CheckProfanityWordsEPjjPPKcm", "profanity check; never a hit", Result, h_ngc_Check, void *self, uint32_t *masks, uint32_t pat, const char **words, uint64_t n) {
    (void)self; (void)pat; (void)words;
    for (uint64_t i = 0; i < n; i++) masks[i] = 0;
    return RES_OK;
}
// Called by name as well as through the vtable (The Great Ace Attorney Chronicles, SDK 10, imports these three): the SDK's versions read the word list the host never mounted
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPcj", "profanity masking (UTF-8); nothing is masked", Result, h_ngc_Mask8, void *self, int *masked, char *text, uint32_t region) { return ngc_v_mask(self, masked, text, region); }
// The UTF-16 forms by name: Dark Souls Remastered (SDK 4) masks the character name with the unsigned short one right after the name entry; the SDK's version allocated from a heap the host never set up
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPtj", "profanity masking (UTF-16); nothing is masked", Result, h_ngc_Mask16, void *self, int *masked, uint16_t *text, uint32_t region) { return ngc_v_mask(self, masked, text, region); }
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter24MaskProfanityWordsInTextEPiPDsj", "profanity masking (char16_t); nothing is masked", Result, h_ngc_Mask16c, void *self, int *masked, uint16_t *text, uint32_t region) { return ngc_v_mask(self, masked, text, region); }
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter11SetMaskModeENS1_8MaskModeE", "profanity mask mode; nothing is masked whatever the mode", void, h_ngc_MaskMode, void *self, int mode) { (void)self; (void)mode; }
HLE_FORCE("_ZN2nn3ngc15ProfanityFilter8FinalizeEv", "profanity filter shutdown; the host mounted no word list", void, h_ngc_Fini, void *self) { (void)self; }

// ---------- nsd server name resolution / pctl free communication: networking, out of scope ----------
HLE_FORCE("_ZN2nn3nsd7ResolveEPNS0_4FqdnERKS1_", "server name resolution, networking out of scope; cut", Result, h_nsd_Resolve, void *out, const void *in) { (void)out; (void)in; return RES_FAIL; }
HLE_FORCE("_ZN2nn3nsd9ResolveExEPNS0_4FqdnERKS1_", "server name resolution, networking out of scope; cut", Result, h_nsd_ResolveEx, void *out, const void *in) { (void)out; (void)in; return RES_FAIL; }
// bool arguments only look at the low 8 bits; returns bool
// The permission query answers as TryBegin / IsFreeCommunicationAvailable do: offline they refuse so games stay on their single-player paths (DRAGON QUEST XI S, Fire Emblem Engage, PR #38);
// when the player enables network mode (DM_NETWORK=lan / online), free communication is permitted without a parental-controls restriction (issues #892, #3597)
HLE_FORCE("_ZN2nn4pctl32CheckFreeCommunicationPermissionEb", "parental controls · permission to communicate with others; denied offline, allowed when DM_NETWORK is enabled", unsigned, h_pctl_CheckFree, unsigned show_ui) { (void)show_ui; return dm_net_enabled() ? 1u : 0u; }
HLE_FORCE("_ZN2nn4pctl25TryBeginFreeCommunicationEb", "parental controls · communication with others; denied offline, allowed when DM_NETWORK is enabled", unsigned, h_pctl_TryBegin, unsigned show_ui) { (void)show_ui; return dm_net_enabled() ? 1u : 0u; }
// Parental control of the 3D (VR goggles) mode, Super Mario Odyssey: no restriction, nothing to configure
HLE_FORCE("_ZN2nn4pctl26GetStereoVisionRestrictionEv", "parental controls · 3D view restriction; never restricted", unsigned, h_pctl_GetStereo, void) { return 0; }
HLE_FORCE("_ZN2nn4pctl26SetStereoVisionRestrictionEb", "parental controls · 3D view restriction; the host does not store it", void, h_pctl_SetStereo, unsigned on) { (void)on; }
HLE_FORCE("_ZN2nn4pctl42ConfirmStereoVisionRestrictionConfigurableEv", "parental controls · whether the 3D view restriction can be changed; yes", Result, h_pctl_ConfStereo, void) { return RES_OK; }
HLE_FORCE("_ZN2nn4pctl53RequestStereoVisionRestrictionConfigurationPermissionEv", "parental controls · permission to change the 3D restriction; granted at once", Result, h_pctl_ReqStereo, void) { return RES_OK; }
HLE_FORCE("_ZN2nn4pctl20EndFreeCommunicationEv", "parental controls · communication with others", void, h_pctl_End, void) {}
// Engage asks on entering a battle map (no UI); without this the SDK connects to the pctl service through sm, which the host does not have, and aborts
HLE_FORCE("_ZN2nn4pctl28IsFreeCommunicationAvailableEv", "parental controls · whether communication with others is available; no offline, yes when DM_NETWORK is enabled", unsigned, h_pctl_IsFree, void) { return dm_net_enabled() ? 1u : 0u; }
// The Legend of Zelda: Breath of the Wild: checks the parental-control permission for stereoscopic 3D before turning on the options' Labo VR mode (returns bool; the argument = whether to
// show UI, the game passes 0). The host has no VR display (pl::BeginVrMode refuses, hle_sdk16.c): not permitted, so the game clears its VR flag and stays 2D (as MacNativeGames found on 1.6.0 and 1.9.0)
HLE_FORCE("_ZN2nn4pctl33CheckAgcPermissionUnderMinimumAgeERKNS_7account3UidE", "parental controls · a user's permission under the minimum age (SDK 22), networking out of scope; never", unsigned, h_pctl_CheckAgc, const void *uid) { (void)uid; return 0; }
HLE_FORCE("_ZN2nn4pctl27CheckStereoVisionPermissionEb", "parental controls · stereoscopic 3D permission; the host has no VR display, not permitted", unsigned, h_pctl_Stereo, unsigned show_ui) { (void)show_ui; return 0; }

// swkbd software keyboard: see hle_swkbd.c

// ---------- streamplay: GameShare / GameChat streaming (Switch 2 SDKs) ----------
// Donkey Kong Bananza initializes it at boot (main+0x5471c0) through the stpl:u service, which the host does not serve. The host streams to nobody: the library is ready, no session is open
// and no guest is connected, so every guest pad, sensor, vibration and mouse query has nothing to report. Opening a session (OpenSessionWithMatchmakeSupport, StartStreaming) is a player
// action and stays unhooked: it would reach the service, open
HLE_FORCE("_ZN2nn10streamplay21GetRequiredMemorySizeENS0_14StreamPlayTypeENS0_13StreamingModeEi", "streamplay work memory (stpl:u): one page, the host keeps no state in it",
          uint32_t, h_stpl_MemSize, int type, int mode, int n) { (void)type; (void)mode; (void)n; return 0x1000; }
HLE_FORCE("_ZN2nn10streamplay10InitializeENS0_14StreamPlayTypeENS0_13StreamingModeEPvm", "streamplay (stpl:u): ready, no session", Result, h_stpl_Init, int type, int mode, void *work, size_t size) {
    (void)type; (void)mode; (void)work; (void)size; return RES_OK; }
HLE_FORCE("_ZN2nn10streamplay8FinalizeEv", "streamplay (stpl:u): nothing to release", void, h_stpl_Fini, void) {}
// Guest displays are per guest: CreateIndividualDisplays only starts vi2 and the guest device resources for them. Pokemon Pokopia creates one at boot (main+0x11321b8), before any session, and
// keeps the window handle for the session it may open (main+0x1133660); with no guest there is no display, and the handle stays unused
HLE_FORCE("_ZN2nn10streamplay24CreateIndividualDisplaysEi", "guest displays: none (no guest)", void, h_stpl_CreateDisplays, int n) { (void)n; }
HLE_FORCE("_ZN2nn10streamplay25DestroyIndividualDisplaysEv", "guest displays: none (no guest)", void, h_stpl_DestroyDisplays, void) {}
HLE_FORCE("_ZN2nn10streamplay21GetNativeWindowHandleENS0_7GuestIdE", "guest window: none (no guest)", void *, h_stpl_NativeWindow, int guest) { (void)guest; return NULL; }
// The connection state change event: a host-owned SystemEvent, bound on first use and never signaled (the state never changes)
static uint8_t g_stpl_ev[0x80] __attribute__((aligned(16)));
HLE_FORCE("_ZN2nn10streamplay30GetConnectionStateChangedEventEv", "streamplay connection state event: bound, never signaled", void *, h_stpl_ConnEv, void) {
    hle_bind_system_event(g_stpl_ev, 0); return g_stpl_ev; }
HLE_FORCE("_ZN2nn10streamplay18GetConnectionStateEPNS0_15ConnectionStateE", "streamplay connection state: not connected (0)", void, h_stpl_ConnState, uint32_t *s) { *s = 0; }
static _Atomic uint32_t g_stpl_styles, g_stpl_hold, g_stpl_hid_features;
HLE_FORCE("_ZN2nn10streamplay29SetSupportedGuestNpadStyleSetENS_4util10BitFlagSetILi32ENS_3hid12NpadStyleTagEEE", "guest pad styles: kept for the getter", void, h_stpl_SetStyles, uint32_t s) { g_stpl_styles = s; }
HLE_FORCE("_ZN2nn10streamplay29GetSupportedGuestNpadStyleSetEv", "guest pad styles: what the game set", uint32_t, h_stpl_GetStyles, void) { return g_stpl_styles; }
HLE_FORCE("_ZN2nn10streamplay23SetGuestNpadJoyHoldTypeENS_3hid15NpadJoyHoldTypeE", "guest Joy-Con hold type: kept for the getter", void, h_stpl_SetHold, uint32_t t) { g_stpl_hold = t; }
HLE_FORCE("_ZN2nn10streamplay23GetGuestNpadJoyHoldTypeEv", "guest Joy-Con hold type: what the game set", uint32_t, h_stpl_GetHold, void) { return g_stpl_hold; }
HLE_FORCE("_ZN2nn10streamplay25SetSupportedHidFeatureSetENS_4util10BitFlagSetILi32ENS0_13HidFeatureTagEEE", "guest hid features: kept for the getter", void, h_stpl_HidFeat, uint32_t s) { g_stpl_hid_features = s; }
// SDK 21.4.4 opens stpl:u lazily here, even when no guest is connected. Match the setter just as the style / hold queries above do; this is a configured mask, not a connected-pad report.
HLE_FORCE("_ZN2nn10streamplay25GetSupportedHidFeatureSetEv", "guest hid features: what the game set", uint32_t, h_stpl_GetHidFeat, void) { return g_stpl_hid_features; }
HLE_FORCE("_ZN2nn10streamplay19GetGuestPadStyleSetERKNS0_10GuestPadIdE", "guest pad style: none (no guest)", uint32_t, h_stpl_PadStyle, const void *id) { (void)id; return 0; }
#define STPL_PAD(mangled, cname) HLE_FORCE(mangled, "guest pad states: none (no guest)", int, cname, void *out, int n, const void *id) { (void)out; (void)n; (void)id; return 0; }
STPL_PAD("_ZN2nn10streamplay17GetGuestPadStatesEPNS0_13GuestPadStateINS_3hid16NpadFullKeyStateEEEiRKNS0_10GuestPadIdE", h_stpl_PadFull)
STPL_PAD("_ZN2nn10streamplay17GetGuestPadStatesEPNS0_13GuestPadStateINS_3hid17NpadHandheldStateEEEiRKNS0_10GuestPadIdE", h_stpl_PadHandheld)
STPL_PAD("_ZN2nn10streamplay17GetGuestPadStatesEPNS0_13GuestPadStateINS_3hid16NpadJoyDualStateEEEiRKNS0_10GuestPadIdE", h_stpl_PadDual)
STPL_PAD("_ZN2nn10streamplay17GetGuestPadStatesEPNS0_13GuestPadStateINS_3hid17NpadJoyRightStateEEEiRKNS0_10GuestPadIdE", h_stpl_PadRight)
STPL_PAD("_ZN2nn10streamplay17GetGuestPadStatesEPNS0_13GuestPadStateINS_3hid16NpadJoyLeftStateEEEiRKNS0_10GuestPadIdE", h_stpl_PadLeft)
HLE_FORCE("_ZN2nn10streamplay28GetGuestSixAxisSensorHandlesEPNS0_24GuestSixAxisSensorHandleEiRKNS0_10GuestPadIdENS_4util10BitFlagSetILi32ENS_3hid12NpadStyleTagEEE", "guest six-axis sensors: none (no guest)",
          int, h_stpl_SixHandles, void *h, int n, const void *id, uint32_t style) { (void)h; (void)n; (void)id; (void)style; return 0; }
HLE_FORCE("_ZN2nn10streamplay27GetGuestSixAxisSensorStatesEPNS0_23GuestSixAxisSensorStateEiRKNS0_24GuestSixAxisSensorHandleE", "guest six-axis states: none (no guest)",
          int, h_stpl_SixStates, void *out, int n, const void *h) { (void)out; (void)n; (void)h; return 0; }
HLE_FORCE("_ZN2nn10streamplay30GetGuestVibrationDeviceHandlesEPNS0_26GuestVibrationDeviceHandleEiRKNS0_10GuestPadIdENS_4util10BitFlagSetILi32ENS_3hid12NpadStyleTagEEE", "guest vibration devices: none (no guest)",
          int, h_stpl_VibHandles, void *h, int n, const void *id, uint32_t style) { (void)h; (void)n; (void)id; (void)style; return 0; }
HLE_FORCE("_ZN2nn10streamplay27GetGuestVibrationDeviceInfoEPNS_3hid19VibrationDeviceInfoERKNS0_26GuestVibrationDeviceHandleE", "guest vibration device info: none (no guest)",
          void, h_stpl_VibInfo, uint64_t *info, const void *h) { (void)h; *info = 0; }
HLE_FORCE("_ZN2nn10streamplay18GetGuestJcmsHandleERKNS0_10GuestPadIdERKNS_3hid8JcmsTypeE", "guest Joy-Con mouse handle: none (no guest)", uint32_t, h_stpl_JcmsHandle, const void *id, const void *type) { (void)id; (void)type; return 0; }
HLE_FORCE("_ZN2nn10streamplay18GetGuestJcmsStatesEPNS0_14GuestJcmsStateEiRKNS0_15GuestJcmsHandleE", "guest Joy-Con mouse states: none (no guest)",
          int, h_stpl_JcmsStates, void *out, int n, const void *h) { (void)out; (void)n; (void)h; return 0; }

// ---------- chat: GameChat (Switch 2 SDKs) ----------
// Hyrule Warriors: Age of Imprisonment initializes it at boot (main+0x14480b8); the SDK's Initialize connects to the chat:u service, which the host does not serve, and aborts (Result 0xe15).
// The host has no GameChat: the library is ready and no chat is running, so the game's screen sharing has nobody to share with. The SDK's other calls go through the service object that
// Initialize would have made, so each one a game imports needs a hook here
HLE_FORCE("_ZN2nn4chat10InitializeEv", "GameChat (chat:u): ready, no chat", void, h_chat_Init, void) {}
HLE_FORCE("_ZN2nn4chat10IsChattingEv", "GameChat: not chatting", unsigned, h_chat_IsChatting, void) { return 0; }
HLE_FORCE("_ZN2nn4chat20SetScreenSharingModeENS0_17ScreenSharingModeE", "GameChat screen sharing mode: no chat to share with", void, h_chat_ShareMode, int mode) { (void)mode; }
HLE_FORCE("_ZN2nn4chat28SetScreenSharingDisallowListEPKNS_7account23NetworkServiceAccountIdEi", "GameChat members not to share the screen with: no chat to share with", void, h_chat_SetDisallow, const void *ids, int n) { (void)ids; (void)n; }
HLE_FORCE("_ZN2nn4chat30ClearScreenSharingDisallowListEv", "GameChat members not to share the screen with, cleared (no chat)", void, h_chat_ClearDisallow, void) {}
HLE_FORCE("_ZN2nn4chat28AttachToRoomInfoChangedEventEPNS_2os11SystemEventE", "GameChat room info event: bound, never signaled (no chat room)", Result, h_chat_RoomEvent, void *ev) {
    hle_bind_system_event(ev, 0); return RES_OK;
}
// Camera video storage: the pictures of the player's own camera (local) and of the other members' cameras (remote), each a set of native images the game makes NVN textures on (Mario Kart
// World 1.8.0 makes three local images of 384x216 at boot, by pull request #1116). SDK 22.2.0 (sdk+0x6b43c0) checks a width of 32 to 1920, a height of 32 to 1080, 1 to 4 images and a
// page-aligned buffer and size, zeroes the 0xe0-byte storage type, and fills it from the chat service. The host has no camera: each image is a blank native image of the size
// (hle_codec_video.c), whose handles the storage type keeps; the game's buffer is not used, so it needs only a page
uint32_t dm_native_image_blank(uint32_t w, uint32_t h);
void dm_native_image_blank_free(uint32_t handle);
typedef struct { uint32_t magic, count, image[4]; } chat_video_t;
_Static_assert(sizeof(chat_video_t) <= 0xe0, "nn::chat::LocalCameraVideoType / RemoteCameraVideoType");
#define CHAT_VIDEO_MAGIC 0x6d436d44u   // "DmCm"
static void chat_video_init(void *type, int w, int h, int n) {
    chat_video_t *v = type; memset(type, 0, 0xe0);
    if (w < 32 || w > 1920 || h < 32 || h > 1080 || n < 1 || n > 4) { LOG("[RED] chat: camera video storage %dx%d x%d is out of the SDK's range", w, h, n); return; }
    v->magic = CHAT_VIDEO_MAGIC; v->count = (uint32_t)n;
    for (int i = 0; i < n; i++) v->image[i] = dm_native_image_blank((uint32_t)w, (uint32_t)h);
}
static void chat_video_fini(void *type) {
    chat_video_t *v = type;
    if (v->magic == CHAT_VIDEO_MAGIC) for (uint32_t i = 0; i < v->count; i++) dm_native_image_blank_free(v->image[i]);
    memset(type, 0, 0xe0);
}
static uint32_t chat_video_image(const void *type, int i) {
    const chat_video_t *v = type;
    return v->magic == CHAT_VIDEO_MAGIC && i >= 0 && (uint32_t)i < v->count ? v->image[i] : 0;
}
HLE_FORCE("_ZN2nn4chat35CalculateLocalCameraVideoBufferSizeEiii", "GameChat local camera storage: a page (the host keeps the images)", size_t, h_chat_LocalSize, int w, int h, int n) {
    (void)w; (void)h; (void)n; return 0x1000; }
HLE_FORCE("_ZN2nn4chat36CalculateRemoteCameraVideoBufferSizeEiii", "GameChat remote camera storage: a page (the host keeps the images)", size_t, h_chat_RemoteSize, int w, int h, int n) {
    (void)w; (void)h; (void)n; return 0x1000; }
HLE_FORCE("_ZN2nn4chat33InitializeLocalCameraVideoStorageEPNS0_20LocalCameraVideoTypeEiiiPvm", "GameChat local camera storage: blank native images (no camera)", void, h_chat_LocalInit,
          void *type, int w, int h, int n, void *buf, size_t size) { (void)buf; (void)size; chat_video_init(type, w, h, n); }
HLE_FORCE("_ZN2nn4chat34InitializeRemoteCameraVideoStorageEPNS0_21RemoteCameraVideoTypeEiiiPvm", "GameChat remote camera storage: blank native images (no chat members)", void, h_chat_RemoteInit,
          void *type, int w, int h, int n, void *buf, size_t size) { (void)buf; (void)size; chat_video_init(type, w, h, n); }
HLE_FORCE("_ZN2nn4chat31FinalizeLocalCameraVideoStorageEPNS0_20LocalCameraVideoTypeE", "GameChat local camera storage: its images released", void, h_chat_LocalFini, void *type) { chat_video_fini(type); }
HLE_FORCE("_ZN2nn4chat32FinalizeRemoteCameraVideoStorageEPNS0_21RemoteCameraVideoTypeE", "GameChat remote camera storage: its images released", void, h_chat_RemoteFini, void *type) { chat_video_fini(type); }
HLE_FORCE("_ZN2nn4chat25GetLocalCameraImageHandleEPKNS0_20LocalCameraVideoTypeEi", "GameChat local camera image: its blank native image", uint32_t, h_chat_LocalImage, const void *type, int i) {
    return chat_video_image(type, i); }
HLE_FORCE("_ZN2nn4chat26GetRemoteCameraImageHandleEPKNS0_21RemoteCameraVideoTypeEi", "GameChat remote camera image: its blank native image", uint32_t, h_chat_RemoteImage, const void *type, int i) {
    return chat_video_image(type, i); }
// Star Fox (SDK 21.4.4) asks after the chat from its title screen on: who is chatting, the room, the sharing key, the virtual camera (what the game shows the other members instead of its
// screen), the members' audio levels, the camera streams and the full-screen sections. The SDK's versions go through the service object Initialize would have made: GetChattingUid read a null
// (sdk+0x6be4d4, from main+0xb57a9d0). No chat here: nobody is chatting (a zero Uid), there is no room (GetRoomInfo fails), the camera and sharing calls succeed and do nothing
typedef struct { uint64_t a, b; } chat_uid_t;   // nn::account::Uid, returned in two registers
HLE_FORCE("_ZN2nn4chat14GetChattingUidEv", "GameChat: the chatting user; nobody (a zero Uid)", chat_uid_t, h_chat_ChattingUid, void) { return (chat_uid_t){0, 0}; }
HLE_FORCE("_ZN2nn4chat11GetRoomInfoEPNS0_8RoomInfoE", "GameChat room: none (fails, the structure is left as it was)", Result, h_chat_RoomInfo, void *info) {
    (void)info; static int once; if (!once++) LOG("chat: GetRoomInfo with no chat room: fails"); return RES_FAIL;   // the chat library's real result is not known; the game reads any failure as "not in a room"
}
HLE_FORCE("_ZN2nn4chat13SetSharingKeyERKNS0_10SharingKeyE", "GameChat sharing key: kept nowhere (no chat)", Result, h_chat_SetKey, const void *key) { (void)key; return RES_OK; }
HLE_FORCE("_ZN2nn4chat15ClearSharingKeyEv", "GameChat sharing key cleared (no chat)", void, h_chat_ClearKey, void) {}
HLE_FORCE("_ZN2nn4chat13ShowChatStartERKNS_7account3UidE", "GameChat start applet: not shown (no chat)", Result, h_chat_ShowStart, const void *uid) { (void)uid; return RES_OK; }
HLE_FORCE("_ZN2nn4chat22ShowCameraSharingGuideEv", "GameChat camera sharing guide: not shown", Result, h_chat_ShowGuide, void) { return RES_OK; }
HLE_FORCE("_ZN2nn4chat28ShowLocalCameraConfigurationENS0_25CameraImageProcessingModeE", "GameChat camera configuration applet: not shown", Result, h_chat_ShowCamCfg, int mode) { (void)mode; return RES_OK; }
HLE_FORCE("_ZN2nn4chat44GetCameraImageProcessingModeForVirtualCameraEv", "GameChat camera image processing mode: the default", int, h_chat_CamMode, void) { return 0; }
// Animal Crossing: New Horizons (Switch 2) binds the local camera's mode event at boot (sdk+0x631f48 read the null service object, from main+0x16ab0d8).
// CameraImageProcessingMode is a 1-byte enum (SDK 20 / 21 IPC clients store it with strb).
HLE_FORCE("_ZN2nn4chat50AttachToLocalCameraImageProcessingModeChangedEventEPNS_2os11SystemEventE", "GameChat local camera mode event: bound, never signaled (no camera)", Result, h_chat_CamModeEvent,
          void *ev) { hle_bind_system_event(ev, 0); return RES_OK; }
HLE_FORCE("_ZN2nn4chat33GetLocalCameraImageProcessingModeEPNS0_25CameraImageProcessingModeE", "GameChat local camera image processing mode: the default", Result, h_chat_LocalCamMode,
          uint8_t *mode) { if (mode) *mode = 0; return RES_OK; }
HLE_FORCE("_ZN2nn4chat22GetRealtimeAudioLevelsEPNS0_10AudioLevelEiPKNS_7account23NetworkServiceAccountIdEi", "GameChat members' audio levels: no members, none written", int, h_chat_AudioLevels,
          void *levels, int n, const void *ids, int nids) { (void)levels; (void)n; (void)ids; (void)nids; return 0; }
HLE_FORCE("_ZN2nn4chat23InitializeVirtualCameraEPNS0_17VirtualCameraTypeE", "GameChat virtual camera: nothing to show it to", Result, h_chat_VcamInit, void *cam) { (void)cam; return RES_OK; }
HLE_FORCE("_ZN2nn4chat21FinalizeVirtualCameraEPNS0_17VirtualCameraTypeE", "GameChat virtual camera finalized", void, h_chat_VcamFini, void *cam) { (void)cam; }
HLE_FORCE("_ZN2nn4chat19EnableVirtualCameraEPNS0_17VirtualCameraTypeE", "GameChat virtual camera enabled: nothing to show it to", Result, h_chat_VcamOn, void *cam) { (void)cam; return RES_OK; }
HLE_FORCE("_ZN2nn4chat20DisableVirtualCameraEPNS0_17VirtualCameraTypeE", "GameChat virtual camera disabled", Result, h_chat_VcamOff, void *cam) { (void)cam; return RES_OK; }
HLE_FORCE("_ZN2nn4chat43SetVirtualCameraContainPhotographedContentsEPNS0_17VirtualCameraTypeEb", "GameChat virtual camera flag: kept nowhere", void, h_chat_VcamPhoto, void *cam, unsigned on) { (void)cam; (void)on; }
// The virtual camera's window: a Switch 2 game that initializes GameChat's virtual camera passes this handle straight to NVN window creation (Star Fox main+0xba540a0: 0 sends its
// window thread into vi::CreateLayer and onto the main display). Return the host's off-screen native window, whose NVN windows drop their frames and do not pace the game (dm_native_window_offscreen, hle_nvn.c).
// Also shared by vi::CreateRecordingLayer (dm/gfx/hle_vi.c) so recording-layer presents stay off-screen.
static char g_vcam_native;
void *dm_native_window_offscreen_handle(void) { return &g_vcam_native; }
int dm_native_window_offscreen(const void *native) { return native == &g_vcam_native; }
HLE_FORCE("_ZN2nn4chat34GetVirtualCameraNativeWindowHandleEPKNS0_17VirtualCameraTypeE", "GameChat virtual camera window: an off-screen one (nobody receives it)", uint64_t, h_chat_VcamWindow,
          const void *cam) {
    (void)cam; return (uint64_t)(uintptr_t)&g_vcam_native;
}
HLE_FORCE("_ZN2nn4chat25StartLocalCameraStreamingEv", "GameChat local camera streaming: no camera, nothing streams", Result, h_chat_LocalStart, void) { return RES_OK; }
HLE_FORCE("_ZN2nn4chat24StopLocalCameraStreamingEv", "GameChat local camera streaming stopped", Result, h_chat_LocalStop, void) { return RES_OK; }
HLE_FORCE("_ZN2nn4chat26StartRemoteCameraStreamingERKNS_7account23NetworkServiceAccountIdE", "GameChat remote camera streaming: no members", Result, h_chat_RemoteStart, const void *id) { (void)id; return RES_OK; }
HLE_FORCE("_ZN2nn4chat25StopRemoteCameraStreamingERKNS_7account23NetworkServiceAccountIdE", "GameChat remote camera streaming stopped", Result, h_chat_RemoteStop, const void *id) { (void)id; return RES_OK; }
HLE_FORCE("_ZN2nn4chat27RequestNextLocalCameraImageEPNS_2gs16NativeSyncHandleEPNS0_20LocalCameraVideoTypeEiS2_", "GameChat next local camera image: none comes (fails)", Result, h_chat_LocalNext,
          void *sync, void *type, int i, void *sync2) { (void)sync; (void)type; (void)i; (void)sync2; return RES_FAIL; }
HLE_FORCE("_ZN2nn4chat28RequestNextRemoteCameraImageEPNS_2gs16NativeSyncHandleEPNS0_21RemoteCameraVideoTypeEiS2_RKNS_7account23NetworkServiceAccountIdE", "GameChat next remote camera image: none comes (fails)",
          Result, h_chat_RemoteNext, void *sync, void *type, int i, void *sync2, const void *id) { (void)sync; (void)type; (void)i; (void)sync2; (void)id; return RES_FAIL; }
HLE_FORCE("_ZN2nn4chat46BeginFullScreenWithLocalCameraAvailableSectionEb", "GameChat full-screen section begun: no chat to tell", Result, h_chat_FullBegin, unsigned on) { (void)on; return RES_OK; }
HLE_FORCE("_ZN2nn4chat44EndFullScreenWithLocalCameraAvailableSectionEv", "GameChat full-screen section ended", void, h_chat_FullEnd, void) {}
// Super Mario Party Jamboree's Switch 2 program binds the zoom event at boot (sdk+0x639208 read the null service object, from main+0x237060)
static _Atomic float g_chat_zoom = 1.0f;
HLE_FORCE("_ZN2nn4chat48AttachToLocalCameraZoomMagnificationChangedEventEPNS_2os11SystemEventE", "GameChat local camera zoom event: bound, never signaled (no camera)", Result, h_chat_ZoomEvent,
          void *ev) { hle_bind_system_event(ev, 0); return RES_OK; }
HLE_FORCE("_ZN2nn4chat31GetLocalCameraZoomMagnificationEv", "GameChat local camera zoom: what the game last set (1.0 at start)", float, h_chat_GetZoom, void) { return g_chat_zoom; }
HLE_FORCE("_ZN2nn4chat31SetLocalCameraZoomMagnificationEf", "GameChat local camera zoom: kept for the getter (no camera)", Result, h_chat_SetZoom, float z) { g_chat_zoom = z; return RES_OK; }
HLE_FORCE("_ZN2nn4chat21ShowCameraPlaySupportENS0_25CameraImageProcessingModeEb", "GameChat camera play support applet: not shown", Result, h_chat_ShowPlay, int mode, unsigned b) { (void)mode; (void)b; return RES_OK; }
HLE_FORCE("_ZN2nn4chat15ReadAudioStreamEPmPvmRKNS_7account23NetworkServiceAccountIdE", "GameChat member audio stream: no members, nothing read", Result, h_chat_ReadAudio,
          size_t *out, void *buf, size_t n, const void *id) { (void)buf; (void)n; (void)id; if (out) *out = 0; return RES_OK; }
HLE_FORCE("_ZN2nn4chat24StopAudioStreamRecordingERKNS_7account23NetworkServiceAccountIdE", "GameChat member audio recording stopped (no members)", void, h_chat_StopAudio, const void *id) { (void)id; }
HLE_FORCE("_ZN2nn4chat28DestroyAudioStreamWorkBufferEv", "GameChat audio stream work buffer: none to release", void, h_chat_AudioBufEnd, void) {}
