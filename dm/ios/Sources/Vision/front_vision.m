// visionOS front (front.h): one system glass window, the game's picture filling it, aspect locked. Curvature is a RealityKit mesh fed by a present-thread copy (present_mirror.h);
// dimming is a mixed immersive space. Neither opens until Play, so the settings screen stays in the room the person left it in. This file is the visionOS target only.
#import <UIKit/UIKit.h>
#import <UserNotifications/UserNotifications.h>
#import <Photos/Photos.h>
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <QuartzCore/CAMetalLayer.h>
#import <Metal/Metal.h>
#import <AVFAudio/AVFAudio.h>
#import <GameController/GameController.h>
#include <TargetConditionals.h>
#if !TARGET_OS_VISION
#error front_vision.m is only for the visionOS target
#endif
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <string.h>
#include "vision_front.h"
#include "present_mirror.h"
#include "front.h"
#include "session_events.h"
#import "front_hdr_apple.h"
#include "hle.h"
#include "dm.h"
#include "haptics_apple.h"
#include "hle_haptics.h"
#include "save_sync.h"
#include "account_users.h"
#include "dm_lan_peers.h"
#import "CloudSaves.h"
#import "DmLayout.h"
#import "DmGameMenu.h"
#import "DmRotation.h"
#include "ios_audio_channels.h"
#include "ctrl_prompt.h"
#include "pad_slots.h"
#include "pad_apple.h"
#include "input_map.h"
#include "stick_deadzone.h"
#include "motion_apple.h"

void front_ios_boot(void);
int front_ios_boot_ok(void);
const char *front_ios_boot_message(void);
const char *front_ios_device_check(void);
bool front_ios_hud_enabled_from_saved_choice(void);
bool dm_show_launcher(void *view_controller, void (*done)(void));
void dm_prewarm_upload_schedule(void);
extern void vision_present_mirror(void *texture);   // DmVisionApp.swift
void mtl_present_edr(float potential, float live);   // nvn_mtl.h

int dm_thermal_now(void);
int dm_low_power_now(void);
double dm_brightness_now(void);
uint64_t mtl_present_count(void);
static void pads_changed(GCController *gone);
static void pads_release(void);
static void pads_reread(void);
static int cp_poll(void);
static void screen_refresh(void);
static void vision_audio_session(void);
static void vision_spatial(AVAudioSession *s);
static UIWindow *vision_app_window(void);

static CAMetalLayer *g_layer;
static int g_drawable_locked;
static UIView *g_game;
static CGFloat g_picture_aspect = DM_PICTURE_16_9;
static _Atomic int g_screen_hz;
static _Atomic int g_px_w, g_px_h;   // window pixels, main thread writes, any thread reads (front_display_pixels)
static _Atomic double g_brightness = -1;   // stays -1: visionOS 27 publishes no screen brightness
static CADisplayLink *g_link;
static _Atomic int g_hdr_want;
static int g_hdr_mode;
static char g_scene_id[128];
static int g_audio_ready;
static int g_session_off, g_audio_bg, g_audio_intr;
static ctrl_prompt g_cp;
static pad_slots g_slots;
static GCController *g_held[DM_PLAYERS];
static pad_map g_padmap;
static int g_merge, g_press_to_join, g_pads_ready;
static UITouch *g_fingers[16];

@interface DmVisionVC : UIViewController
- (void)startGame;
- (void)showFPS:(BOOL)on;
- (void)powerWatch;
- (void)displayLinkStart;
- (void)displayTick:(CADisplayLink *)link;
- (void)windowTraitsChanged;
@end
static DmVisionVC *g_host;

static UIWindowScene *vision_app_scene(void) {
    if (g_host.view.window.windowScene.session.role == UIWindowSceneSessionRoleApplication) return g_host.view.window.windowScene;
    for (UIScene *s in UIApplication.sharedApplication.connectedScenes)
        if ([s isKindOfClass:UIWindowScene.class] && s.session.role == UIWindowSceneSessionRoleApplication) return (UIWindowScene *)s;
    return nil;
}
static UIWindow *vision_app_window(void) {
    UIWindowScene *ws = vision_app_scene();
    for (UIWindow *w in ws.windows) if (w.rootViewController) return w;
    return ws.windows.firstObject ?: g_host.view.window;
}
// visionOS 27 marks UIScreen API_UNAVAILABLE, and UIWindow.screen / UIWindowScene.screen with it. Scale is the view's trait.
// The display link's duration is the interval at the display's maximum rate (CADisplayLink.h). Brightness is not published: dm_brightness_now stays -1.
static CGFloat vision_point_scale(UITraitCollection *traits) {
    CGFloat scale = traits.displayScale;
    return scale >= 1 ? scale : 1;
}
static void vision_cache_pixels_of(UIView *v) {
    if (g_drawable_locked || !v) return;   // Play froze the size the guest was told. The later control bar is not a new panel.
    CGFloat scale = vision_point_scale(v.traitCollection);
    int w = (int)llround(v.bounds.size.width * scale), h = (int)llround(v.bounds.size.height * scale);
    if (w < 2 || h < 2) return;
    atomic_store_explicit(&g_px_w, w, memory_order_relaxed);
    atomic_store_explicit(&g_px_h, h, memory_order_relaxed);
}
static int vision_hz_from_duration(CFTimeInterval d) {
    if (!(d > 0)) return 0;
    double hz = 1.0 / d;
    // A near miss lands on the rate the headset advertises (90, 96, 100, 120, and the slower ones). Anything else is kept as measured.
    static const int known[] = {120, 100, 96, 90, 80, 72, 60, 48, 40, 30, 24};
    for (size_t i = 0; i < sizeof known / sizeof known[0]; i++) if (fabs(hz - known[i]) < 1.0) return known[i];
    return (int)llround(hz);
}
static void vision_note_hz(int hz) {
    if (hz <= 0) return;
    int was = atomic_exchange_explicit(&g_screen_hz, hz, memory_order_relaxed);
    if (was != hz) LOG("front end: screen %d Hz", hz);
}
// No potentialEDRHeadroom on this SDK. imageDynamicRange says whether the window renders HDR images; hdrHeadroomUsageLimit Active means restrict it now.
// Open: the ratio is not published. While the window is not standard-dynamic-range, the present is told kCGDefaultHDRImageContentHeadroom, the typical PQ/HLG
// content headroom (1000 nits over the 203-nit paper white). That is not a measurement of this window. A headset reading replaces it.
static void vision_push_edr(UITraitCollection *traits) {
    if (!traits) return;
    UIImageDynamicRange range = traits.imageDynamicRange;
    UIHDRHeadroomUsageLimit limit = traits.hdrHeadroomUsageLimit;
    float pot = range == UIImageDynamicRangeStandard ? 1.f : kCGDefaultHDRImageContentHeadroom;
    float live = limit == UIHDRHeadroomUsageLimitActive ? 1.f : pot;
    static float pot_was = -1, live_was = -1;
    if (pot == pot_was && live == live_was) return;
    pot_was = pot; live_was = live;
    LOG("front end: EDR headroom %.2f at most, %.2f now (image range %ld, headroom limit %ld). No UIScreen ratio on visionOS 27; %.2f is the typical PQ content headroom, open",
        pot, live, (long)range, (long)limit, (float)kCGDefaultHDRImageContentHeadroom);
    mtl_present_edr(pot, live);
}
static UIViewController *vision_present_vc(void) {
    UIViewController *vc = vision_app_window().rootViewController;
    while (vc.presentedViewController && !vc.presentedViewController.isBeingDismissed) vc = vc.presentedViewController;
    return (vc && !vc.isBeingDismissed) ? vc : nil;
}
static void vision_release_input(void) {
    dm_touch_set(NULL, 0);
    for (int i = 0; i < 16; i++) g_fingers[i] = nil;
    pads_release();
}
static void vision_note(NSString *name, NSDictionary *info) {
    dispatch_async(dispatch_get_main_queue(), ^{
        [NSNotificationCenter.defaultCenter postNotificationName:name object:nil userInfo:info];
    });
}

