// A stub of the visionOS front (vision_front.h) for the simulator harness. In place of the game it draws a test picture into a CAMetalLayer at 60 Hz,
// copies each frame to the curved mesh through vision_present_mirror when the mirror is on, and counts the pause calls the model makes.
// It presents the way nvn_mtl.m present_now does on the headset: a 2560x1440 BGRA8Unorm drawable, a shared event signalled after the frame's GPU
// work, and the mirror called straight after the commit with that event, before the frame is drawn.
// The counts are on screen and in the "guest.state" accessibility label, which the UI test reads.
#import <UIKit/UIKit.h>
#import <QuartzCore/CAMetalLayer.h>
#import <Metal/Metal.h>
#import "vision_front.h"

void vision_present_mirror(void *texture, void *event, uint64_t value);   // EngineBridge.swift
long vision_mirror_copied(void);   // EngineBridge.swift

static int g_pauses, g_resumes, g_paused, g_mirror, g_touches;
static CAMetalLayer *g_layer;
static UIView *g_game;
static UILabel *g_state;

// Every engine call is also appended to Documents/shell.log, which a test run can read back (simctl get_app_container ... data).
static void shell_log(NSString *line) {
    NSLog(@"shell: %@", line);
    static NSFileHandle *file;
    if (!file) {
        NSString *path = [NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject stringByAppendingPathComponent:@"shell.log"];
        [NSFileManager.defaultManager createFileAtPath:path contents:nil attributes:nil];
        file = [NSFileHandle fileHandleForWritingAtPath:path];
    }
    [file writeData:[[NSString stringWithFormat:@"%.3f %@\n", CACurrentMediaTime(), line] dataUsingEncoding:NSUTF8StringEncoding]];
}

static void state_refresh(void) {
    g_state.text = [NSString stringWithFormat:@"%@ · pauses %d · resumes %d · touches %d%@", g_paused ? @"paused" : @"running", g_pauses, g_resumes, g_touches,
                    g_mirror ? [NSString stringWithFormat:@" · curved · mirrored %ld", vision_mirror_copied()] : @""];
    g_state.accessibilityLabel = g_state.text;
}

@interface ShellGameView : UIView
@end
@implementation ShellGameView
+ (Class)layerClass { return CAMetalLayer.class; }
- (void)touchesBegan:(NSSet<UITouch *> *)t withEvent:(UIEvent *)e { (void)t; (void)e; g_touches++; shell_log(@"flat touch"); state_refresh(); }
@end

