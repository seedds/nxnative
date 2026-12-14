// Core Haptics adapts the game's bands; it cannot reproduce the Switch's exact waveforms.
// All engines and players belong to one serial queue. Guest threads enqueue ordered snapshots only.
#import "haptics_apple.h"
#import <CoreHaptics/CoreHaptics.h>
#import <TargetConditionals.h>
#if TARGET_OS_IPHONE
#import <UIKit/UIKit.h>
#import <AVFAudio/AVFAudio.h>
#else
#import <AppKit/AppKit.h>
#import <GameController/GCSyntheticDeviceKeys.h>
#import <IOKit/IOKitLib.h>
#import <IOKit/hid/IOHIDDevice.h>
#include "pad_jc1.h"
#endif
#include <math.h>
#include <pthread.h>
#include <time.h>

// The session's end (hle_dormant.c, dm.h): this file does not include dm.h, which declares now_ns as the host's, and a test builds it alone
int dm_dormant(void);   // from the start of the end, every callback into this image returns at once
void dm_end_on(int stage, const char *what, void (*fn)(void));
enum { END_STOP = 0 };   // DM_END_STOP

@interface DmRumbleChannel : NSObject
@property(nonatomic) CHHapticEngine *engine;
@property(nonatomic) id<CHHapticPatternPlayer> pattern;
@property(nonatomic, copy) CHHapticEngine *(^createEngine)(NSError **);
@property(nonatomic, copy) NSString *target;
@property(nonatomic, copy) void (^fallback)(NSTimeInterval);
@property(nonatomic) int player;
@property(nonatomic) int motor;   // the game's motor it plays (0 left, 1 right), or -1 for both mixed
@property(nonatomic, copy) void (^merge)(void);   // replaces a split route by one engine for both motors
@property(nonatomic) uint64_t generation;
@property(nonatomic) uint64_t silenceGeneration;
@property(nonatomic) NSTimeInterval retryAfter;
@property(nonatomic) unsigned failures;
@property(nonatomic) BOOL simple;   // the engine's server offers no advanced players: plain players play the effect in pulses
@property(nonatomic) id<CHHapticPatternPlayer> previous;   // the pulse before the scheduled one, still playing
@property(nonatomic) NSTimeInterval pulseEnd;   // engine time at which the last scheduled pulse ends
@property(nonatomic) dm_haptic_level level;   // the level the next pulse starts at
- (void)apply:(dm_haptic_level)level;
- (void)stop;
- (NSTimeInterval)silence;
- (void)close;
@end

