// Nintendo Switch 2 controllers (Pro Controller 2, Joy-Con 2) over Bluetooth LE, shared by the Mac and iOS front ends as haptics_apple.m is: the CoreBluetooth transport
// (pad_switch2_apple.m) turns each controller's reports into a pad, and the front end gives a pad a player slot through dm_switch2_front. switch2_proto.h is the protocol.
//
// Off unless DM_SW2=1 (the "Switch 2 controllers" setting): with it off no Bluetooth client is created, so no permission prompt appears. The app's Info.plist needs
// NSBluetoothAlwaysUsageDescription (dm/mac/pack_app.py writes it); without it macOS ends the process at the first scan, so this stays off without it.
//
// Pairing happens in the game: hold Sync on a controller until its player lights sweep. On the Mac the host then bonds it to this Mac (switch2_proto.h, Bonding), and from then on
// a press of any button wakes it toward this Mac and it connects without Sync. A controller woken for another host (a nearby Switch 2) is left alone and nothing is written to it.
// Where this host's address cannot be known (iOS) a controller in pairing mode is used without bonding, and needs Sync again next time.
// The feedback is the controller's player LEDs and a log line.
//
// A pad is one player: a Pro Controller 2, a left and a right Joy-Con 2 together, or one Joy-Con 2 held sideways. Two Joy-Cons that connect pair up; holding SL and SR on one of a
// pair for three seconds makes it a player of its own, and holding L on a left one alone and R on a right one alone together for three seconds pairs them (switch2_proto.h,
// s2_gesture). Each Joy-Con also reports its own buttons, stick and sensor to the npad layer (dm_joy_attach, dm_joy_set, dm_motion_set_joy), which shows the game a pair as one
// JoyDual npad or two single ones as it asks; a game that supports no Joy-Con style reads the pad as a Pro Controller. Motion comes from the Pro Controller 2's
// sensor, the right Joy-Con's of a pair (DM_SW2_MOTION_SIDE=L for the left) or the single Joy-Con's, as the game's six-axis sensor of that player (dm_motion_set_hid).
// DM_SW2_HOST=aa:bb:cc:dd:ee:ff names this Mac's Bluetooth address when it cannot be read; DM_SW2_VERBOSE=1 logs the first report of each second; DM_SW2_MAP=a,b,c,d,e,f and
// DM_SW2_GYRO_DPS=<degrees per second per count> adjust the motion axes and scale (switch2_proto.h s2_motion). On a Pro Controller 2, pairing, buttons, sticks and Home are checked on hardware; its motion map and scale are not measured.
#pragma once
#import "switch2_ops_apple.h"   // S2CalOutcome, NSString
#include "switch2_proto.h"
#include "input_map.h"
#include "hle_haptics.h"

typedef struct s2_pad { s2_pad_state st; char name[48]; struct s2_pad *next; } s2_pad;

// The front end's side. All calls come on the main queue.
typedef struct {
    int (*attach)(s2_pad *p);    // a new pad: take it a player slot (player() then names it). 1: kept, with a player or waiting for its first button press (DM_PAD_PRESS_TO_JOIN:
                                 // player() is -1 until read() gives it one); 0: no free player, and the controller is let go
    void (*detach)(s2_pad *p);   // the pad's last controller went: it is already off the list and is freed after the call
    void (*read)(s2_pad *p);     // the pad's state changed
    int (*player)(s2_pad *p);    // 0-based player, -1 without one
    int (*blocked)(void);        // the game takes no controller input now (focus lost, the Home quit prompt open); NULL: never
    const pad_map *padmap;       // optional DM_PAD_MAP (input_map.h): resolves GL / GR on separate Joy-Con device states (dm_joy_set); NULL leaves them unassigned
} dm_switch2_front;

