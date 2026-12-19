// Ring-Con on the original right Joy-Con's existing HID transport. SDK callers
// wait on a guest thread; the main run loop keeps processing input and replies.
#pragma once
#include "hidbus_device.h"
#include <pthread.h>
#include <errno.h>

typedef struct {
    uint32_t token;
    unsigned player;
    int detected, ready, enabled, polling;
    uint64_t checked, received, sampling;
    dm_bus_sample sample[DM_BUS_HISTORY];
    unsigned next, count;
} ring_bus;
static ring_bus g_ring[DM_PLAYERS];
static pthread_mutex_t g_ring_api = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_ring_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_ring_reply = PTHREAD_COND_INITIALIZER;
static pthread_once_t g_ring_exit_once = PTHREAD_ONCE_INIT;
static _Atomic int g_ring_exiting;
static struct { uint32_t token; uint8_t sub, data[512]; size_t size; int waiting, ok; } g_ring_rx;

// SDK aborts also run atexit. Stop external polling and restore ordinary IMU
// reports before this process gives the controller back to the next game.
static void ring_exit(void) {
    if (!g_jc1_out || atomic_exchange(&g_ring_exiting,1)) return;
    void (^restore)(void) = ^{
        for (jc1_dev *d=g_jc1_devs;d;d=d->next) {
            int used=0;
            pthread_mutex_lock(&g_ring_lock);
            for(int i=0;i<DM_PLAYERS;i++) if(g_ring[i].token==d->id) used=1;
            used |= ir_used_locked((uint32_t)d->id);
            pthread_mutex_unlock(&g_ring_lock);
            if(!used || !d->right) continue;
            IOHIDDeviceRef hid=(IOHIDDeviceRef)CFRetain(d->hid);
            uint8_t seq=d->counter;d->counter+=5;
            dispatch_async(g_jc1_out, ^{
                const uint8_t sub[5]={0x5b,0x25,0x22,0x40,0x03}, arg[5]={0,0,0,1,0x30};
                for(int i=0;i<5;i++) {
                    uint8_t out[49];jc1_output_report(out,seq+(uint8_t)i,sub[i],i>=2?arg+i:NULL,i>=2?1:0);
                    IOHIDDeviceSetReport(hid,kIOHIDReportTypeOutput,1,out,sizeof out);usleep(60000);
                }
                CFRelease(hid);
            });
        }
    };
    if([NSThread isMainThread]) restore(); else dispatch_sync(dispatch_get_main_queue(),restore);
    dispatch_sync(g_jc1_out,^{});
}
void dm_bus_exit(void) { ring_exit(); }
static void ring_exit_install(void) { atexit(ring_exit); }