@interface ShellVC : UIViewController
@end
@implementation ShellVC {
    id<MTLDevice> _device;
    id<MTLCommandQueue> _queue;
    id<MTLTexture> _art;
    id<MTLSharedEvent> _presented;
    uint64_t _presents;
    CADisplayLink *_link;
    NSUInteger _frame;
}
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.blackColor;
    _device = MTLCreateSystemDefaultDevice();
    _queue = [_device newCommandQueue];
    ShellGameView *game = [[ShellGameView alloc] initWithFrame:self.view.bounds];
    game.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    g_layer = (CAMetalLayer *)game.layer;
    g_layer.device = _device;
    g_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    g_layer.framebufferOnly = NO;
    g_layer.drawableSize = CGSizeMake(2560, 1440);   // locked at the window's pixel size, as vision_lock_drawable does for the game on the headset
    _presented = [_device newSharedEvent];
    [self.view addSubview:game];
    g_game = game;
    g_state = [[UILabel alloc] initWithFrame:CGRectMake(24, 24, 900, 44)];
    g_state.font = [UIFont monospacedSystemFontOfSize:22 weight:UIFontWeightSemibold];
    g_state.textColor = UIColor.whiteColor;
    g_state.accessibilityIdentifier = @"guest.state";
    [self.view addSubview:g_state];
    state_refresh();
}
- (void)viewDidAppear:(BOOL)animated {
    [super viewDidAppear:animated];
    if (_link) return;
    _link = [self.view.window.windowScene displayLinkWithTarget:self selector:@selector(tick:)];
    [_link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [NSNotificationCenter.defaultCenter postNotificationName:@"dm.vision.play" object:nil];
        [NSNotificationCenter.defaultCenter postNotificationName:@"dm.vision.picture" object:nil userInfo:@{@"w": @1280, @"h": @720}];
    });
}
// The test picture: a grid, a frame counter and the guest state, so a still frame shows the pause and the curved copy shows the same picture.
- (void)paint {
    const int w = 2560, h = 1440;
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(NULL, w, h, 8, w * 4, cs, (CGBitmapInfo)kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little);
    CGColorSpaceRelease(cs);
    CGContextScaleCTM(ctx, 2, 2);   // drawn in 1280x720 units
    CGContextSetRGBFillColor(ctx, 0.05, 0.12, 0.25, 1); CGContextFillRect(ctx, CGRectMake(0, 0, 1280, 720));
    CGContextSetRGBStrokeColor(ctx, 0.3, 0.6, 1, 1); CGContextSetLineWidth(ctx, 2);
    for (int x = 0; x <= 1280; x += 80) { CGContextMoveToPoint(ctx, x, 0); CGContextAddLineToPoint(ctx, x, 720); }
    for (int y = 0; y <= 720; y += 80) { CGContextMoveToPoint(ctx, 0, y); CGContextAddLineToPoint(ctx, 1280, y); }
    CGContextStrokePath(ctx);
    CGFloat sweep = (CGFloat)(_frame % 240) / 240.0 * 1280;
    CGContextSetRGBFillColor(ctx, 1, 0.55, 0.1, 1); CGContextFillRect(ctx, CGRectMake(sweep, 300, 120, 120));
    UIGraphicsPushContext(ctx);
    CGContextTranslateCTM(ctx, 0, 720); CGContextScaleCTM(ctx, 1, -1);
    NSString *title = [NSString stringWithFormat:@"nxnative stub engine · frame %lu", (unsigned long)_frame];
    [title drawAtPoint:CGPointMake(40, 560) withAttributes:@{NSFontAttributeName: [UIFont boldSystemFontOfSize:48], NSForegroundColorAttributeName: UIColor.whiteColor}];
    UIGraphicsPopContext();
    if (!_art) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:w height:h mipmapped:NO];
        _art = [_device newTextureWithDescriptor:d];
    }
    [_art replaceRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0 withBytes:CGBitmapContextGetData(ctx) bytesPerRow:w * 4];
    CGContextRelease(ctx);
}
- (void)tick:(CADisplayLink *)link {
    (void)link;
    if (!g_paused) _frame++;   // a paused guest presents its last frame again
    if (!_art || _frame % 4 == 0) [self paint];
    id<CAMetalDrawable> drawable = [g_layer nextDrawable];
    if (!drawable) return;
    id<MTLCommandBuffer> cb = [_queue commandBuffer];
    id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
    [blit copyFromTexture:_art toTexture:drawable.texture];
    [blit endEncoding];
    id<MTLTexture> presented = drawable.texture;
    uint64_t n = ++_presents;
    [cb encodeSignalEvent:_presented value:n];
    [cb presentDrawable:drawable];
    [cb commit];
    if (g_mirror) vision_present_mirror((__bridge void *)presented, (__bridge void *)_presented, n);   // like present_now: right after the commit
    if (g_mirror && n % 30 == 0) state_refresh();
}
@end

// UI tests launch with --reset-settings so a run that stopped half way (curve left on) cannot change the next run's starting state.
int front_player_prepare(void) {
    if ([NSProcessInfo.processInfo.arguments containsObject:@"--reset-settings"])
        for (NSString *key in @[@"vision.dimming", @"vision.curved", @"vision.curveAmount"]) [NSUserDefaults.standardUserDefaults removeObjectForKey:key];
    return 1;
}
UIViewController *vision_root_controller(void) { return [ShellVC new]; }
void vision_focus(int ev) { shell_log([NSString stringWithFormat:@"focus %d", ev]); }
void vision_set_scene_id(const char *ident) { (void)ident; }
void vision_lock_drawable(void) {}
void vision_mirror_set(int on) { shell_log([NSString stringWithFormat:@"mirror %d", on]); g_mirror = on; state_refresh(); }
void vision_picture_hidden(int hidden) {
    g_game.alpha = hidden ? 0 : 1;
    g_game.superview.backgroundColor = hidden ? UIColor.clearColor : UIColor.blackColor;
}
int vision_controller_connected(void) { return 0; }
int vision_frame_desc(int *w, int *h, int *hdr) {
    if (!g_layer) return 0;
    if (w) *w = (int)g_layer.drawableSize.width;
    if (h) *h = (int)g_layer.drawableSize.height;
    if (hdr) *hdr = 0;
    return 1;
}
void vision_touch_replace(const uint32_t *ids, const float *x, const float *y, int n) { (void)ids; (void)x; (void)y; if (n > 0) g_touches++; state_refresh(); }
void vision_log(const char *line) { shell_log(@(line)); }
int vision_fps_state(int *fps) { if (fps) *fps = -1; return 0; }   // the harness has no counter
void vision_settings_open(int on) { shell_log(on ? @"settings open" : @"settings closed"); }
void vision_pause(int on) {
    shell_log(on ? @"pause" : @"resume");
    if (on) g_pauses++; else g_resumes++;
    g_paused = on;
    state_refresh();
}
