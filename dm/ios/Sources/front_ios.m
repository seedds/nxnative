// iOS front end (the iOS implementation of front.h): a Metal view of the picture's shape (16:9, or what the game presents: front_picture_shape) + a full-screen virtual gamepad layer (DmGamepad.m). Where they go is DmLayout.h's: in landscape the picture
// is centered (black bars) and the controls are drawn over it; in portrait, or on an iPhone Duo half folded, the picture sits above the controls. With a TV connected the Metal view
// is on the TV and the phone shows the pad (DmTVSceneDelegate).
// The host runs on the big-stack thread started by main.m; front_run runs the guest directly on the calling thread.
#import <UIKit/UIKit.h>
#import <UserNotifications/UserNotifications.h>
#import <Photos/Photos.h>
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <QuartzCore/CAMetalLayer.h>
#import <Metal/Metal.h>
#import <AVFAudio/AVFAudio.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>   // g_screen_hz: read on the main thread, used from the render thread (front_screen_max_fps)
#include <unistd.h>
#include "front.h"
#include "audio_input.h"
#include "ios_audio_session.h"
#include "session_events.h"
#import "front_hdr_apple.h"
#include "hle.h"
#include "dm.h"
#include "haptics_apple.h"
#include "save_sync.h"
#include "account_users.h"
#include "dm_lan_peers.h"
#import "CloudSaves.h"

void dm_gamepad_active(void);
void dm_gamepad_inactive(void);
#import "DmLayout.h"
#import "DmGameMenu.h"
#import "DmRotation.h"
#include "ios_audio_channels.h"

void front_ios_boot(void);
int front_ios_boot_ok(void);
const char *front_ios_boot_message(void);   // main.m: why a build that keeps the game files off the IPA found none usable (NULL = the generic hint)
const char *front_ios_device_check(void);   // main.m: why this device cannot run the games (its GPU has no BC textures; NULL = supported)
bool front_ios_hud_enabled_from_saved_choice(void);   // main.m: the saved choice enabled Metal's HUD at launch
bool dm_show_launcher(void *view_controller, void (*done)(void));   // Launcher.swift: false = no launcher (no dm/launcher.json, or DM_LAUNCHER=0)
void dm_prewarm_upload_schedule(void);

static CAMetalLayer *g_layer;
static void front_ios_notify_setup(void);
static void front_ios_notify_ask(void);
static void front_ios_power_watch(void);
static void screen_refresh(void);
static void front_ios_audio_watch(void);
static void front_ios_audio_mute_changed(void);
static UILabel *front_ios_fps_label(void);
int mtl_present_filter_parse(const char *s);   // nvn_mtl.h
const char *mtl_present_filter_label(int mode);
void mtl_present_filter_set(int mode);

@interface DmGameView : UIView
@property (nonatomic) CGFloat maxPixelWidth;   // 0: the screen's own pixels; a TV caps the drawable at 1920 across (tv_attach)
@end
@implementation DmGameView
+ (Class)layerClass { return CAMetalLayer.class; }
- (instancetype)initWithFrame:(CGRect)f {
    if ((self = [super initWithFrame:f])) {
        [self registerForTraitChanges:@[UITraitDisplayScale.class] withHandler:^(id<UITraitEnvironment> environment, UITraitCollection *previous) {
            [(UIView *)environment setNeedsLayout];
        }];
        CAMetalLayer *l = (CAMetalLayer *)self.layer;
        l.device = MTLCreateSystemDefaultDevice();
        front_hdr_layer_apply(l, 0);   // the game's sRGB bytes, labelled as such (HDR output, below)
        l.contentsScale = MAX(self.traitCollection.displayScale, 1); l.framebufferOnly = NO; l.opaque = YES;
        self.backgroundColor = UIColor.blackColor;
    }
    return self;
}
- (void)didMoveToWindow { [super didMoveToWindow]; [self setNeedsLayout]; screen_refresh(); }   // the phone's screen or a TV's (DmTVSceneDelegate)
- (void)layoutSubviews {   // render at the pixels of the screen the view is on (an iPad window can move to another), at most maxPixelWidth across
    [super layoutSubviews];
    CAMetalLayer *l = (CAMetalLayer *)self.layer;
    UIScreen *screen = self.window.windowScene.screen;
    CGFloat scale = screen ? screen.nativeScale : MAX(self.traitCollection.displayScale, 1);
    if (self.maxPixelWidth > 0) scale = MIN(scale, self.maxPixelWidth / MAX(self.bounds.size.width, 1));
    l.contentsScale = scale;
    screen_refresh();   // an iPad window moved to another display lays out again (the display scale trait above)
    CGSize px = CGSizeMake(self.bounds.size.width * l.contentsScale, self.bounds.size.height * l.contentsScale);
    if (!CGSizeEqualToSize(l.drawableSize, px)) { l.drawableSize = px; dm_fstep_settle(); }
}
@end
static void tv_attach(void);

@interface DmRootView : UIView
@end
@implementation DmRootView
+ (BOOL)requiresConstraintBasedLayout { return YES; }
- (void)updateConstraints {
#if __has_include(<UIKit/UIHingeInteraction.h>)
    if (@available(iOS 27.1, *)) {
        // Reading here registers UIKit's automatic reserved-region invalidation.
        [self reservedRegionsOfKind:UIViewReservedRegionKind.divisionRegionKind options:UIViewReservedRegionQueryOptionsIncludeInactive];
        [self setNeedsLayout];
    }
#endif
    [super updateConstraints];
}
@end

@interface DmRootVC : UIViewController
@property (nonatomic, strong) DmGameView *game;
@property (nonatomic, strong) UIView *pad;
@property (nonatomic, strong) UILabel *fps;
@property (nonatomic) BOOL launched;
@property (nonatomic) BOOL starting;
@property (nonatomic, strong) id tv;   // the TV scene accessory's registration (iOS 27)
@property (nonatomic) BOOL customPicture;   // DM_VIEWPORT_CUSTOM: custom landscape viewport (DmLayout.h dm_layout_custom_picture)
@property (nonatomic) CGFloat pictureScale, pictureX, pictureY;
@property (nonatomic) BOOL partiallyOpen;   // an iPhone Duo's hinge half open (UIHingeInteraction, iOS 27.1)
@property (nonatomic) NSInteger hingeStatus;
@property (nonatomic, copy) NSString *layoutLog;   // the last layout line logged
#if __has_include(<UIKit/UIHingeInteraction.h>)
- (void)hingeChanged:(UIHinge *)hinge API_AVAILABLE(ios(27.1));
#endif
- (void)startGame;
- (void)showFPS:(BOOL)on;
@end
static DmRootVC *g_root;
static CGFloat picture_number(const char *value, CGFloat fallback) {
    if (!value || !*value) return fallback;
    char *end;
    double n = strtod(value, &end);
    return end != value && !*end && isfinite(n) ? n : fallback;
}
static CGFloat g_picture_aspect = DM_PICTURE_16_9;   // the presented picture's width / height (front_picture_shape); main thread
static void launcher_done(void) { [g_root startGame]; }
@implementation DmRootVC
- (void)loadView { self.view = [DmRootView new]; }
- (void)showHint:(NSString *)text {   // why the game cannot start, centered over the black screen
    UILabel *lb = [[UILabel alloc] initWithFrame:CGRectInset(self.view.bounds, 40, 40)];
    lb.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    lb.numberOfLines = 0; lb.textAlignment = NSTextAlignmentCenter; lb.textColor = UIColor.whiteColor;
    lb.text = text; [self.view addSubview:lb];
}
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.blackColor;
#if __has_include(<UIKit/UIHingeInteraction.h>)
    if (@available(iOS 27.1, *)) {
        __weak DmRootVC *weakSelf = self;
        [self.view addInteraction:[[UIHingeInteraction alloc] initWithUpdateHandler:^(UIHingeInteraction *interaction, UIHingeInteractionUpdate *update) {
            [weakSelf hingeChanged:update.hinge];
        }]];
    }
#endif
    front_ios_power_watch();
    front_ios_notify_setup();
    if (!front_ios_boot_ok()) {   // No game files: show a hint and do not start the host
        const char *why = front_ios_boot_message();
        [self showHint:why ? [NSString stringWithFormat:@"Game files unusable.\n%s", why] : @"Game files not found.\nPut the RomFS folder into this App's Documents as \"romfs\" (Files app), then restart."]; return;
    }
    front_ios_audio_watch();
#if defined(__IPHONE_27_0)   // compiled only with an SDK that has the scene accessory API
    if (@available(iOS 27.0, *)) {   // iOS 27 offers a TV scene only to a registered scene accessory, no longer from the Info.plist entry alone (that path stays for iOS 26)
        UISceneConfiguration *c = [[UISceneConfiguration alloc] initWithName:@"TV" sessionRole:UIWindowSceneSessionRoleExternalDisplayNonInteractive];
        c.delegateClass = NSClassFromString(@"DmTVSceneDelegate");
        self.tv = [self registerSceneAccessory:[UISceneAccessory externalNonInteractiveSceneAccessoryWithConfiguration:c]];
    }