static dispatch_queue_t queue;
static NSMutableArray<DmRumbleChannel *> *channels[DM_PLAYERS];
static GCController *controllers[DM_PLAYERS];
#if TARGET_OS_IPHONE
static BOOL phoneSupported;
#endif
static float gain = 1;
static pthread_mutex_t routeLock = PTHREAD_MUTEX_INITIALIZER;
static unsigned errors;
static uint64_t now_ns(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * NSEC_PER_SEC + (uint64_t)t.tv_nsec;
}
static NSTimeInterval now(void) { return (double)now_ns() / 1e9; }
// A plain player cannot loop, and one stopped in the middle of an event leaves an Xbox controller's motors running at its level after the engine and the
// process are gone (gamecontrollerd, macOS 27.0.1; only power-cycling the controller stopped them). So plain players play pulses that end on their own:
// each one PULSE long, the next scheduled where the last ends while the effect lasts; a stop silences them and waits for the last one to end
#define PULSE 0.5
#define PULSE_LEAD 0.15   // the next pulse is made this long before the last one ends
static CHHapticPattern *simple_pattern(dm_haptic_level level, NSError **error) {
    CHHapticEvent *event = [[CHHapticEvent alloc] initWithEventType:CHHapticEventTypeHapticContinuous parameters:@[
        [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticIntensity value:1],
        [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticSharpness value:0.5]
    ] relativeTime:0 duration:PULSE];
    // The level is the pattern's own initial control: a plain player has no mute to hide its first instant at full intensity
    return [[CHHapticPattern alloc] initWithEvents:@[event] parameters:@[
        [[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticIntensityControl value:level.intensity relativeTime:0],
        [[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticSharpnessControl value:level.sharpness - 0.5f relativeTime:0]
    ] error:error];
}
// DM_RUMBLE_MIN (0 to 0.9, default 0): controller levels below it stay silent and the rest is stretched over the full range. On a Joy-Con's
// resonant actuator a game's quiet texture is felt as texture; on rotating motors it is rumble that never lets up (Mario Kart 8 Deluxe holds its
// low band at 0.1-0.4 all race long: 0.45 leaves crashes and drifts). The mapping stays linear by default: the opposite need, low levels that
// rotating motors do not render at all (Breath of the Wild's charged attack on an Xbox controller), is open (docs/reference/services.md)
static float rumble_min;
// DM_RUMBLE_GAIN (0 to RUMBLE_GAIN_MAX, default 1) scales the game's amplitudes before each route clamps to [0, 1] (controller_level or
// dm_haptics_level). A game written for the Switch 2's actuators authors quiet, short effects: Ocarina of Time's hits and swings are 0.02-0.07 over
// about 60 ms and its charged spin attack 0.23, which a genuine Switch Pro Controller on its rumble report renders 2-3 times too weak at 3 and right
// at 12 (issue #2148). 16 leaves a third more than that for weaker controllers or quieter games. dm/games/settings.tsv's slider stops at the same value (test_launcher_settings)
#define RUMBLE_GAIN_MAX 16.0f
static float rumble_gain(const char *e, float current) {
    if (!e) return current;
    float v = strtof(e, NULL);
    return isfinite(v) ? fmaxf(0, fminf(RUMBLE_GAIN_MAX, v)) : current;
}
static float controller_level(float x) {
    x = isfinite(x) ? fmaxf(0, fminf(1, x)) : 0;
    return x <= rumble_min ? 0 : (x - rumble_min) / (1 - rumble_min);
}
static void report(NSError *e, NSString *target, const char *stage) {
    if (++errors <= 8 || errors % 64 == 0) {
        fprintf(stderr, "[RED] haptics: %s %s: %s (%s %ld)\n", target.UTF8String, stage,
                e.localizedDescription.UTF8String ?: "engine unavailable", e.domain.UTF8String ?: "no error", (long)e.code);
        NSError *underlying = e.userInfo[NSUnderlyingErrorKey];
        if (underlying) fprintf(stderr, "[RED] haptics: underlying %s %ld: %s\n", underlying.domain.UTF8String,
                                (long)underlying.code, underlying.userInfo[NSDebugDescriptionErrorKey] ?
                                [underlying.userInfo[NSDebugDescriptionErrorKey] UTF8String] : underlying.localizedDescription.UTF8String);
    }
}

@implementation DmRumbleChannel
// Core Haptics raises an NSException, not an NSError, when a player call reaches an engine that is not running ("-[CHHapticEngine(CHHapticEngineInternal)
// checkEngineRunning:]: self.running"), and it offers no running state to ask first: the engine stops on its own at any time (an audio interruption,
// the haptics helper's exit) while its stopped handler is only queued here, and a stop is asynchronous. So every entry into a channel (apply:, stop,
// the queued renewals and stops) runs its Core Haptics calls through guarded:work:, and a raise drops the engine as a failed one. Uncaught, it ended
// Mario Kart World on an iPhone (2026-11-07); which call raised there is not known. The host is ARC without -fobjc-arc-exceptions, so a raise leaks
// what ARC held in the frames it unwinds: the player whose call raised (and so perhaps its dead engine) and the parameters sent to it, once per engine
// failure (t_haptics_apple under leaks: about 300 bytes a raise, none with the flag). The flag would cover the whole host, or need a per-file rule in
// both the Makefile and the iOS project; not worth it for this
- (void)guarded:(const char *)stage work:(void (^)(void))work {
    @try { work(); }
    @catch (NSException *x) { [self stoppedEngine:x stage:stage]; }
}
// Like a failed start (failed:), except that neither the engine nor its players are called again: a stop sends the players zero, which raises once more.
// Nothing plays from an engine that is not running. The next effect makes a new engine after the backoff
- (void)stoppedEngine:(NSException *)x stage:(const char *)stage {
    if (++errors <= 8 || errors % 64 == 0)
        fprintf(stderr, "[RED] haptics: %s %s on a stopped engine (%s: %s)\n", self.target.UTF8String, stage,
                x.name.UTF8String ?: "exception", x.reason.UTF8String ?: "no reason");
    self.generation++; self.silenceGeneration++;   // its renewals, idle release and callbacks are stale
    self.engine.stoppedHandler = ^(CHHapticEngineStoppedReason reason) { (void)reason; }; self.engine.resetHandler = ^{};
    self.engine = nil; self.pattern = nil; self.previous = nil; self.level = (dm_haptic_level){0, 0};
    self.failures = MIN(self.failures + 1, 4u);
    self.retryAfter = now() + (1u << (self.failures - 1));
    dm_haptics_clear(self.player);
}
- (void)stop { [self guarded:"stop" work:^{ [self halt]; }]; }
// stop's work, for callers already inside guarded:work:
- (void)halt {
    self.generation++; self.silenceGeneration++;
    self.engine.stoppedHandler = ^(CHHapticEngineStoppedReason reason) { (void)reason; }; self.engine.resetHandler = ^{};
    if (self.simple) {
        // Never cut a pulse: silence the playing ones and stop the engine once the last has ended
        NSArray *zero = @[[[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticIntensityControl value:0 relativeTime:0]];
        [self.previous sendParameters:zero atTime:CHHapticTimeImmediate error:nil];
        [self.pattern sendParameters:zero atTime:CHHapticTimeImmediate error:nil];
        self.pattern = nil; self.previous = nil; self.level = (dm_haptic_level){0, 0};
        NSTimeInterval left = self.engine ? self.pulseEnd - self.engine.currentTime : 0;
        if (left > 0) {
            __weak DmRumbleChannel *weak = self; CHHapticEngine *engine = self.engine;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)((left + 0.05) * NSEC_PER_SEC)), queue, ^{
                DmRumbleChannel *c = weak; if (dm_dormant() || (c && c.engine == engine && c.pattern)) return;   // a new effect took the engine meanwhile
                @try { [engine stopWithCompletionHandler:nil]; }
                @catch (NSException *x) { if (c && c.engine == engine) [c stoppedEngine:x stage:"stop engine"]; }   // one no channel holds is gone anyway
            });
            return;
        }
    } else {
        [self.pattern stopAtTime:CHHapticTimeImmediate error:nil]; self.pattern = nil;
    }
    [self.engine stopWithCompletionHandler:nil];   // the engine stays: the next effect restarts it
}
// The next pulse at the current level, from where the last one ends, and the renewal of the one after while the effect lasts
- (BOOL)pulse:(NSError **)error {
    id<CHHapticPatternPlayer> next = [self.engine createPlayerWithPattern:simple_pattern(self.level, error) error:error];
    NSTimeInterval at = MAX(self.engine.currentTime, self.pulseEnd);
    if (!next || ![next startAtTime:at error:error]) return NO;
    self.previous = self.pattern; self.pattern = next; self.pulseEnd = at + PULSE;
    __weak DmRumbleChannel *weak = self; uint64_t generation = self.generation;
    NSTimeInterval wait = MAX(0, self.pulseEnd - PULSE_LEAD - self.engine.currentTime);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(wait * NSEC_PER_SEC)), queue, ^{
        DmRumbleChannel *c = weak;
        if (!c || c.generation != generation || c.pattern != next || c.level.intensity == 0 || dm_dormant()) return;   // stopped, replaced or silent
        [c guarded:"pulse" work:^{ NSError *e = nil; if (![c pulse:&e]) [c failed:e stage:"pulse"]; }];
    });
    return YES;
}
- (void)failed:(NSError *)error stage:(const char *)stage {   // inside guarded:work: (apply: or a renewal), which handles a raise from halt
    report(error, self.target, stage);
    [self halt]; self.engine = nil;   // A failed helper connection must not be reused for every later vibration.
    self.failures = MIN(self.failures + 1, 4u);
    self.retryAfter = now() + (1u << (self.failures - 1));
    dm_haptics_clear(self.player);
}
- (void)engineFailed:(NSError *)error stage:(const char *)stage {
    [self failed:error stage:stage];
    // A handle engine that cannot be made or started may fall back to the default locality.
    // Other failures, and Joy-Cons whose localities must stay separate, retry the same actuator.
    if (self.fallback) self.fallback(self.retryAfter);
}
- (BOOL)startEngine {
    NSError *error = nil;
    if (!self.engine) {
        self.engine = self.createEngine(&error);
        if (!self.engine) { [self engineFailed:error stage:"create engine"]; return NO; }
        self.engine.playsHapticsOnly = YES; self.engine.autoShutdownEnabled = NO;
    }
    __weak DmRumbleChannel *weak = self;
    uint64_t generation = ++self.generation;
    void (^reset)(void) = ^{
        dispatch_async(queue, ^{
            DmRumbleChannel *c = weak; if (!c || c.generation != generation || dm_dormant()) return;
            [c stop];
            dm_haptics_clear(c.player);   // queued effects from before an interruption cannot restart
        });
    };
    self.engine.stoppedHandler = ^(CHHapticEngineStoppedReason reason) { (void)reason; reset(); };
    self.engine.resetHandler = reset;
    // Startup can itself fail or reset the service: install handlers before contacting it.
    if (![self.engine startAndReturnError:&error]) { [self engineFailed:error stage:"start engine"]; return NO; }
    return YES;
}
- (void)apply:(dm_haptic_level)level { [self guarded:"apply" work:^{ [self applyLevel:level]; }]; }
- (void)applyLevel:(dm_haptic_level)level {
    if ([self.target hasPrefix:@"controller"]) level.intensity = controller_level(level.intensity);
    uint64_t silence = ++self.silenceGeneration;
    NSError *error = nil;
    self.level = level;
    if (!self.pattern) {
        if (level.intensity == 0) return;
        if (now() < self.retryAfter) {
            // Discard this effect, so an identical fresh send after the backoff is not deduplicated away.
            dm_haptics_clear(self.player); return;
        }
        if (![self startEngine]) return;
        if (!self.simple) {
            CHHapticEvent *event = [[CHHapticEvent alloc] initWithEventType:CHHapticEventTypeHapticContinuous parameters:@[
                [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticIntensity value:1],
                [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticSharpness value:0.5]
            ] relativeTime:0 duration:30];
            CHHapticPattern *pattern = [[CHHapticPattern alloc] initWithEvents:@[event] parameters:@[] error:&error];
            id<CHHapticAdvancedPatternPlayer> advanced = pattern ? [self.engine createAdvancedPlayerWithPattern:pattern error:&error] : nil;
            if (advanced) { advanced.loopEnabled = YES; advanced.isMuted = YES; self.pattern = advanced; }
            else if (pattern) {
                // Game controllers' haptic server (gamecontrollerd, macOS 27) reports no advanced players to CoreHaptics ("adv players: 0" in its log), and
                // creating one fails over XPC (NSCocoaErrorDomain 4097): the Xbox controllers never vibrated. The refusal also leaves that engine unusable
                // (a plain player or a restart on it fails with -4810), so plain players play from a new engine
                fprintf(stderr, "haptics: player %d %s has no advanced players (%s %ld): plain players\n", self.player + 1, self.target.UTF8String,
                        error.domain.UTF8String ?: "no error", (long)error.code);
                error = nil;
                [self halt]; self.engine = nil;
                // Without advanced players, the engines of the left and right handles override each other on an Xbox Wireless Controller instead of
                // adding up: with both playing, the handle motors were not felt, while one engine for both handles was. A route with no merge
                // (one engine, a DualSense's handles, or separate Joy-Cons) keeps its channels
                if (self.merge) { dm_haptics_clear(self.player); self.merge(); return; }
                self.simple = YES;
                if (![self startEngine]) return;
            }
        }
        if (self.simple) {
            self.pulseEnd = 0;
            if (![self pulse:&error]) { [self failed:error stage:"start pulse"]; return; }
        }
        if (!self.pattern) { [self failed:error stage:"create player"]; return; }
        if (!self.simple && ![self.pattern startAtTime:CHHapticTimeImmediate error:&error]) { [self failed:error stage:"start player"]; return; }
    } else if (self.simple && level.intensity > 0 && self.pulseEnd <= self.engine.currentTime) {
        if (![self pulse:&error]) { [self failed:error stage:"start pulse"]; return; }   // the pulses ran out while the effect was silent
    }
    // Controls live outside the loop: the loop boundary never replays an initial intensity.
    NSArray *parameters = @[
        [[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticIntensityControl value:level.intensity relativeTime:0],
        [[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticSharpnessControl value:level.sharpness - 0.5f relativeTime:0]
    ];
    [self.previous sendParameters:parameters atTime:CHHapticTimeImmediate error:nil];   // still playing until the scheduled pulse starts
    if (![self.pattern sendParameters:parameters atTime:CHHapticTimeImmediate error:&error]) {
        [self failed:error stage:"send parameters"]; return;
    }
    self.failures = 0;
    if (!self.simple) ((id<CHHapticAdvancedPatternPlayer>)self.pattern).isMuted = NO;
    if (level.intensity == 0) {
        // Reuse a warm player for nearby pulses, then release idle hardware. This never times out an active effect.
        __weak DmRumbleChannel *weak = self;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), queue, ^{
            DmRumbleChannel *c = weak; if (c && c.silenceGeneration == silence && !dm_dormant()) [c stop];
        });
    }
}
// The end of the session (haptics_end): silence now, and how long a plain player's pulse has still to run, so its engine is not stopped in the middle of one (PULSE)
- (NSTimeInterval)silence {
    __block NSTimeInterval left = 0;
    [self guarded:"end" work:^{
        if (self.simple && self.engine) left = MAX(0, self.pulseEnd - self.engine.currentTime);
        [self halt];
    }];
    return left;
}
// ... then the engine goes: stopped (halt left a plain player's running) and let go, with every block that could reach this channel again
- (void)close {
    CHHapticEngine *engine = self.engine;
    self.generation++; self.silenceGeneration++;
    self.engine = nil; self.pattern = nil; self.previous = nil; self.createEngine = nil; self.fallback = nil; self.merge = nil;
    if (self.simple) @try { [engine stopWithCompletionHandler:nil]; } @catch (NSException *x) { (void)x; }   // an engine that already stopped raises
}
@end

