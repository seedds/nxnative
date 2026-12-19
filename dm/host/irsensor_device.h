// Physical original Joy-Con IR transport. Payloads come from the controller;
// the game's own Tera plugin decodes them and calculates heart rate.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
enum { DM_IR_HISTORY = 5, DM_IR_DATA = 300 };
typedef struct {
    int64_t sampling;
    uint64_t timestamp;
    uint32_t noise;
    uint8_t data[DM_IR_DATA];
} dm_ir_sample;
_Static_assert(sizeof(dm_ir_sample) == 0x140, "SDK TeraPluginProcessorState");
typedef struct {
    dm_ir_sample samples[DM_IR_HISTORY];
    uint64_t received;
    int64_t sampling;
    unsigned next, count;
    uint8_t sequence, seen;
} dm_ir_history;

// Mode 0x0d packets carry a complete 300-byte Tera record. Byte 52 is an
// advancing sequence, not an image fragment index. Drop repeats, never invent
// data for skipped packets; preserve the sensor's bytes exactly.
static inline int dm_ir_push(dm_ir_history *h, const uint8_t *r, size_t n, uint64_t now) {
    if (!r || n < 359 || r[0] != 0x31 || r[49] != 3 || r[51] != 0x0d) return 0;
    if (h->seen && now < h->received) return 0;
    if (h->seen && r[52] == h->sequence && now >= h->received && now-h->received < 1000000000ull) return 0;
    if (h->seen && now-h->received >= 250000000ull) h->count=0;
    h->seen=1;h->sequence=r[52];h->received=now;
    dm_ir_sample *s=&h->samples[h->next];
    memset(s,0,sizeof *s);s->sampling=++h->sampling;s->timestamp=now;
    // The tested stream reports zero ambient-noise pixels. Until the firmware's
    // nonzero thresholds are mapped, classify nonzero noise conservatively high.
    s->noise=(r[57] || r[58])?2:0;
    memcpy(s->data,r+59,DM_IR_DATA);
    h->next=(h->next+1)%DM_IR_HISTORY;if(h->count<DM_IR_HISTORY)h->count++;
    return 1;
}
static inline int dm_ir_read(const dm_ir_history *h, dm_ir_sample *out, int capacity,
                            int64_t since, uint32_t prefix, unsigned bits, uint64_t now) {
    if (!out || capacity<=0 || bits>32 || !h->count || now<h->received || now-h->received>=250000000ull) return 0;
    uint32_t mask=bits==32?UINT32_MAX:bits?(1u<<bits)-1:0;
    int count=0;
    for(unsigned i=0;i<h->count && count<capacity;i++) {
        const dm_ir_sample *s=&h->samples[(h->next+DM_IR_HISTORY-1-i)%DM_IR_HISTORY];
        uint32_t tag=(uint32_t)s->data[0]|(uint32_t)s->data[1]<<8|(uint32_t)s->data[2]<<16|(uint32_t)s->data[3]<<24;
        if(now>=s->timestamp && now-s->timestamp<250000000ull && s->sampling>=since && (tag&mask)==(prefix&mask))out[count++]=*s;
    }
    return count;
}
static inline uint8_t dm_ir_crc(const uint8_t *p,size_t n) {
    uint8_t c=0;while(n--){c^=*p++;for(int k=0;k<8;k++)c=(uint8_t)((c<<1)^((c&0x80)?7:0));}return c;
}
static inline void dm_ir_request(uint8_t out[49],uint8_t sequence,uint8_t command,uint8_t sub,uint8_t ack) {
    static const uint8_t quiet[8]={0,1,0x40,0x40,0,1,0x40,0x40};
    memset(out,0,49);out[0]=0x11;out[1]=sequence&15;memcpy(out+2,quiet,8);
    out[10]=command;out[11]=sub;out[14]=ack;out[47]=dm_ir_crc(out+11,36);out[48]=command==3?0xff:0;
}
int dm_hid_ir_player(uint32_t npad);
uint32_t dm_ir_lookup(int player);
int dm_ir_start(uint32_t token,unsigned hand_mode);
void dm_ir_stop(uint32_t token);
int dm_ir_firmware(uint32_t token,unsigned *major,unsigned *minor);
int dm_ir_samples(uint32_t token,dm_ir_sample *out,int count,int64_t since,uint32_t prefix,unsigned bits);