@interface DmVisionGameView : UIView
@end
@implementation DmVisionGameView
+ (Class)layerClass { return CAMetalLayer.class; }
- (instancetype)initWithFrame:(CGRect)f {
    if ((self = [super initWithFrame:f])) {
        self.multipleTouchEnabled = YES;
        CAMetalLayer *l = (CAMetalLayer *)self.layer;
        l.device = MTLCreateSystemDefaultDevice();
        front_hdr_layer_apply(l, 0);
        l.contentsScale = vision_point_scale(self.traitCollection);
        l.framebufferOnly = NO;   // the curved mesh copies the presented texture; the layer is created once, before the person turns curvature on
        l.opaque = YES;
        self.backgroundColor = UIColor.blackColor;
    }
    return self;
}
- (void)layoutSubviews {
    [super layoutSubviews];
    if (g_drawable_locked) return;   // Play froze the guest's resolution. Later window changes scale the layer and leave the drawable alone.
    CAMetalLayer *l = (CAMetalLayer *)self.layer;
    CGFloat scale = vision_point_scale(self.traitCollection);
    l.contentsScale = scale;
    l.drawableSize = CGSizeMake(MAX(self.bounds.size.width, 1) * scale, MAX(self.bounds.size.height, 1) * scale);
    vision_cache_pixels_of(self);
}
static int finger_slot(UITouch *t) {
    for (int i = 0; i < 16; i++) if (g_fingers[i] == t) return i;
    for (int i = 0; i < 16; i++) if (!g_fingers[i]) { g_fingers[i] = t; return i; }
    return -1;
}
- (void)pushTouches:(UIEvent *)event {
    if (cp_blocks_input(g_cp.phase)) return;
    dm_touch buf[16]; int n = 0;
    for (UITouch *t in event.allTouches) {
        if (t.phase == UITouchPhaseEnded || t.phase == UITouchPhaseCancelled) {
            for (int i = 0; i < 16; i++) if (g_fingers[i] == t) g_fingers[i] = nil;
            continue;
        }
        int s = finger_slot(t);
        if (s < 0 || n == 16) continue;
        CGPoint p = [t locationInView:self];
        CGFloat w = MAX(self.bounds.size.width, 1), h = MAX(self.bounds.size.height, 1);
        float u = (float)MIN(MAX(p.x / w, 0), 0.999), v = (float)MIN(MAX(p.y / h, 0), 0.999);
        buf[n++] = (dm_touch){ (uint32_t)s, u, v };
    }
    dm_touch_set(n ? buf : NULL, n);
}
- (void)touchesBegan:(NSSet<UITouch *> *)t withEvent:(UIEvent *)e { (void)t; [self pushTouches:e]; }
- (void)touchesMoved:(NSSet<UITouch *> *)t withEvent:(UIEvent *)e { (void)t; [self pushTouches:e]; }
- (void)touchesEnded:(NSSet<UITouch *> *)t withEvent:(UIEvent *)e { (void)t; [self pushTouches:e]; }
- (void)touchesCancelled:(NSSet<UITouch *> *)t withEvent:(UIEvent *)e { (void)t; [self pushTouches:e]; }
@end

static void launcher_done(void) { [g_host startGame]; }
static UILabel *g_fps;
@interface DmVisionVC (Notify)
- (void)notifySetup;
- (void)notifyAsk;
@end
@interface DmVisionVC (Audio)
- (void)audioWatch;
@end
@interface DmVisionVC (Pads)
- (void)padsWatch;
@end
@implementation DmVisionVC
- (void)showHint:(NSString *)text {
    UILabel *lb = [[UILabel alloc] initWithFrame:CGRectInset(self.view.bounds, 40, 40)];
    lb.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    lb.numberOfLines = 0; lb.textAlignment = NSTextAlignmentCenter; lb.textColor = UIColor.whiteColor;
    lb.text = text; [self.view addSubview:lb];
}
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.blackColor;
    g_host = self;
    [self registerForTraitChanges:@[UITraitDisplayScale.class, UITraitImageDynamicRange.class, UITraitHDRHeadroomUsageLimit.class] withAction:@selector(windowTraitsChanged)];
    [self powerWatch];
    [self notifySetup];
    [self audioWatch];
    if (!g_pads_ready) { g_pads_ready = 1; [self padsWatch]; }
    if (!front_ios_boot_ok()) {
        const char *why = front_ios_boot_message();
        [self showHint:why ? [NSString stringWithFormat:@"Game files unusable.\n%s", why] : @"Game files not found.\nPut the RomFS folder into this App's Documents as \"romfs\" (Files app), then restart."];
    }
}
- (void)viewDidAppear:(BOOL)animated {
    [super viewDidAppear:animated];
    [self displayLinkStart];
    NSString *ident = self.view.window.windowScene.session.persistentIdentifier;
    if (ident.length) vision_set_scene_id(ident.UTF8String);
    if (!front_ios_boot_ok()) {
        if (front_ios_boot_message() && !self.presentedViewController) {
            UIAlertController *a = [UIAlertController alertControllerWithTitle:@"Game files" message:@(front_ios_boot_message()) preferredStyle:UIAlertControllerStyleAlert];
            [a addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
            [self presentViewController:a animated:YES completion:nil];
        }
        return;
    }
    static int launched;
    if (launched) return;
    launched = 1;
    if (!dm_show_launcher((__bridge void *)self, launcher_done)) [self startGame];
    [self notifyAsk];
}
// The Metal view is made only after the launcher's switches. The drawable is locked from this full window, then Swift hears dm.vision.play and may shrink the glass to a control bar.
- (void)startGame {
    if (g_game) return;
    [self displayLinkStart];
    const char *net = getenv("DM_NETWORK");
    if (net && !strcmp(net, "lan")) { dm_lan_apply_saved_peers(); dm_lan_discovery_start(); }
    dm_cloud_saves_env();
    if (!getenv("DM_USER")) {
        NSString *saved = [NSUserDefaults.standardUserDefaults stringForKey:@"account.user"];
        unsigned mask = dm_account_users_reload();
        int slot = saved ? dm_account_parse_user_env(saved.UTF8String) : -1;
        if (slot > 0 && (mask & (1u << slot))) { char num[4]; snprintf(num, sizeof num, "%d", slot + 1); setenv("DM_USER", num, 0); }
    }
    front_hud_env();
    const char *dev = front_ios_device_check();
    if (dev) { dm_session_events_end_boot_failed(); [self showHint:[NSString stringWithFormat:@"This device is not supported.\n%s", dev]]; return; }
    const char *aspect = getenv("DM_SCREEN_ASPECT");
    if (aspect && !strcmp(aspect, "auto")) {
        CGSize sz = self.view.window ? self.view.window.bounds.size : self.view.bounds.size;
        double r = MAX(sz.width, sz.height) / MAX(MIN(sz.width, sz.height), 1);
        char v[16]; if (r >= 1.3 && r < 1.77) snprintf(v, sizeof v, "%.3f", r); else strcpy(v, "0");
        setenv("DM_SCREEN_ASPECT", v, 1);
        LOG("front end: picture shape auto: window %.0fx%.0f points (%.3f:1) → DM_SCREEN_ASPECT=%s", sz.width, sz.height, r, v);
    }
    if (self.view.window) self.view.window.traitOverrides.preferredContentSizeCategory = UIContentSizeCategorySmall;
    DmVisionGameView *game = [[DmVisionGameView alloc] initWithFrame:self.view.bounds];
    game.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:game];
    g_game = game;
    g_layer = (CAMetalLayer *)game.layer;
    if (getenv("DM_METAL_HUD") && atoi(getenv("DM_METAL_HUD"))) g_layer.developerHUDProperties = @{@"mode": @"default"};
    else if (front_ios_hud_enabled_from_saved_choice()) g_layer.developerHUDProperties = @{@"mode": @"disabled"};
    dm_prewarm_upload_schedule();
    dm_haptics_apple_init();
    const char *fps = getenv("DM_SHOW_FPS");
    [self showFPS:fps ? atoi(fps) != 0 : [[NSBundle.mainBundle objectForInfoDictionaryKey:@"DMShowFPS"] boolValue]];
    [self.view layoutIfNeeded];
    vision_lock_drawable();   // before the play note, so a saved curve shrinks the window only after this size is frozen
    pads_changed(nil);
    vision_note(@"dm.vision.play", nil);
    UIApplication.sharedApplication.idleTimerDisabled = YES;
    front_ios_boot();
}
- (void)showFPS:(BOOL)on {
    if (on && !g_fps) {
        UILabel *l = [UILabel new];
        l.font = [UIFont monospacedDigitSystemFontOfSize:13 weight:UIFontWeightSemibold];
        l.textColor = UIColor.whiteColor; l.textAlignment = NSTextAlignmentCenter;
        l.backgroundColor = [UIColor colorWithWhite:0 alpha:0.45]; l.layer.cornerRadius = 6; l.layer.masksToBounds = YES;
        l.userInteractionEnabled = NO; l.text = @"-- fps";
        l.frame = CGRectMake(16, 16, 72, 22);
        l.autoresizingMask = UIViewAutoresizingFlexibleRightMargin | UIViewAutoresizingFlexibleBottomMargin;
        __block uint64_t n0 = mtl_present_count(); __block double t0 = CACurrentMediaTime();
        [NSTimer scheduledTimerWithTimeInterval:1.0 repeats:YES block:^(NSTimer *t) {
            (void)t; uint64_t n = mtl_present_count(); double now = CACurrentMediaTime();
            if (now - t0 < 1.5) l.text = [NSString stringWithFormat:@"%.0f fps", (n - n0) / (now - t0)];
            n0 = n; t0 = now;
        }];
        [self.view addSubview:l]; g_fps = l;
        LOG("front end: frame-rate counter on");
    }
    g_fps.hidden = !on;
}
- (void)displayLinkStart {
    if (g_link) return;
    UIWindowScene *ws = self.view.window.windowScene ?: vision_app_scene();
    if (!ws) return;
    CADisplayLink *link = [ws displayLinkWithTarget:self selector:@selector(displayTick:)];
    if (!link) { LOG("[RED] front end: the window scene gave no display link"); return; }
    link.preferredFrameRateRange = CAFrameRateRangeDefault;   // native cadence. duration is then the display's maximum rate, not a 30/60/120 request
    [link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
    g_link = link;
}
- (void)displayTick:(CADisplayLink *)link {
    vision_note_hz(vision_hz_from_duration(link.duration));   // no Low Power Mode clamp: the link reports the rate the system is advertising
}
- (void)windowTraitsChanged { screen_refresh(); }
- (void)powerWatch {
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    [nc addObserverForName:NSProcessInfoThermalStateDidChangeNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        (void)n; LOG("front end: thermal state → %d (%.0f s after launch)", dm_thermal_now(), (now_ns() - g_t0_ns) / 1e9);
    }];
    [nc addObserverForName:NSProcessInfoPowerStateDidChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        (void)n; LOG("front end: Low Power Mode → %s (%.0f s after launch)", dm_low_power_now() ? "on" : "off", (now_ns() - g_t0_ns) / 1e9);
    }];
    screen_refresh();
    LOG("front end: thermal state %d, brightness unavailable, Low Power Mode %s, screen %d Hz", dm_thermal_now(), dm_low_power_now() ? "on" : "off", front_screen_max_fps());
}
@end
UIViewController *vision_root_controller(void) { return [DmVisionVC new]; }