#endif
}
#if __has_include(<UIKit/UIHingeInteraction.h>)
- (void)hingeChanged:(UIHinge *)hinge API_AVAILABLE(ios(27.1)) {
    NSInteger status = hinge ? hinge.status : UIHingeStatusUnknown;
    if (self.hingeStatus != status) {
        self.hingeStatus = status;
        LOG("front end: Duo hinge status %ld, angle %.3f", (long)status, hinge.angle);
    }
    self.partiallyOpen = status == UIHingeStatusPartiallyOpen;
    [self.view setNeedsUpdateConstraints];
    [self.view setNeedsLayout];
}
#endif
// The game view, the pad and the frame-rate counter are made once the launcher has set the switches they read (DM_SHOW_FPS, DM_METAL_HUD); the host's loading began at app launch (main.m)
- (void)startGame {
    if (self.game || self.starting) return;
    self.starting = YES;
    const char *mic = getenv("DM_MIC");
    if (mic && !strcmp(mic, "1")) {
        // Guard against TCC SIGABRT in custom front ends or harnesses that omit NSMicrophoneUsageDescription.
        id usage = [NSBundle.mainBundle objectForInfoDictionaryKey:@"NSMicrophoneUsageDescription"];
        if (![usage isKindOfClass:NSString.class] || ![usage length]) {
            LOG("front end: microphone disabled (NSMicrophoneUsageDescription missing from Info.plist)");
            setenv("DM_MIC", "0", 1);
        } else {
            AVAudioApplicationRecordPermission perm = AVAudioApplication.sharedInstance.recordPermission;
            if (perm == AVAudioApplicationRecordPermissionUndetermined) {
                __weak DmRootVC *weakSelf = self;
                [AVAudioApplication requestRecordPermissionWithCompletionHandler:^(BOOL granted) {
                    dispatch_async(dispatch_get_main_queue(), ^{
                        LOG("front end: microphone permission %s", granted ? "allowed" : "denied");
                        if (!granted) setenv("DM_MIC", "0", 1);
                        [weakSelf finishStartGame];
                    });
                }];
                return;
            }
            if (perm != AVAudioApplicationRecordPermissionGranted) {
                LOG("front end: microphone permission denied; starting without microphone input");
                setenv("DM_MIC", "0", 1);
            }
        }
    }
    [self finishStartGame];
}
- (void)finishStartGame {
    if (self.game) return;
    const char *net = getenv("DM_NETWORK");
    if (net && !strcmp(net, "lan")) {
        dm_lan_apply_saved_peers();
        dm_lan_discovery_start();   // A prompt still on screen does not hold the game or clear the player's choice.
    }
    dm_cloud_saves_env();   // DM_SAVE_SYNC from the launcher's Cloud saves pick, before the game's first save mount reads it (CloudSaves.m, save_sync.h)
    if (!getenv("DM_USER")) {   // saved account.user applies on DM_LAUNCHER=0 / multi-program launches too
        NSString *saved = [NSUserDefaults.standardUserDefaults stringForKey:@"account.user"];
        unsigned mask = dm_account_users_reload();
        int slot = saved ? dm_account_parse_user_env(saved.UTF8String) : -1;
        if (slot > 0 && (mask & (1u << slot))) {
            char num[4]; snprintf(num, sizeof num, "%d", slot + 1);
            setenv("DM_USER", num, 0);
        }
    }
    front_hud_env();   // apply the Play selection before the device check and game view (GitHub issue #840)
    const char *dev = front_ios_device_check();
    if (dev) { dm_session_events_end_boot_failed(); [self showHint:[NSString stringWithFormat:@"This device is not supported.\n%s", dev]]; return; }   // the host does not start
    dm_rotation_set(NULL);   // the launcher's pick (Play put it in the environment), a saved one with DM_LAUNCHER=0, or an env file's
    const char *custom = getenv("DM_VIEWPORT_CUSTOM");
    self.customPicture = custom && atoi(custom) != 0;
    self.pictureScale = picture_number(getenv("DM_VIEWPORT_SCALE"), 1);
    self.pictureX = picture_number(getenv("DM_VIEWPORT_X"), 0);
    self.pictureY = picture_number(getenv("DM_VIEWPORT_Y"), 0);
    self.view.window.traitOverrides.preferredContentSizeCategory = UIContentSizeCategorySmall;   // UIKit draws the in-game menu (GameMenu.swift) in this window: it keeps one compact text size over the game, whatever the system's text size
    self.game = [[DmGameView alloc] initWithFrame:self.view.bounds];
    dm_prewarm_upload_schedule();
    [self.view addSubview:self.game];
    g_layer = (CAMetalLayer *)self.game.layer;
    if (getenv("DM_METAL_HUD") && atoi(getenv("DM_METAL_HUD"))) { g_layer.developerHUDProperties = @{@"mode": @"default"}; LOG("front end: Metal performance HUD on (DM_METAL_HUD)"); }   // Apple's HUD over the game: frame rate, frame and GPU time, memory
    else if (front_ios_hud_enabled_from_saved_choice()) g_layer.developerHUDProperties = @{@"mode": @"disabled"};   // the launcher switched off a HUD enabled by the saved choice
    dm_haptics_apple_init();
    self.pad = dm_gamepad_view(self.view.bounds);
    self.pad.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:self.pad];
    const char *fps = getenv("DM_SHOW_FPS");
    [self showFPS:fps ? atoi(fps) != 0 : [[NSBundle.mainBundle objectForInfoDictionaryKey:@"DMShowFPS"] boolValue]];
    [self.view setNeedsLayout]; [self.view layoutIfNeeded];
    UIApplication.sharedApplication.idleTimerDisabled = YES;
    tv_attach();   // a TV connected while the launcher showed
    const char *mute = getenv("DM_AUDIO_MUTE");
    if (mute) dm_audio_mute_set(atoi(mute) != 0);
    front_ios_boot();
}
- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    CGRect b = self.view.bounds; if (!self.game) return;
    CGRect division = CGRectNull;   // an iPhone Duo's fold, as UIKit reports it (iOS 27.1)
    NSMutableArray<NSString *> *regionLog = [NSMutableArray array];
#if __has_include(<UIKit/UIHingeInteraction.h>)
    if (@available(iOS 27.1, *)) {
        for (UIViewReservedRegion *region in [self.view reservedRegionsOfKind:UIViewReservedRegionKind.divisionRegionKind options:UIViewReservedRegionQueryOptionsIncludeInactive]) {
            [regionLog addObject:[NSString stringWithFormat:@"%@ active=%d", NSStringFromCGRect(region.frame), region.isActive]];
            CGRect candidate = dm_horizontal_division(b, region.frame);
            if (CGRectIsNull(division) && !CGRectIsNull(candidate)) division = candidate;
        }
    }
