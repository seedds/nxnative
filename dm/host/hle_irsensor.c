// Public SDK IR interface. Physical data is provided by the Mac Joy-Con backend;
// other platforms continue to report disconnected cameras.
#include "hle.h"
#include "irsensor_device.h"
#include <stdbool.h>
#ifndef DM_IR_TEST
__attribute__((weak)) uint32_t dm_ir_lookup(int player) {(void)player;return 0;}
__attribute__((weak)) int dm_ir_start(uint32_t token,unsigned mode) {(void)token;(void)mode;return 0;}
__attribute__((weak)) void dm_ir_stop(uint32_t token) {(void)token;}
__attribute__((weak)) int dm_ir_firmware(uint32_t token,unsigned *major,unsigned *minor) {(void)token;(void)major;(void)minor;return 0;}
__attribute__((weak)) int dm_ir_samples(uint32_t token,dm_ir_sample *out,int n,int64_t since,uint32_t prefix,unsigned bits) {
    (void)token;(void)out;(void)n;(void)since;(void)prefix;(void)bits;return -1;
}
#endif
enum { IRS_UNCONNECTED=2, IRS_DISCONNECTED=0xdccd, IRS_INVALID_HANDLE=0x198cd, IRS_INVALID_CONFIG=0x19ccd, IRS_NOT_READY=0x140cd };
static uint32_t ir_token(const uint32_t *h) {
    if(!h || *h>8)return 0;
    return dm_ir_lookup(dm_hid_ir_player(*h==8?0x20:*h));
}
HLE_FORCE("_ZN2nn8irsensor17GetIrCameraHandleERKj", "IR camera handle of an npad", uint32_t, h_irs_Handle, const uint32_t *npad) {
    return !npad?0xff:*npad==0x20?8:*npad<8?*npad:0xff;
}
HLE_FORCE("_ZN2nn8irsensor10InitializeERKNS0_14IrCameraHandleE", "register a physical IR camera without starting capture", void, h_irs_Init, const uint32_t *h) {(void)ir_token(h);}
HLE_FORCE("_ZN2nn8irsensor8FinalizeERKNS0_14IrCameraHandleE", "stop the physical IR processor", void, h_irs_Fini, const uint32_t *h) {uint32_t t=ir_token(h);if(t)dm_ir_stop(t);}
HLE_FORCE("_ZN2nn8irsensor17GetIrCameraStatusERKNS0_14IrCameraHandleE", "status of the original right Joy-Con IR camera", int, h_irs_Status, const uint32_t *h) {return ir_token(h)?0:IRS_UNCONNECTED;}
HLE_FORCE("_ZN2nn8irsensor18StopImageProcessorERKNS0_14IrCameraHandleE", "stop IR sampling and restore accessory transport", void, h_irs_Stop, const uint32_t *h) {uint32_t t=ir_token(h);if(t)dm_ir_stop(t);}
HLE_FORCE("_ZN2nn8irsensor28CheckFirmwareUpdateNecessityEPbRKNS0_14IrCameraHandleE", "compare the actual IR MCU version with the supported function level", Result,
          h_irs_Firmware, bool *needed,const uint32_t *h) {
    if(!needed || !h || *h>8)return IRS_INVALID_HANDLE;
    uint32_t t=ir_token(h);unsigned major,minor;
    if(!t || !dm_ir_firmware(t,&major,&minor))return IRS_DISCONNECTED;
    // HOS 8's IR function level (libnx irsInitialize), used by SDK 9.3.
    *needed=major<8 || (major==8 && minor<0x1b);return RES_OK;
}
HLE_FORCE("_ZN2nn8irsensor15RunHandAnalysisERKNS0_14IrCameraHandleERKNS0_18HandAnalysisConfigE", "start the original Joy-Con's silhouette and pulse Tera stream", Result,
          h_irs_RunHand, const uint32_t *h,const uint32_t *config) {
    if(!h || *h>8)return IRS_INVALID_HANDLE;
    // Only mode 1's MCU stream has been captured and validated on hardware.
    if(!config || *config!=1)return IRS_INVALID_CONFIG;
    uint32_t t=ir_token(h);if(!t)return IRS_DISCONNECTED;
    return dm_ir_start(t,*config)?RES_OK:IRS_NOT_READY;
}
HLE_FORCE("_ZN2nn8irsensor28GetTeraPluginProcessorStatesEPNS0_24TeraPluginProcessorStateEPiiljiRKNS0_14IrCameraHandleE", "actual Tera records, newest first, filtered by sample and prefix", Result,
          h_irs_Tera, dm_ir_sample *out,int *total,int capacity,int64_t since,uint32_t prefix,int bits,const uint32_t *h) {
    if(!total)return IRS_INVALID_CONFIG;*total=0;
    if(!h || *h>8)return IRS_INVALID_HANDLE;
    if(!out || capacity<1 || bits<0 || bits>32)return IRS_INVALID_CONFIG;
    uint32_t t=ir_token(h);if(!t)return IRS_DISCONNECTED;
    if(capacity>DM_IR_HISTORY)capacity=DM_IR_HISTORY;
    int n=dm_ir_samples(t,out,capacity,since,prefix,(unsigned)bits);
    if(n<0)return IRS_NOT_READY;
    *total=n;return RES_OK;
}