void front_picture_shape(int w, int h) {
    if (w <= 0 || h <= 0) return;
    CGFloat a = (CGFloat)w / (CGFloat)h;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (a == g_picture_aspect) return;
        g_picture_aspect = a;
        LOG("front end: picture shape %dx%d", w, h);
        vision_note(@"dm.vision.picture", @{@"w": @(w), @"h": @(h)});
    });
}

static UIView *g_prog; static UILabel *g_prog_count, *g_prog_title; static UIProgressView *g_prog_bar;
void (*front_progress_hook)(const char *title, long done, long total);
void front_progress(const char *title, long done, long total) {
    if (!g_layer) return;
    NSString *tt = title ? @(title) : nil;
    void (*hook)(const char *, long, long) = front_progress_hook;
    if (hook) { dispatch_async(dispatch_get_main_queue(), ^{ hook(tt.UTF8String, done, total); }); return; }
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!tt) { [g_prog removeFromSuperview]; g_prog = nil; return; }
        UIView *root = g_host.view; if (!root) return;
        if (!g_prog) {
            g_prog = [[UIView alloc] initWithFrame:root.bounds];
            g_prog.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
            g_prog.backgroundColor = [UIColor colorWithWhite:0.06 alpha:0.94];
            UIView *box = [[UIView alloc] initWithFrame:CGRectMake(floor((root.bounds.size.width - 320) / 2), floor((root.bounds.size.height - 96) / 2), 320, 96)];
            box.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin | UIViewAutoresizingFlexibleRightMargin | UIViewAutoresizingFlexibleTopMargin | UIViewAutoresizingFlexibleBottomMargin;
            g_prog_title = [[UILabel alloc] initWithFrame:CGRectMake(0, 4, 320, 30)]; g_prog_title.textAlignment = NSTextAlignmentCenter; g_prog_title.textColor = UIColor.whiteColor;
            g_prog_title.font = [UIFont systemFontOfSize:20 weight:UIFontWeightSemibold];
            g_prog_bar = [[UIProgressView alloc] initWithProgressViewStyle:UIProgressViewStyleDefault]; g_prog_bar.frame = CGRectMake(20, 48, 280, 4);
            g_prog_count = [[UILabel alloc] initWithFrame:CGRectMake(0, 64, 320, 22)]; g_prog_count.textAlignment = NSTextAlignmentCenter;
            g_prog_count.textColor = [UIColor colorWithWhite:0.72 alpha:1]; g_prog_count.font = [UIFont monospacedDigitSystemFontOfSize:13 weight:UIFontWeightRegular];
            [box addSubview:g_prog_title]; [box addSubview:g_prog_bar]; [box addSubview:g_prog_count]; [g_prog addSubview:box];
            [root addSubview:g_prog];
        }
        g_prog_title.text = tt; g_prog_bar.progress = total > 0 ? (float)done / (float)total : 0;
        g_prog_count.text = [NSString stringWithFormat:@"%@ of %@", [NSNumberFormatter localizedStringFromNumber:@(done) numberStyle:NSNumberFormatterDecimalStyle],
                             [NSNumberFormatter localizedStringFromNumber:@(total) numberStyle:NSNumberFormatterDecimalStyle]];
    });
}
void *front_metal_layer(void) { return (__bridge void *)g_layer; }
void front_run(void (*guest)(void)) { guest(); }
int front_display_pixels(int *w, int *h) {
    // The window in pixels, written on the main thread and frozen at Play. There is no UIScreen.nativeBounds on visionOS. Any thread.
    int a = atomic_load_explicit(&g_px_w, memory_order_relaxed), c = atomic_load_explicit(&g_px_h, memory_order_relaxed);
    if (a <= 0 || c <= 0 || !w || !h) return 0;
    *w = a > c ? a : c; *h = a > c ? c : a; return 1;
}
int front_screen_max_fps(void) { return atomic_load_explicit(&g_screen_hz, memory_order_relaxed); }
int front_screen_capable_fps(void) { return front_screen_max_fps(); }
void vision_log(const char *line) { if (line && *line) LOG("%s", line); }
static void screen_refresh(void) {
    UIView *v = g_game ?: g_host.view;
    if (!v) return;
    vision_cache_pixels_of(v);
    vision_push_edr(v.traitCollection);
}
int dm_thermal_now(void) { return (int)NSProcessInfo.processInfo.thermalState; }
int dm_low_power_now(void) { return NSProcessInfo.processInfo.lowPowerModeEnabled; }
double dm_brightness_now(void) { return g_brightness; }

void front_layer_hdr(int mode) {
    if (atomic_exchange(&g_hdr_want, mode) == mode) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        int m = g_hdr_want;
        if (m == g_hdr_mode || !g_layer) return;
        g_hdr_mode = m;
        front_hdr_layer_apply(g_layer, m);
        g_layer.contentsHeadroom = m ? kCGDefaultHDRImageContentHeadroom : 0;   // same open peak vision_push_edr tells the present; 0 is untagged SDR
        char b[96];
        LOG("front end: %s, in %s", m ? "HDR layer (RGBA16Float, extended linear)" : "SDR layer (BGRA8Unorm)", front_hdr_space_name(g_layer.colorspace, b, sizeof b));
        screen_refresh();
        vision_note(@"dm.vision.hdr", @{@"mode": @(m)});
    });
}
void front_edr_poll(void) {
    static _Atomic int pending; if (atomic_exchange(&pending, 1)) return;
    dispatch_async(dispatch_get_main_queue(), ^{ atomic_store(&pending, 0); screen_refresh(); });
}
void front_web_attach(UIView *box) {
    UIView *v = g_host.view; if (!v) return;
    box.frame = v.bounds; box.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    if (g_game) [v insertSubview:box aboveSubview:g_game]; else [v addSubview:box];
}
void front_web_detach(UIView *box) { (void)box; }