#endif
    BOOL duoPortrait = b.size.height > b.size.width && (self.hingeStatus != 0 || !CGRectIsNull(division));
    UIEdgeInsets gameInsets = dm_game_safe_insets(b, self.view.safeAreaInsets, duoPortrait);
    BOOL onTV = self.game.superview != self.view;   // the TV's view lays the picture out; the phone is all pad
    DmLayout layout = onTV ? dm_layout_pad_only(b) : dm_layout(b, gameInsets, self.partiallyOpen, division, g_picture_aspect);
    if (!onTV && self.customPicture)
        layout = dm_layout_custom_picture(layout, b, self.pictureScale, self.pictureX, self.pictureY);
    if (!onTV) self.game.frame = layout.game;
    layout.topSafeOnly = duoPortrait;
    NSString *line = [NSString stringWithFormat:@"%@, hinge %ld%s, divisions %@, picture %@, controls %@", onTV ? @"pad only (picture on the TV)" : layout.separated ? @"split" : layout.customPicture ? @"overlay, Custom" : @"overlay",
                      (long)self.hingeStatus, self.partiallyOpen ? " (half open)" : "", regionLog, NSStringFromCGRect(layout.game), NSStringFromCGRect(layout.controls)];
    if (![line isEqualToString:self.layoutLog]) { self.layoutLog = line; LOG("front end: layout %s", line.UTF8String); }
    self.pad.frame = b;
    dm_gamepad_arrange(self.pad, layout);
    if (self.fps) {   // the top row's free stretch: right of DmGamepad.m's L3 key (102 + 17 of its units from the safe edge), level with − / + (22 units down); u is its unit
        CGRect s = CGRectIntersection(layout.controls, UIEdgeInsetsInsetRect(b, gameInsets));
        CGFloat u = layout.separated ? MIN(MIN(s.size.height / 430.0, s.size.width / 700.0), 1.3) : MIN(b.size.height / 430.0, 1.3);
        self.fps.frame = CGRectMake(floor(CGRectGetMinX(s) + 130 * u), floor(CGRectGetMinY(s) + 22 * u - 11), 64, 22);
    }
}
- (void)showFPS:(BOOL)on {   // the frame-rate counter: DM_SHOW_FPS at Play, then the in-game menu
    if (on && !self.fps) { self.fps = front_ios_fps_label(); [self.view addSubview:self.fps]; [self.view setNeedsLayout]; }   // above the pad, which hides while a controller is connected
    self.fps.hidden = !on;
}
- (void)viewDidAppear:(BOOL)a {
    [super viewDidAppear:a];
    if (!front_ios_boot_ok() && front_ios_boot_message() && !self.presentedViewController) {   // a slim build whose game file image is missing or another version (main.m)
        UIAlertController *a = [UIAlertController alertControllerWithTitle:@"Game files" message:@(front_ios_boot_message()) preferredStyle:UIAlertControllerStyleAlert];
        [a addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
        [self presentViewController:a animated:YES completion:nil];
    }
    if (self.launched || !front_ios_boot_ok()) return;
    self.launched = YES; g_root = self;
    if (!dm_show_launcher((__bridge void *)self, launcher_done)) [self startGame];   // the settings screen first (Launcher.swift), when the app has one
    front_ios_notify_ask();
}
- (BOOL)prefersHomeIndicatorAutoHidden { return YES; }
- (UIRectEdge)preferredScreenEdgesDeferringSystemGestures { return UIRectEdgeAll; }   // Edge gestures need two swipes, to avoid accidental exits
- (BOOL)prefersStatusBarHidden { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return dm_rotation_vc_mask(); }
@end
UIViewController *front_ios_root(void) { return [DmRootVC new]; }

// Rotation (DM_ROTATION; DmRotation.h, DmLayout.h dm_rotation_mask). The phone's Info.plist lists only the two landscapes (the Duo's inner display follows its bounds) and the iPad's
// all four; the app delegate (main.m) answers with this, which replaces that list, so portrait can be chosen on a phone too while auto keeps each device's list
UIInterfaceOrientationMask dm_rotation_vc_mask(void) { return dm_rotation_mask(getenv("DM_ROTATION"), UIInterfaceOrientationMaskAll); }
static UIInterfaceOrientationMask plist_orientations(void) {
    NSArray *list = nil;
    if (UIDevice.currentDevice.userInterfaceIdiom == UIUserInterfaceIdiomPad) list = [NSBundle.mainBundle objectForInfoDictionaryKey:@"UISupportedInterfaceOrientations~ipad"];
    if (![list isKindOfClass:NSArray.class]) list = [NSBundle.mainBundle objectForInfoDictionaryKey:@"UISupportedInterfaceOrientations"];
    UIInterfaceOrientationMask m = 0;
    if ([list isKindOfClass:NSArray.class]) for (id o in list) {
        if ([o isEqual:@"UIInterfaceOrientationPortrait"]) m |= UIInterfaceOrientationMaskPortrait;
        else if ([o isEqual:@"UIInterfaceOrientationPortraitUpsideDown"]) m |= UIInterfaceOrientationMaskPortraitUpsideDown;
        else if ([o isEqual:@"UIInterfaceOrientationLandscapeLeft"]) m |= UIInterfaceOrientationMaskLandscapeLeft;
        else if ([o isEqual:@"UIInterfaceOrientationLandscapeRight"]) m |= UIInterfaceOrientationMaskLandscapeRight;
    }
    return m ? m : UIInterfaceOrientationMaskAll;
}
UIInterfaceOrientationMask front_ios_app_orientations(void) { return dm_rotation_mask(getenv("DM_ROTATION"), plist_orientations()); }
void dm_rotation_set(const char *value) {
    if (value) setenv("DM_ROTATION", value, 1);
    const char *now = getenv("DM_ROTATION"); if (!now || !*now) now = "auto";
    static char was[16]; if (strcmp(was, now)) { snprintf(was, sizeof was, "%s", now); LOG("front end: rotation %s (DM_ROTATION)", now); }
    UIInterfaceOrientationMask m = front_ios_app_orientations() & dm_rotation_vc_mask();
    for (UIScene *sc in UIApplication.sharedApplication.connectedScenes) {
        if (![sc isKindOfClass:UIWindowScene.class] || ![sc.session.role isEqualToString:UIWindowSceneSessionRoleApplication]) continue;   // not a TV's
        UIWindowScene *ws = (UIWindowScene *)sc;
        for (UIWindow *w in ws.windows) for (UIViewController *vc = w.rootViewController; vc; vc = vc.presentedViewController) [vc setNeedsUpdateOfSupportedInterfaceOrientations];
        // UIKit turns a window whose orientation the new mask leaves out only when asked: a lock chosen while upright turns the screen at once
        if (m && !(m & (1u << ws.effectiveGeometry.interfaceOrientation)))
            [ws requestGeometryUpdateWithPreferences:[[UIWindowSceneGeometryPreferencesIOS alloc] initWithInterfaceOrientations:m] errorHandler:^(NSError *e) {
                LOG("front end: rotation %s: the window did not turn (%s)", now, e.localizedDescription.UTF8String); }];
    }
}

// A TV (cable or AirPlay): iOS gives the app the TV as a scene of its own instead of mirroring the phone. The game's view moves there, 16:9 fills the TV, and the game is
// docked as a Switch on its dock (1080p, the operation mode change notification); the phone keeps the pad. Unplugging puts the view back and the mode the game had before
@interface DmTVVC : UIViewController
@end
@implementation DmTVVC
- (void)viewDidLoad { [super viewDidLoad]; self.view.backgroundColor = UIColor.blackColor; }
- (void)viewDidLayoutSubviews { [super viewDidLayoutSubviews]; for (UIView *v in self.view.subviews) v.frame = dm_aspect_fit(self.view.bounds, g_picture_aspect); }
@end
static UIWindow *g_tv; static int g_tv_mode_was = -1;
static void tv_attach(void) {
    DmGameView *v = g_root.game; if (!g_tv || !v || v.superview == g_tv.rootViewController.view) return;
    // at most 1080p: the game renders 1080p docked, and a 4K drawable only adds an upscale and a 4K stream (an AirPlay TV showed black, the GPU went from 15 to 60 ms a frame).
    // Taken from the picture, not the screen, so a display of another shape still gets the full 1920 pixels across the picture (DmGameView layoutSubviews applies it)
    v.maxPixelWidth = 1920;
    [g_tv.rootViewController.view addSubview:v]; [g_tv.rootViewController.view setNeedsLayout]; [g_root.view setNeedsLayout];   // the phone's pad takes the whole screen
    CGRect f = dm_aspect_fit(g_tv.bounds, g_picture_aspect); CGFloat scale = MIN(g_tv.windowScene.screen.nativeScale, 1920.0 / MAX(f.size.width, 1));
    if (g_tv_mode_was < 0) g_tv_mode_was = dm_opmode();
    dm_set_opmode(1); dm_gamepad_opmode_changed();
    LOG("front end: TV connected (%.0fx%.0f points), the picture moves there at %.0fx%.0f, console mode", g_tv.bounds.size.width, g_tv.bounds.size.height, f.size.width * scale, f.size.height * scale);
}
static void tv_detach(void) {
    DmGameView *v = g_root.game; g_tv = nil; v.maxPixelWidth = 0;
    if (v && v.superview != g_root.view) { [g_root.view insertSubview:v atIndex:0]; [g_root.view setNeedsLayout]; }
    if (g_tv_mode_was >= 0) { dm_set_opmode(g_tv_mode_was); g_tv_mode_was = -1; dm_gamepad_opmode_changed(); }
    LOG("front end: TV disconnected, the picture is back on the phone");
}
void front_picture_shape(int w, int h) {   // front.h: the views take the presented picture's shape (a sized vi::CreateLayer's) instead of 16:9
    if (w <= 0 || h <= 0) return;
    CGFloat a = (CGFloat)w / h;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (a == g_picture_aspect) return;
        g_picture_aspect = a; LOG("front end: picture shape %dx%d, the game's view follows it", w, h);
        [g_root.view setNeedsLayout]; if (g_tv) [g_tv.rootViewController.view setNeedsLayout];
    });
}

// The settings the in-game menu offers (GameMenu.swift, from the gamepad's menu button), each taking effect while the game runs; the launcher's other settings need the next start.
// value NULL: only whether env is one of them; otherwise apply it (GameMenu.swift has saved it and put it in the environment). Console mode changes as on a Switch put in or taken out of its
// dock (the operation mode change notification); while a TV shows the picture the game stays docked, and the choice applies when the TV is unplugged
bool dm_setting_live(const char *env, const char *value) {
    if (!env || !g_root.game) return false;
    if (!strcmp(env, "DM_VIEWPORT_CUSTOM")) {
        if (value) { g_root.customPicture = atoi(value) != 0; [g_root.view setNeedsLayout]; }
        return true;
    }
    if (!strcmp(env, "DM_VIEWPORT_SCALE")) {
        if (value) { g_root.pictureScale = picture_number(value, 1); [g_root.view setNeedsLayout]; }
        return true;
    }
    if (!strcmp(env, "DM_VIEWPORT_X")) {
        if (value) { g_root.pictureX = picture_number(value, 0); [g_root.view setNeedsLayout]; }
        return true;
    }
    if (!strcmp(env, "DM_VIEWPORT_Y")) {
        if (value) { g_root.pictureY = picture_number(value, 0); [g_root.view setNeedsLayout]; }
        return true;
    }
    if (!strcmp(env, "DM_OPMODE")) {
        if (!value) return true;
        int m = atoi(value) ? 1 : 0;
        if (g_tv_mode_was >= 0) { g_tv_mode_was = m; LOG("front end: console mode %s once the TV is unplugged (in-game menu)", m ? "docked" : "handheld"); return true; }
        dm_set_opmode(m); dm_gamepad_opmode_changed(); LOG("front end: console mode %s (in-game menu)", m ? "docked" : "handheld");
        return true;
    }
    if (!strcmp(env, "DM_ROTATION")) { if (value) dm_rotation_set(value); return true; }
    if (!strcmp(env, "DM_PRESENT_FILTER")) {
        if (value) {
            int m = mtl_present_filter_parse(value);
            if (m < 0) m = 0;
            mtl_present_filter_set(m);
            LOG("front end: screen filter %s (in-game menu)", mtl_present_filter_label(m));
        }
        return true;
    }
    if (!strcmp(env, "DM_SHOW_FPS")) { if (value) [g_root showFPS:atoi(value) != 0]; return true; }
    if (!strcmp(env, "DM_TOUCH_HAPTICS")) { if (value) dm_gamepad_touch_feedback(atoi(value) != 0); return true; }
    if (!strcmp(env, "DM_RUMBLE")) { if (value) { dm_haptics_set_enabled(atoi(value) != 0); LOG("front end: game rumble %s (in-game menu)", atoi(value) ? "on" : "off"); } return true; }
    if (!strcmp(env, "DM_AUDIO_MUTE")) {
        if (value) {
            int m = atoi(value) != 0;
            dm_audio_mute_set(m);
            LOG("front end: sound %s (in-game menu)", m ? "muted" : "unmuted");
            front_ios_audio_mute_changed();
        }
        return true;
    }
    return false;
}
@interface DmTVSceneDelegate : UIResponder <UIWindowSceneDelegate>
@property (strong, nonatomic) UIWindow *window;
@end
@implementation DmTVSceneDelegate
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session options:(UISceneConnectionOptions *)o {
    UIWindowScene *ws = (UIWindowScene *)scene;
    ws.screen.overscanCompensation = UIScreenOverscanCompensationNone;   // fill 16:9 HDMI monitors/TVs edge-to-edge instead of UIKit's default overscan downscale
    self.window = [[UIWindow alloc] initWithWindowScene:ws];
    self.window.rootViewController = [DmTVVC new];
    self.window.hidden = NO;   // without a window iOS goes on mirroring the phone; not key, so the phone's window keeps the keyboard
    g_tv = self.window; tv_attach();
}
- (void)sceneDidDisconnect:(UIScene *)s { if (g_tv == self.window) tv_detach(); self.window = nil; }
@end