int dm_switch2_start(const dm_switch2_front *front);   // 1: started; 0: off (DM_SW2 is not 1, or the Info.plist has no Bluetooth usage description)
void dm_switch2_active(int on);                         // focus lost (0): the sensors stop driving the game's; back (1): they continue
s2_pad *dm_switch2_pads(void);                          // the pads, a list through next
// Rumble: the sink for a player whose pad is a Switch 2 controller (dm_haptics_apple_set_sink(player, dm_switch2_rumble)). The game's two full-key motors, left and right, reach the
// pad's controllers as s2_rumble_pick says: every value the game sets plays once, in its own 5 ms sample (switch2_proto.h, Rumble timing), three to a packet every 15 ms while they
// buzz, then a few packets of silence (a write without response can be lost).
void dm_switch2_rumble(const dm_haptic_state *state);

// The stick tester's side (the Controller panel): what the controllers' sessions hold and the one write they allow. All calls come on the main queue.
typedef struct {
    uint32_t id;              // this connection's id: a reconnect gets a new one
    uint16_t pid;             // S2_PID_PRO, S2_PID_JOYCON_L, S2_PID_JOYCON_R
    const char *kind;         // "Pro Controller 2", "Joy-Con 2 (L)", "Joy-Con 2 (R)"
    char serial[15];
    int player;               // 0-based, -1 without one
    s2_cal cal[2];            // what the game uses now: the user calibration, else the factory one
    s2_cal factory[2];        // the factory blocks; a copy of cal[i] when the factory block did not read
    uint16_t stick[2][2];     // the latest raw 12-bit x, y of each stick (index 1 only on a Pro Controller 2)
    uint32_t clock_ms;        // the controller's clock at that report (the s2_clock milliseconds the session already keeps)
    int saving;               // a save on it is running
    char firmware[40];        // "2.1.4 (DSP 0.2.3)", empty until it is read after the handshake
    int has_colour; uint8_t colour[4][3];   // body, buttons, highlight, grip (S2_COLOUR_*), red green blue, from the identity block
    uint16_t battery_mv;      // the latest report's battery voltage
    int battery_level;        // about 0..100 from the controller's own thresholds (s2_battery_level, inferred), -1 unknown
    int charging;             // the report's charge status is not 0 (on a cable)
    int pairings, paired_here;   // the hosts in its pairing table (-1 unknown) and whether this one is among them
} dm_sw2_info;
int dm_switch2_on(void);                                   // dm_switch2_start returned 1
int dm_switch2_controllers(dm_sw2_info *out, int max);     // connected controllers whose handshake finished, oldest connection first, at most max; returns the count
// The tester's hooks (one observer; NULL blocks remove it): changed = a controller came, went, finished its handshake or a save began or ended; report = a new input report of controller id
void dm_switch2_observe(void (^changed)(void), void (^report)(uint32_t id));
// cal as controller id's user calibration of slot (s2op_save_user_cal with s2op_backup_dir()). Refused at once (S2CalNoBackup, nil path, a log line) for a slot the controller has no stick in (1 only on a Pro Controller 2), an unknown id, a save already running on it,
// or an invalid cal. After any other outcome the session re-reads that slot's calibration (user, else factory) into the pad the game reads before done runs. done on the main queue, after this returns
void dm_switch2_save(uint32_t id, int slot, s2_cal cal, void (^done)(S2CalOutcome outcome, NSString *backupPath));
int dm_switch2_saving(void);                               // some save is running (the quit wait)
// The dead zone the game applies to stick slot of controller id, set on this host: a share of the stick's travel, held to S2_DEAD_SET_MIN..S2_DEAD_SET_MAX; 0 goes back to the
// stick's own. Kept in this app's defaults under the controller's serial and the stick (the controller refuses writes to its own), so it holds at each connect. Ignored for an
// unknown id or a slot the controller has no stick in
void dm_switch2_set_dead_zone(uint32_t id, int slot, float share);
// Actions on controller id, ignored for an unknown id and refused (a log line) while a save runs on it: identify flashes its player lights and plays the console's search tone for
// four seconds; rumble_test plays a buzz of about a second; power_off turns it off (it disconnects; a button press wakes it)
void dm_switch2_identify(uint32_t id);
void dm_switch2_rumble_test(uint32_t id);
void dm_switch2_power_off(uint32_t id);