// Screenshots, as on iOS: the next presented frame, Photos add-only, Files fallback. The vision target does not link front_ios.m, so the path lives here.
static UIView *g_shot_toast; static uint64_t g_shot_seq;
static NSString *shot_fallback_dir(void) {
    const char *env = getenv("DM_ALBUM_DIR");
    if (env && *env) return @(env);
    NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
    return docs.length ? [docs stringByAppendingPathComponent:@"album"] : nil;
}
static void shot_toast(NSString *text, int flash) {
    UIView *host = g_host.view; if (!host) return;
    if (flash) {
        UIView *f = [[UIView alloc] initWithFrame:host.bounds];
        f.backgroundColor = UIColor.whiteColor; f.alpha = 0.55f; f.userInteractionEnabled = NO;
        f.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        [host addSubview:f];
        [UIView animateWithDuration:0.35 animations:^{ f.alpha = 0; } completion:^(BOOL done) { (void)done; [f removeFromSuperview]; }];
    }
    [g_shot_toast removeFromSuperview];
    UILabel *label = [UILabel new]; label.text = text; label.font = [UIFont systemFontOfSize:15 weight:UIFontWeightSemibold]; label.textColor = UIColor.whiteColor;
    UIView *pill = [UIView new]; pill.backgroundColor = [UIColor colorWithWhite:0 alpha:0.7]; pill.layer.cornerRadius = 20; pill.userInteractionEnabled = NO;
    pill.translatesAutoresizingMaskIntoConstraints = NO; label.translatesAutoresizingMaskIntoConstraints = NO;
    [pill addSubview:label]; [host addSubview:pill];
    UILayoutGuide *safe = host.safeAreaLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [label.leadingAnchor constraintEqualToAnchor:pill.leadingAnchor constant:16], [label.trailingAnchor constraintEqualToAnchor:pill.trailingAnchor constant:-16],
        [label.topAnchor constraintEqualToAnchor:pill.topAnchor constant:8], [label.bottomAnchor constraintEqualToAnchor:pill.bottomAnchor constant:-8],
        [pill.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor constant:16], [pill.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor constant:-16]]];
    g_shot_toast = pill; pill.alpha = 0;
    [UIView animateWithDuration:0.2 animations:^{ pill.alpha = 1; }];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.2 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        if (g_shot_toast != pill) return;
        [UIView animateWithDuration:0.3 animations:^{ pill.alpha = 0; } completion:^(BOOL done) { (void)done; if (g_shot_toast == pill) { [pill removeFromSuperview]; g_shot_toast = nil; } }];
    });
}
static void shot_toast_main(NSString *text, int flash) {
    if ([NSThread isMainThread]) shot_toast(text, flash);
    else dispatch_async(dispatch_get_main_queue(), ^{ shot_toast(text, flash); });
}
static NSString *shot_save_fallback(NSString *tmp) {
    NSFileManager *fm = [NSFileManager new]; NSString *dir = shot_fallback_dir();
    if (!dir.length || ![fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil]) { unlink(tmp.fileSystemRepresentation); return nil; }
    NSDateFormatter *df = [NSDateFormatter new]; df.dateFormat = @"yyyy-MM-dd 'at' HH.mm.ss"; df.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    NSString *stamp = [df stringFromDate:NSDate.date]; const char *src = tmp.fileSystemRepresentation;
    for (int n = 1; n <= 999; n++) {
        NSString *name = n == 1 ? [NSString stringWithFormat:@"%@.png", stamp] : [NSString stringWithFormat:@"%@-%d.png", stamp, n];
        NSString *dst = [dir stringByAppendingPathComponent:name];
        if (link(src, dst.fileSystemRepresentation) == 0) { unlink(src); return dst; }
        if (errno == EEXIST) continue;
        if (errno == EXDEV && [fm copyItemAtPath:tmp toPath:dst error:nil]) { unlink(src); return dst; }
        break;
    }
    unlink(src); return nil;
}
static void shot_finish_fallback(NSString *tmp, const char *why, int is_error) {
    NSString *saved = shot_save_fallback(tmp);
    if (saved) LOG("%sfront end: screenshot saved to Files (%s): %s", is_error ? "[RED] " : "", why, saved.fileSystemRepresentation);
    else LOG("[RED] front end: screenshot not saved (%s; fallback write failed)", why);
    shot_toast_main(saved ? @"Screenshot saved to Files" : @"Screenshot not saved", 0);
}
static void shot_import_photos(CGImageRef img) {
    size_t w = CGImageGetWidth(img), h = CGImageGetHeight(img);
    NSString *tmp = [NSTemporaryDirectory() stringByAppendingFormat:@"dm-screenshot-%@.png", NSUUID.UUID.UUIDString];
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)tmp.fileSystemRepresentation, (CFIndex)strlen(tmp.fileSystemRepresentation), false);
    CGImageDestinationRef dst = url ? CGImageDestinationCreateWithURL(url, (__bridge CFStringRef)UTTypePNG.identifier, 1, NULL) : NULL;
    if (dst) CGImageDestinationAddImage(dst, img, NULL);
    BOOL wrote = dst && CGImageDestinationFinalize(dst);
    if (dst) CFRelease(dst); if (url) CFRelease(url);
    if (!wrote) { unlink(tmp.fileSystemRepresentation); LOG("[RED] front end: screenshot PNG encode failed (%zux%zu)", w, h); shot_toast_main(@"Screenshot not saved", 0); return; }
    id usage = [NSBundle.mainBundle objectForInfoDictionaryKey:@"NSPhotoLibraryAddUsageDescription"];
    if (![usage isKindOfClass:NSString.class] || ![usage length]) { shot_finish_fallback(tmp, "NSPhotoLibraryAddUsageDescription missing from Info.plist", 0); return; }
    void (^commit)(PHAuthorizationStatus) = ^(PHAuthorizationStatus st) {
        if (st != PHAuthorizationStatusAuthorized && st != PHAuthorizationStatusLimited) { shot_finish_fallback(tmp, "Photos add permission not granted", 0); return; }
        [[PHPhotoLibrary sharedPhotoLibrary] performChanges:^{
            [PHAssetChangeRequest creationRequestForAssetFromImageAtFileURL:[NSURL fileURLWithPath:tmp]];
        } completionHandler:^(BOOL success, NSError *error) {
            if (success) { unlink(tmp.fileSystemRepresentation); LOG("front end: screenshot saved to Photos (%zux%zu)", w, h); shot_toast_main(@"Screenshot saved to Photos", 0); }
            else shot_finish_fallback(tmp, error.localizedDescription.UTF8String ?: "Photos import failed", 1);
        }];
    };
    PHAuthorizationStatus st = [PHPhotoLibrary authorizationStatusForAccessLevel:PHAccessLevelAddOnly];
    if (st == PHAuthorizationStatusNotDetermined) [PHPhotoLibrary requestAuthorizationForAccessLevel:PHAccessLevelAddOnly handler:commit];
    else commit(st);
}
static void shot_capture_cb(void *cgimage, void *ctx) {
    uint64_t seq = (uint64_t)(uintptr_t)ctx;
    if (!cgimage) { dispatch_async(dispatch_get_main_queue(), ^{ if (seq == g_shot_seq) shot_toast(@"Screenshot not saved", 0); }); return; }
    CGImageRef img = CGImageRetain((CGImageRef)cgimage);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ shot_import_photos(img); CGImageRelease(img); });
}
void front_screenshot_take(void) {
    if (![NSThread isMainThread]) { dispatch_async(dispatch_get_main_queue(), ^{ front_screenshot_take(); }); return; }
    if (!g_host || !g_layer || UIApplication.sharedApplication.applicationState != UIApplicationStateActive) return;
    uint64_t seq = ++g_shot_seq;
    shot_toast(@"Saving screenshot…", 1);
    uint64_t cap = dm_gfx_capture_next(shot_capture_cb, (void *)(uintptr_t)seq);
    if (cap) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ dm_gfx_capture_cancel(cap); });
}

void front_save_failed(int err) {
    LOG("front end: save data write failed errno=%d, telling the player", err);
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *vc = vision_present_vc();
        if (!vc) { LOG("[RED] front end: no window for the save-failure alert errno=%d", err); return; }
        NSString *m = err == ENOSPC ? @"Storage is full, so progress was not saved. Free up space and save again."
                                    : [NSString stringWithFormat:@"Saving failed (errno %d); progress was not saved.", err];
        UIAlertController *a = [UIAlertController alertControllerWithTitle:@"Save failed" message:m preferredStyle:UIAlertControllerStyleAlert];
        [a addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
        [vc presentViewController:a animated:YES completion:nil];
    });
}