// Thermal state and screen brightness for the power and present rows every 300 frames (hle_nvn.c; its weak defaults return -1 on the Mac). thermalState: 0 nominal, 1 fair, 2 serious, 3 critical.
// Brightness is read on the main thread at start and on each change; every change of the thermal state and of Low Power Mode (which lowers the CPU clock) is logged with the time since launch
static _Atomic double g_brightness = -1;
int dm_thermal_now(void) { return (int)NSProcessInfo.processInfo.thermalState; }
int dm_low_power_now(void) { return NSProcessInfo.processInfo.lowPowerModeEnabled; }   // the frame step does not probe in it (hle_nvn.c fstep_cpu_slowed)
double dm_brightness_now(void) { return g_brightness; }
static void front_ios_power_watch(void) {
    g_brightness = UIScreen.mainScreen.brightness;
    [NSNotificationCenter.defaultCenter addObserverForName:UIScreenBrightnessDidChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) { (void)n; g_brightness = UIScreen.mainScreen.brightness; }];
    [NSNotificationCenter.defaultCenter addObserverForName:NSProcessInfoThermalStateDidChangeNotification object:nil queue:nil usingBlock:^(NSNotification *n) {
        (void)n; LOG("front end: thermal state → %d (%.0f s after launch)", dm_thermal_now(), (now_ns() - g_t0_ns) / 1e9); }];
    [NSNotificationCenter.defaultCenter addObserverForName:NSProcessInfoPowerStateDidChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        (void)n; LOG("front end: Low Power Mode → %s (%.0f s after launch)", dm_low_power_now() ? "on" : "off", (now_ns() - g_t0_ns) / 1e9); screen_refresh(); }];
    [NSNotificationCenter.defaultCenter addObserverForName:UIScreenModeDidChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) { (void)n; screen_refresh(); }];
    screen_refresh();
    LOG("front end: thermal state %d, brightness %.2f, Low Power Mode %s, screen %d Hz", dm_thermal_now(), g_brightness, dm_low_power_now() ? "on" : "off", front_screen_max_fps());
}

// Frame-rate counter: the frames put on screen in the last second (nvn_mtl.m counts them for NVN and for the Vulkan layer alike; frames the display link merged away are not counted).
// On when the IPA was built with it (the NSP script's SHOW_FPS / --show-fps → DMShowFPS in Info.plist); DM_SHOW_FPS=0 / 1 (the launcher, Documents/env.txt) overrides that without a rebuild,
// and the in-game menu turns it on and off ([DmRootVC showFPS:])
uint64_t mtl_present_count(void);
static UILabel *front_ios_fps_label(void) {
    UILabel *l = [UILabel new];
    l.font = [UIFont monospacedDigitSystemFontOfSize:13 weight:UIFontWeightSemibold]; l.textColor = UIColor.whiteColor; l.textAlignment = NSTextAlignmentCenter;
    l.backgroundColor = [UIColor colorWithWhite:0 alpha:0.45]; l.layer.cornerRadius = 6; l.layer.masksToBounds = YES; l.userInteractionEnabled = NO;
    l.text = @"-- fps";
    __block uint64_t n0 = mtl_present_count(); __block double t0 = CACurrentMediaTime();
    [NSTimer scheduledTimerWithTimeInterval:1.0 repeats:YES block:^(NSTimer *t) {
        (void)t; uint64_t n = mtl_present_count(); double now = CACurrentMediaTime();
        if (now - t0 < 1.5) l.text = [NSString stringWithFormat:@"%.0f fps", (n - n0) / (now - t0)];   // a longer span is the time in the background: no reading
        n0 = n; t0 = now;
    }];
    LOG("front end: frame-rate counter on");
    return l;
}

