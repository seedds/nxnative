// Original right Joy-Con IR pulse/Tera transport, sharing the existing HID
// writer and accessory transaction lock. No firmware or SPI writes.
#pragma once
#include "irsensor_device.h"
typedef struct {
    uint32_t token;
    int owned, active, used, version_valid, mcu_mode, ir_mode;
    uint8_t version[4];
    dm_ir_history history;
} ir_camera;
static ir_camera g_ir[DM_PLAYERS];
static pthread_cond_t g_ir_changed = PTHREAD_COND_INITIALIZER;

// All state below uses g_ring_lock, including the input callback. No locked
// section dispatches to the main queue or waits for an output write.
static ir_camera *ir_find_locked(uint32_t token) {
    if (token) for (int i=0;i<DM_PLAYERS;i++) if (g_ir[i].token==token) return &g_ir[i];
    return NULL;
}
static int ir_owns_locked(uint32_t token) { ir_camera *c=ir_find_locked(token);return c && c->owned; }
static int ir_used_locked(uint32_t token) { ir_camera *c=ir_find_locked(token);return c && c->used; }
static void ir_removed(uint32_t token) {
    pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked(token);if(c)memset(c,0,sizeof *c);
    pthread_cond_broadcast(&g_ir_changed);pthread_mutex_unlock(&g_ring_lock);
}
static void ir_send(jc1_dev *d,uint8_t cmd,uint8_t sub,uint8_t ack) {
    uint8_t out[49];dm_ir_request(out,d->counter++,cmd,sub,ack);jc1_write(d,out,sizeof out,0);
}
static void ir_report(jc1_dev *d,const uint8_t *r,size_t n) {
    if(!d->right || atomic_load(&g_ring_exiting))return;
    int ack=0,first=0;uint8_t sequence=0;
    pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked((uint32_t)d->id);
    if(c && n>=22 && r[0]==0x21 && r[14]==0x21 && r[15]==1 && (r[13]&0x80)) {
        memcpy(c->version,r+18,4);c->version_valid=1;
    }
    if(c && n>=57 && r[0]==0x31) {
        if(r[49]==1) { memcpy(c->version,r+52,4);c->version_valid=1;c->mcu_mode=r[56]; }
        if(r[49]==0x13)c->ir_mode=r[51];
        if(c->active) {
            int added=dm_ir_push(&c->history,r,n,now_ns());
            first=added && c->history.sampling==1;
            sequence=c->history.sequence;
            ack=(r[49]==3 && n>=359) || r[49]==0xff || r[49]==0;
        }
        pthread_cond_broadcast(&g_ir_changed);
    }
    pthread_mutex_unlock(&g_ring_lock);
    if(first)LOG("irsensor: physical pulse/Tera records arriving from right Joy-Con");
    if(ack)ir_send(d,3,0,sequence);
}
uint32_t dm_ir_lookup(int player) {
    if(player<0 || player>=DM_PLAYERS || atomic_load(&g_ring_exiting))return 0;
    pthread_once(&g_ring_exit_once,ring_exit_install);
    __block uint32_t token=0;
    void (^lookup)(void)=^{
        for(jc1_dev *d=g_jc1_devs;d;d=d->next) {
            if(!d->right || d->steps || d->id>UINT32_MAX || !d->pad || jc1pad_player(d->pad)!=player)continue;
            pthread_mutex_lock(&g_ring_lock);
            ir_camera *c=ir_find_locked((uint32_t)d->id);
            if(!c)for(int i=0;i<DM_PLAYERS;i++)if(!g_ir[i].token){c=&g_ir[i];*c=(ir_camera){.token=(uint32_t)d->id,.mcu_mode=-1,.ir_mode=-1};break;}
            if(c)token=c->token;
            pthread_mutex_unlock(&g_ring_lock);break;
        }
    };
    if([NSThread isMainThread])lookup();else dispatch_sync(dispatch_get_main_queue(),lookup);
    return token;
}
static int ir_request(uint32_t token,int cmd,int sub) {
    __block int sent=0;
    dispatch_sync(dispatch_get_main_queue(),^{
        jc1_dev *d=jc1_by_id(token);
        if(d && !d->steps && !atomic_load(&g_ring_exiting)){ir_send(d,(uint8_t)cmd,(uint8_t)sub,0);sent=1;}
    });
    return sent;
}
// State requests are polled until the MCU confirms the transition. A subcommand
// ACK only confirms receipt, not the current MCU mode.
static int ir_wait_mode(uint32_t token,int want,int ir) {
    for(int i=0;i<30;i++) {
        if(!ir_request(token,ir?3:1,ir?2:0))return 0;
        struct timespec end;clock_gettime(CLOCK_REALTIME,&end);end.tv_nsec+=100000000;
        if(end.tv_nsec>=1000000000){end.tv_sec++;end.tv_nsec-=1000000000;}
        pthread_mutex_lock(&g_ring_lock);
        ir_camera *c;
        while((c=ir_find_locked(token)) && c->owned && !atomic_load(&g_ring_exiting) && (ir?c->ir_mode:c->mcu_mode)!=want)
            if(pthread_cond_timedwait(&g_ir_changed,&g_ring_lock,&end)==ETIMEDOUT)break;
        int ok=c && (ir?c->ir_mode:c->mcu_mode)==want;
        int live=c && c->owned && !atomic_load(&g_ring_exiting);
        pthread_mutex_unlock(&g_ring_lock);
        if(ok || !live)return ok;
    }
    LOG("irsensor: MCU did not enter %s mode 0x%x",ir?"IR":"accessory",want);return 0;
}
static int ir_prepare(uint32_t token) {
    pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked(token);
    if(c){c->owned=c->used=1;c->active=0;c->mcu_mode=c->ir_mode=-1;memset(&c->history,0,sizeof c->history);}
    ring_bus *b=ring_find(token);if(b){b->ready=0;b->count=0;b->received=0;}
    pthread_mutex_unlock(&g_ring_lock);
    if(!c)return 0;
    uint8_t on=1,off=0,report=0x31;
    ring_command(token,0x5b,NULL,0,NULL,NULL);
    return ring_command(token,0x22,&off,1,NULL,NULL) && ring_command(token,0x40,&on,1,NULL,NULL)
        && ring_command(token,0x03,&report,1,NULL,NULL) && ring_command(token,0x22,&on,1,NULL,NULL)
        && ir_wait_mode(token,1,0);
}
// Called with the transaction lock held. Keep ownership until the last command
// so neither the watchdog nor Ring-Con samples interpret transitional reports.
static int ir_restore(uint32_t token) {
    pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked(token);int owned=c && c->owned;
    int64_t samples=c?c->history.sampling:0;
    if(c){c->active=0;c->history.count=0;c->history.received=0;}
    ring_bus *b=ring_find(token);int enabled=b && b->enabled,polling=b && b->polling;
    pthread_mutex_unlock(&g_ring_lock);
    if(!owned)return 1;
    uint8_t off=0,on=1,report=0x30;
    int ok=ring_command(token,0x25,NULL,0,NULL,NULL);
    ok &= ring_command(token,0x22,&off,1,NULL,NULL);
    ok &= ring_command(token,0x40,&on,1,NULL,NULL);
    ok &= ring_command(token,0x03,&report,1,NULL,NULL);
    if(enabled) {
        uint8_t poll[]={4,1,1,2};
        ok &= ring_prepare(token);ok &= ring_format(token);
        if(polling)ok &= ring_command(token,0x5a,poll,sizeof poll,NULL,NULL);
    }
    pthread_mutex_lock(&g_ring_lock);
    c=ir_find_locked(token);if(c)c->owned=0;
    b=ring_find(token);
    if(b){
        b->count=0;b->received=0;
        if(!enabled || !ok)b->enabled=b->polling=b->ready=0;
        if(!ok){b->detected=0;b->checked=0;}
    }
    pthread_mutex_unlock(&g_ring_lock);
    LOG("irsensor: stopped after %lld records; %s transport restore %s",(long long)samples,enabled?"Ring-Con":"ordinary IMU",ok?"ok":"failed");
    return ok;
}
int dm_ir_firmware(uint32_t token,unsigned *major,unsigned *minor) {
    if(!major || !minor || [NSThread isMainThread])return 0;
    pthread_mutex_lock(&g_ring_api);pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked(token);int cached=c && c->version_valid;
    pthread_mutex_unlock(&g_ring_lock);
    int ok=cached;
    if(!cached){ok=ir_prepare(token);ok=ir_restore(token) && ok;}
    pthread_mutex_lock(&g_ring_lock);
    c=ir_find_locked(token);ok=ok && c && c->version_valid;
    if(ok){*major=(unsigned)c->version[0]<<8|c->version[1];*minor=(unsigned)c->version[2]<<8|c->version[3];}
    pthread_mutex_unlock(&g_ring_lock);pthread_mutex_unlock(&g_ring_api);return ok;
}
int dm_ir_start(uint32_t token,unsigned mode) {
    if(mode!=1 || [NSThread isMainThread])return 0;
    pthread_mutex_lock(&g_ring_api);pthread_mutex_lock(&g_ring_lock);
    ir_camera *c=ir_find_locked(token);int active=c && c->active;
    pthread_mutex_unlock(&g_ring_lock);
    if(active){pthread_mutex_unlock(&g_ring_api);return 1;}
    int ok=ir_prepare(token) && ring_mcu(token,0,5) && ir_wait_mode(token,5,0);
    uint8_t cfg[38]={0x23,1,0x0d,1};
    pthread_mutex_lock(&g_ring_lock);
    c=ir_find_locked(token);ok=ok && c && c->version_valid;if(ok)memcpy(cfg+4,c->version,4);
    pthread_mutex_unlock(&g_ring_lock);
    cfg[37]=dm_ir_crc(cfg+1,36);
    ok=ok && ring_command(token,0x21,cfg,sizeof cfg,NULL,NULL) && ir_wait_mode(token,0x0d,1);
    // Runtime filter from the controller's pulse-rate protocol, not image mode.
    // https://github.com/Yamakaky/joy/blob/master/crates/joycon/src/hid.rs
    memset(cfg,0xff,sizeof cfg);cfg[0]=3;memset(cfg+1,0,4);cfg[37]=9;
    ok=ok && ring_command(token,0x24,cfg,sizeof cfg,NULL,NULL);
    pthread_mutex_lock(&g_ring_lock);c=ir_find_locked(token);ok=ok && c;
    if(ok)c->active=1;
    pthread_mutex_unlock(&g_ring_lock);
    if(ok)ok=ir_request(token,3,0);
    if(!ok)ir_restore(token);
    LOG("irsensor: physical pulse/Tera processor start %s",ok?"ok":"failed");
    pthread_mutex_unlock(&g_ring_api);return ok;
}
void dm_ir_stop(uint32_t token) {
    if([NSThread isMainThread])return;
    pthread_mutex_lock(&g_ring_api);ir_restore(token);pthread_mutex_unlock(&g_ring_api);
}
int dm_ir_samples(uint32_t token,dm_ir_sample *out,int count,int64_t since,uint32_t prefix,unsigned bits) {
    pthread_mutex_lock(&g_ring_lock);ir_camera *c=ir_find_locked(token);
    int n=c && c->active?dm_ir_read(&c->history,out,count,since,prefix,bits,now_ns()):-1;
    pthread_mutex_unlock(&g_ring_lock);return n;
}