static int multi_program(void) { const char *e = getenv("DM_EXEC_OUT"); return e && *e; }
@interface DmVisionNotify : NSObject <UNUserNotificationCenterDelegate>
@end
@implementation DmVisionNotify
- (void)userNotificationCenter:(UNUserNotificationCenter *)c willPresentNotification:(UNNotification *)n withCompletionHandler:(void (^)(UNNotificationPresentationOptions))done {
    (void)c; (void)n; done(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}
@end
static DmVisionNotify *g_notify;
@implementation DmVisionVC (Notify)
- (void)notifySetup {
    if (!multi_program()) return;
    UNUserNotificationCenter *c = UNUserNotificationCenter.currentNotificationCenter;
    g_notify = [DmVisionNotify new]; c.delegate = g_notify;
    [c removeAllPendingNotificationRequests]; [c removeAllDeliveredNotifications];
}
- (void)notifyAsk {
    if (!multi_program()) return;
    [UNUserNotificationCenter.currentNotificationCenter requestAuthorizationWithOptions:UNAuthorizationOptionAlert | UNAuthorizationOptionSound completionHandler:^(BOOL granted, NSError *e) {
        LOG("front end: notifications %s%s%s", granted ? "allowed" : "not allowed", e ? ": " : "", e ? e.localizedDescription.UTF8String : "");
    }];
}
@end
static int notify_allowed(void) {
    __block UNAuthorizationStatus st = UNAuthorizationStatusNotDetermined; dispatch_semaphore_t got = dispatch_semaphore_create(0);
    [UNUserNotificationCenter.currentNotificationCenter getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *t) { st = t.authorizationStatus; dispatch_semaphore_signal(got); }];
    if (dispatch_semaphore_wait(got, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC))) return 0;
    return st == UNAuthorizationStatusAuthorized || st == UNAuthorizationStatusProvisional || st == UNAuthorizationStatusEphemeral;
}
static void handoff_notice(NSString *text) {
    dm_audio_suspend(1);
    dispatch_async(dispatch_get_main_queue(), ^{
        UIWindow *w = vision_app_window(); if (!w) return;
        UIView *o = [[UIView alloc] initWithFrame:w.bounds]; o.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        o.backgroundColor = [UIColor colorWithWhite:0 alpha:0.85];
        UILabel *lb = [[UILabel alloc] initWithFrame:CGRectInset(o.bounds, 40, 0)]; lb.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        lb.numberOfLines = 0; lb.textAlignment = NSTextAlignmentCenter; lb.textColor = UIColor.whiteColor;
        lb.font = [UIFont systemFontOfSize:22 weight:UIFontWeightSemibold]; lb.text = text;
        [o addSubview:lb]; [w addSubview:o];
    });
}
void front_program_handoff(int index, const char *name) {
    if (!multi_program()) {
        handoff_notice(@"The game restarts.\nOpen the app again to continue.");
        LOG("front end: the app ends to start again; the player is asked to open it again");
        usleep(3000 * 1000); return;
    }
    NSString *nm = name && *name ? @(name) : [NSString stringWithFormat:@"program %d", index];
    if (!notify_allowed()) {
        handoff_notice([NSString stringWithFormat:@"Open the app again to start %@.", nm]);
        LOG("front end: program %d starts at the next start of the app (notifications not allowed)", index);
        usleep(3000 * 1000); return;
    }
    handoff_notice([NSString stringWithFormat:@"Starting %@\u2026", nm]);
    usleep(1500 * 1000);
    UNMutableNotificationContent *c = [UNMutableNotificationContent new]; c.body = [NSString stringWithFormat:@"Tap to start %@", nm];
    UNNotificationRequest *r = [UNNotificationRequest requestWithIdentifier:@"dm.program" content:c trigger:[UNTimeIntervalNotificationTrigger triggerWithTimeInterval:1.0 repeats:NO]];
    __block NSError *err = nil; dispatch_semaphore_t added = dispatch_semaphore_create(0);
    [UNUserNotificationCenter.currentNotificationCenter addNotificationRequest:r withCompletionHandler:^(NSError *e) { err = e; dispatch_semaphore_signal(added); }];
    if (dispatch_semaphore_wait(added, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC))) LOG("[RED] front end: the notification for program %d was not scheduled within 2 s", index);
    else if (err) LOG("[RED] front end: the notification for program %d could not be scheduled: %s", index, err.localizedDescription.UTF8String);
    else LOG("front end: \"Starting %s\" shown, notification for program %d scheduled", nm.UTF8String, index);
}

int front_user_select(const front_user *users, int count, int allow_create, int allow_skip) {
    if (!g_layer) return FRONT_USER_CANCEL;
    __block int result = FRONT_USER_CANCEL; dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *vc = vision_present_vc();
        if (!vc) { dispatch_semaphore_signal(done); return; }
        UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Choose a user" message:@"Choose who will play. Each user keeps separate progress." preferredStyle:UIAlertControllerStyleAlert];
        for (int i = 0; i < count; i++) {
            int slot = users[i].slot;
            NSString *title = [NSString stringWithFormat:@"%s (user %d)%s", users[i].nickname, slot + 1, users[i].open ? " - in use" : ""];
            [alert addAction:[UIAlertAction actionWithTitle:title style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) { (void)a; result = slot; dispatch_semaphore_signal(done); }]];
        }
        if (allow_create) [alert addAction:[UIAlertAction actionWithTitle:@"Add user" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) { (void)a; result = FRONT_USER_CREATE; dispatch_semaphore_signal(done); }]];
        if (allow_skip) [alert addAction:[UIAlertAction actionWithTitle:@"Skip" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) { (void)a; result = FRONT_USER_SKIP; dispatch_semaphore_signal(done); }]];
        [alert addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:^(UIAlertAction *a) { (void)a; dispatch_semaphore_signal(done); }]];
        vision_release_input();
        [vc presentViewController:alert animated:YES completion:nil];
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return result;
}
int front_text_input(const char *title, const char *sub, const char *guide, const char *initial, int max_chars, char *out, int out_cap) {
    (void)max_chars;
    if (!g_layer) return -1;
    __block int r = 0; __block NSString *text = nil; dispatch_semaphore_t done = dispatch_semaphore_create(0);
    NSString *t = title && *title ? @(title) : @"", *m = [NSString stringWithFormat:@"%s%s%s", sub ? sub : "", sub && *sub && guide && *guide ? "\n" : "", guide ? guide : ""];
    NSString *init = initial ? @(initial) : @"", *ph = guide ? @(guide) : @"";
    dispatch_async(dispatch_get_main_queue(), ^{
        UIAlertController *ac = [UIAlertController alertControllerWithTitle:t message:m preferredStyle:UIAlertControllerStyleAlert];
        [ac addTextFieldWithConfigurationHandler:^(UITextField *f) { f.text = init; f.placeholder = ph; }];
        [ac addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:^(UIAlertAction *x) { (void)x; r = 1; text = ac.textFields.firstObject.text; dispatch_semaphore_signal(done); }]];
        [ac addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:^(UIAlertAction *x) { (void)x; dispatch_semaphore_signal(done); }]];
        UIViewController *vc = vision_present_vc();
        if (!vc) { dispatch_semaphore_signal(done); return; }
        vision_release_input();
        [vc presentViewController:ac animated:YES completion:nil];
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    if (!r) return 0;
    snprintf(out, (size_t)out_cap, "%s", text.UTF8String ? text.UTF8String : "");
    return 1;
}
int front_message(const char *title, const char *text) {
    if (!g_layer) return -1;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    NSString *t = (title ? [NSString stringWithUTF8String:title] : nil) ?: @"", *m = (text ? [NSString stringWithUTF8String:text] : nil) ?: @"";
    __block int shown = 0;
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *vc = vision_present_vc();
        if (!vc) { dispatch_semaphore_signal(done); return; }
        UIAlertController *ac = [UIAlertController alertControllerWithTitle:t message:m preferredStyle:UIAlertControllerStyleAlert];
        [ac addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:^(UIAlertAction *x) { (void)x; dispatch_semaphore_signal(done); }]];
        vision_release_input(); shown = 1;
        [vc presentViewController:ac animated:YES completion:nil];
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return shown ? 1 : -1;
}

static void vision_audio_channels(AVAudioSession *s) {
    NSError *e = nil;
    NSInteger most = s.maximumOutputNumberOfChannels;
    const char *env = getenv("DM_AUDIO_CHANNELS");
    dm_ios_audio_channel_plan plan = dm_ios_audio_channel_plan_for(most, s.outputNumberOfChannels, s.preferredOutputNumberOfChannels, env);
    if (plan.invalid_env) LOG("audio session: ignoring invalid DM_AUDIO_CHANNELS=\"%s\"; using stereo (expected 2, 6, 0, or auto)", env);
    if (plan.capped) LOG("audio session: output channels capped to 2 (%s)", plan.from_env ? "DM_AUDIO_CHANNELS" : "default; set DM_AUDIO_CHANNELS=6 for 5.1");
    if (plan.set_preferred && ![s setPreferredOutputNumberOfChannels:plan.want error:&e])
        LOG("[RED] audio session: %ld output channels could not be set: %s", (long)plan.want, e.localizedDescription.UTF8String);
    LOG("audio session: route %s, output channels %ld (route maximum %ld)", s.currentRoute.outputs.firstObject.portType.UTF8String ?: "(none)", (long)s.outputNumberOfChannels, (long)most);
}
static void vision_spatial(AVAudioSession *s) {
    NSMutableDictionary *opt = [NSMutableDictionary dictionary];
    opt[AVAudioSessionSpatialExperienceOptionSoundStageSize] = @(AVAudioSessionSoundStageSizeLarge);
    if (g_scene_id[0]) {
        opt[AVAudioSessionSpatialExperienceOptionAnchoringStrategy] = @(AVAudioSessionAnchoringStrategyScene);
        opt[AVAudioSessionSpatialExperienceOptionSceneIdentifier] = @(g_scene_id);
    }
    NSError *e = nil;
    if (![s setIntendedSpatialExperience:AVAudioSessionSpatialExperienceHeadTracked options:opt error:&e])
        LOG("[RED] audio session: spatial experience not set%s%s", e ? ": " : "", e ? e.localizedDescription.UTF8String : "");
    else LOG("audio session: head-tracked, large sound stage, anchored %s", g_scene_id[0] ? "to the window" : "automatically (the window's scene id is not known yet)");
}
static void vision_audio_session(void) {
    AVAudioSession *s = AVAudioSession.sharedInstance; NSError *e = nil;
    if (![s setCategory:AVAudioSessionCategoryPlayback error:&e]) LOG("[RED] audio session category could not be set: %s", e.localizedDescription.UTF8String);
    [s setPreferredSampleRate:48000 error:nil];
    if (![s setPreferredIOBufferDuration:0.005 error:&e]) LOG("[RED] audio session I/O buffer duration could not be set: %s", e.localizedDescription.UTF8String);
    g_session_off = ![s setActive:YES error:&e];
    if (g_session_off) LOG("[RED] audio session activation failed: %s", e.localizedDescription.UTF8String);
    LOG("audio session: sample rate %.0f Hz, I/O buffer %.2f ms (asked for 5 ms)", s.sampleRate, s.IOBufferDuration * 1000);
    vision_audio_channels(s);
    vision_spatial(s);
    g_audio_ready = 1;
}
void front_vision_audio_session(void) { vision_audio_session(); }
int dm_ios_output_channels(void) { return (int)AVAudioSession.sharedInstance.outputNumberOfChannels; }