// Progress screen of the prepare step (front.h front_progress): a dark view over the game's view and the pad, the title, a bar and a count, centered; UIKit views, so it draws while the game's thread waits
static UIView *g_prog; static UILabel *g_prog_count; static UIProgressView *g_prog_bar; static UILabel *g_prog_title;
void (*front_progress_hook)(const char *title, long done, long total);
void front_progress(const char *title, long done, long total) {
    if (!g_layer) return;
    NSString *tt = title ? @(title) : nil;
    void (*hook)(const char *, long, long) = front_progress_hook;
    if (hook) { dispatch_async(dispatch_get_main_queue(), ^{ hook(tt.UTF8String, done, total); }); return; }   // the host app draws it (front.h)
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!tt) { [g_prog removeFromSuperview]; g_prog = nil; return; }
        if (!g_prog) {
            UIView *root = g_root.view; if (!root) return;
            g_prog = [[UIView alloc] initWithFrame:root.bounds]; g_prog.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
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
int front_display_pixels(int *w, int *h) {   // the screen in pixels, landscape (nativeBounds is portrait); UIScreen's sizes may be read from any thread
    CGRect b = UIScreen.mainScreen.nativeBounds; int a = (int)b.size.width, c = (int)b.size.height;
    if (a <= 0 || c <= 0) return 0;
    *w = a > c ? a : c; *h = a > c ? c : a; return 1;
}
// The highest frame rate of the screen the game is shown on (front.h), which the 120 fps path needs at 120: hle_nvn.c high_cap_tick caps at 60 on a screen below 120 Hz,
// and the display link follows it (nvn_mtl.m link_range, link_sync). Read on the main thread, as the Mac front end does (front_mac.m screen_refresh), whenever it can change:
// at launch, when the game view moves to a window (the phone's, or a TV's: its own rate, as the picture is there) or lays out (an iPad window moved to another display),
// when the screen's mode changes and when Low Power Mode is turned on or off. Low Power Mode holds a ProMotion screen at 60 Hz, so the rate is 60 then, whatever
// maximumFramesPerSecond says. Before the game view has a window: the app's own scene (UIScreen.mainScreen is deprecated in iOS 26). 0 until read
static _Atomic int g_screen_hz;
int front_screen_max_fps(void) { return atomic_load_explicit(&g_screen_hz, memory_order_relaxed); }
static void hdr_screen_for(UIScreen *s);
static void screen_refresh(void) {
    UIWindowScene *ws = (g_root.game ?: g_root.view).window.windowScene;
    if (!ws) for (UIScene *s in UIApplication.sharedApplication.connectedScenes)
        if ([s isKindOfClass:UIWindowScene.class] && [s.session.role isEqualToString:UIWindowSceneSessionRoleApplication]) { ws = (UIWindowScene *)s; break; }
    if (ws) hdr_screen_for(ws.screen);
    int hz = ws ? (int)ws.screen.maximumFramesPerSecond : 0, lpm = dm_low_power_now();
    if (hz <= 0) return;   // no screen yet: keep what was read
    if (lpm && hz > 60) hz = 60;
    int was = atomic_exchange_explicit(&g_screen_hz, hz, memory_order_relaxed);
    if (was && was != hz) LOG("front end: screen %d Hz → %d Hz%s", was, hz, lpm ? " (Low Power Mode)" : "");
}
// HDR output (front.h front_layer_hdr, front_edr_poll; nvn_mtl.m, HDR output). The layer the present asks for, applied on the main thread: as in front_mac.m, each layer labelled with the
// colours its values are in, never left to the system's default: SDR is BGRA8Unorm in kCGColorSpaceSRGB (DmGameView sets it); HDR is RGBA16Float with extended range content and
// no EDR metadata in kCGColorSpaceExtendedLinearSRGB, for both HDR routes (the present writes linear BT.709 values for a PQ window too, and its colours outside BT.709 as negative
// values); leaving HDR sets kCGColorSpaceSRGB again, never NULL. The headroom of the screen the game view is on (the phone's, or a TV's) goes to the present on screen refresh (including before boot,
// so a game querying HDR once at startup sees EDR) and every 32 presents while HDR is on: UIScreen's potentialEDRHeadroom and currentEDRHeadroom (iOS 16), which UIKit reads on the main thread and posts no notification for
void mtl_present_edr(float potential, float live);   // nvn_mtl.h
static _Atomic int g_hdr_want;   // the mode the present asked for (front.h): 0 SDR, 1 HDR
static int g_hdr_mode;   // main thread: the mode the layer has
static void hdr_screen_for(UIScreen *s) {   // main thread: the screen's headroom to the present
    if (s) mtl_present_edr((float)s.potentialEDRHeadroom, (float)s.currentEDRHeadroom);
}
static void hdr_screen(void) { hdr_screen_for((g_root.game ?: g_root.view).window.windowScene.screen); }
void front_layer_hdr(int mode) {
    if (atomic_exchange(&g_hdr_want, mode) == mode) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        int m = g_hdr_want;
        if (m == g_hdr_mode || !g_layer) return;
        g_hdr_mode = m;
        front_hdr_layer_apply(g_layer, m);
        char b[96];
        LOG("front end: %s, in %s", m ? "HDR layer (RGBA16Float, extended linear)" : "SDR layer (BGRA8Unorm)", front_hdr_space_name(g_layer.colorspace, b, sizeof b));
        hdr_screen();
    });
}
void front_edr_poll(void) {
    static _Atomic int pending; if (atomic_exchange(&pending, 1)) return;
    dispatch_async(dispatch_get_main_queue(), ^{ atomic_store(&pending, 0); hdr_screen(); });
}
// Offline HTML pages (web_apple.m): the page's view goes over the game view and under the gamepad, which lets touches on no control through to it while the page is
// shown (DmGamepad.m hitTest); the page takes them as a click on what they land on, and the gamepad and controllers drive it as on the Switch
void front_web_attach(UIView *box) {
    UIView *v = g_root.view; box.frame = v.bounds;
    if (g_root.game) [v insertSubview:box aboveSubview:g_root.game]; else [v addSubview:box];
}
void front_web_detach(UIView *box) { (void)box; }
// An app of several programs (main.m: dm/programs.txt; DM_EXEC_OUT is set only there). iOS cannot start the app's process again, so oe::ExecuteProgram records the next program and the
// app ends (hle_oe.c); the next start runs it. To spare the player a silent quit, the app names the program on screen for 1.5 s, then schedules a local notification 1 s ahead that
// opens the app again ("Tap to start …"), then ends. Notifications are asked for at the first start of such an app; a player who refuses is asked on screen to open the app again.
// An app of one program that asks to start again (oe::RequestToRelaunchApplication: Super Smash Bros. Ultimate after a language change) cannot either: it asks the player on screen to
// open it again, for 3 s, then ends. No notification there: such an app never asked for them, and a prompt now would come as the app ends
static int multi_program(void) { const char *e = getenv("DM_EXEC_OUT"); return e && *e; }
@interface DmNotifyDelegate : NSObject <UNUserNotificationCenterDelegate>
@end
@implementation DmNotifyDelegate
// The notification can come due before the graceful exit has ended the process: show it anyway, so it waits in the notification centre once the app is gone
- (void)userNotificationCenter:(UNUserNotificationCenter *)c willPresentNotification:(UNNotification *)n withCompletionHandler:(void (^)(UNNotificationPresentationOptions))done {
    (void)c; (void)n; done(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}
@end
static DmNotifyDelegate *g_notify_delegate;
static void front_ios_notify_setup(void) {   // at each start: the delegate, and no notification left from an earlier hand-off (the app is open now)
    if (!multi_program()) return;
    UNUserNotificationCenter *c = UNUserNotificationCenter.currentNotificationCenter;
    g_notify_delegate = [DmNotifyDelegate new]; c.delegate = g_notify_delegate;
    [c removeAllPendingNotificationRequests]; [c removeAllDeliveredNotifications];
}
static void front_ios_notify_ask(void) {   // iOS asks the player only while the choice is not made, so this shows a prompt at the first start alone
    if (!multi_program()) return;
    [UNUserNotificationCenter.currentNotificationCenter requestAuthorizationWithOptions:UNAuthorizationOptionAlert | UNAuthorizationOptionSound completionHandler:^(BOOL granted, NSError *e) {
        LOG("front end: notifications %s%s%s", granted ? "allowed" : "not allowed", e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); }];
}
static int notify_allowed(void) {
    __block UNAuthorizationStatus st = UNAuthorizationStatusNotDetermined; dispatch_semaphore_t got = dispatch_semaphore_create(0);
    [UNUserNotificationCenter.currentNotificationCenter getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *t) { st = t.authorizationStatus; dispatch_semaphore_signal(got); }];
    if (dispatch_semaphore_wait(got, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC))) return 0;
    return st == UNAuthorizationStatusAuthorized || st == UNAuthorizationStatusProvisional || st == UNAuthorizationStatusEphemeral;
}
static void handoff_notice(NSString *text) {   // the game is ending: no sound, and a line on a dark screen in its place
    dm_audio_suspend(1);
    dispatch_async(dispatch_get_main_queue(), ^{
        UIWindow *w = g_root.view.window; if (!w) return;
        UIView *o = [[UIView alloc] initWithFrame:w.bounds]; o.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        o.backgroundColor = [UIColor colorWithWhite:0 alpha:0.85];
        UILabel *lb = [[UILabel alloc] initWithFrame:CGRectInset(o.bounds, 40, 0)]; lb.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        lb.numberOfLines = 0; lb.textAlignment = NSTextAlignmentCenter; lb.textColor = UIColor.whiteColor;
        lb.font = [UIFont systemFontOfSize:22 weight:UIFontWeightSemibold]; lb.text = text;
        [o addSubview:lb]; [w addSubview:o];
    });
}
void front_program_handoff(int index, const char *name) {   // front.h; on the guest thread that called oe::ExecuteProgram or oe::RequestToRelaunchApplication, before the graceful exit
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
void front_run(void (*guest)(void)) { guest(); }   // Already on main.m's big-stack thread

// Topmost presented view controller of the key window (nil if there is no key window).
static UIViewController *front_ios_top_vc(void) {
    UIViewController *vc = nil;
    for (UIScene *s in UIApplication.sharedApplication.connectedScenes)
        if ([s isKindOfClass:UIWindowScene.class])
            for (UIWindow *w in ((UIWindowScene *)s).windows)
                if (w.isKeyWindow) vc = w.rootViewController;
    while (vc.presentedViewController) vc = vc.presentedViewController;
    return vc;
}

// Present a modal alert over whatever is up on the key window, on the main thread.
// If the top controller is mid-presentation or mid-dismissal (e.g. an animated "Save failed" notice
// appearing or closing), wait for its transition to finish and re-query the top controller so the
// dialog still opens cleanly instead of silently cancelling or being refused by UIKit.
// Calls on_refused if no presenter exists or UIKit refuses presentation, so blocking callers never deadlock.
static void front_ios_present_alert_try(int retries, bool reset_pad, UIAlertController *(^build)(void), void (^on_refused)(void)) {
    UIViewController *vc = front_ios_top_vc();
    if (!vc) { if (on_refused) on_refused(); return; }
    if (vc.isBeingPresented || vc.isBeingDismissed) {
        if (retries <= 0) { if (on_refused) on_refused(); return; }
        id<UIViewControllerTransitionCoordinator> tc = vc.transitionCoordinator ?: vc.presentingViewController.transitionCoordinator;
        void (^again)(void) = ^{
            dispatch_async(dispatch_get_main_queue(), ^{
                front_ios_present_alert_try(retries - 1, reset_pad, build, on_refused);
            });
        };
        if (tc) [tc animateAlongsideTransition:nil completion:^(id<UIViewControllerTransitionCoordinatorContext> ctx) { (void)ctx; again(); }];
        else dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            front_ios_present_alert_try(retries - 1, reset_pad, build, on_refused);
        });
        return;
    }
    UIAlertController *ac = build();
    if (reset_pad) dm_gamepad_reset();
    [vc presentViewController:ac animated:YES completion:nil];
    if (!ac.presentingViewController) { if (on_refused) on_refused(); }
}

static void front_ios_present_alert(bool reset_pad, UIAlertController *(^build)(void), void (^on_refused)(void)) {
    dispatch_async(dispatch_get_main_queue(), ^{
        front_ios_present_alert_try(4, reset_pad, build, on_refused);
    });
}

// The account applet offers only choices allowed by the host. Native actions keep
// the choice with the player, including creation, skip and cancellation.
int front_user_select(const front_user *users, int count, int allow_create, int allow_skip) {
    if (!g_layer) return FRONT_USER_CANCEL;
    __block int result = FRONT_USER_CANCEL;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    front_ios_present_alert(true, ^UIAlertController *{
        UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Choose a user" message:@"Choose who will play. Each user keeps separate progress." preferredStyle:UIAlertControllerStyleAlert];
        for (int i = 0; i < count; i++) {
            int slot = users[i].slot;
            // %s reads the C string in the system encoding, not UTF-8: a Japanese nickname came out garbled. Truncated mid-character (nil), the name shows empty
            NSString *name = [NSString stringWithUTF8String:users[i].nickname] ?: @"";
            NSString *title = [NSString stringWithFormat:@"%@ (user %d)%s", name, slot + 1, users[i].open ? " - in use" : ""];
            [alert addAction:[UIAlertAction actionWithTitle:title style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
                (void)a; result = slot; dispatch_semaphore_signal(done);
            }]];
        }
        if (allow_create) [alert addAction:[UIAlertAction actionWithTitle:@"Add user" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
            (void)a; result = FRONT_USER_CREATE; dispatch_semaphore_signal(done);
        }]];
        if (allow_skip) [alert addAction:[UIAlertAction actionWithTitle:@"Skip" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
            (void)a; result = FRONT_USER_SKIP; dispatch_semaphore_signal(done);
        }]];
        [alert addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:^(UIAlertAction *a) {
            (void)a; dispatch_semaphore_signal(done);
        }]];
        return alert;
    }, ^{
        dispatch_semaphore_signal(done);
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return result;
}

// The software keyboard's box for a game that asks for a minimum length (ShowKeyboardArg's, in UTF-16 units): OK works once the text is long enough, as on the Switch, and so does Return.
// With OK only disabled, Return ran Cancel; with OK the preferred action, Return ran it although it was disabled (iOS 27.2)
@interface DmTextMinimum : NSObject <UITextFieldDelegate>
@property (nonatomic) NSUInteger chars;
@property (nonatomic, weak) UIAlertAction *ok;
- (void)check:(UITextField *)field;
@end
@implementation DmTextMinimum
- (void)check:(UITextField *)field { self.ok.enabled = field.text.length >= self.chars; }
- (BOOL)textFieldShouldReturn:(UITextField *)field { return field.text.length >= self.chars; }
@end

