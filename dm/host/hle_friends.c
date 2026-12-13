// nn::friends (friends / presence / invitations, out of scope): every interface that connects to the friends service is cut to "unavailable".
// Not cut: the getters of Friend / Profile / FriendPresence and the constructors of Friend / Profile / UserPresence (they only read and write the game's own objects and do not go through the service).
// Unless stated otherwise (presence and the notification queue are local and succeed), Result returns RES_FAIL; bool returns false; event pointers get a SystemEvent that is bound to a kernel event and never fires.
#include "hle.h"
#include "account_users.h"
#include "online.h"
#include "net_socket.h"
#include <pthread.h>
#include <stdlib.h>

// Notification event that never fires (GetSystemEvent-style calls return a pointer; bound on the guest thread on first use)
static _Alignas(16) uint8_t g_ev_notify[0x100], g_ev_invite[0x100];
static void *quiet_event(uint8_t *ev) { hle_bind_system_event(ev, 0); return ev; }

HLE_FORCE("_ZN2nn7friends10InitializeEv", "connects to the friends service (cut)", void, h_fr_Initialize, void) {}
// AsyncContext: no request is sent; the completion event fires immediately and the result is failure (same as hle_account.c)
HLE_FORCE("_ZN2nn7friends12AsyncContextC1Ev", "async context creates no session (cut)", void, h_fr_AcCtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn7friends12AsyncContextD1Ev", "async context has no session to close (cut)", void, h_fr_AcDtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn7friends12AsyncContext14GetSystemEventEPNS_2os11SystemEventE", "completion event fires immediately (cut)", Result, h_fr_AcGetEv, void *self, void *ev) { (void)self; hle_signal_system_event(ev); return RES_OK; }
HLE_FORCE("_ZNK2nn7friends12AsyncContext9GetResultEv", "async result always fails (cut)", Result, h_fr_AcResult, const void *self) { (void)self; return dm_account_identity() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends12AsyncContext6CancelEv", "async context has nothing to cancel (cut)", Result, h_fr_AcCancel, void *self) { (void)self; return RES_OK; }
// Lists / profiles / play history
// Horizon's GetFriendList reads the local friend cache offline and succeeds with zero entries when the user has no friends.
// Double Dragon & Kunio-kun: Retro Brawler Bundle aborts on a failed GetFriendList during start-up (main+0x3439674, main+0x3439728).
HLE_FORCE("_ZN2nn7friends13GetFriendListEPiPNS0_6FriendEiiRKNS0_12FriendFilterE", "friend list is empty", Result, h_fr_GetFriendList, int *count, void *out, int off, int n, const void *filt) {
    if (dm_account_identity()) return dm_online_friends(count, out, off, n, filt, 0) ? RES_FAIL : RES_OK;
    if (count) *count = 0; return RES_OK;
}
HLE_FORCE("_ZN2nn7friends25EnsureFriendListAvailableEPNS0_12AsyncContextE", "friend list (cut): the request fails at once", Result, h_fr_ListEnsureNoUid, void *ctx) { (void)ctx; return dm_account_identity() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends27CheckFriendListAvailabilityEPb", "friend list unavailable (cut)", Result, h_fr_ListAvailNoUid, uint8_t *out) { if (out) *out = (uint8_t)(dm_account_identity() != 0); return RES_OK; }
// Blocked users, SDK 4's overload without a Uid: an empty list and success. Dark Souls Remastered asks after the opening movie and turns a failure into an error for the error applet
// (main+0x8ff9f0). The Uid overload below reports a failure, which DRAGON QUEST XI S takes as it is
HLE_FORCE("_ZN2nn7friends18GetBlockedUserListEPiPNS_7account23NetworkServiceAccountIdEii", "blocked user list is empty (cut)", Result, h_fr_GetBlocked4, int *count, void *out, int off, int n) {
    (void)out; (void)off; (void)n; if (count) *count = 0; return RES_OK;
}
// Blocked-user list availability (SUPER BOMBERMAN R 2 1.0.0 calls EnsureBlockedUserListAvailable(ctx) at the title screen, aborting 0xe15 when the SDK opens friend:u)
HLE_FORCE("_ZN2nn7friends30EnsureBlockedUserListAvailableEPNS0_12AsyncContextE", "blocked user list (cut): the request fails at once; with an online identity it is there (empty)", Result, h_fr_BlockedEnsureNoUid, void *ctx) { (void)ctx; return dm_account_identity() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends30EnsureBlockedUserListAvailableEPNS0_12AsyncContextERKNS_7account3UidE", "blocked user list (cut): the request fails at once; with an online identity it is there (empty)",
          Result, h_fr_BlockedEnsure, void *ctx, const void *uid) { (void)ctx; (void)uid; return dm_account_identity() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends32CheckBlockedUserListAvailabilityEPb", "blocked user list unavailable (cut)", Result, h_fr_BlockedAvailNoUid, uint8_t *out) { if (out) *out = (uint8_t)(dm_account_identity() != 0); return RES_OK; }
HLE_FORCE("_ZN2nn7friends32CheckBlockedUserListAvailabilityEPbRKNS_7account3UidE", "blocked user list unavailable (cut)", Result, h_fr_BlockedAvail, uint8_t *out, const void *uid) {
    (void)uid; if (out) *out = (uint8_t)(dm_account_identity() != 0); return RES_OK;
}
HLE_FORCE("_ZN2nn7friends14GetProfileListEPNS0_12AsyncContextEPNS0_7ProfileERKNS_7account3UidEPKNS5_23NetworkServiceAccountIdEi", "profile query fails (cut)",
          Result, h_fr_GetProfileList, void *ctx, void *out, const void *uid, const void *ids, int n) { (void)ctx; (void)uid; if (dm_account_identity()) return dm_online_profiles(out, ids, n) ? RES_FAIL : RES_OK; (void)out; (void)ids; (void)n; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends14GetProfileListEPNS0_12AsyncContextEPNS0_7ProfileEPKNS_7account23NetworkServiceAccountIdEi", "profile query fails (cut)",
          Result, h_fr_GetProfileListNoUid, void *ctx, void *out, const void *ids, int n) { (void)ctx; if (dm_account_identity()) return dm_online_profiles(out, ids, n) ? RES_FAIL : RES_OK; (void)out; (void)ids; (void)n; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends16UpdateFriendInfoEPNS0_6FriendERKNS_7account3UidEPKNS3_23NetworkServiceAccountIdEi", "friend info update fails (cut)",
          Result, h_fr_UpdateFriendInfo, void *f, const void *uid, const void *ids, int n) { (void)f; (void)uid; (void)ids; (void)n; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends16UpdateFriendInfoEPNS0_6FriendEPKNS_7account23NetworkServiceAccountIdEi", "friend info update fails (cut)",
          Result, h_fr_UpdateFriendInfoNoUid, void *f, const void *ids, int n) { (void)f; (void)ids; (void)n; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends6Friend6UpdateEv", "friend info update fails (cut)", Result, h_fr_FriendUpdate, void *self) { (void)self; return RES_FAIL; }
// PlayHistoryRegistrationKey (0x40 bytes): u16 type 0x101, u8 key index (0-7), u8 user-ID flag, u8 local-play flag, 11 reserved bytes, 16-byte per-user UUID, 32-byte HMAC.
// Offline it stays unavailable. In network mode, Pia builds one per local player on joining a local session and aborts the join on failure (Animal Crossing: New Horizons 3.0.3,
// main+0x16c698, PR #871). Each distinct Uid (and the no-Uid form) gets a stable per-run random UUID with a blank HMAC; no Nintendo key material or firmware data is involved.
static pthread_mutex_t g_ph_lock = PTHREAD_MUTEX_INITIALIZER;
static struct { int used; uint8_t uid[16], uuid[16]; } g_ph_ids[9];
static Result friends_fill_ph_key(void *k, const void *uid, int local) {
    if (!dm_net_enabled() || !k) return RES_FAIL;
    uint8_t want_uid[16] = {0}, uuid[16];
    if (uid) memcpy(want_uid, uid, sizeof want_uid);
    pthread_mutex_lock(&g_ph_lock);
    int slot = -1;
    if (!uid) {
        slot = 0;
    } else {
        for (int i = 1; i < 9; i++) {
            if (g_ph_ids[i].used && !memcmp(g_ph_ids[i].uid, want_uid, 16)) { slot = i; break; }
            if (!g_ph_ids[i].used && slot < 0) slot = i;
        }
        if (slot < 0) slot = 0;
    }
    if (!g_ph_ids[slot].used) {
        memcpy(g_ph_ids[slot].uid, want_uid, 16);
        arc4random_buf(g_ph_ids[slot].uuid, sizeof g_ph_ids[slot].uuid);
        g_ph_ids[slot].used = 1;
    }
    memcpy(uuid, g_ph_ids[slot].uuid, sizeof uuid);
    pthread_mutex_unlock(&g_ph_lock);
    uint8_t *o = k;
    memset(o, 0, 0x40);
    o[0] = 0x01; o[1] = 0x01;
    o[2] = (uint8_t)(arc4random() & 7u);
    o[3] = 0;
    o[4] = (uint8_t)((local & 0xff) ? 1 : 0);
    memcpy(o + 0x10, uuid, 16);
    return RES_OK;
}
HLE_FORCE("_ZN2nn7friends14AddPlayHistoryERKNS0_26PlayHistoryRegistrationKeyERKNS0_15InAppScreenNameES6_", "play history is not kept; accepted in network mode, else not registered (cut)",
          Result, h_fr_AddPlayHistory, const void *k, const void *a, const void *b) { (void)k; (void)a; (void)b; return dm_net_enabled() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends29GetPlayHistoryRegistrationKeyEPNS0_26PlayHistoryRegistrationKeyERKNS_7account3UidEb", "play history key: built with blank HMAC in network mode, else unavailable (cut)",
          Result, h_fr_GetPHKey, void *k, const void *uid, int local) { return friends_fill_ph_key(k, uid, local); }
// The form without a Uid (SDK 20; Super Nintendo Entertainment System – Nintendo Classics 6.0.0 asks first thing in nnMain, main+0xc608): the SDK's own opens the friends service and
// aborts with 0xe15 when it cannot; same offline/network behavior as the Uid form
HLE_FORCE("_ZN2nn7friends29GetPlayHistoryRegistrationKeyEPNS0_26PlayHistoryRegistrationKeyEb", "play history key: built with blank HMAC in network mode, else unavailable (cut)",
          Result, h_fr_GetPHKeyNoUid, void *k, int local) { return friends_fill_ph_key(k, NULL, local); }
// Notification queue
HLE_FORCE("_ZN2nn7friends17NotificationQueueC1Ev", "notification queue creates no session (cut)", void, h_fr_NqCtor, void *self) { (void)self; }
HLE_FORCE("_ZN2nn7friends17NotificationQueueD1Ev", "notification queue has no session to close (cut)", void, h_fr_NqDtor, void *self) { (void)self; }
// Notification queue: a console without a connection opens one too (friend:u's notification service is local; it only queues what the friends daemon receives), and it stays empty.
// Initialize succeeds, Pop finds nothing, Clear succeeds, the event never fires. Beach Buggy Racing 2 takes a failed Initialize as a failed start-up ("Unable to init game.",
// then exit(-1): VuGameServices init at main+0x584); see services.md, "The friends notification queue opens offline"
HLE_FORCE("_ZN2nn7friends17NotificationQueue10InitializeERKNS_7account3UidE", "notification queue opens, stays empty (cut)", Result, h_fr_NqInit, void *self, const void *uid) { (void)self; (void)uid; return RES_OK; }
HLE_FORCE("_ZN2nn7friends17NotificationQueue10InitializeEv", "notification queue opens, stays empty (cut)", Result, h_fr_NqInitNoUid, void *self) { (void)self; return RES_OK; }
HLE_FORCE("_ZN2nn7friends17NotificationQueue8FinalizeEv", "notification queue has no session to close (cut)", void, h_fr_NqFini, void *self) { (void)self; }
HLE_FORCE("_ZN2nn7friends17NotificationQueue14GetSystemEventEv", "notification event never fires (cut)", void *, h_fr_NqGetEv, void *self) { (void)self; return quiet_event(g_ev_notify); }
HLE_FORCE("_ZN2nn7friends17NotificationQueue3PopEPNS0_16NotificationInfoE", "notification queue is always empty (cut)", Result, h_fr_NqPop, void *self, void *info) { (void)self; (void)info; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends17NotificationQueue5ClearEv", "notification queue is already empty (cut)", Result, h_fr_NqClear, void *self) { (void)self; return RES_OK; }
// Invitations
HLE_FORCE("_ZN2nn7friends36GetFriendInvitationNotificationEventEv", "invitation notification event never fires (cut)", void *, h_fr_InvEv, void) { return quiet_event(g_ev_invite); }
HLE_FORCE("_ZN2nn7friends38TryPopFriendInvitationNotificationInfoEPNS_7account3UidEPmPvm", "no invitations (cut)", int, h_fr_InvPop, void *uid, uint64_t *sz, void *buf, size_t n) {
    (void)uid; (void)sz; (void)buf; (void)n; return 0;
}
HLE_FORCE("_ZN2nn7friends21StartFriendInvitationERKNS_7account3UidEiRKNS0_35FriendInvitationGameModeDescriptionEPKvm", "invitations unavailable (cut)",
          Result, h_fr_StartInv, const void *uid, int n, const void *d, const void *p, size_t sz) { (void)uid; (void)n; (void)d; (void)p; (void)sz; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends28StartSendingFriendInvitationERKNS_7account3UidEPKNS1_23NetworkServiceAccountIdEiRKNS0_35FriendInvitationGameModeDescriptionEPKvm", "invitations unavailable (cut)",
          Result, h_fr_SendInv, const void *uid, const void *ids, int n, const void *d, const void *p, size_t sz) { (void)uid; (void)ids; (void)n; (void)d; (void)p; (void)sz; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends18ShowUserDetailInfoERKNS_7account3UidERKNS1_23NetworkServiceAccountIdERKNS0_15InAppScreenNameESA_", "friend detail applet (cut)",
          Result, h_fr_ShowDetail, const void *uid, const void *id, const void *a, const void *b) { (void)uid; (void)id; (void)a; (void)b; return RES_FAIL; }
// Friend list applets (Engage's friends menu): the original starts an applet, the host has no applet proxy
HLE_FORCE("_ZN2nn7friends14ShowFriendListERKNS_7account3UidE", "friend list applet (cut)", Result, h_fr_ShowList, const void *uid) { (void)uid; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends19ShowBlockedUserListERKNS_7account3UidE", "blocked user list applet (cut)", Result, h_fr_ShowBlocked, const void *uid) { (void)uid; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends29ShowReceivedFriendRequestListERKNS_7account3UidE", "received friend request applet (cut)", Result, h_fr_ShowRecv, const void *uid) { (void)uid; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends23StartFacedFriendRequestERKNS_7account3UidE", "in-person friend request applet (cut)", Result, h_fr_StartFaced, const void *uid) { (void)uid; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends25StartSendingFriendRequestERKNS_7account3UidERKNS1_23NetworkServiceAccountIdERKNS0_15InAppScreenNameESA_", "send friend request applet (cut)",
          Result, h_fr_StartSend, const void *uid, const void *nsa, const void *mine, const void *theirs) { (void)uid; (void)nsa; (void)mine; (void)theirs; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends33ShowMethodsOfSendingFriendRequestERKNS_7account3UidE", "send friend request applet (cut)", Result, h_fr_ShowSend, const void *uid) { (void)uid; return RES_FAIL; }
HLE_FORCE("_ZN2nn7friends18GetBlockedUserListEPiPNS_7account23NetworkServiceAccountIdERKNS2_3UidEii", "blocked user list is empty (cut)",
          Result, h_fr_GetBlocked, int *count, void *out, const void *uid, int off, int n) { (void)out; (void)uid; (void)off; (void)n; if (count) *count = 0; return dm_account_identity() ? RES_OK : RES_FAIL; }
// Online play sessions (DRAGON QUEST XI S)
HLE_FORCE("_ZN2nn7friends28DeclareOpenOnlinePlaySessionERKNS_7account3UidE", "online play session unavailable (cut); declared in a room", Result, h_fr_OpenSession, const void *uid) { (void)uid; return dm_online_enabled() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends28DeclareOpenOnlinePlaySessionEv", "online play session unavailable (cut); declared in a room", Result, h_fr_OpenSessionNoUid, void) { return dm_online_enabled() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends29DeclareCloseOnlinePlaySessionERKNS_7account3UidE", "online play session unavailable (cut); declared in a room", Result, h_fr_CloseSession, const void *uid) { (void)uid; return dm_online_enabled() ? RES_OK : RES_FAIL; }
HLE_FORCE("_ZN2nn7friends29DeclareCloseOnlinePlaySessionEv", "online play session unavailable (cut); declared in a room", Result, h_fr_CloseSessionNoUid, void) { return dm_online_enabled() ? RES_OK : RES_FAIL; }
// A user's own presence succeeds offline. The host accepts initialization, description and commit without publishing to the friends service.
// Returning failure here can stop a game's startup; see services.md, "Friends presence is accepted offline".
HLE_FORCE("_ZN2nn7friends12UserPresence10InitializeERKNS_7account3UidE", "presence accepted, not published (cut)", Result, h_fr_UpInit, void *self, const void *uid) { (void)self; (void)uid; return RES_OK; }
HLE_FORCE("_ZN2nn7friends12UserPresence10InitializeEv", "presence accepted, not published (cut)", Result, h_fr_UpInitNoUid, void *self) { (void)self; return RES_OK; }
HLE_FORCE("_ZN2nn7friends12UserPresence14SetDescriptionEPKc", "presence accepted, not published (cut)", Result, h_fr_UpDesc, void *self, const char *s) { (void)self; (void)s; return RES_OK; }
HLE_FORCE("_ZN2nn7friends12UserPresence6CommitEv", "presence accepted, not published (cut)", Result, h_fr_UpCommit, void *self) { (void)self; return RES_OK; }