static void vision_audio_apply(void) { dm_audio_suspend(g_audio_bg || g_audio_intr); }
static BOOL vision_same_outputs(NSArray<AVAudioSessionPortDescription *> *previous, NSArray<AVAudioSessionPortDescription *> *current) {
    if (previous.count != current.count) return NO;
    for (NSUInteger i = 0; i < current.count; i++) {
        AVAudioSessionPortDescription *a = previous[i], *b = current[i];
        if (![a.UID isEqualToString:b.UID] || ![a.portType isEqualToString:b.portType]) return NO;
    }
    return YES;
}
@implementation DmVisionVC (Audio)
- (void)audioWatch {
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    // visionOS 27 replaces the interruption notification with inactive / resumption. An inactive session suspends the guest; a recommendation to resume starts it again.
    [nc addObserverForName:AVAudioSessionDidBecomeInactiveNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        AVAudioSessionDeactivationContext *ctx = n.userInfo[AVAudioSessionDeactivationContextKey];
        if (ctx.source == AVAudioSessionDeactivationSourceApp) return;   // our own setActive: the focus path already suspended
        AVAudioSessionInterruptionReason reason = ctx.interruptionContext ? ctx.interruptionContext.reason : AVAudioSessionInterruptionReasonDefault;
        LOG("audio session: inactive (source %ld, reason %lu)", (long)ctx.source, (unsigned long)reason);
        g_audio_intr = 1; vision_audio_apply();
    }];
    [nc addObserverForName:AVAudioSessionResumptionRecommendationNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        AVAudioSessionResumptionContext *ctx = n.userInfo[AVAudioSessionResumptionContextKey];
        if (ctx.recommendation != AVAudioSessionResumptionRecommendationShouldResume) { LOG("audio session: resumption not recommended"); return; }
        LOG("audio session: resumption recommended");
        g_audio_intr = 0; if (!g_audio_bg) vision_audio_session(); vision_audio_apply();
    }];
    [nc addObserverForName:AVAudioSessionRouteChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        NSUInteger reason = [n.userInfo[AVAudioSessionRouteChangeReasonKey] unsignedIntegerValue];
        AVAudioSession *session = AVAudioSession.sharedInstance;
        AVAudioSessionRouteDescription *previous = n.userInfo[AVAudioSessionRouteChangePreviousRouteKey];
        BOOL moved = previous ? !vision_same_outputs(previous.outputs, session.currentRoute.outputs) : reason != AVAudioSessionRouteChangeReasonCategoryChange;
        if (!moved && reason == AVAudioSessionRouteChangeReasonCategoryChange) return;
        int old_channels = dm_audio_route();
        vision_audio_channels(session);
        if (moved || (session.outputNumberOfChannels >= 6 ? 6 : 2) != old_channels) { LOG("audio session: output route changed (reason %lu)", (unsigned long)reason); dm_audio_route_changed(); }
    }];
    [nc addObserverForName:AVAudioSessionMediaServicesWereResetNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        (void)n; LOG("audio session: the media services were reset; setting the session and the outputs up again");
        vision_audio_session(); dm_audio_reset();
    }];
}
@end

static void save_sync_background(void) {
    UIApplication *app = UIApplication.sharedApplication;
    __block UIBackgroundTaskIdentifier task = UIBackgroundTaskInvalid;
    void (^end)(void) = ^{ if (task != UIBackgroundTaskInvalid) { [app endBackgroundTask:task]; task = UIBackgroundTaskInvalid; } };
    task = [app beginBackgroundTaskWithName:@"cloud save" expirationHandler:end];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        if (!save_sync_flush(20000)) LOG("front end: the save did not reach the cloud before the app was suspended; it goes after the next save or at the next start");
        dispatch_async(dispatch_get_main_queue(), end);
    });
}
static void motion_rearm_all(void) {
    if (g_merge) { for (GCController *c in GCController.controllers) if (c.extendedGamepad) dm_motion_rearm(c); return; }
    for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p]) dm_motion_rearm(g_held[p]);
}
void vision_focus(int ev) {
    if (!g_layer) return;
    switch (ev) {
    case 0:
        dm_movie_active(0); vision_release_input(); dm_focus_set(2); break;
    case 1:
        UIApplication.sharedApplication.idleTimerDisabled = NO;
        dm_focus_set(3); g_audio_bg = 1; vision_audio_apply();
        guest_clock_freeze_for(1, 1); save_sync_background(); dm_gfx_suspend(1); vision_release_input();
        break;
    case 2:
        dm_gfx_suspend(0); guest_clock_freeze_for(1, 0); vision_audio_session(); g_audio_bg = 0; vision_audio_apply(); dm_focus_set(2); break;
    case 3:
        UIApplication.sharedApplication.idleTimerDisabled = YES;
        if (g_audio_intr) { LOG("audio session: active again with no interruption-ended notice; resuming"); g_audio_intr = 0; g_session_off = 1; }
        if (g_session_off) vision_audio_session();
        vision_audio_apply(); pads_reread(); motion_rearm_all(); dm_focus_set(1); dm_movie_active(1); dm_prewarm_upload_schedule();
        break;
    }
}