// Software keyboard: show a UIAlertController on the main thread, the calling thread waits for the result
int front_text_input(const char *title, const char *sub, const char *guide, const char *initial, int min_chars, int max_chars, char *out, int out_cap) {
    (void)max_chars;
    if (!g_layer) return -1;
    __block int r = 0; __block NSString *text = nil;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    NSString *t = title && *title ? @(title) : @"", *m = [NSString stringWithFormat:@"%s%s%s", sub ? sub : "", sub && *sub && guide && *guide ? "\n" : "", guide ? guide : ""];
    NSString *init = initial ? @(initial) : @"", *ph = guide ? @(guide) : @"";
    NSUInteger min_len = min_chars > 0 ? (NSUInteger)min_chars : 0;
    if (min_len > 1) m = [m stringByAppendingFormat:@"%sAt least %lu characters are needed here.", m.length ? "\n" : "", (unsigned long)min_len];   // why OK is disabled
    front_ios_present_alert(true, ^UIAlertController *{
        UIAlertController *ac = [UIAlertController alertControllerWithTitle:t message:m preferredStyle:UIAlertControllerStyleAlert];
        [ac addTextFieldWithConfigurationHandler:^(UITextField *f) { f.text = init; f.placeholder = ph; }];
        UITextField *field = ac.textFields.firstObject;
        UIAlertAction *ok = [UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:^(UIAlertAction *x) { (void)x; r = 1; text = field.text; dispatch_semaphore_signal(done); }];
        if (min_len) {
            DmTextMinimum *rule = [DmTextMinimum new]; rule.chars = min_len; rule.ok = ok;
            [rule check:field]; field.delegate = rule;
            [field addAction:[UIAction actionWithHandler:^(UIAction *x) { [rule check:x.sender]; }] forControlEvents:UIControlEventEditingChanged];   // also keeps rule while the box is up: a delegate is weak
        }
        [ac addAction:ok];
        [ac addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:^(UIAlertAction *x) { (void)x; dispatch_semaphore_signal(done); }]];
        return ac;
    }, ^{
        dispatch_semaphore_signal(done);
    });
    // The guest clock keeps running meanwhile, as on the Switch (hle_swkbd.c): a freeze here as well stopped Octopath Traveler 0's frame loop for as long as the box was up and made its sound stutter
    // (4,977 ms and 2,577 ms frames, 5,181 wakeups a second). The inline keyboard freezes around its own call (hle_swkbd.c)
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    if (!r) return 0;
    snprintf(out, out_cap, "%s", text.UTF8String ? text.UTF8String : "");
    return 1;
}

// Error applet dialog (front.h): a UIAlertController on the main thread while the guest thread waits until dismissed. OK only: an iOS app does not terminate itself, and the
// player can leave a game repeating an error from the app switcher. Resets gamepad/touch inputs and guards presentation transitions/refusals via front_ios_present_alert so it never deadlocks.
int front_message(const char *title, const char *text) {
    if (!g_layer) return -1;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    // stringWithUTF8String: both texts are UTF-8 (hle_err.c validates guest text) and taken as literal data; nil only on invalid UTF-8, shown empty.
    NSString *t = (title ? [NSString stringWithUTF8String:title] : nil) ?: @"", *m = (text ? [NSString stringWithUTF8String:text] : nil) ?: @"";
    __block int shown = 0;
    front_ios_present_alert(true, ^UIAlertController *{
        UIAlertController *ac = [UIAlertController alertControllerWithTitle:t message:m preferredStyle:UIAlertControllerStyleAlert];
        [ac addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:^(UIAlertAction *x) { (void)x; dispatch_semaphore_signal(done); }]];
        shown = 1;
        return ac;
    }, ^{
        shown = 0;
        dispatch_semaphore_signal(done);
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return shown ? 1 : -1;
}

// Screenshots: the in-game menu's Take Screenshot, or a controller's Capture / Share button, captures the next presented frame asynchronously at the game's cropped presented
// resolution (before screen scaling and without touch/menu overlays; SDR games skip the inverse tone map and PQ HDR games decode to SDR through present_route into BGRA8Unorm).
// Saves directly to the Photos library (add-only permission requested on first use), falling back to DM_ALBUM_DIR (Documents/album/, visible in Files) if Photos is unavailable or denied.
static UIView *g_shot_toast;
static uint64_t g_shot_seq;
static NSString *shot_fallback_dir(void) {
    const char *env = getenv("DM_ALBUM_DIR");
    if (env && *env) return @(env);
    NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
    return docs.length ? [docs stringByAppendingPathComponent:@"album"] : nil;
}
static void shot_flash(void) {
    UIView *host = g_root.view; if (!host) return;
    UIView *f = [[UIView alloc] initWithFrame:host.bounds];
    f.backgroundColor = UIColor.whiteColor; f.alpha = 0.55f; f.userInteractionEnabled = NO;
    f.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [host addSubview:f];
    [UIView animateWithDuration:0.35 animations:^{ f.alpha = 0.0f; } completion:^(BOOL done) { (void)done; [f removeFromSuperview]; }];
}
static void status_toast(NSString *text, NSString *symbol, int flash, int autohide) {
    UIView *host = g_root.view; if (!host) return;
    if (flash) shot_flash();
    [g_shot_toast removeFromSuperview];
    UILabel *label = [UILabel new]; label.text = text; label.font = [UIFont systemFontOfSize:15 weight:UIFontWeightSemibold]; label.textColor = UIColor.whiteColor;
    UIImageView *icon = [[UIImageView alloc] initWithImage:[UIImage systemImageNamed:symbol]]; icon.tintColor = UIColor.whiteColor;
    UIStackView *row = [[UIStackView alloc] initWithArrangedSubviews:@[icon, label]]; row.spacing = 8; row.alignment = UIStackViewAlignmentCenter;
    row.translatesAutoresizingMaskIntoConstraints = NO;
    UIView *pill = [UIView new]; pill.backgroundColor = [UIColor colorWithWhite:0 alpha:0.7]; pill.layer.cornerRadius = 20;
    pill.userInteractionEnabled = NO; pill.translatesAutoresizingMaskIntoConstraints = NO;
    [pill addSubview:row]; [host addSubview:pill];
    UILayoutGuide *safe = host.safeAreaLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [row.leadingAnchor constraintEqualToAnchor:pill.leadingAnchor constant:16], [row.trailingAnchor constraintEqualToAnchor:pill.trailingAnchor constant:-16],
        [row.centerYAnchor constraintEqualToAnchor:pill.centerYAnchor], [pill.heightAnchor constraintEqualToConstant:40],
        [pill.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor constant:16], [pill.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor constant:-16]]];
    g_shot_toast = pill; pill.alpha = 0.0f;
    [UIView animateWithDuration:0.2 animations:^{ pill.alpha = 1.0f; }];
    if (!autohide) return;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.2 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        if (g_shot_toast != pill) return;
        [UIView animateWithDuration:0.3 animations:^{ pill.alpha = 0.0f; } completion:^(BOOL done) { (void)done; if (g_shot_toast == pill) { [pill removeFromSuperview]; g_shot_toast = nil; } }];
    });
}
static void shot_toast(NSString *text, int flash) { status_toast(text, @"camera.fill", flash, 1); }
static void shot_toast_main(NSString *text, int flash) {
    if ([NSThread isMainThread]) { shot_toast(text, flash); return; }
    dispatch_async(dispatch_get_main_queue(), ^{ shot_toast(text, flash); });
}
static NSString *shot_save_fallback(NSString *tmp) {
    NSFileManager *fm = [NSFileManager new];
    NSString *dir = shot_fallback_dir();
    if (!dir.length || ![fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil]) {
        unlink(tmp.fileSystemRepresentation);
        return nil;
    }
    NSDateFormatter *df = [NSDateFormatter new];
    df.dateFormat = @"yyyy-MM-dd 'at' HH.mm.ss";
    df.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    NSString *stamp = [df stringFromDate:NSDate.date];
    const char *src = tmp.fileSystemRepresentation;
    for (int n = 1; n <= 999; n++) {
        NSString *name = n == 1 ? [NSString stringWithFormat:@"%@.png", stamp] : [NSString stringWithFormat:@"%@-%d.png", stamp, n];
        NSString *dst = [dir stringByAppendingPathComponent:name];
        if (link(src, dst.fileSystemRepresentation) == 0) { unlink(src); return dst; }
        if (errno == EEXIST) continue;
        if (errno == EXDEV) {
            if ([fm copyItemAtPath:tmp toPath:dst error:nil]) { unlink(src); return dst; }
            if ([fm fileExistsAtPath:dst]) continue;
        }
        break;
    }
    unlink(src);
    return nil;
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
    if (!wrote) {
        unlink(tmp.fileSystemRepresentation);
        LOG("[RED] front end: screenshot PNG encode failed (%zux%zu)", w, h);
        shot_toast_main(@"Screenshot not saved", 0);
        return;
    }
    // Guard against TCC SIGABRT in custom front ends or harnesses that omit NSPhotoLibraryAddUsageDescription
    id usage = [NSBundle.mainBundle objectForInfoDictionaryKey:@"NSPhotoLibraryAddUsageDescription"];
    if (![usage isKindOfClass:NSString.class] || ![usage length]) {
        shot_finish_fallback(tmp, "NSPhotoLibraryAddUsageDescription missing from Info.plist", 0);
        return;
    }
    void (^commit)(PHAuthorizationStatus) = ^(PHAuthorizationStatus st) {
        if (st != PHAuthorizationStatusAuthorized && st != PHAuthorizationStatusLimited) {
            shot_finish_fallback(tmp, "Photos add permission not granted", 0);
            return;
        }
        [[PHPhotoLibrary sharedPhotoLibrary] performChanges:^{
            [PHAssetChangeRequest creationRequestForAssetFromImageAtFileURL:[NSURL fileURLWithPath:tmp]];
        } completionHandler:^(BOOL success, NSError *error) {
            if (success) {
                unlink(tmp.fileSystemRepresentation);
                LOG("front end: screenshot saved to Photos (%zux%zu)", w, h);
                shot_toast_main(@"Screenshot saved to Photos", 0);
            } else {
                shot_finish_fallback(tmp, error.localizedDescription.UTF8String ?: "Photos import failed", 1);
            }
        }];
    };
    PHAuthorizationStatus st = [PHPhotoLibrary authorizationStatusForAccessLevel:PHAccessLevelAddOnly];
    if (st == PHAuthorizationStatusNotDetermined) [PHPhotoLibrary requestAuthorizationForAccessLevel:PHAccessLevelAddOnly handler:commit];
    else commit(st);
}
static void shot_capture_cb(void *cgimage, void *ctx) {
    uint64_t seq = (uint64_t)(uintptr_t)ctx;
    if (!cgimage) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (seq == g_shot_seq) shot_toast(@"Screenshot not saved", 0);
        });
        return;
    }
    CGImageRef img = CGImageRetain((CGImageRef)cgimage);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        shot_import_photos(img);
        CGImageRelease(img);
    });
}
void front_screenshot_take(void) {
    if (![NSThread isMainThread]) { dispatch_async(dispatch_get_main_queue(), ^{ front_screenshot_take(); }); return; }
    if (!g_root || !g_layer || UIApplication.sharedApplication.applicationState != UIApplicationStateActive) return;
    uint64_t seq = ++g_shot_seq;
    shot_toast(@"Saving screenshot…", 1);
    uint64_t cap = dm_gfx_capture_next(shot_capture_cb, (void *)(uintptr_t)seq);
    // Cancel only if no frame presents within 3 s; once grab_capture pops the callback, cancel is a no-op and never races with the Photos permission alert.
    if (cap) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        dm_gfx_capture_cancel(cap);
    });
}

