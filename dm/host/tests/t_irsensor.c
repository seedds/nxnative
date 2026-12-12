// Packet/history and SDK boundary contracts, with no controller required.
#define DM_IR_TEST
#include "../hle_irsensor.c"
#include <assert.h>
#include <stdio.h>
static int connected, active, firmware_ok=1, stopped;
static unsigned fw_major=9,fw_minor=0x20;
static dm_ir_history history;
static uint64_t clock_ns=1000000000ull;
int dm_guest_as_contains(uintptr_t a){(void)a;return 0;}
int dm_hid_ir_player(uint32_t p){return p==0 || p==0x20?0:-1;}
uint32_t dm_ir_lookup(int p){return connected && p==0?123:0;}
int dm_ir_start(uint32_t t,unsigned m){active=connected && t==123 && m==1;return active;}
void dm_ir_stop(uint32_t t){if(t==123){active=0;stopped++;}}
int dm_ir_firmware(uint32_t t,unsigned *major,unsigned *minor){
    if(!connected || t!=123 || !firmware_ok)return 0;
    *major=fw_major;*minor=fw_minor;return 1;
}
int dm_ir_samples(uint32_t t,dm_ir_sample *out,int n,int64_t since,uint32_t prefix,unsigned bits){
    return connected && t==123 && active?dm_ir_read(&history,out,n,since,prefix,bits,clock_ns):-1;
}
int main(void){
    uint8_t r[359]={0x31};r[49]=3;r[51]=0x0d;r[52]=254;
    for(int i=0;i<DM_IR_DATA;i++)r[59+i]=(uint8_t)(i*17+2);
    for(size_t n=0;n<sizeof r;n++)assert(!dm_ir_push(&history,r,n,clock_ns));
    assert(!dm_ir_push(&history,NULL,sizeof r,clock_ns));
    r[0]=0x30;assert(!dm_ir_push(&history,r,sizeof r,clock_ns));r[0]=0x31;
    r[51]=7;assert(!dm_ir_push(&history,r,sizeof r,clock_ns));r[51]=0x0d;
    assert(dm_ir_push(&history,r,sizeof r,clock_ns));
    assert(!dm_ir_push(&history,r,sizeof r,clock_ns+1));
    dm_ir_sample out[6];memset(out,0xa5,sizeof out);dm_ir_sample guard=out[5];
    assert(dm_ir_read(&history,out,5,0,2,2,clock_ns)==1);
    assert(out[0].sampling==1 && out[0].timestamp==clock_ns && out[0].noise==0);
    assert(!memcmp(out[0].data,r+59,300) && !memcmp(out+5,&guard,sizeof guard));
    for(int i=0;i<7;i++){r[52]++;clock_ns+=15000000;assert(dm_ir_push(&history,r,sizeof r,clock_ns));}
    assert(history.count==5 && history.sampling==8);
    assert(dm_ir_read(&history,out,6,0,0,0,clock_ns)==5);
    for(int i=0;i<5;i++)assert(out[i].sampling==8-i);
    uint32_t tag=(uint32_t)r[59]|(uint32_t)r[60]<<8|(uint32_t)r[61]<<16|(uint32_t)r[62]<<24;
    assert(dm_ir_read(&history,out,5,7,tag,32,clock_ns)==2);
    assert(dm_ir_read(&history,out,5,0,tag^1,32,clock_ns)==0);
    assert(dm_ir_read(&history,out,5,0,0,33,clock_ns)==0);
    assert(dm_ir_read(&history,out,5,0,0,0,clock_ns-1)==0);
    assert(dm_ir_read(&history,out,5,0,0,0,clock_ns+250000000)==0);
    r[52]++;clock_ns+=300000000;
    assert(dm_ir_push(&history,r,sizeof r,clock_ns) && history.count==1 && history.sampling==9);
    r[52]++;assert(!dm_ir_push(&history,r,sizeof r,clock_ns-1));
    r[57]=1;clock_ns+=15000000;assert(dm_ir_push(&history,r,sizeof r,clock_ns));
    assert(dm_ir_read(&history,out,1,0,0,0,clock_ns)==1 && out[0].noise==2);
    uint8_t req[49];dm_ir_request(req,0x21,3,0,0xab);
    assert(req[0]==0x11 && req[1]==1 && req[10]==3 && req[14]==0xab && req[48]==0xff);
    assert(req[47]==dm_ir_crc(req+11,36));
    assert(dm_ir_crc((const uint8_t *)"123456789",9)==0xf4);
    dm_ir_request(req,2,1,0,0);assert(req[48]==0 && req[47]==0);

    uint32_t id=0,h=h_irs_Handle(&id),mode=1;int n=999;bool update=true;
    assert(h==0 && h_irs_Handle(&(uint32_t){0x20})==8 && h_irs_Handle(NULL)==0xff);
    assert(h_irs_Status(&h)==2 && h_irs_RunHand(&h,&mode)==IRS_DISCONNECTED);
    connected=1;h_irs_Init(&h);assert(h_irs_Status(&h)==0);
    assert(h_irs_Firmware(&update,&h)==0 && !update);
    fw_major=8;fw_minor=0x1a;assert(h_irs_Firmware(&update,&h)==0 && update);
    fw_minor=0x1b;assert(h_irs_Firmware(&update,&h)==0 && !update);
    firmware_ok=0;update=true;assert(h_irs_Firmware(&update,&h) && update);
    assert(h_irs_RunHand(&h,&(uint32_t){2})==IRS_INVALID_CONFIG && !active);
    assert(h_irs_RunHand(&(uint32_t){0xff},&mode)==IRS_INVALID_HANDLE);
    assert(h_irs_Tera(out,&n,1,0,0,0,&h)==IRS_NOT_READY && n==0);
    assert(!h_irs_RunHand(&h,&mode) && active);
    memset(out,0xa5,sizeof out);guard=out[5];
    assert(!h_irs_Tera(out,&n,16,0,2,2,&h) && n==2);
    assert(!memcmp(out+5,&guard,sizeof guard));
    dm_ir_sample before=out[0];
    assert(h_irs_Tera(out,&n,1,0,0,33,&h)==IRS_INVALID_CONFIG && n==0);
    assert(!memcmp(out,&before,sizeof before));
    clock_ns+=250000000;
    assert(!h_irs_Tera(out,&n,5,0,0,0,&h) && n==0 && !memcmp(out,&before,sizeof before));
    h_irs_Stop(&h);assert(!active && stopped==1);
    h_irs_Fini(&h);assert(stopped==2);
    connected=0;assert(h_irs_Tera(out,&n,1,0,0,0,&h)==IRS_DISCONNECTED && n==0);
    assert(!memcmp(out,&before,sizeof before));
    puts("t_irsensor: passed");return 0;
}