// Extended gamepads only. No HID, keyboard, Switch 2 or Home-button claim: visionOS keeps Home, and Share's system gesture is the one this front turns off.
static const char *pad_name(GCController *c) { return c.vendorName.UTF8String ?: "?"; }
static void pad_lights(GCController *c, int p) {
    if (dm_pad_lights(c, p)) LOG("controller '%s': player lights %d", pad_name(c), p + 1);
    else if (p >= 0) LOG("controller '%s': player lights off (only players 1-4 have them)", pad_name(c));
}
static void npad_name(int p, char *out, size_t cap) { uint32_t id = dm_player_npad(p); if (id == 0x20) snprintf(out, cap, "handheld"); else snprintf(out, cap, "%u", id); }
static int pad_join(const void *owner, const char *name) {
    int p = g_press_to_join ? pad_slot_take_lowest(&g_slots, owner, name) : pad_slot_take(&g_slots, owner, name);
    char nb[16];
    if (p < 0) { LOG("controller '%s': a button pressed, but all %d players are taken", name, DM_PLAYERS); return -1; }
    npad_name(p, nb, sizeof nb); LOG("controller '%s': a button pressed: player %d (npad %s)", name, p + 1, nb);
    dm_pad_players(pad_slot_mask(&g_slots));
    return p;
}
static uint64_t pad_buttons(GCExtendedGamepad *g) {
    uint64_t m = dm_pad_face(g);
    #define K(btn, bit) if (btn.isPressed) m |= bit
    K(g.leftShoulder, DM_BTN_L); K(g.rightShoulder, DM_BTN_R);
    if (g.leftTrigger.value > 0.25f) m |= DM_BTN_ZL;
    if (g.rightTrigger.value > 0.25f) m |= DM_BTN_ZR;
    K(g.buttonMenu, DM_BTN_PLUS); K(g.buttonOptions, DM_BTN_MINUS); K(g.leftThumbstickButton, DM_BTN_LS); K(g.rightThumbstickButton, DM_BTN_RS);
    K(g.dpad.left, DM_BTN_LEFT); K(g.dpad.up, DM_BTN_UP); K(g.dpad.right, DM_BTN_RIGHT); K(g.dpad.down, DM_BTN_DOWN);
    #undef K
    return m;
}
static void pad_apply(int p, uint64_t m, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    m = pad_map_apply(&g_padmap, m);
    dm_pad_set_player(p, m, lx, ly, rx, ry);
}
static void pad_share(GCController *c) {
    GCControllerButtonInput *share = c.physicalInputProfile.buttons[GCInputButtonShare];
    if (!share) return;
    share.preferredSystemGestureState = GCSystemGestureStateDisabled;   // Share takes the screenshot. Home stays a system gesture.
    share.pressedChangedHandler = ^(GCControllerButtonInput *b, float v, BOOL down) {
        (void)b; (void)v;
        if (down && !cp_blocks_input(g_cp.phase)) front_screenshot_take();
    };
}
static void pad_read(GCExtendedGamepad *g) {
    if (!g_layer) return;
    GCController *c = g.controller;
    int p = g_merge ? 0 : pad_slot_of(&g_slots, (__bridge const void *)c);
    uint64_t m = pad_buttons(g);
    if (p < 0) {
        if (!g_press_to_join || !pad_slot_ready(&g_slots, (__bridge const void *)c, m) || (p = pad_join((__bridge const void *)c, pad_name(c))) < 0) return;
        g_held[p] = c; pad_lights(c, p); dm_motion_attach(c, p);
    }
    if (cp_poll()) return;
    dm_haptics_apple_controller(p, c);
    int32_t st[4];
    stick_deadzone_stick_f(g.leftThumbstick.xAxis.value, g.leftThumbstick.yAxis.value, stick_deadzone_for(0, STICK_DEADZONE_GC_DEFAULT), &st[0], &st[1]);
    stick_deadzone_stick_f(g.rightThumbstick.xAxis.value, g.rightThumbstick.yAxis.value, stick_deadzone_for(1, STICK_DEADZONE_GC_DEFAULT), &st[2], &st[3]);
    pad_apply(p, m, st[0], st[1], st[2], st[3]);
}
static void pads_release(void) {
    if (g_merge) { dm_pad_set_player(0, 0, 0, 0, 0, 0); return; }
    for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p]) dm_pad_set_player(p, 0, 0, 0, 0, 0);
}
static void pads_reread(void) {
    for (GCController *c in GCController.controllers) if (c.extendedGamepad) pad_read(c.extendedGamepad);
}
static void pads_changed(GCController *gone) {
    NSArray<GCController *> *now = GCController.controllers;
    if (g_merge) {
        int any = 0;
        for (GCController *c in now) if (c.extendedGamepad && c != gone) {
            any = 1; pad_share(c); if (!c.extendedGamepad.valueChangedHandler) pad_lights(c, 0);
            c.extendedGamepad.valueChangedHandler = ^(GCExtendedGamepad *g, GCControllerElement *el) { (void)el; pad_read(g); };
            dm_motion_attach(c, 0); pad_read(c.extendedGamepad);
        }
        if (gone) { pad_lights(gone, -1); dm_motion_detach(gone, 0); }
        if (!any) { dm_pad_set_player(0, 0, 0, 0, 0, 0); dm_haptics_apple_controller(0, nil); }
        vision_note(@"dm.vision.pads", nil); cp_poll(); return;
    }
    for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p] && (g_held[p] == gone || ![now containsObject:g_held[p]])) {
        char nb[16]; npad_name(p, nb, sizeof nb);
        LOG("controller '%s' disconnected: player %d (npad %s) is free", pad_name(g_held[p]), p + 1, nb);
        g_held[p].extendedGamepad.valueChangedHandler = nil; pad_lights(g_held[p], -1); dm_motion_detach(g_held[p], p);
        dm_haptics_apple_controller(p, nil);
        pad_slot_free(&g_slots, (__bridge const void *)g_held[p]); g_held[p] = nil;
        dm_pad_set_player(p, 0, 0, 0, 0, 0);
    }
    if (gone) pad_slot_free(&g_slots, (__bridge const void *)gone);
    for (GCController *c in now) if (c.extendedGamepad && c != gone && pad_slot_of(&g_slots, (__bridge const void *)c) < 0) {
        pad_share(c);
        if (g_press_to_join) {
            if (!c.extendedGamepad.valueChangedHandler) {
                if (c.playerIndex != GCControllerPlayerIndexUnset) pad_lights(c, -1);
                LOG("controller '%s' connected: press a button to play", pad_name(c));
            }
            c.extendedGamepad.valueChangedHandler = ^(GCExtendedGamepad *g, GCControllerElement *el) { (void)el; pad_read(g); };
            continue;
        }
        int p = pad_slot_take(&g_slots, (__bridge const void *)c, pad_name(c));
        if (p < 0) { if (c.playerIndex != GCControllerPlayerIndexUnset) pad_lights(c, -1); LOG("controller '%s' connected: all %d players are taken, not used", pad_name(c), DM_PLAYERS); continue; }
        char nb[16]; g_held[p] = c; pad_lights(c, p);
        c.extendedGamepad.valueChangedHandler = ^(GCExtendedGamepad *g, GCControllerElement *el) { (void)el; pad_read(g); };
        dm_motion_attach(c, p); npad_name(p, nb, sizeof nb);
        LOG("controller '%s' connected: player %d (npad %s)%s", pad_name(c), p + 1, nb, c.motion.hasRotationRate ? ", with motion (gyro)" : "");
        pad_read(c.extendedGamepad);
    }
    dm_pad_players(pad_slot_mask(&g_slots));
    vision_note(@"dm.vision.pads", nil);
    cp_poll();
}
@implementation DmVisionVC (Pads)
- (void)padsWatch {
    pad_map_default(&g_padmap);
    const char *merge = getenv("DM_PAD_MERGE"), *join = getenv("DM_PAD_PRESS_TO_JOIN"), *map = getenv("DM_PAD_MAP");
    g_merge = merge && atoi(merge);
    g_press_to_join = join && atoi(join) && !g_merge;
    if (map && *map) { int bad = pad_map_parse(&g_padmap, map); LOG("front end: controller buttons from DM_PAD_MAP (%s)%s", map, bad ? ", malformed entries left out" : ""); }
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    for (NSNotificationName name in @[GCControllerDidConnectNotification, GCControllerDidDisconnectNotification]) {
        [nc addObserverForName:name object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
            pads_changed(n.name == GCControllerDidDisconnectNotification ? n.object : nil);
        }];
    }
    pads_changed(nil);
}
@end