// Clean in-game quit (GameMenu.swift): when a game holds Horizon's exit lock (nn::oe::EnterExitRequestHandlingSection),
// deliver AppletMessage 4 (ExitRequest) and wait up to Horizon's 15 s timeout for LeaveExitRequestHandlingSection so
// buffered saves are written and committed (The Wolf Among Us Remastered, GitHub issue #4317; KINGDOM HEARTS II FINAL MIX, #4008).
// Then flush any newly committed cloud saves and run dm_host_shutdown() for a clean pipeline archive, session event and exit.
static _Atomic int g_quit_started;
static _Atomic int g_quit_finishing;
static _Atomic uint64_t g_quit_gen;
static _Atomic uint64_t g_quit_timeout_ns = 15ull * NSEC_PER_SEC;
static void ios_quit_finish(uint64_t gen) {
    if (atomic_load(&g_quit_gen) != gen || atomic_exchange(&g_quit_finishing, 1)) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        if (!save_sync_flush(5000))
            LOG("front end: the save did not reach the cloud before quitting; it goes at the next start");
        dm_host_shutdown("in-game quit");
    });
}
// Called on the guest thread from LeaveExitRequestHandlingSection once depth returns to 0 after message 4.
// Never returns to the guest: matches front_mac.m quit_after_unlock so the guest cannot start a second teardown
// while the background queue flushes cloud saves and shuts the host down.
static _Noreturn void ios_quit_after_unlock(void) {
    ios_quit_finish(atomic_load(&g_quit_gen));
    for (;;) pause();
}
void front_ios_quit_reset_for_test(uint64_t timeout_ns) {
    atomic_fetch_add(&g_quit_gen, 1);
    atomic_store(&g_quit_started, 0);
    atomic_store(&g_quit_finishing, 0);
    atomic_store(&g_quit_timeout_ns, timeout_ns ? timeout_ns : 15ull * NSEC_PER_SEC);
}
void front_ios_quit(void) {
    if (![NSThread isMainThread]) { dispatch_async(dispatch_get_main_queue(), ^{ front_ios_quit(); }); return; }
    if (!g_layer) return;
    if (atomic_exchange(&g_quit_started, 1)) return;
    uint64_t gen = atomic_load(&g_quit_gen);
    dm_gamepad_reset();
    if (!dm_oe_request_exit(ios_quit_after_unlock)) {
        status_toast(@"Quitting…", @"rectangle.portrait.and.arrow.right", 0, 0);
        ios_quit_finish(gen);
        return;
    }
    status_toast(@"Saving and quitting…", @"rectangle.portrait.and.arrow.right", 0, 0);
    uint64_t wait_ns = atomic_load(&g_quit_timeout_ns);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)wait_ns),
                   dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        if (atomic_load(&g_quit_gen) != gen || atomic_load(&g_quit_finishing)) return;
        LOG("[RED] oe: the game did not leave the exit request handling section within %.1f s of message 4: quitting anyway, as Horizon ends it",
            wait_ns / 1e9);
        ios_quit_finish(gen);
    });
}