#if !TARGET_OS_IPHONE
// A DualShock 4, or a controller that presents itself as one (a GameSir Cyclone over Bluetooth: Sony 054C / 05C4, whose Core Haptics helper
// failed on every locality on macOS 27.0.1), is driven through its own effects report, as SDL's hidapi driver does: 0x11 over Bluetooth
// (78 bytes, CRC32 over 0xA2 and the first 74 bytes, rumble only, so the light bar is left alone), 0x05 over USB (32 bytes). Unlike the
// handle engines of a server without advanced players, the report keeps the strong (left) and weak (right) motor apart.
typedef struct { IOHIDDeviceRef dev; uint64_t id; BOOL bluetooth; uint8_t motor[2], sent[2]; } ds4_out;   // id: its registry entry
static ds4_out ds4[DM_PLAYERS];
static uint32_t ds4_crc(const uint8_t *p, size_t n) {
    uint32_t c = ~0u;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = c >> 1 ^ (0xEDB88320u & -(c & 1)); }
    return ~c;
}
static void ds4_send(int p) {
    ds4_out *o = &ds4[p]; uint8_t r[78] = {0}; size_t n;
    if (o->bluetooth) {
        r[0] = 0x11; r[1] = 0xC4; r[3] = 0x01; r[6] = o->motor[1]; r[7] = o->motor[0]; n = 78;
        uint8_t c[75] = {0xA2}; memcpy(c + 1, r, 74);
        uint32_t crc = ds4_crc(c, sizeof c); r[74] = crc; r[75] = crc >> 8; r[76] = crc >> 16; r[77] = crc >> 24;
    } else { r[0] = 0x05; r[1] = 0x01; r[4] = o->motor[1]; r[5] = o->motor[0]; n = 32; }
    IOReturn e = IOHIDDeviceSetReport(o->dev, kIOHIDReportTypeOutput, r[0], r, n);
    if (e != kIOReturnSuccess) { if (++errors <= 8 || errors % 64 == 0) fprintf(stderr, "[RED] haptics: DualShock 4 effects report: IOReturn 0x%x\n", e); return; }
    o->sent[0] = o->motor[0]; o->sent[1] = o->motor[1];
}
// As the emulators feed SDL: the strong motor follows the low band and the weak one the high band, mostly from the left and the right motor
// respectively, linearly. The combined level of the Core Haptics route (dm_haptics_level) would run both motors on either band.
static void erm_mix_f(const dm_haptic_state *s, float out[2]) {
    const dm_vibration *l = &s->motor[0], *r = &s->motor[1];
    out[0] = controller_level((0.85f * l->amplitude_low + 0.15f * r->amplitude_low) * gain);
    out[1] = controller_level((0.15f * l->amplitude_high + 0.85f * r->amplitude_high) * gain);
}
static void erm_mix(const dm_haptic_state *s, uint8_t out[2]) {
    float f[2]; erm_mix_f(s, f);
    out[0] = (uint8_t)lrintf(f[0] * 255);
    out[1] = (uint8_t)lrintf(f[1] * 255);
}
static void ds4_apply(dm_haptic_state s) {
    ds4_out *o = &ds4[s.player];
    if (!o->dev) return;
    erm_mix(&s, o->motor);
    if (o->motor[0] == o->sent[0] && o->motor[1] == o->sent[1]) return;
    ds4_send(s.player);
}
static void ds4_release(int p) {
    ds4_out *o = &ds4[p];
    if (o->dev) { o->motor[0] = o->motor[1] = 0; if (o->sent[0] || o->sent[1]) ds4_send(p); IOHIDDeviceClose(o->dev, kIOHIDOptionsTypeNone); CFRelease(o->dev); }
    *o = (ds4_out){0};
}
@interface DmDs4Channel : DmRumbleChannel   // one per motor; the route takes both motors' values at once (ds4_apply)
@end
@implementation DmDs4Channel
- (void)apply:(dm_haptic_level)level { (void)level; }
- (void)stop {
    ds4_out *o = &ds4[self.player];
    o->motor[self.motor] = 0;
    if (o->dev && (o->sent[0] || o->sent[1]) && !o->motor[0] && !o->motor[1]) ds4_send(self.player);
}
@end
// A Switch Pro Controller, or a controller that presents itself as one (Nintendo 057E / 2009: genuine Pro Controller, 8BitDo, GameSir Nova, XTRE041), is driven
// through its own HD rumble report 0x10 (pad_jc1.h), as SDL's hidapi driver and pad_jc1_mac.h / pad_hid_mac.h send it. Core Haptics without advanced players merges
// both handles onto one engine and collapses both frequency bands into one intensity and sharpness, and on Switch-mode clones gamecontrollerd's output stays silent
// (PR #2607, issue #2804, PR #2787). Output reports are padded to 49 bytes over Bluetooth (JC1_REPORT_LEN) and 64 bytes over USB, after subcommand 0x48 enables
// vibration on connect. Changes are paced to PRO_MIN_NS with peak-hold (jc1_rumble_hold) so 5 ms pulses are not dropped and Bluetooth is not flooded at 200 Hz, and
// an active level is refreshed every PRO_REFRESH_NS.
#define PRO_MIN_NS     15000000ull
#define PRO_REFRESH_NS 30000000ull
typedef struct {
    IOHIDDeviceRef dev;
    uint64_t id, gen, last, due;   // id: its registry entry; gen: cancels stale dispatch_after ticks; last/due: CLOCK_MONOTONIC ns
    size_t len;                    // 49 over Bluetooth (JC1_REPORT_LEN), 64 over USB
    jc1_rumble_hold hold;          // peak-hold across the pacing interval (pad_jc1.h)
    uint8_t sent[8], counter;
    BOOL armed, bluetooth;
} pro_out;
static pro_out pro[DM_PLAYERS];
static void pro_encode_side(const dm_vibration *v, uint8_t out[4]) {
    if (!jc1_vibration_on(v)) { memcpy(out, jc1_neutral_rumble, 4); return; }
    jc1_rumble_encode(v, out);
}
static void pro_want(const pro_out *o, dm_vibration out[2]) {
    for (int k = 0; k < 2; k++) out[k] = jc1_vibration_on(&o->hold.peak[k]) ? o->hold.peak[k] : o->hold.cur[k];
}
static BOOL pro_send(int p, const uint8_t data[8]) {
    pro_out *o = &pro[p]; uint8_t r[64] = {0};
    jc1_rumble_report(r, o->counter++, data, data + 4);
    IOReturn e = IOHIDDeviceSetReport(o->dev, kIOHIDReportTypeOutput, r[0], r, (CFIndex)o->len);
    o->last = now_ns();
    if (e != kIOReturnSuccess) { if (++errors <= 8 || errors % 64 == 0) fprintf(stderr, "[RED] haptics: Pro Controller rumble report: IOReturn 0x%x\n", e); return NO; }
    memcpy(o->sent, data, 8);
    return YES;
}
static void pro_step(int p);
static void pro_arm(int p, uint64_t t, uint64_t target) {
    pro_out *o = &pro[p];
    if (o->armed && o->due <= target) return;
    uint64_t gen = ++o->gen; o->armed = YES; o->due = target;
    int64_t wait = target > t ? (int64_t)(target - t) : 0;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, wait), queue, ^{
        if (pro[p].gen != gen) return;
        pro[p].armed = NO;
        pro_step(p);
    });
}
static void pro_step(int p) {
    pro_out *o = &pro[p];
    if (!o->dev) return;
    dm_vibration m[2]; uint8_t data[8];
    pro_want(o, m);
    pro_encode_side(&m[0], data); pro_encode_side(&m[1], data + 4);
    BOOL on = jc1_vibration_on(&m[0]) || jc1_vibration_on(&m[1]);
    BOOL dirty = memcmp(data, o->sent, 8) != 0;
    if (!on && !dirty) return;
    uint64_t t = now_ns(), need = dirty ? PRO_MIN_NS : PRO_REFRESH_NS;
    if (!o->last || t >= o->last + need) {
        BOOL ok = pro_send(p, data);
        t = o->last;
        o->hold.peak[0] = o->hold.peak[1] = (dm_vibration){0};
        if (!ok && !on) return;
        pro_want(o, m);
        pro_encode_side(&m[0], data); pro_encode_side(&m[1], data + 4);
        on = jc1_vibration_on(&m[0]) || jc1_vibration_on(&m[1]);
        dirty = memcmp(data, o->sent, 8) != 0;
        if (!on && !dirty) return;
        need = dirty ? PRO_MIN_NS : PRO_REFRESH_NS;
    }
    pro_arm(p, t, o->last + need);
}
static void pro_apply(dm_haptic_state s) {
    pro_out *o = &pro[s.player];
    if (!o->dev) return;
    dm_vibration m[2];
    for (int i = 0; i < 2; i++) {
        m[i] = s.motor[i];
        m[i].amplitude_low = controller_level(m[i].amplitude_low * gain);
        m[i].amplitude_high = controller_level(m[i].amplitude_high * gain);
    }
    jc1_rumble_set(&o->hold, m);
    pro_step(s.player);
}
static void pro_release(int p) {
    pro_out *o = &pro[p];
    uint64_t gen = o->gen + 1;
    o->gen = gen; o->armed = NO;
    if (o->dev) {
        if (memcmp(o->sent, jc1_neutral_rumble, 8)) pro_send(p, jc1_neutral_rumble);
        IOHIDDeviceClose(o->dev, kIOHIDOptionsTypeNone); CFRelease(o->dev);
    }
    *o = (pro_out){0};
    o->gen = gen;
}
@interface DmProChannel : DmRumbleChannel   // one per motor; the route takes both motors' values at once (pro_apply)
@end
@implementation DmProChannel
- (void)apply:(dm_haptic_level)level { (void)level; }
- (void)stop {
    pro_out *o = &pro[self.player];
    o->hold.cur[self.motor] = o->hold.peak[self.motor] = (dm_vibration){0};
    if (jc1_vibration_on(&o->hold.cur[0]) || jc1_vibration_on(&o->hold.cur[1]) ||
        jc1_vibration_on(&o->hold.peak[0]) || jc1_vibration_on(&o->hold.peak[1])) return;
    o->gen++; o->armed = NO;
    if (o->dev && memcmp(o->sent, jc1_neutral_rumble, 8)) pro_send(self.player, jc1_neutral_rumble);
}
@end
// Dual-ERM controllers that GameController exposes with no haptics localities ("localities none, 0 channels"), driven through HID output reports:
// - 8BitDo Ultimate 2 Wireless (2DC8:6012, firmware 1.03+): {0x05, low u8, high u8, 0, 0}, 20 ms peak-hold pacing, 50 ms active refresh, 3 zero stops over BLE.
// - Google Stadia Controller rev. A (18D1:9400, USB & BLE): {0x05, low u16le, high u16le}, 20 ms peak-hold pacing, no active refresh, 3 zero stops over BLE (1 over USB).
// - Amazon Luna Controller over Bluetooth LE (0171:0419): PID Set Effect {0x03, 0x0F, 0, 0, left 0-100, right 0-100, 0xFF, 0, 0xEB}. macOS writes third-party BLE
//   output reports as ATT Write Requests (blocking ~40-170 ms on firmware 305165720, or 30 s until timeout + forced disconnect on 305164020), so connect skips the
//   zero probe and a timeout disables the spec for the session.
// All use the same linear erm_mix_f (DM_RUMBLE_GAIN, DM_RUMBLE_MIN) as the DualShock 4 route and only attach when GameController reports zero localities.
// Output writes run on a per-output serial queue so a slow or timing-out BLE write never blocks dm.rumble, main-thread controller/focus changes, or other players.
static BOOL rumble_log;
enum { ERM_HID_U8_05, ERM_HID_U16_05, ERM_HID_PID_03 };
typedef struct {
    const char *name, *target, *log;   // vendorName substring, channel target, log description
    int vendor, pid;
    uint8_t fmt;                       // ERM_HID_* report encoding
    uint16_t max_val;                  // motor scale: 255, 65535 or 100
    uint64_t min_ns, refresh_ns;       // pacing interval (0 = paced by write completion); active refresh interval (0 = none)
    int bt_stops;                      // zero reports on a normal transition to silence over Bluetooth/BLE (1 over USB)
    BOOL probe;                        // YES: zero probe on connect to skip dead/unsupported entries; NO: skip probe (blocking BLE ATT writes)
    const char *timeout_hint;          // appended to the timeout diagnostic, or NULL
} erm_hid_spec;
static const erm_hid_spec erm_hid_specs[] = {
    {"8BitDo", "8BitDo report", "8BitDo output report 0x05", 0x2DC8, 0x6012, ERM_HID_U8_05, 255, 20000000ull, 50000000ull, 3, YES, NULL},
    {"Stadia", "Stadia report", "Stadia effects report 0x05", 0x18D1, 0x9400, ERM_HID_U16_05, 65535, 20000000ull, 0, 3, YES, NULL},
    {"Luna", "Luna report", "Luna output report 0x03", 0x0171, 0x0419, ERM_HID_PID_03, 100, 0, 0, 1, NO,
     " (Luna firmware 305164020 never answers; update it with the Luna Controller app)"},
};
typedef struct { uint8_t b[9]; size_t n; } erm_hid_pkt;
static erm_hid_pkt erm_hid_encode(const erm_hid_spec *spec, const uint16_t m[2]) {
    erm_hid_pkt p = {{0}, 5};
    if (spec->fmt == ERM_HID_PID_03) {
        const uint8_t l[9] = {0x03, 0x0F, 0, 0, (uint8_t)m[0], (uint8_t)m[1], 0xFF, 0x00, 0xEB};
        memcpy(p.b, l, sizeof l); p.n = sizeof l;
    } else if (spec->fmt == ERM_HID_U16_05) {
        p.b[0] = 0x05;
        p.b[1] = (uint8_t)(m[0] & 255); p.b[2] = (uint8_t)(m[0] >> 8);
        p.b[3] = (uint8_t)(m[1] & 255); p.b[4] = (uint8_t)(m[1] >> 8);
    } else {
        p.b[0] = 0x05; p.b[1] = (uint8_t)m[0]; p.b[2] = (uint8_t)m[1];
    }
    return p;
}
// Tracks active and retiring off-queue erm_hid writes so shutdown can wait up to 1 s for final stops without blocking on a timed-out device.
static dispatch_group_t erm_hid_grp(void) {
    static dispatch_group_t g;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ g = dispatch_group_create(); });
    return g;
}
@interface DmErmHidDev : NSObject {
@public
    IOHIDDeviceRef dev;
    dispatch_queue_t q;
    BOOL timedOut;   // q only: skips sending a second timing-out stop on release
}
- (void)close;
@end
@implementation DmErmHidDev
- (void)close { if (dev) { IOHIDDeviceClose(dev, kIOHIDOptionsTypeNone); CFRelease(dev); dev = NULL; } }
- (void)dealloc { [self close]; }
@end
typedef struct {
    DmErmHidDev *io;
    const erm_hid_spec *spec;
    uint64_t id, gen, last, due;   // id: its registry entry; gen: cancels stale dispatch_after ticks; last/due: CLOCK_MONOTONIC ns
    uint16_t cur[2], peak[2], sent[2];
    int stops;                     // zero reports still to send on a normal transition to silence
    BOOL armed, bluetooth, uncertain, guest_on, in_flight, in_flight_zero, dead, want_suspend_stop;
} erm_hid_out;
static erm_hid_out erm_hid[DM_PLAYERS];
static uint32_t erm_hid_timed_out;   // specs that timed out this session (queue only): avoids looping 30 s disconnects on reconnect
static void erm_hid_want(const erm_hid_out *o, uint16_t out[2]) {
    for (int i = 0; i < 2; i++) out[i] = o->peak[i] ? o->peak[i] : o->cur[i];
}
static void erm_hid_step(int p);
static void erm_hid_send(int p, const uint16_t m[2], const char *why);
static void erm_hid_done(int p, DmErmHidDev *io, const erm_hid_spec *spec, uint16_t m0, uint16_t m1, const char *why,
                         BOOL was_on, IOReturn e, uint64_t t0, uint64_t t1) {
    erm_hid_out *o = &erm_hid[p];
    BOOL current = o->io == io;
    BOOL now_on = m0 || m1;
    if (rumble_log && (now_on != was_on || !now_on || e != kIOReturnSuccess)) {
        dm_vibration gl = dm_haptics_actual(p, 0), gr = dm_haptics_actual(p, 1);
        fprintf(stderr, "rumble: player %d %s (%s) -> [%u, %u] guest L(%.3f,%.3f) R(%.3f,%.3f) err=0x%x (%.1f ms)\n",
                p + 1, spec->log, why, m0, m1, gl.amplitude_low, gl.amplitude_high, gr.amplitude_low, gr.amplitude_high, e, (double)(t1 - t0) / 1e6);
    }
    if (e == kIOReturnTimeout) {
        size_t idx = (size_t)(spec - erm_hid_specs);
        if (idx < 32) erm_hid_timed_out |= 1u << idx;
        fprintf(stderr, "[RED] haptics: player %d %s timed out: disabling for this session%s\n",
                p + 1, spec->log, spec->timeout_hint ?: "");
        if (current) {
            o->in_flight = NO; o->dead = YES; o->armed = NO; o->gen++; o->stops = 0; o->uncertain = NO;
            o->want_suspend_stop = NO; o->cur[0] = o->cur[1] = o->peak[0] = o->peak[1] = 0;
            [o->io close]; o->io = nil;
            [channels[p] removeAllObjects];
            dm_haptics_route(p, 0);
        }
        return;
    }
    if (!current) return;
    o->in_flight = NO;
    o->last = t1;
    if (e != kIOReturnSuccess) {
        o->uncertain = YES;   // a transport error does not prove the device ignored the report
        if (++errors <= 8 || errors % 64 == 0) fprintf(stderr, "[RED] haptics: %s: IOReturn 0x%x\n", spec->log, e);
        if (!now_on) { o->stops = 0; o->want_suspend_stop = NO; return; }
        dm_haptics_clear(p);   // failed nonzero write: clear guest state so a later identical command is not deduplicated away
        if (!o->want_suspend_stop) return;
    } else {
        o->sent[0] = m0; o->sent[1] = m1; o->uncertain = NO;
        if (now_on) o->stops = o->bluetooth ? spec->bt_stops : 1;
        else if (o->stops > 0) o->stops--;
    }
    if (o->want_suspend_stop) {
        o->want_suspend_stop = NO;
        if (!o->cur[0] && !o->cur[1] && !o->peak[0] && !o->peak[1] && (o->uncertain || o->sent[0] || o->sent[1])) {
            const uint16_t z[2] = {0, 0};
            erm_hid_send(p, z, "suspend");
            return;
        }
    }
    erm_hid_step(p);
}
static void erm_hid_send(int p, const uint16_t m[2], const char *why) {
    erm_hid_out *o = &erm_hid[p];
    DmErmHidDev *io = o->io;
    const erm_hid_spec *spec = o->spec;
    erm_hid_pkt pkt = erm_hid_encode(spec, m);
    uint16_t m0 = m[0], m1 = m[1];
    BOOL was_on = o->sent[0] || o->sent[1];
    o->in_flight = YES;
    o->in_flight_zero = !m0 && !m1;
    o->peak[0] = o->peak[1] = 0;
    dispatch_group_t grp = erm_hid_grp();
    dispatch_group_enter(grp);
    dispatch_async(io->q, ^{
        uint64_t t0 = now_ns();
        IOReturn e = io->timedOut ? kIOReturnTimeout : IOHIDDeviceSetReport(io->dev, kIOHIDReportTypeOutput, pkt.b[0], pkt.b, (CFIndex)pkt.n);
        uint64_t t1 = now_ns();
        if (e == kIOReturnTimeout) io->timedOut = YES;
        dispatch_async(queue, ^{
            erm_hid_done(p, io, spec, m0, m1, why, was_on, e, t0, t1);
            dispatch_group_leave(grp);
        });
    });
}
static void erm_hid_arm(int p, uint64_t t, uint64_t target) {
    erm_hid_out *o = &erm_hid[p];
    if (o->armed && o->due <= target) return;
    uint64_t gen = ++o->gen; o->armed = YES; o->due = target;
    int64_t wait = target > t ? (int64_t)(target - t) : 0;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, wait), queue, ^{
        if (erm_hid[p].gen != gen) return;
        erm_hid[p].armed = NO;
        erm_hid_step(p);
    });
}
static void erm_hid_step(int p) {
    erm_hid_out *o = &erm_hid[p];
    if (!o->io || o->dead || o->in_flight) return;
    uint16_t m[2];
    erm_hid_want(o, m);
    BOOL on = m[0] || m[1];
    BOOL dirty = o->uncertain || m[0] != o->sent[0] || m[1] != o->sent[1];
    BOOL stopping = !on && (dirty || o->stops > 0);
    BOOL refresh = on && o->spec->refresh_ns > 0;
    if (!dirty && !stopping && !refresh) return;
    uint64_t t = now_ns(), need = (dirty || stopping) ? o->spec->min_ns : o->spec->refresh_ns;
    if (!o->last || !need || t >= o->last + need) {
        erm_hid_send(p, m, on ? (dirty ? "send" : "refresh") : "stop");
        return;
    }
    erm_hid_arm(p, t, o->last + need);
}
static void erm_hid_apply(dm_haptic_state s) {
    erm_hid_out *o = &erm_hid[s.player];
    if (!o->io || o->dead) return;
    float f[2];
    erm_mix_f(&s, f);
    float scale = (float)o->spec->max_val;
    uint16_t m[2] = {(uint16_t)lrintf(f[0] * scale), (uint16_t)lrintf(f[1] * scale)};
    BOOL on = m[0] || m[1];
    if (rumble_log && on != o->guest_on) {
        fprintf(stderr, "rumble: player %d %s guest -> %s L(%.3f,%.3f) R(%.3f,%.3f) out=[%u,%u]\n",
                s.player + 1, o->spec->log, on ? "on" : "off",
                s.motor[0].amplitude_low, s.motor[0].amplitude_high,
                s.motor[1].amplitude_low, s.motor[1].amplitude_high, m[0], m[1]);
    }
    o->guest_on = on;
    for (int i = 0; i < 2; i++) {
        o->cur[i] = m[i];
        if (m[i] > o->peak[i]) o->peak[i] = m[i];
    }
    erm_hid_step(s.player);
}
static void erm_hid_release(int p) {
    erm_hid_out *o = &erm_hid[p];
    uint64_t gen = o->gen + 1;
    o->gen = gen; o->armed = NO;
    DmErmHidDev *io = o->io;
    const erm_hid_spec *spec = o->spec;
    BOOL in_flight = o->in_flight;
    BOOL need_stop = io && !o->dead && ((in_flight && !o->in_flight_zero) || (!in_flight && (o->uncertain || o->sent[0] || o->sent[1])));
    *o = (erm_hid_out){0};
    o->gen = gen;
    if (!io) return;
    if (need_stop || in_flight) {
        dispatch_group_t grp = erm_hid_grp();
        dispatch_group_enter(grp);
        dispatch_async(io->q, ^{
            if (need_stop && !io->timedOut) {
                const uint16_t z[2] = {0, 0};
                erm_hid_pkt pkt = erm_hid_encode(spec, z);
                IOReturn e = IOHIDDeviceSetReport(io->dev, kIOHIDReportTypeOutput, pkt.b[0], pkt.b, (CFIndex)pkt.n);
                if (e == kIOReturnTimeout) io->timedOut = YES;
            }
            [io close];
            dispatch_group_leave(grp);
        });
    } else {
        [io close];
    }
}
@interface DmErmHidChannel : DmRumbleChannel   // one per motor; the route takes both motors' values at once (erm_hid_apply)
@end
@implementation DmErmHidChannel
- (void)apply:(dm_haptic_level)level { (void)level; }
- (void)stop {
    erm_hid_out *o = &erm_hid[self.player];
    o->cur[self.motor] = o->peak[self.motor] = 0;
    if (o->cur[0] || o->cur[1] || o->peak[0] || o->peak[1]) return;
    int prev_stops = o->stops;
    o->gen++; o->armed = NO; o->stops = 0; o->guest_on = NO;
    if (o->io && !o->dead) {
        // Explicit stop silences any active/uncertain state immediately, and on an idle unacknowledged Bluetooth/BLE link sends a safety zero
        // (unless apply(idle) just sent one inside the same suspend) in case an earlier BLE stop was lost.
        BOOL ble_idle_safety = o->bluetooth && o->spec->bt_stops > 1 && !prev_stops && o->last && now_ns() >= o->last + o->spec->min_ns;
        if (o->in_flight) {
            o->want_suspend_stop = YES;
        } else if (o->uncertain || o->sent[0] || o->sent[1] || ble_idle_safety) {
            const uint16_t z[2] = {0, 0};
            erm_hid_send(self.player, z, "suspend");
        }
    }
}
@end
// The first non-synthetic HID device of the vendor, with one of the products, that no other player drives (ds4[] / pro[]: taken), opened for player p. The registry
// is asked at each connect: an IOHIDManager that is never scheduled keeps the devices of the moment its matching was set, so a controller turned on later found none
// and stayed on Core Haptics, and one that came back got its dead device. A scheduled one would depend on its arrival callback running before GameController's connect;
// the registry has the device by then. accept may refuse an opened device (it is then closed and the next one tried)
static IOHIDDeviceRef hid_take(int vendor, const int *pids, int npids, BOOL (^taken)(uint64_t id), BOOL (^accept)(IOHIDDeviceRef dev), uint64_t *taken_id) {
    CFMutableDictionaryRef match = IOServiceMatching(kIOHIDDeviceKey); io_iterator_t it = 0;
    if (!match) return NULL;
    CFDictionarySetValue(match, CFSTR(kIOHIDVendorIDKey), (__bridge CFNumberRef)@(vendor));
    if (IOServiceGetMatchingServices(kIOMainPortDefault, match, &it) != KERN_SUCCESS) return NULL;   // takes match
    IOHIDDeviceRef found = NULL;
    for (io_service_t s; !found && (s = IOIteratorNext(it)); IOObjectRelease(s)) {
        uint64_t id = 0;   // GameController does not name a controller's HID device: two connecting together may get each other's
        if (IORegistryEntryGetRegistryEntryID(s, &id) != KERN_SUCCESS || taken(id)) continue;
        IOHIDDeviceRef dev = IOHIDDeviceCreate(kCFAllocatorDefault, s);
        if (!dev) continue;
        BOOL synthetic = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue;
        int pid = [(__bridge NSNumber *)IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDProductIDKey)) intValue]; BOOL want = NO;
        for (int i = 0; i < npids; i++) want |= pid == pids[i];
        if (!synthetic && want && IOHIDDeviceOpen(dev, kIOHIDOptionsTypeNone) == kIOReturnSuccess) {
            if (!accept || accept(dev)) { found = dev; *taken_id = id; continue; }
            IOHIDDeviceClose(dev, kIOHIDOptionsTypeNone);
        }
        CFRelease(dev);
    }
    IOObjectRelease(it);
    return found;
}
// Only a controller GameController calls a Pro Controller, and only while a live non-synthetic 057E:2009 HID device accepts subcommand 0x48 (enable vibration):
// after a long Bluetooth disconnect IOKit can keep a second entry of the pad whose output fails (MACH_SEND_INVALID_DEST, #2237), so this picks the live one
static BOOL pro_route(int p, GCController *controller) {
    if (![controller.productCategory isEqualToString:@"Switch Pro Controller"]) return NO;
    static const int pids[] = {0x2009};
    uint64_t id = 0;
    IOHIDDeviceRef dev = hid_take(0x057E, pids, 1, ^BOOL(uint64_t i) { for (int q = 0; q < DM_PLAYERS; q++) if (q != p && pro[q].dev && pro[q].id == i) return YES; return NO; },
                                  ^BOOL(IOHIDDeviceRef d) {
                                      BOOL bt = [(__bridge NSString *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDTransportKey)) isEqualToString:@"Bluetooth"];
                                      uint8_t r[64] = {0}, on = 1;
                                      jc1_output_report(r, 0, JC1_SUB_VIBRATION, &on, 1);
                                      return IOHIDDeviceSetReport(d, kIOHIDReportTypeOutput, r[0], r, (CFIndex)(bt ? JC1_REPORT_LEN : 64)) == kIOReturnSuccess;
                                  }, &id);
    if (!dev) return NO;
    pro_out *o = &pro[p];
    o->dev = dev; o->id = id; o->gen++; o->counter = 1;
    o->bluetooth = [(__bridge NSString *)IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey)) isEqualToString:@"Bluetooth"];
    o->len = o->bluetooth ? JC1_REPORT_LEN : 64;
    memcpy(o->sent, jc1_neutral_rumble, 8);
    for (int m = 0; m < 2; m++) { DmProChannel *c = [DmProChannel new]; c.player = p; c.motor = m; c.target = @"Pro Controller report"; [channels[p] addObject:c]; }
    fprintf(stderr, "haptics: player %d controller %s, rumble through the Pro Controller rumble report (%s)\n", p + 1, controller.vendorName.UTF8String ?: "unknown",
            [(__bridge NSString *)IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey)) UTF8String] ?: "unknown transport");
    return YES;
}
// The first free DualShock 4 device, opened for player p
static BOOL ds4_take(int p) {
    static const int pids[] = {0x05C4, 0x09CC, 0x0BA0};   // DualShock 4 v1, v2, the USB wireless adapter
    uint64_t id = 0;
    IOHIDDeviceRef dev = hid_take(0x054C, pids, 3, ^BOOL(uint64_t i) { for (int q = 0; q < DM_PLAYERS; q++) if (q != p && ds4[q].dev && ds4[q].id == i) return YES; return NO; }, nil, &id);
    if (!dev) return NO;
    ds4[p].dev = dev; ds4[p].id = id;
    ds4[p].bluetooth = [(__bridge NSString *)IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey)) isEqualToString:@"Bluetooth"];
    return YES;
}
// Only a controller GameController calls a DualShock 4, and only while such a HID device is free
static BOOL ds4_route(int p, GCController *controller) {
    if (![controller.productCategory isEqualToString:GCProductCategoryDualShock4] || !ds4_take(p)) return NO;
    for (int m = 0; m < 2; m++) { DmDs4Channel *c = [DmDs4Channel new]; c.player = p; c.motor = m; c.target = @"DualShock 4 report"; [channels[p] addObject:c]; }
    fprintf(stderr, "haptics: player %d controller %s, rumble through the DualShock 4 effects report (%s, product 0x%04x)\n", p + 1, controller.vendorName.UTF8String ?: "unknown",
            ds4[p].bluetooth ? "Bluetooth" : "USB", [(__bridge NSNumber *)IOHIDDeviceGetProperty(ds4[p].dev, CFSTR(kIOHIDProductIDKey)) intValue]);
    return YES;
}
// Only a controller with no haptics of its own whose name matches a known dual-ERM HID controller, while a free live non-synthetic
// gamepad/joystick HID device of its vendor/product is available. Specs with probe=YES send a zero report on connect to skip dead Bluetooth
// entries (#2237) and unsupported firmware; specs with probe=NO (Luna BLE ATT Write Requests) skip the probe so old firmware cannot block connect for 30 s.
static BOOL erm_hid_route(int p, GCController *controller) {
    if (!controller.vendorName || controller.haptics.supportedLocalities.count) return NO;
    const erm_hid_spec *spec = NULL;
    size_t spec_idx = 0;
    for (size_t k = 0; k < sizeof erm_hid_specs / sizeof erm_hid_specs[0]; k++) {
        if ([controller.vendorName rangeOfString:@(erm_hid_specs[k].name) options:NSCaseInsensitiveSearch].location != NSNotFound) {
            spec = &erm_hid_specs[k]; spec_idx = k; break;
        }
    }
    if (!spec || (spec_idx < 32 && (erm_hid_timed_out & (1u << spec_idx)))) return NO;
    uint64_t id = 0;
    IOHIDDeviceRef dev = hid_take(spec->vendor, &spec->pid, 1,
                                  ^BOOL(uint64_t i) { for (int q = 0; q < DM_PLAYERS; q++) if (q != p && erm_hid[q].io && erm_hid[q].id == i) return YES; return NO; },
                                  ^BOOL(IOHIDDeviceRef d) {
                                      int page = [(__bridge NSNumber *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDPrimaryUsagePageKey)) intValue];
                                      int usage = [(__bridge NSNumber *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDPrimaryUsageKey)) intValue];
                                      if (page != 1 || (usage != 4 && usage != 5)) return NO;
                                      if (!spec->probe) return YES;
                                      const uint16_t z[2] = {0, 0};
                                      erm_hid_pkt pkt = erm_hid_encode(spec, z);
                                      return IOHIDDeviceSetReport(d, kIOHIDReportTypeOutput, pkt.b[0], pkt.b, (CFIndex)pkt.n) == kIOReturnSuccess;
                                  }, &id);
    if (!dev) return NO;
    NSString *tr = (__bridge NSString *)IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey));
    DmErmHidDev *io = [DmErmHidDev new];
    io->dev = dev;
    io->q = dispatch_queue_create("dm.rumble.hid", DISPATCH_QUEUE_SERIAL);
    erm_hid_out *o = &erm_hid[p];
    o->io = io; o->spec = spec; o->id = id; o->gen++;
    o->bluetooth = tr && [tr rangeOfString:@"Bluetooth" options:NSCaseInsensitiveSearch].location != NSNotFound;
    for (int m = 0; m < 2; m++) { DmErmHidChannel *c = [DmErmHidChannel new]; c.player = p; c.motor = m; c.target = @(spec->target); [channels[p] addObject:c]; }
    fprintf(stderr, "haptics: player %d controller %s, rumble through the %s (%s)\n", p + 1, controller.vendorName.UTF8String, spec->log,
            tr ? tr.UTF8String : "unknown transport");
    return YES;
}
#endif