static int g_cp_confirm, g_cp_cancel, g_cp_ok;
static UIView *g_cp_view; static UILabel *g_cp_count; static UIButton *g_cp_done_btn; static dispatch_semaphore_t g_cp_done;
@interface DmVisionPrompt : NSObject
@end
@implementation DmVisionPrompt
- (void)done { g_cp_confirm = 1; cp_poll(); }
- (void)cancel { g_cp_cancel = 1; cp_poll(); }
@end
static DmVisionPrompt *g_cp_target;
static void cp_buttons(int *a, int *b) {
    *a = *b = 0;
    for (GCController *c in GCController.controllers) {
        GCExtendedGamepad *g = c.extendedGamepad;
        if (g) { *a |= g.buttonA.isPressed; *b |= g.buttonB.isPressed; }
    }
}
static int cp_waiting(void) {
    if (g_merge) return 0;
    int n = 0;
    for (GCController *c in GCController.controllers)
        if (c.extendedGamepad && pad_slot_of(&g_slots, (__bridge const void *)c) < 0) n++;
    return n;
}
static UILabel *cp_label(const char *text, CGFloat size, UIFontWeight w, CGFloat alpha) {
    UILabel *l = [UILabel new]; l.text = @(text); l.font = [UIFont systemFontOfSize:size weight:w]; l.textColor = [UIColor colorWithWhite:1 alpha:alpha];
    l.numberOfLines = 0; l.textAlignment = NSTextAlignmentCenter; return l;
}
static UIButton *cp_button(const char *title, SEL action, int primary) {
    UIButtonConfiguration *cfg = primary ? UIButtonConfiguration.filledButtonConfiguration : UIButtonConfiguration.grayButtonConfiguration;
    cfg.title = @(title); cfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule; cfg.buttonSize = UIButtonConfigurationSizeLarge;
    UIButton *b = [UIButton buttonWithConfiguration:cfg primaryAction:nil];
    [b addTarget:g_cp_target action:action forControlEvents:UIControlEventTouchUpInside]; return b;
}
static void cp_show(void) {
    if (![NSThread isMainThread]) { dispatch_async(dispatch_get_main_queue(), ^{ cp_show(); }); return; }
    const char *env = getenv("DM_CTRL_PROMPT_TEXT"); char t[CP_TEXTS][256];
    for (int i = 0; i < CP_TEXTS; i++) cp_text(env, i, &g_cp, t[i], sizeof t[i]);
    if (!g_cp_view) {
        UIWindow *w = vision_app_window(); if (!w) return;
        if (!g_cp_target) g_cp_target = [DmVisionPrompt new];
        UIView *scrim = [[UIView alloc] initWithFrame:w.bounds]; scrim.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        scrim.backgroundColor = [UIColor colorWithWhite:0 alpha:0.6];
        g_cp_count = cp_label(t[CP_TEXT_COUNT], 20, UIFontWeightSemibold, 0.9);
        g_cp_done_btn = cp_button(t[CP_TEXT_DONE], @selector(done), 1);
        UIStackView *actions = [[UIStackView alloc] initWithArrangedSubviews:@[g_cp_done_btn, cp_button(t[CP_TEXT_CANCEL], @selector(cancel), 0)]];
        actions.spacing = 16; actions.distribution = UIStackViewDistributionFillEqually;
        UIStackView *card = [[UIStackView alloc] initWithArrangedSubviews:@[cp_label(t[CP_TEXT_TITLE], 26, UIFontWeightBold, 1), cp_label(t[CP_TEXT_HINT], 17, UIFontWeightRegular, 0.6), g_cp_count, actions]];
        card.axis = UILayoutConstraintAxisVertical; card.spacing = 14; [card setCustomSpacing:28 afterView:g_cp_count];
        card.layoutMargins = UIEdgeInsetsMake(32, 36, 28, 36); card.layoutMarginsRelativeArrangement = YES;
        card.backgroundColor = [UIColor colorWithWhite:0.12 alpha:1]; card.layer.cornerRadius = 28; card.translatesAutoresizingMaskIntoConstraints = NO;
        [scrim addSubview:card];
        NSLayoutConstraint *wide = [card.widthAnchor constraintEqualToConstant:520]; wide.priority = UILayoutPriorityDefaultHigh;
        [NSLayoutConstraint activateConstraints:@[[card.centerXAnchor constraintEqualToAnchor:scrim.centerXAnchor], [card.centerYAnchor constraintEqualToAnchor:scrim.centerYAnchor],
            [card.widthAnchor constraintLessThanOrEqualToAnchor:scrim.widthAnchor constant:-32], wide]];
        [w addSubview:scrim]; g_cp_view = scrim;
    }
    g_cp_count.text = @(t[CP_TEXT_COUNT]);
    g_cp_done_btn.enabled = cp_can_confirm(&g_cp);
}
static int cp_poll(void) {
    if (g_cp.phase == CP_IDLE) return 0;
    int a, b, joined = dm_players_reported(); cp_buttons(&a, &b);
    int confirm = g_cp_confirm, cancel = g_cp_cancel; g_cp_confirm = g_cp_cancel = 0;
    cp_phase was = g_cp.phase, ph = cp_step(&g_cp, joined, cp_waiting(), a, b, confirm, cancel);
    if (was == CP_OPEN && ph == CP_OPEN) cp_show();
    if (was == CP_OPEN && ph != CP_OPEN) {
        UIView *view = g_cp_view; g_cp_view = nil; g_cp_count = nil; g_cp_done_btn = nil;
        dispatch_async(dispatch_get_main_queue(), ^{ [view removeFromSuperview]; });
        LOG("front end: controller prompt closed: %d players (%s)", joined, g_cp.ok ? "done" : "canceled");
        g_cp_ok = g_cp.ok; dispatch_semaphore_signal(g_cp_done);
        ph = cp_step(&g_cp, joined, 0, a, b, 0, 0);
    }
    if (ph == CP_IDLE) { pads_reread(); return 0; }
    return 1;
}
int front_ctrl_support(int min, int max) {
    if (!g_layer) return -1;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        vision_release_input();
        int a, b; cp_buttons(&a, &b);
        g_cp_done = done; cp_open(&g_cp, min, max, dm_players_reported(), a, b);
        LOG("front end: controller prompt open: %d to %d players wanted, %d in, %d controllers waiting to join", min, max, g_cp.joined, cp_waiting());
        cp_show(); cp_poll();
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return g_cp_ok;
}

bool dm_setting_live(const char *env, const char *value) {
    if (!env || !g_game) return false;
    if (!strcmp(env, "DM_OPMODE")) {
        if (!value) return true;
        int m = atoi(value) ? 1 : 0;
        dm_set_opmode(m);
        LOG("front end: console mode %s (in-game menu)", m ? "docked" : "handheld");
        return true;
    }
    if (!strcmp(env, "DM_SHOW_FPS")) { if (value) [g_host showFPS:atoi(value) != 0]; return true; }
    if (!strcmp(env, "DM_RUMBLE")) {
        if (value) { dm_haptics_set_enabled(atoi(value) != 0); LOG("front end: game rumble %s (in-game menu)", atoi(value) ? "on" : "off"); }
        return true;
    }
    return false;   // viewport, rotation and touch haptics are iPhone layout; the vision window does not offer them
}
void dm_rotation_set(const char *value) { if (value) setenv("DM_ROTATION", value, 1); }
UIInterfaceOrientationMask dm_rotation_vc_mask(void) { return UIInterfaceOrientationMaskAll; }

bool dm_pad_tap(void) { return false; }
bool dm_pad_tap_offered(void) { return false; }
void dm_pad_tap_set(bool on) { (void)on; }
bool dm_pad_custom_offered(void) { return false; }
bool dm_pad_swap_face(void) { return false; }
void dm_pad_swap_face_set(bool on) { (void)on; }
bool dm_pad_control_shown(int control) { (void)control; return false; }
void dm_pad_control_set(int control, bool on) { (void)control; (void)on; }
int dm_pad_scale(void) { return 100; }
void dm_pad_scale_set(int pct) { (void)pct; }
int dm_pad_opacity(void) { return 100; }
void dm_pad_opacity_set(int pct) { (void)pct; }
bool dm_pad_custom_changed(void) { return false; }
void dm_pad_custom_reset(void) {}
void dm_gamepad_touch_feedback(bool on) { (void)on; }

void vision_settings_pause(int on) { guest_clock_freeze_for(DM_CLOCK_VISION_UI, on ? 1 : 0); }
void vision_lock_drawable(void) {
    if (g_drawable_locked || !g_layer || !g_game) return;
    CGFloat scale = vision_point_scale(g_game.traitCollection);
    CGSize px = CGSizeMake(MAX(g_game.bounds.size.width, 1) * scale, MAX(g_game.bounds.size.height, 1) * scale);
    if (px.width < 2 || px.height < 2) return;
    g_layer.contentsScale = scale;
    g_layer.drawableSize = px;
    atomic_store_explicit(&g_px_w, (int)llround(px.width), memory_order_relaxed);
    atomic_store_explicit(&g_px_h, (int)llround(px.height), memory_order_relaxed);
    g_drawable_locked = 1;
    dm_fstep_settle();
    LOG("front end: drawable locked at %.0fx%.0f", px.width, px.height);
}
void vision_mirror_set(int on) { dm_present_mirror_set(on ? vision_present_mirror : NULL); }
void vision_picture_hidden(int hidden) {
    if (!g_game) return;
    g_game.alpha = hidden ? 0 : 1;
    g_game.userInteractionEnabled = !hidden;
    // The glass plate stays. A black fill would leave a solid slab once the picture moves onto the mesh; clear shows the system glass of the control bar.
    if (g_host) g_host.view.backgroundColor = hidden ? UIColor.clearColor : UIColor.blackColor;
    if (hidden) { dm_touch_set(NULL, 0); for (int i = 0; i < 16; i++) g_fingers[i] = nil; }
}
int vision_controller_connected(void) {
    for (GCController *c in GCController.controllers) if (c.extendedGamepad) return 1;
    return 0;
}
int vision_frame_desc(int *w, int *h, int *hdr) {
    if (!g_layer) return 0;
    int ww = (int)llround(g_layer.drawableSize.width), hh = (int)llround(g_layer.drawableSize.height);
    if (ww <= 0 || hh <= 0) return 0;
    if (w) *w = ww;
    if (h) *h = hh;
    if (hdr) *hdr = g_layer.pixelFormat == MTLPixelFormatRGBA16Float;
    return 1;
}
void vision_touch_replace(const uint32_t *ids, const float *x, const float *y, int n) {
    if (cp_blocks_input(g_cp.phase)) return;
    if (n <= 0 || !ids || !x || !y) { dm_touch_set(NULL, 0); return; }
    dm_touch t[16]; int w = 0;
    if (n > 16) n = 16;
    for (int i = 0; i < n; i++) {
        if (ids[i] > 15) continue;
        float u = x[i] < 0 ? 0 : x[i] > 0.999f ? 0.999f : x[i];
        float v = y[i] < 0 ? 0 : y[i] > 0.999f ? 0.999f : y[i];
        t[w++] = (dm_touch){ ids[i], u, v };
    }
    dm_touch_set(w ? t : NULL, w);
}
void vision_set_scene_id(const char *ident) {
    if (!ident) ident = "";
    if (!strncmp(g_scene_id, ident, sizeof g_scene_id)) return;
    snprintf(g_scene_id, sizeof g_scene_id, "%s", ident);
    if (g_audio_ready) vision_spatial(AVAudioSession.sharedInstance);
}
