#define DM_ONLINE_IMPL
#include "../hle_account.c"
#include <assert.h>
#include <stdio.h>

static int online;
int dm_online_enabled(void) { return online; }
uint32_t dm_online_id_token(uint64_t id, uint64_t device, uint64_t *n, char *buf, uint64_t cap) {
    (void)id; (void)device;
    if (cap < 4) return 1;
    memcpy(buf, "eyJ", 4); if (n) *n = 3; return 0;
}
void hle_signal_system_event(void *g) { (void)g; }
void dm_applet_enter(const char *name) { (void)name; }
void dm_applet_leave(void) {}
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
void dm_thread_native_wait(int entering) { (void)entering; }
int front_user_select(const front_user *users, int n, int create, int skip) { (void)users; (void)n; (void)create; (void)skip; return FRONT_USER_CANCEL; }

int main(void) {
    UserHandle h = {{0, 0, UINT64_C(0x5553455200000001)}};
    uint8_t ctx[0x40] = {0};
    char tok[64]; uint64_t n = 0;
    uint32_t err[2] = {2306, 102};
    online = 0;
    assert(h_acc_LicenseAsync(ctx, &h) == RES_FAIL);
    assert(h_acc_LicenseKind(ctx) == 0);
    assert(h_acc_ShowLic(&h) == RES_FAIL && h_acc_ShowLicErr(&h, err) == RES_FAIL);
    setenv("DM_NSA_ID", "00000000000000a0", 1);
    online = 1;
    assert(h_acc_ShowLic(&h) == RES_OK && h_acc_ShowLicErr(&h, err) == RES_OK);
    assert(h_acc_EnsureNsa(&h) == RES_OK);
    assert(h_acc_EnsureTokAsync(ctx, &h) == RES_OK);
    assert(h_acc_LoadTok(&n, tok, sizeof tok, &h) == RES_OK && n == 3);
    assert(h_acc_LicenseAsync(ctx, &h) == RES_OK);
    uint8_t done = 0;
    assert(h_acc_AcHasDone(ctx, &done) == RES_OK && done);
    assert(h_acc_AcGetRes(ctx) == RES_OK);
    assert(h_acc_LicenseKind(ctx) == 1);
    for (size_t i = 0; i < sizeof ctx; i++) assert(!ctx[i]);
    online = 0;
    uint8_t avail = 0;
    uint64_t id = 0;
    assert(h_acc_NsaAvail(&avail, &h) == RES_OK && avail);
    assert(h_acc_EnsureNsa(&h) == RES_OK && h_acc_GetNsaId(&id, &h) == RES_OK && id && id <= 0xff);
    assert(h_acc_LoadTok(&n, tok, sizeof tok, &h) == RES_FAIL);
    setenv("DM_NSA_ID", "not hex", 1);
    assert(!dm_account_identity());
    unsetenv("DM_NSA_ID");
    assert(h_acc_NsaAvail(&avail, &h) == RES_OK && !avail && h_acc_EnsureNsa(&h) != RES_OK && h_acc_GetNsaId(&id, &h) == RES_FAIL);
    assert(h_acc_ShowLic(&h) == RES_FAIL);
    puts("t_account_online: the account follows the online identity, in a room and offline (a token only with the room server); a local-only player has none");
    return 0;
}
