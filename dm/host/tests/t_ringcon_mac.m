// Exercise the real accessory state machine with a simulated Joy-Con command
// channel. An SDK handle survives disable, transport errors and accessory
// reattachment; only physical controller removal invalidates its token.
#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#include <stdatomic.h>
#include <assert.h>
#include <stdio.h>
#include "../pad_jc1.h"
#define DM_PLAYERS 8
#define LOG(...) ((void)0)
typedef struct {int player;} jc1_pad;
typedef struct jc1_dev {IOHIDDeviceRef hid;int right,steps;uint64_t id;uint8_t counter;jc1_pad *pad;struct jc1_dev *next;} jc1_dev;
static jc1_dev *g_jc1_devs;
static dispatch_queue_t g_jc1_out;
static int g_jc1_log;
static _Atomic uint64_t clock_ns=1000000000;
static uint64_t now_ns(void){return atomic_load(&clock_ns);}
static int test_spacing(useconds_t us){atomic_fetch_add(&clock_ns,(uint64_t)us*1000);return 0;}
static int jc1pad_player(jc1_pad *p){return p->player;}
static jc1_dev *jc1_by_id(uint64_t id){return g_jc1_devs && g_jc1_devs->id==id?g_jc1_devs:NULL;}
static void jc1_send(jc1_dev *d,uint8_t sub,const uint8_t *p,size_t n);
static _Atomic int ir_owned;
static int ir_owns_locked(uint32_t token){return token==1 && atomic_load(&ir_owned);}
static int ir_used_locked(uint32_t token){(void)token;return 0;}
#define usleep test_spacing
#include "../pad_ringcon_mac.h"
#undef usleep

static int powered,external,formatted,polling,attached=1,fail_sub=-1,wakes,commands;
static void jc1_send(jc1_dev *d,uint8_t sub,const uint8_t *p,size_t n){
    assert([NSThread isMainThread]);commands++;
    uint8_t r[49]={0x21};r[13]=0x80;r[14]=sub;
    if(fail_sub==sub){fail_sub=-1;r[13]=0;}
    else switch(sub){
    case 0x5b:polling=0;break;
    case 0x40:assert(n==1);break;
    case 0x22:
        assert(n==1);powered=!!p[0];
        if(!powered){external=formatted=polling=0;}else wakes++;
        break;
    case 0x21:
        assert(n==38 && p[0]==0x21);
        if(!powered)r[13]=0;else if(p[1]==0)external=p[2]==3;
        break;
    case 0x59:
        if(!powered || !external)r[13]=0;
        r[16]=attached?0x20:0;break;
    case 0x5c:
        assert(n==37);
        formatted=powered && external && attached;if(!formatted)r[13]=0;break;
    case 0x5a:
        assert(n==4);polling=formatted && attached;if(!polling)r[13]=0;break;
    default:assert(0);
    }
    ring_report(d,r,sizeof r);
}
static uint64_t force_sample(uint32_t token){
    dispatch_sync(dispatch_get_main_queue(),^{
        assert(polling);uint8_t r[49]={0x30};r[39]=0x80;r[40]=0x0c;r[42]=0x20;
        atomic_fetch_add(&clock_ns,15000000);ring_report(g_jc1_devs,r,sizeof r);
    });
    dm_bus_sample s={0};assert(dm_bus_samples(token,&s,1));
    assert(s.size==8 && s.data[4]==0x80 && s.data[5]==0x0c);return s.sampling;
}
static _Atomic int finished;
int main(void){@autoreleasepool{
    jc1_pad pad={0};jc1_dev device={.right=1,.id=1,.pad=&pad};g_jc1_devs=&device;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{
        uint32_t token=dm_bus_probe(0);assert(token==1);
        assert(dm_bus_enable(token,1) && dm_bus_polling(token,1));
        uint64_t previous=force_sample(token);
        for(int i=0;i<3;i++){
            int before=wakes;
            assert(dm_bus_enable(token,0));assert(dm_bus_enable(token,0));
            dm_bus_sample out;memset(&out,0xa5,sizeof out);dm_bus_sample old=out;
            assert(!dm_bus_samples(token,&out,1) && !memcmp(&out,&old,sizeof out));
            assert(dm_bus_enable(token,1) && wakes>before && dm_bus_polling(token,1));
            uint64_t next=force_sample(token);assert(next>previous);previous=next;
        }
        assert(dm_bus_enable(token,0));
        fail_sub=0x5c;assert(!dm_bus_enable(token,1));
        assert(dm_bus_enable(token,1) && dm_bus_polling(token,1));
        assert(force_sample(token)>previous);
        assert(dm_bus_enable(token,0));attached=0;
        assert(!dm_bus_enable(token,1));attached=1;
        assert(dm_bus_enable(token,1) && dm_bus_polling(token,1));assert(force_sample(token)>0);
        // IR owns the MCU: disable records the desired state without sending
        // external-device commands. Once IR releases it, enable wakes it again.
        atomic_store(&ir_owned,1);int before=commands;
        assert(dm_bus_enable(token,0) && commands==before);
        atomic_store(&ir_owned,0);assert(dm_bus_enable(token,1) && dm_bus_polling(token,1));
        assert(force_sample(token)>0);
        dispatch_sync(dispatch_get_main_queue(),^{ring_removed(token);g_jc1_devs->id=2;});
        assert(!dm_bus_enable(token,1));uint32_t fresh=dm_bus_probe(0);assert(fresh==2);
        assert(dm_bus_enable(fresh,1) && dm_bus_polling(fresh,1));assert(force_sample(fresh)>0);
        assert(!dm_bus_enable(token,1));assert(dm_bus_enable(fresh,0));
        puts("t_ringcon_mac: passed");atomic_store(&finished,1);
    });
    while(!atomic_load(&finished))CFRunLoopRunInMode(kCFRunLoopDefaultMode,.01,true);
    g_jc1_devs=NULL;return 0;
}}