static void (*sinks[DM_PLAYERS])(const dm_haptic_state *);   // a player's own output instead of engines (dm_haptics_apple_set_sink)
static void sink_apply(dm_haptic_state s) {   // on the queue: Rumble strength and cutoff, as the engines get them
    for (int m = 0; m < 2; m++) { s.motor[m].amplitude_low = controller_level(s.motor[m].amplitude_low * gain); s.motor[m].amplitude_high = controller_level(s.motor[m].amplitude_high * gain); }
    sinks[s.player](&s);
}
static void sink_silence(int p) { dm_haptic_state z = {0}; z.player = p; if (sinks[p]) sinks[p](&z); }
static void apply(dm_haptic_state s) {
    if (dm_dormant()) return;
    dispatch_async(queue, ^{ @autoreleasepool {
        if (dm_dormant() || s.epoch != dm_haptics_epoch(s.player)) return;
        if (sinks[s.player]) { sink_apply(s); return; }   // the player is in range, as channels[] below assumes (hle_haptics.c)
        NSArray<DmRumbleChannel *> *out = channels[s.player];
#if !TARGET_OS_IPHONE
        if ([out.firstObject isKindOfClass:DmDs4Channel.class]) { ds4_apply(s); return; }
        if ([out.firstObject isKindOfClass:DmProChannel.class]) { pro_apply(s); return; }
        if ([out.firstObject isKindOfClass:DmErmHidChannel.class]) { erm_hid_apply(s); return; }
#endif
        for (NSUInteger i = 0; i < out.count; i++) {
            if (s.epoch != dm_haptics_epoch(s.player)) break;   // a failed channel may replace this route
            int m = out[i].motor;
            dm_haptic_level level = m >= 0 ? dm_haptics_level(&s.motor[m], 1, gain) : dm_haptics_level(s.motor, 2, gain);
            [out[i] apply:level];
        }
    } });
}
static void add_engine(int p, int motor, NSString *target, CHHapticEngine *(^create)(NSError **)) {
    DmRumbleChannel *c = [DmRumbleChannel new]; c.createEngine = create; c.target = target; c.player = p; c.motor = motor;
    [channels[p] addObject:c];
}
static void default_controller(int p, GCDeviceHaptics *h, NSTimeInterval retryAfter) {
    add_engine(p, -1, @"controller default", ^CHHapticEngine *(NSError **e) { (void)e; return [h createEngineWithLocality:GCHapticsLocalityDefault]; });
    channels[p].lastObject.retryAfter = retryAfter;
}
static GCHapticsLocality const kJoyConLeftLocality = (GCHapticsLocality)@"JoyCon (L)";
static GCHapticsLocality const kJoyConRightLocality = (GCHapticsLocality)@"JoyCon (R)";

