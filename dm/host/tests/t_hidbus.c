// SDK contracts and failure writes, without Bluetooth or a running game.
#define DM_BUS_TEST
#include "../hle_hidbus.c"
#include <assert.h>
#include <stdio.h>
static int connected, enabled, polling;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
uint32_t dm_bus_probe(unsigned player) { return connected && player == 0 ? 123 : 0; }
int dm_bus_enable(uint32_t token, int on) { if (!connected || token != 123) return 0; enabled=on; return 1; }
int dm_bus_polling(uint32_t token, int on) { if (!connected || token != 123 || !enabled) return 0; polling=on; return 1; }
int dm_bus_command(uint32_t token, const void *cmd, size_t n, void *reply, size_t cap, size_t *received) {
    (void)cmd;
    if (!connected || !enabled || token != 123 || n != 4 || cap < 8) return 0;
    const uint8_t data[8]={0,0,0,0,0,44,0,0};memcpy(reply,data,8);*received=8;return 1;
}
int dm_bus_samples(uint32_t token, dm_bus_sample *out, int n) {
    if (!connected || !enabled || !polling || token != 123) return 0;
    for (int i=0;i<n;i++) { memset(out+i,0,sizeof *out);out[i].size=8;out[i].sampling=100-(unsigned)i;out[i].data[4]=0x72;out[i].data[5]=0x0b; }
    return 1;
}
int main(void) {
    uint32_t id=0;bus_handle h;memset(&h,0xa5,sizeof h);bus_handle original=h;
    assert(!dm_hidbus_lookup(&h,&id,1) && !memcmp(&h,&original,sizeof h));
    connected=1;
    assert(!dm_hidbus_lookup(&h,&id,0) && !memcmp(&h,&original,sizeof h));
    assert(!dm_hidbus_lookup(&h,&id,2) && !memcmp(&h,&original,sizeof h));
    id=8;assert(!dm_hidbus_lookup(&h,&id,1));id=0;
    assert(dm_hidbus_lookup(&h,&id,1) && h.token==123 && h.valid==1 && h.bus==1);
    assert(!h_hidbus_Initialize(&h));assert(h_hidbus_Enable(1,0x21,&h));
    assert(!h_hidbus_Enable(1,0x20,&h));
    uint8_t out[32];memset(out,0xa5,sizeof out);uint64_t got=999;uint32_t cmd=0x20000;
    assert(h_hidbus_Send(&got,out,4,&h,&cmd,4) && got==999 && out[0]==0xa5);
    assert(h_hidbus_Send(&got,out,sizeof out,&h,&cmd,38));
    assert(!h_hidbus_Send(&got,out,sizeof out,&h,&cmd,4) && got==8 && out[5]==44 && out[8]==0xa5);
    uint8_t work[4096];uint32_t force=0x20101;
    assert(h_hidbus_PollOn(&h,&force,4,work,1,1));
    assert(h_hidbus_PollOn(&h,&force,4,work,sizeof work,2));
    assert(!h_hidbus_PollOn(&h,&force,4,work,sizeof work,1));
    struct { dm_bus_sample s[9];uint64_t guard; } samples;memset(&samples,0xa5,sizeof samples);samples.guard=12345;
    assert(!h_hidbus_Read(samples.s,9,&h) && samples.guard==12345);
    assert(samples.s[0].sampling==100 && samples.s[8].sampling==92);
    assert(samples.s[0].size==8 && samples.s[0].data[4]==0x72 && samples.s[0].data[5]==0x0b);
    assert(h_hidbus_Read(samples.s,10,&h) && samples.guard==12345);
    dm_bus_sample saved=samples.s[0];connected=0;
    assert(h_hidbus_ReadOne(samples.s,&h) && !memcmp(&saved,samples.s,sizeof saved));
    connected=1;assert(!h_hidbus_PollOff(&h));assert(h_hidbus_ReadOne(samples.s,&h));
    assert(!h_hidbus_Finalize(&h) && !enabled);
    puts("t_hidbus: passed");return 0;
}