// Called only by the main run loop. Ring-Con polling replaces the last IMU
// sample in 0x30; only the first two remain six-axis samples.
static int ring_report(jc1_dev *d, const uint8_t *r, size_t n) {
    int enabled = 0;
    pthread_mutex_lock(&g_ring_lock);
    if (n >= 15 && r[0] == 0x21 && g_ring_rx.waiting && g_ring_rx.token == d->id && r[14] == g_ring_rx.sub) {
        g_ring_rx.size = n < sizeof g_ring_rx.data ? n : sizeof g_ring_rx.data;
        memcpy(g_ring_rx.data, r, g_ring_rx.size); g_ring_rx.ok = !!(r[13] & 0x80);
        g_ring_rx.waiting = 0; pthread_cond_broadcast(&g_ring_reply);
    }
    for (int i = 0; i < DM_PLAYERS; i++) {
        ring_bus *b = &g_ring[i];
        if (b->token != d->id) continue;
        enabled = b->enabled && !ir_owns_locked((uint32_t)d->id);
        if (enabled && b->polling && n >= 49 && r[0] == 0x30) {
            if (r[42] != 0x20) { b->received = 0; continue; }
            dm_bus_sample s = {.size = 8, .sampling = ++b->sampling};
            // Ring-Con force is a little-endian 16-bit value, not byte 40
            // alone. The SDK's response is {status,pad[3],s16 force,pad[2]}.
            s.data[4] = r[39]; s.data[5] = r[40];
            b->sample[b->next] = s; b->next = (b->next + 1) % DM_BUS_HISTORY;
            if (b->count < DM_BUS_HISTORY) b->count++;
            b->received = now_ns();
        }
    }
    pthread_mutex_unlock(&g_ring_lock); return enabled;
}
static void ring_removed(uint64_t id) {
    pthread_mutex_lock(&g_ring_lock);
    for (int i = 0; i < DM_PLAYERS; i++) if (g_ring[i].token == id) memset(&g_ring[i], 0, sizeof g_ring[i]);
    if (g_ring_rx.waiting && g_ring_rx.token == id) { g_ring_rx.waiting = g_ring_rx.ok = 0; pthread_cond_broadcast(&g_ring_reply); }
    pthread_mutex_unlock(&g_ring_lock);
}
// g_ring_api serializes complete SDK operations; the reply mutex is never held
// while dispatching to the main queue. Packet counters and device lists stay on
// that queue, shared with the Joy-Con handshake, vibration and disconnection.
static int ring_command(uint32_t token, uint8_t sub, const uint8_t *arg, size_t n, uint8_t *reply, size_t *reply_n) {
    if ([NSThread isMainThread] || n > 38 || atomic_load(&g_ring_exiting)) return 0;
    pthread_mutex_lock(&g_ring_lock);
    memset(&g_ring_rx, 0, sizeof g_ring_rx); g_ring_rx.token = token; g_ring_rx.sub = sub; g_ring_rx.waiting = 1;
    pthread_mutex_unlock(&g_ring_lock);
    __block int sent = 0;
    dispatch_sync(dispatch_get_main_queue(), ^{
        jc1_dev *d = jc1_by_id(token);
        if (d && d->right && !d->steps && !atomic_load(&g_ring_exiting)) { jc1_send(d, sub, arg, n); sent = 1; }
    });
    pthread_mutex_lock(&g_ring_lock);
    struct timespec end; clock_gettime(CLOCK_REALTIME, &end); end.tv_sec += 2;
    while (sent && g_ring_rx.waiting) {
        int e = pthread_cond_timedwait(&g_ring_reply, &g_ring_lock, &end);
        if (e == ETIMEDOUT) break;
    }
    int ok = sent && !g_ring_rx.waiting && g_ring_rx.ok;
    if(g_jc1_log) LOG("hidbus: subcommand 0x%02x %s (reply %02x %02x %02x)",sub,ok?"ok":"failed",
                     g_ring_rx.size>13?g_ring_rx.data[13]:0,g_ring_rx.size>15?g_ring_rx.data[15]:0,g_ring_rx.size>16?g_ring_rx.data[16]:0);
    if (ok && reply && reply_n) { *reply_n = g_ring_rx.size; memcpy(reply, g_ring_rx.data, *reply_n); }
    g_ring_rx.waiting = 0; pthread_mutex_unlock(&g_ring_lock);
    // The controller's command channel requires 60 ms spacing (pad_jc1.h).
    // MCU replies acknowledge the request before a power/mode transition has
    // completed. The physical probe's transition sequence needs 200 ms here.
    usleep(sub==0x22 || sub==0x21 ? 200000 : 60000); return ok;
}
static uint8_t ring_crc(const uint8_t *p, size_t n) {
    uint8_t c = 0;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = (uint8_t)((c << 1) ^ ((c & 0x80) ? 7 : 0)); }
    return c;
}
static int ring_mcu(uint32_t token, int sub, int mode) {
    uint8_t arg[38] = {0x21, (uint8_t)sub, (uint8_t)mode}; arg[37] = ring_crc(arg + 1, 36);
    return ring_command(token, 0x21, arg, sizeof arg, NULL, NULL);
}
// The handle names the physical controller connection. Disabling the external
// device suspends its MCU, but does not invalidate that handle. A later enable
// must wake and detect the accessory again even when the SDK keeps the handle.
static ring_bus *ring_find(uint32_t token) {
    if (token) for (int i=0;i<DM_PLAYERS;i++) if (g_ring[i].token==token) return &g_ring[i];
    return NULL;
}
// Caller holds g_ring_api. This initializes the MCU's external-device mode;
// the format and polling commands are separate from attachment detection.
static int ring_prepare(uint32_t token) {
    pthread_mutex_lock(&g_ring_lock);
    ring_bus *b=ring_find(token);
    if(b){b->ready=0;b->count=0;b->received=0;}
    pthread_mutex_unlock(&g_ring_lock);
    if(!b)return 0;
    uint8_t on=1,suspend=0,resume=0x21,query=0,reply[512];size_t n=0;
    ring_command(token,0x5b,NULL,0,NULL,NULL);
    ring_command(token,0x40,&on,1,NULL,NULL);
    ring_command(token,0x22,&suspend,1,NULL,NULL);
    int found=ring_command(token,0x22,&on,1,NULL,NULL) && ring_command(token,0x22,&resume,1,NULL,NULL)
        && ring_mcu(token,0,3) && ring_mcu(token,1,1)
        && ring_command(token,0x59,&query,1,reply,&n) && n>16 && reply[15]==0 && reply[16]==0x20;
    pthread_mutex_lock(&g_ring_lock);b=ring_find(token);
    if(b){b->detected=b->ready=found;b->checked=now_ns();}else found=0;
    pthread_mutex_unlock(&g_ring_lock);return found;
}
static int ring_format(uint32_t token) {
    // Runtime format descriptor only: no SPI, firmware or stored calibration
    // writes. Modes 3 -> 2 -> 1 retain the ordinary raw IMU layout while polling.
    const uint8_t imu[]={3,2,1};uint8_t format[37]={6,3,0x25,6};int ok=1;
    for(size_t i=0;ok && i<sizeof imu;i++)ok=ring_command(token,0x40,imu+i,1,NULL,NULL);
    return ok && ring_command(token,0x5c,format,sizeof format,NULL,NULL);
}
uint32_t dm_bus_probe(unsigned player) {
    if (player >= DM_PLAYERS || [NSThread isMainThread]) return 0;
    pthread_once(&g_ring_exit_once,ring_exit_install);
    pthread_mutex_lock(&g_ring_api);
    __block uint32_t token = 0;
    dispatch_sync(dispatch_get_main_queue(), ^{
        for (jc1_dev *d = g_jc1_devs; d; d = d->next)
            if (d->right && !d->steps && d->id <= UINT32_MAX && d->pad && jc1pad_player(d->pad) == (int)player) { token = (uint32_t)d->id; break; }
    });
    ring_bus *b = &g_ring[player]; uint64_t now = now_ns();
    pthread_mutex_lock(&g_ring_lock);
    if (b->token != token) { memset(b, 0, sizeof *b); b->token = token; b->player = player; }
    int cached = ir_owns_locked(token) || b->detected || (b->checked && now - b->checked < 1000000000ull);
    int found = b->detected; pthread_mutex_unlock(&g_ring_lock);
    if (token && !cached) {
        found=ring_prepare(token);
        LOG("hidbus: player %u right Joy-Con Ring-Con: %s", player + 1, found ? "detected" : "not attached");
    }
    pthread_mutex_unlock(&g_ring_api); return found ? token : 0;
}
int dm_bus_enable(uint32_t token, int enable) {
    if ([NSThread isMainThread]) return 0;
    pthread_mutex_lock(&g_ring_api); pthread_mutex_lock(&g_ring_lock);
    ring_bus *b = ring_find(token); int already=b && b->enabled,ready=b && b->ready,detected=b && b->detected,ir_busy=ir_owns_locked(token);
    pthread_mutex_unlock(&g_ring_lock);
    int ok = b != NULL;
    if (b && enable && !already && !ir_busy) {
        ok=(ready && detected) || ring_prepare(token);
        pthread_mutex_lock(&g_ring_lock);b=ring_find(token);if(b)b->enabled=ok;else ok=0;pthread_mutex_unlock(&g_ring_lock);
        ok=ok && ring_format(token);
    } else if(b && enable && ir_busy) {
        ok=detected;   // record the requested state; IR stop restores the MCU
    } else if (b && !enable && (already || ready) && !ir_busy) {
        uint8_t imu=1, suspend=0;
        ring_command(token,0x5b,NULL,0,NULL,NULL);
        ok = ring_command(token,0x40,&imu,1,NULL,NULL) && ring_command(token,0x22,&suspend,1,NULL,NULL);
    }
    pthread_mutex_lock(&g_ring_lock);
    b=ring_find(token);
    if(b){
        b->enabled=!!enable && ok;
        if(!b->enabled){b->ready=b->polling=0;b->count=0;b->received=0;}
        if(!ok){b->detected=0;b->checked=0;}
    }else ok=0;
    pthread_mutex_unlock(&g_ring_lock); pthread_mutex_unlock(&g_ring_api); return ok;
}
int dm_bus_command(uint32_t token, const void *command, size_t n, void *reply, size_t capacity, size_t *received) {
    if (!n || n > 37 || !command || !reply || !received || [NSThread isMainThread]) return 0;
    pthread_mutex_lock(&g_ring_api); pthread_mutex_lock(&g_ring_lock);
    ring_bus *b = ring_find(token); int ok = b && b->detected && b->ready && b->enabled && !ir_owns_locked(token); pthread_mutex_unlock(&g_ring_lock);
    uint8_t arg[38] = {(uint8_t)n}, raw[512]; size_t size = 0; memcpy(arg + 1, command, n);
    ok = ok && ring_command(token,0x58,arg,n+1,raw,&size);
    // 0x58 reply: status, length, then the unmodified accessory response.
    if (ok) ok = size >= 17 && raw[15] == 0 && raw[16] <= size - 17 && raw[16] <= capacity;
    if (ok) { *received = raw[16]; memcpy(reply,raw+17,*received); }
    pthread_mutex_unlock(&g_ring_api); return ok;
}
int dm_bus_polling(uint32_t token, int enable) {
    if ([NSThread isMainThread]) return 0;
    pthread_mutex_lock(&g_ring_api); pthread_mutex_lock(&g_ring_lock);
    ring_bus *b = ring_find(token); int ok = b && b->enabled, ir_busy=ir_owns_locked(token); pthread_mutex_unlock(&g_ring_lock);
    uint8_t arg[4] = {4,1,1,2};
    if (ok && !ir_busy) ok = ring_command(token, enable ? 0x5a : 0x5b, enable ? arg : NULL, enable ? sizeof arg : 0,NULL,NULL);
    pthread_mutex_lock(&g_ring_lock);
    if (b) { b->polling = enable && ok; b->count=0; b->received=0; }
    pthread_mutex_unlock(&g_ring_lock); pthread_mutex_unlock(&g_ring_api); return ok;
}
int dm_bus_samples(uint32_t token, dm_bus_sample *out, int count) {
    if (!out || count < 1 || count > DM_BUS_HISTORY) return 0;
    pthread_mutex_lock(&g_ring_lock); ring_bus *b = ring_find(token);
    int ok = b && b->enabled && b->polling;
    if (ok) {
        memset(out,0,sizeof *out * (size_t)count);
        if (!ir_owns_locked(token) && b->received && now_ns() - b->received < 1000000000ull)
            for (int i=0;i<count && (unsigned)i<b->count;i++) out[i] = b->sample[(b->next + DM_BUS_HISTORY - 1 - (unsigned)i) % DM_BUS_HISTORY];
    }
    pthread_mutex_unlock(&g_ring_lock); return ok;
}
