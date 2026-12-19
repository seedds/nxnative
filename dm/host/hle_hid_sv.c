// Direct Horizon hid service (IHidServer / IAppletResource) for statically linked clients.
// Most nn::hid calls are intercepted at the SDK symbol boundary in hle_hid.c, but SDK 19.3.x Ounce builds
// (Donkey Kong Bananza 1.0, SDK 19.3.2) link the Joy-Con 2 mouse sensor (JCMS) client statically into main:
// detail::InitializeJcms calls sdk's CreateHidServerProxy ("hid"), sends InitializeJcms (0xc26) with a
// ReadOnly transfer-memory handle, and then activates AppletResourceHolder (CreateAppletResource ->
// IAppletResource::GetSharedMemoryHandle, 0x40000 bytes). Unimplemented hid commands still log [RED].
#include "hle.h"

enum {
    HID_SHMEM_SIZE = 0x40000,
    HID_OWNER_PERM_READ = 1,
    HID_BAD_REQUEST = 0x1ce0au,
    HID_BAD_ARUID = 0x60au,
    HID_INVALID_HANDLE = 0xe401u,
    HID_OUT_OF_HANDLES = 0xce01u,
    HID_CMD_CREATE_APPLET_RESOURCE = 0,
    HID_CMD_GET_SHARED_MEMORY_HANDLE = 0,
    HID_CMD_INIT_JCMS = 0xc26,   // 3110
    HID_CMD_FINI_JCMS = 0xc27,   // 3111
    HID_CMD_START_JCMS = 0xc28,  // 3112
    HID_CMD_STOP_JCMS = 0xc29,   // 3113
};

static uint8_t hid_shmem_bytes[HID_SHMEM_SIZE];
static const hle_readonly_shmem hid_shmem = { hid_shmem_bytes, sizeof hid_shmem_bytes };
static hle_transfer_mapping hid_jcms_transfer;
static pthread_mutex_t hid_sv_lock = PTHREAD_MUTEX_INITIALIZER;

static uint64_t hid_sv_u64(const uint8_t *p) {
    uint64_t value;
    memcpy(&value, p, sizeof value);
    return value;
}

static int hid_sv_no_bufs(const sf_req *r, unsigned ncopy) {
    return !r->na && !r->nx && !r->nb && !r->nmove && r->ncopy == ncopy;
}

static Result hid_sv_aruid(const uint8_t *p) {
    uint64_t aruid = hid_sv_u64(p);
    return (!aruid || aruid == DM_APPLET_RESOURCE_USER_ID) ? RES_OK : HID_BAD_ARUID;
}

static Result hid_applet_resource_answer(sf_req *r) {
    switch (r->cmd) {
    case HID_CMD_GET_SHARED_MEMORY_HANDLE: {
        if (!hid_sv_no_bufs(r, 0)) return HID_BAD_REQUEST;
        uint32_t handle = hle_new_readonly_shmem(&hid_shmem);
        if (!handle) return HID_OUT_OF_HANDLES;
        r->out_copy = handle;
        return RES_OK;
    }
    default:
        LOG("[RED] hid:ar: unimplemented command %u", r->cmd);
        return 0xf601u;
    }
}

static Result hid_server_answer(sf_req *r) {
    switch (r->cmd) {
    // Horizon remaps its system Capture button here. Host screenshots are
    // handled by the front end's Capture/Share shortcut, not Horizon's input
    // assignment, so there is no system mapping to change. Still validate the
    // real command ABI rather than aborting clients that configure it.
    case 135: { // SetNpadCaptureButtonAssignment: style, pad, ARUID, buttons
        if (!hid_sv_no_bufs(r, 0) || r->in_len < 24) return HID_BAD_REQUEST;
        return hid_sv_aruid(r->in + 8);
    }
    case 136: { // ClearNpadCaptureButtonAssignment: ARUID
        if (!hid_sv_no_bufs(r, 0) || r->in_len < 8) return HID_BAD_REQUEST;
        return hid_sv_aruid(r->in);
    }
    case HID_CMD_CREATE_APPLET_RESOURCE: {
        if (!hid_sv_no_bufs(r, 0) || r->in_len < 8) return HID_BAD_REQUEST;
        Result rc = hid_sv_aruid(r->in);
        if (rc) return rc;
        r->out_move = sf_session("hid:ar", hid_applet_resource_answer, NULL, NULL);
        return RES_OK;
    }
    case HID_CMD_INIT_JCMS: {
        if (!hid_sv_no_bufs(r, 1) || r->in_len < 16) return HID_BAD_REQUEST;
        Result rc = hid_sv_aruid(r->in);
        if (rc) return rc;
        uint64_t size = hid_sv_u64(r->in + 8);
        pthread_mutex_lock(&hid_sv_lock);
        int mapped = hle_map_transfer_memory(&hid_jcms_transfer, r->copy[0], size, HID_OWNER_PERM_READ);
        if (mapped) {
            // Zero the Lifo ring memory so statically linked GetJcmsStates reads count == 0 (no sensor samples).
            dm_guest_write_prepare((void *)hid_jcms_transfer.address, hid_jcms_transfer.size);
            memset((void *)hid_jcms_transfer.address, 0, hid_jcms_transfer.size);
        }
        pthread_mutex_unlock(&hid_sv_lock);
        return mapped ? RES_OK : HID_INVALID_HANDLE;
    }
    case HID_CMD_FINI_JCMS: {
        if (!hid_sv_no_bufs(r, 0) || r->in_len < 8) return HID_BAD_REQUEST;
        Result rc = hid_sv_aruid(r->in);
        if (rc) return rc;
        pthread_mutex_lock(&hid_sv_lock);
        hle_unmap_transfer_memory(&hid_jcms_transfer);
        pthread_mutex_unlock(&hid_sv_lock);
        return RES_OK;
    }
    case HID_CMD_START_JCMS:
    case HID_CMD_STOP_JCMS: {
        if (!hid_sv_no_bufs(r, 0) || r->in_len < 16) return HID_BAD_REQUEST;
        return hid_sv_aruid(r->in + 8);
    }
    default:
        LOG("[RED] hid: unimplemented command %u", r->cmd);
        return 0xf601u;
    }
}
SF_SERVICE("hid", hid_server_answer);