// Save write failed (most likely the phone's storage is full): show a notice on the main thread without blocking the game. hle_fs.c calls this when a save transaction is refused or a mount has to fall back to read-only;
// the iOS front end used not to implement it, so there was only a log line and the player never learned that progress was not being saved
void front_save_failed(int err) {
    LOG("front end: save data write failed errno=%d, telling the player", err);
    front_ios_present_alert(false, ^UIAlertController *{
        NSString *m = err == ENOSPC ? @"Storage is full, so progress was not saved. Free up space and save again."
                                    : [NSString stringWithFormat:@"Saving failed (errno %d); progress was not saved.", err];
        UIAlertController *a = [UIAlertController alertControllerWithTitle:@"Save failed" message:m preferredStyle:UIAlertControllerStyleAlert];
        [a addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
        return a;
    }, ^{
        LOG("[RED] front end: no window for the save-failure alert errno=%d", err);
    });
}

// Audio session: the frames RemoteIO asks for in each callback follow the I/O buffer duration, about 21 ms by default on iOS (1024 frames at 48 kHz). The game keeps only 4 blocks × 5 ms = 20 ms in flight,
// so every callback came up 1.3 ms short and was zero-filled, about 47 gaps per second (crackling; reproducible on the Mac by forcing 1024-frame callbacks: 1999 underruns in 2000 callbacks). Ask for 5 ms and the system picks the nearest it supports;
// the category is Playback, as a game's or media app's: the ring / silent switch does not mute it (the default SoloAmbient follows the switch, which silenced the game whenever the phone was on silent) and it still interrupts other apps' audio.
// Set once at boot and again on return to the foreground (the system may reset it after an interruption)
static pthread_mutex_t g_session_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_session_off;   // under g_session_lock: the last activation failed (another app or a call still held the session): tried again when the app becomes active
static int g_audio_mic_active;   // under g_session_lock: 1 while live microphone capture needs PlayAndRecord
static _Atomic int g_audio_bg, g_audio_intr;
// Default to stereo (2 channels, clamped to the route's maximum on mono routes): unlike macOS, iOS has no HDMI speaker-layout setting or API
// (AVAudioSession.supportedOutputChannelLayouts is empty for HDMI), and many USB-C HDMI adapters and TVs advertise 6-8 channels in EDID while only playing 2-ch LPCM.
// Set DM_AUDIO_CHANNELS=6 (or 0 / auto) for 5.1 on routes with maximumOutputNumberOfChannels >= 6. Asked at activation and on each route change (front_ios_audio_watch),
// including an explicit 2-channel request when an HDMI route opens at 6 channels on its own (GitHub issue #3826)
static void front_ios_audio_channels(AVAudioSession *s) {
    NSError *e = nil;
    NSInteger most = s.maximumOutputNumberOfChannels;
    const char *env = getenv("DM_AUDIO_CHANNELS");
    dm_ios_audio_channel_plan plan = dm_ios_audio_channel_plan_for(most, s.outputNumberOfChannels, s.preferredOutputNumberOfChannels, env);
    if (plan.invalid_env)
        LOG("audio session: ignoring invalid DM_AUDIO_CHANNELS=\"%s\"; using stereo (expected 2, 6, 0, or auto)", env);
    if (plan.capped)
        LOG("audio session: output channels capped to 2 (%s)", plan.from_env ? "DM_AUDIO_CHANNELS" : "iOS default; set DM_AUDIO_CHANNELS=6 for 5.1");
    if (plan.set_preferred && ![s setPreferredOutputNumberOfChannels:plan.want error:&e])
        LOG("[RED] audio session: %ld output channels could not be set: %s", (long)plan.want, e.localizedDescription.UTF8String);
    LOG("audio session: route %s, output channels %ld (route maximum %ld)", s.currentRoute.outputs.firstObject.portType.UTF8String ?: "(none)", (long)s.outputNumberOfChannels, (long)most);
}
static AVAudioSessionCategoryOptions front_ios_session_options(unsigned mask) {
    AVAudioSessionCategoryOptions opts = 0;
    if (mask & DM_IOS_AUDIO_OPT_MIX) opts |= AVAudioSessionCategoryOptionMixWithOthers;
    if (mask & DM_IOS_AUDIO_OPT_DEFAULT_SPEAKER) opts |= AVAudioSessionCategoryOptionDefaultToSpeaker;
    if (mask & DM_IOS_AUDIO_OPT_ALLOW_BT_A2DP) opts |= AVAudioSessionCategoryOptionAllowBluetoothA2DP;
    if (mask & DM_IOS_AUDIO_OPT_ALLOW_AIRPLAY) opts |= AVAudioSessionCategoryOptionAllowAirPlay;
    if (mask & DM_IOS_AUDIO_OPT_OVERRIDE_MUTED_MIC) opts |= AVAudioSessionCategoryOptionOverrideMutedMicrophoneInterruption;
    return opts;
}
static int front_ios_audio_session_locked(void) {
    AVAudioSession *s = AVAudioSession.sharedInstance; NSError *e = nil;
    // Stay in Playback whenever mic capture is inactive (default), mixing with other apps only while muted.
    // Under PlayAndRecord, default to the main speaker, preserve Bluetooth A2DP stereo output and AirPlay,
    // and keep audio playing if a hardware mute (e.g. closed iPad Smart Folio) silences the built-in mic.
    dm_ios_audio_session_plan plan = dm_ios_audio_session_plan_for(g_audio_mic_active, dm_audio_muted());
    AVAudioSessionCategory cat = plan.play_and_record ? AVAudioSessionCategoryPlayAndRecord : AVAudioSessionCategoryPlayback;
    AVAudioSessionCategoryOptions opts = front_ios_session_options(plan.options);
    if (![s setCategory:cat mode:AVAudioSessionModeDefault options:opts error:&e]) {
        LOG("[RED] audio session category (%s) could not be set: %s", plan.play_and_record ? "PlayAndRecord" : "Playback", e.localizedDescription.UTF8String);
        if (plan.play_and_record) return -1;
    }
    [s setPreferredSampleRate:48000 error:nil];
    if (![s setPreferredIOBufferDuration:0.005 error:&e]) LOG("[RED] audio session I/O buffer duration could not be set: %s", e.localizedDescription.UTF8String);
    g_session_off = ![s setActive:YES error:&e];
    if (g_session_off) LOG("[RED] audio session activation failed: %s", e.localizedDescription.UTF8String);
    LOG("audio session: %s, sample rate %.0f Hz, I/O buffer %.2f ms (asked for 5 ms)", plan.play_and_record ? "PlayAndRecord" : "Playback", s.sampleRate, s.IOBufferDuration * 1000);
    front_ios_audio_channels(s);
    return g_session_off ? -1 : 0;
}
void front_ios_audio_session(void) {
    pthread_mutex_lock(&g_session_lock);
    (void)front_ios_audio_session_locked();
    pthread_mutex_unlock(&g_session_lock);
}
int dm_ios_audio_session_set_input(int active) {
    int want = active ? 1 : 0;
    pthread_mutex_lock(&g_session_lock);
    if (atomic_load_explicit(&g_audio_bg, memory_order_acquire) || atomic_load_explicit(&g_audio_intr, memory_order_acquire)) {
        if (!want) g_audio_mic_active = 0;
        pthread_mutex_unlock(&g_session_lock);
        return want ? -1 : 0;
    }
    if (g_audio_mic_active == want && !g_session_off) {
        pthread_mutex_unlock(&g_session_lock);
        return 0;
    }
    int prev = g_audio_mic_active;
    g_audio_mic_active = want;
    int rc = front_ios_audio_session_locked();
    if (rc != 0 && want) g_audio_mic_active = prev;
    pthread_mutex_unlock(&g_session_lock);
    return rc;
}
static void front_ios_audio_session_retry(int force) {
    pthread_mutex_lock(&g_session_lock);
    if (force || g_session_off) (void)front_ios_audio_session_locked();
    pthread_mutex_unlock(&g_session_lock);
}
// The channels the route takes now (hle_audio.c decides the output from it: six only when the session has six)
int dm_ios_output_channels(void) { return (int)AVAudioSession.sharedInstance.outputNumberOfChannels; }

// Real audio output is suspended (the silent sink paces the game) while the app is in the background or another audio session has interrupted ours (Siri, an alarm, a call).
// Without the interruption observer the AudioUnits stayed "started" while iOS no longer called them, and a game waiting for its buffers back lost its sound until restart.
// All of this runs on the main queue, like the scene callbacks
static void front_ios_audio_apply(void) {
    int suspended = atomic_load_explicit(&g_audio_bg, memory_order_acquire) || atomic_load_explicit(&g_audio_intr, memory_order_acquire);
    dm_audio_suspend(suspended);
    dm_audio_input_suspend(suspended);
}
static void front_ios_audio_mute_changed(void) {
    if (!atomic_load_explicit(&g_audio_bg, memory_order_acquire) && !atomic_load_explicit(&g_audio_intr, memory_order_acquire)) front_ios_audio_session();
}
static BOOL front_ios_same_outputs(NSArray<AVAudioSessionPortDescription *> *previous, NSArray<AVAudioSessionPortDescription *> *current) {
    if (previous.count != current.count) return NO;
    for (NSUInteger i = 0; i < current.count; i++) {
        AVAudioSessionPortDescription *a = previous[i], *b = current[i];
        if (![a.UID isEqualToString:b.UID] || ![a.portType isEqualToString:b.portType]) return NO;
    }
    return YES;
}
static void front_ios_audio_watch(void) {
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    [nc addObserverForName:AVAudioSessionInterruptionNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        NSUInteger type = [n.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue], reason = [n.userInfo[AVAudioSessionInterruptionReasonKey] unsignedIntegerValue];
        if (type == AVAudioSessionInterruptionTypeBegan) { LOG("audio session: interrupted (reason %lu)", (unsigned long)reason); atomic_store_explicit(&g_audio_intr, 1, memory_order_release); }
        else {
            LOG("audio session: interruption ended"); atomic_store_explicit(&g_audio_intr, 0, memory_order_release);
            if (!atomic_load_explicit(&g_audio_bg, memory_order_acquire)) front_ios_audio_session();
        }
        front_ios_audio_apply();
    }];
    // Reapply the channel preference first. A changed output can also interrupt callbacks at the same channel count.
    [nc addObserverForName:AVAudioSessionRouteChangeNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        NSUInteger reason = [n.userInfo[AVAudioSessionRouteChangeReasonKey] unsignedIntegerValue];
        AVAudioSession *session = AVAudioSession.sharedInstance;
        AVAudioSessionRouteDescription *previous = n.userInfo[AVAudioSessionRouteChangePreviousRouteKey];
        BOOL moved = previous ? !front_ios_same_outputs(previous.outputs, session.currentRoute.outputs)
                              : reason != AVAudioSessionRouteChangeReasonCategoryChange;
        int old_channels = dm_audio_route();
        int new_channels = session.outputNumberOfChannels >= 6 ? 6 : 2;
        if (!moved && reason == AVAudioSessionRouteChangeReasonCategoryChange && new_channels == old_channels) return;
        front_ios_audio_channels(session);
        if (moved || (session.outputNumberOfChannels >= 6 ? 6 : 2) != old_channels) {
            LOG("audio session: output route changed (reason %lu)", (unsigned long)reason);
            dm_audio_route_changed();
        }
    }];
    [nc addObserverForName:AVAudioSessionMediaServicesWereResetNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
        (void)n; LOG("audio session: the media services were reset; setting the session and the outputs up again");
        front_ios_audio_session(); dm_audio_reset(); dm_audio_input_reset();
    }];
}

// Scene lifecycle (called by SceneDelegate in main.m): 0 resign active, 1 enter background, 2 return to foreground, 3 become active.
// The screen stays on while the game is active: only touches reset the idle timer, so with a controller (or during a cutscene) the screen dimmed and locked mid-game
// Cloud saves (save_sync.h): what the game committed goes out before iOS suspends the app, without the sender's quiet wait. iOS gives a background task about half a minute
static void save_sync_background(void) {
    UIApplication *app = UIApplication.sharedApplication;
    __block UIBackgroundTaskIdentifier task = UIBackgroundTaskInvalid;
    void (^end)(void) = ^{ if (task != UIBackgroundTaskInvalid) { [app endBackgroundTask:task]; task = UIBackgroundTaskInvalid; } };   // on the main queue, as the expiry handler runs
    task = [app beginBackgroundTaskWithName:@"cloud save" expirationHandler:end];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        if (!save_sync_flush(20000)) LOG("front end: the save did not reach the cloud before the app was suspended; it goes after the next save or at the next start");
        dispatch_async(dispatch_get_main_queue(), end);
    });
}

void front_ios_focus_event(int ev) {
    if (!g_layer) return;
    switch (ev) {
        case 0: dm_movie_active(0); dm_gamepad_inactive(); dm_focus_set(2); break;
        case 1:
            UIApplication.sharedApplication.idleTimerDisabled = NO;
            dm_focus_set(3);
            atomic_store_explicit(&g_audio_bg, 1, memory_order_release);
            front_ios_audio_apply();
            guest_clock_freeze_for(1, 1);
            save_sync_background();
            dm_gfx_suspend(1);
            break;
        case 2: dm_gfx_suspend(0); guest_clock_freeze_for(1, 0); front_ios_audio_session(); atomic_store_explicit(&g_audio_bg, 0, memory_order_release); front_ios_audio_apply(); dm_focus_set(2); break;
        case 3:   // Becoming active again also ends an interruption whose "ended" never came (not every one sends it), and retries a session that would not activate on the way back
            UIApplication.sharedApplication.idleTimerDisabled = YES;
            if (atomic_exchange_explicit(&g_audio_intr, 0, memory_order_acq_rel)) {
                LOG("audio session: active again with no interruption-ended notice; resuming");
                front_ios_audio_session_retry(1);
            } else {
                front_ios_audio_session_retry(0);
            }
            front_ios_audio_apply(); dm_gamepad_active(); dm_focus_set(1); dm_movie_active(1);
            dm_prewarm_upload_schedule();
            break;
    }
}