static void configure(int p, GCController *controller) {
    for (DmRumbleChannel *c in channels[p]) [c stop];
    channels[p] = [NSMutableArray new];
#if !TARGET_OS_IPHONE
    ds4_release(p); pro_release(p); erm_hid_release(p);
#endif
    if (sinks[p]) { sink_silence(p); dm_haptics_route(p, 1); return; }
#if !TARGET_OS_IPHONE
    if (controller && (ds4_route(p, controller) || pro_route(p, controller) || erm_hid_route(p, controller))) { dm_haptics_route(p, 1); return; }   // the report first, as SDL drives it
#endif
    if (controller) {
        GCDeviceHaptics *h = controller.haptics;
        NSSet *localities = h.supportedLocalities;
        BOOL handles = [localities containsObject:GCHapticsLocalityLeftHandle] && [localities containsObject:GCHapticsLocalityRightHandle];
        BOOL joycons = !handles && [localities containsObject:kJoyConLeftLocality] && [localities containsObject:kJoyConRightLocality];
        if (handles || joycons) {
            GCHapticsLocality leftLoc = handles ? GCHapticsLocalityLeftHandle : kJoyConLeftLocality;
            GCHapticsLocality rightLoc = handles ? GCHapticsLocalityRightHandle : kJoyConRightLocality;
            add_engine(p, 0, handles ? @"controller left handle" : @"controller left Joy-Con", ^CHHapticEngine *(NSError **e) { (void)e; return [h createEngineWithLocality:leftLoc]; });
            add_engine(p, 1, handles ? @"controller right handle" : @"controller right Joy-Con", ^CHHapticEngine *(NSError **e) { (void)e; return [h createEngineWithLocality:rightLoc]; });
            // Advertised handle localities can still fail to start. Fall back to the standard controller engine once.
            // Joy-Cons can belong to different npads: Default mixes their motors, so a failed channel must retry its own locality.
            __weak NSArray *route = channels[p];
            if (handles) for (DmRumbleChannel *c in channels[p]) c.fallback = ^(NSTimeInterval retryAfter) {
                if (!route || channels[p] != route) return;
                for (DmRumbleChannel *old in channels[p]) [old stop];
                channels[p] = [NSMutableArray new];
                default_controller(p, h, retryAfter);
                dm_haptics_route(p, 1);
                fprintf(stderr, "haptics: player %d retrying with the default controller locality\n", p + 1);
            };
            // A server without advanced players gets one engine for both handles (see applyLevel), except for a DualSense or paired Joy-Cons:
            // plain players on the DualSense's handle engines are felt apart (PR #986), and JoyCon (L) / JoyCon (R) are two separate Bluetooth
            // controllers whose motors are routed per npad when split into JoyLeft and JoyRight
            if (handles && ![controller.productCategory isEqualToString:GCProductCategoryDualSense]) for (DmRumbleChannel *c in channels[p]) c.merge = ^{
                if (!route || channels[p] != route) return;
                for (DmRumbleChannel *old in channels[p]) [old stop];
                channels[p] = [NSMutableArray new];
                GCHapticsLocality both = [localities containsObject:GCHapticsLocalityHandles] ? GCHapticsLocalityHandles : GCHapticsLocalityDefault;
                add_engine(p, -1, @"controller handles", ^CHHapticEngine *(NSError **e) { (void)e; return [h createEngineWithLocality:both]; });
                channels[p].lastObject.simple = YES;
                dm_haptics_route(p, 1);
                fprintf(stderr, "haptics: player %d plays both motors on one engine (%s)\n", p + 1, both.UTF8String);
            };
        }
        else if (localities.count) default_controller(p, h, 0);
        fprintf(stderr, "haptics: player %d controller %s, localities %s, %lu channels\n", p + 1,
                controller.vendorName.UTF8String ?: "unknown", [[localities.allObjects sortedArrayUsingSelector:@selector(compare:)] componentsJoinedByString:@", "].UTF8String ?: "none", (unsigned long)channels[p].count);
    }
#if TARGET_OS_IPHONE
    else if (!p && phoneSupported) {
        // Do not initialize the phone's engine before the game's audio session is active.
        add_engine(p, -1, @"phone", ^CHHapticEngine *(NSError **e) { return [[CHHapticEngine alloc] initWithAudioSession:AVAudioSession.sharedInstance error:e]; });
    }
#endif
    dm_haptics_route(p, channels[p].count != 0);
}
void dm_haptics_apple_set_sink(int p, void (*sink)(const dm_haptic_state *)) {
    if (!queue || dm_dormant() || p < 0 || p >= DM_PLAYERS) return;
    pthread_mutex_lock(&routeLock);
    dm_haptics_route(p, 0);   // invalidate queued work before changing the output
    dispatch_sync(queue, ^{ sink_silence(p); sinks[p] = sink; configure(p, controllers[p]); });
    pthread_mutex_unlock(&routeLock);
}
void dm_haptics_apple_controller(int p, GCController *controller) {
    if (!queue || dm_dormant() || p < 0 || p >= DM_PLAYERS) return;
    pthread_mutex_lock(&routeLock);
    if (controllers[p] != controller) {
        controllers[p] = controller;
        dm_haptics_route(p, 0);   // invalidate queued work before changing hardware
        dispatch_sync(queue, ^{ configure(p, controller); });
    }
    pthread_mutex_unlock(&routeLock);
}
static void suspend(unsigned reason, BOOL on) {
#if !TARGET_OS_IPHONE
    if (on && rumble_log) {
        // Capture guest state before dm_haptics_suspend clears it, so a focus-change stop distinguishes guest nonzero vs lost BLE stop.
        uint32_t avail = dm_haptics_available();
        for (int p = 0; p < DM_PLAYERS; p++) if (avail >> p & 1) {
            dm_vibration l = dm_haptics_actual(p, 0), r = dm_haptics_actual(p, 1);
            fprintf(stderr, "rumble: player %d suspend reason=%u guest L(%.3f,%.3f) R(%.3f,%.3f)\n",
                    p + 1, reason, l.amplitude_low, l.amplitude_high, r.amplitude_low, r.amplitude_high);
        }
    }
#endif
    dm_haptics_suspend(reason, on);
    void (^stop)(void) = ^{
        for (int p = 0; p < DM_PLAYERS; p++) { for (DmRumbleChannel *c in channels[p]) [c stop]; sink_silence(p); }
    };
    if (on) { if (dispatch_get_specific(&queue)) stop(); else dispatch_sync(queue, stop); }
}
void dm_haptics_apple_shutdown(void) {
    if (!queue || dm_dormant()) return;
    suspend(DM_HAPTICS_INACTIVE, YES);
#if !TARGET_OS_IPHONE
    // HID motors keep running until the next report: wait up to 1 s for queued stops to finish without hanging exit on a timed-out BLE device.
    dispatch_group_wait(erm_hid_grp(), dispatch_walltime(NULL, NSEC_PER_SEC));
#endif
}
static NSMutableArray *observers;   // the notification observers below: the end removes them
static void observe(NSNotificationName name, void (^block)(NSNotification *n)) {
    [observers addObject:[NSNotificationCenter.defaultCenter addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *n) { if (!dm_dormant()) block(n); }]];
}
// The end of the session (dm_end_on, hle_dormant.c): the players are silenced, the engines and the HID devices let go, and the app's notifications no longer reach the adapter.
// A plain player's last pulse is waited for first (silence), as a stop does
static void haptics_end(void) {
    for (id o in observers) [NSNotificationCenter.defaultCenter removeObserver:o];
    observers = nil;
    dispatch_sync(queue, ^{
        NSTimeInterval left = 0;
        for (int p = 0; p < DM_PLAYERS; p++) { for (DmRumbleChannel *c in channels[p]) left = MAX(left, [c silence]); sink_silence(p); }
        if (left > 0) [NSThread sleepForTimeInterval:left + 0.05];
        for (int p = 0; p < DM_PLAYERS; p++) {
            for (DmRumbleChannel *c in channels[p]) [c close];
            channels[p] = nil; sinks[p] = NULL; controllers[p] = nil;
#if !TARGET_OS_IPHONE
            ds4_release(p); pro_release(p); erm_hid_release(p);
#endif
        }
    });
#if !TARGET_OS_IPHONE
    dispatch_group_wait(erm_hid_grp(), dispatch_walltime(NULL, NSEC_PER_SEC));   // the HID motors' last stops, as dm_haptics_apple_shutdown waits
#endif
}
void dm_haptics_apple_init(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        queue = dispatch_queue_create("dm.rumble", DISPATCH_QUEUE_SERIAL);
        dispatch_queue_set_specific(queue, &queue, &queue, NULL);
        gain = rumble_gain(getenv("DM_RUMBLE_GAIN"), gain);
        const char *e = getenv("DM_RUMBLE_MIN");
        if (e) { float v = strtof(e, NULL); if (isfinite(v)) rumble_min = fmaxf(0, fminf(0.9f, v)); }
        e = getenv("DM_RUMBLE");
        dm_haptics_init(apply, !e || atoi(e) != 0);
#if !TARGET_OS_IPHONE
        e = getenv("DM_RUMBLE_LOG");
        rumble_log = e && (!*e || atoi(e) != 0);
#endif
#if TARGET_OS_IPHONE
        phoneSupported = CHHapticEngine.capabilitiesForHardware.supportsHaptics;
#endif
        dispatch_sync(queue, ^{ configure(0, nil); });
        observers = [NSMutableArray new];
#if TARGET_OS_IPHONE
        observe(UIApplicationWillResignActiveNotification, ^(NSNotification *n) { (void)n; suspend(DM_HAPTICS_INACTIVE, YES); });
        observe(UIApplicationDidBecomeActiveNotification, ^(NSNotification *n) { (void)n; suspend(DM_HAPTICS_INACTIVE, NO); });
        observe(UIApplicationWillTerminateNotification, ^(NSNotification *n) { (void)n; dm_haptics_apple_shutdown(); });
        observe(AVAudioSessionInterruptionNotification, ^(NSNotification *n) {
            suspend(DM_HAPTICS_INTERRUPTED, [n.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue] == AVAudioSessionInterruptionTypeBegan);
        });
        observe(AVAudioSessionRouteChangeNotification, ^(NSNotification *n) {
            (void)n; dm_haptics_clear(0);
        });
#else
        observe(NSApplicationWillResignActiveNotification, ^(NSNotification *n) { (void)n; suspend(DM_HAPTICS_INACTIVE, YES); });
        observe(NSApplicationDidBecomeActiveNotification, ^(NSNotification *n) { (void)n; suspend(DM_HAPTICS_INACTIVE, NO); });
        observe(NSApplicationWillTerminateNotification, ^(NSNotification *n) { (void)n; dm_haptics_apple_shutdown(); });
#endif
        atexit(dm_haptics_apple_shutdown);
        dm_end_on(END_STOP, "haptics", haptics_end);
    });
}
