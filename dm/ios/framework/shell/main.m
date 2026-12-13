// The smallest app that hosts a game framework (DmGame.h): it loads Frameworks/DmGame.framework, points the game at the files the player put in its Documents
// folder (data/, shaders/, pipelines/: the build's folder, dm/ios/tools/build_framework.sh), starts it in its window and logs what the game reports. A check of
// the framework's contract on a device, and the example docs/frontends.md points to.
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include "../DmGame.h"

static struct {
    int (*api)(void);
    const char *(*start)(void);
    void *(*view_controller)(void);
    void (*set_event_handler)(void (*)(dm_game_event, void *), void *);
    void (*focus)(int);
    void (*stop)(void);
} g;

static NSString *documents(void) { return NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES)[0]; }

static void note(NSString *line) {
    NSString *path = [documents() stringByAppendingPathComponent:@"shell.log"];
    NSString *stamped = [NSString stringWithFormat:@"%@ %@\n", [NSDate date], line];
    NSFileHandle *h = [NSFileHandle fileHandleForWritingAtPath:path];
    if (!h) { [stamped writeToFile:path atomically:NO encoding:NSUTF8StringEncoding error:nil]; return; }
    [h seekToEndOfFile]; [h writeData:[stamped dataUsingEncoding:NSUTF8StringEncoding]]; [h closeFile];
}

static void on_event(dm_game_event ev, void *ctx) {
    (void)ctx;
    note(ev == DM_GAME_EVENT_FIRST_FRAME ? @"event: first frame" : ev == DM_GAME_EVENT_GPU_LOST ? @"event: GPU lost" : [NSString stringWithFormat:@"event: %d", ev]);
    if (ev == DM_GAME_EVENT_GPU_LOST) g.stop();
}

static NSString *load(void) {
    NSString *path = [NSBundle.mainBundle.privateFrameworksPath stringByAppendingPathComponent:@"DmGame.framework/DmGame"];
    void *h = dlopen(path.fileSystemRepresentation, RTLD_NOW | RTLD_LOCAL);
    if (!h) return [NSString stringWithFormat:@"dlopen: %s", dlerror()];
    g.api = dlsym(h, "dm_game_api"); g.start = dlsym(h, "dm_game_start"); g.view_controller = dlsym(h, "dm_game_view_controller");
    g.set_event_handler = dlsym(h, "dm_game_set_event_handler"); g.focus = dlsym(h, "dm_game_focus"); g.stop = dlsym(h, "dm_game_stop");
    if (!g.api || !g.start || !g.view_controller || !g.set_event_handler || !g.focus || !g.stop) return @"the framework lacks a function of DmGame.h";
    if (g.api() != DM_GAME_API) return [NSString stringWithFormat:@"the framework's API is %d, this shell's %d", g.api(), DM_GAME_API];
    NSString *doc = documents(), *data = [doc stringByAppendingPathComponent:@"data"];
    NSString *romfs = [data stringByAppendingPathComponent:@"romfs.img"];
    if (![NSFileManager.defaultManager fileExistsAtPath:romfs]) romfs = [data stringByAppendingPathComponent:@"romfs"];
    setenv("DM_ROOT", [doc stringByAppendingPathComponent:@"game"].fileSystemRepresentation, 1);
    setenv("DM_ROMFS", romfs.fileSystemRepresentation, 1);
    NSString *aoc = [data stringByAppendingPathComponent:@"aoc"];
    if ([NSFileManager.defaultManager fileExistsAtPath:aoc]) setenv("DM_AOC_DIR", aoc.fileSystemRepresentation, 1);
    setenv("DM_MSL_DIR", [doc stringByAppendingPathComponent:@"shaders"].fileSystemRepresentation, 1);
    NSString *pso = [doc stringByAppendingPathComponent:@"pipelines"];
    if ([NSFileManager.defaultManager fileExistsAtPath:pso]) setenv("DM_PSO_BUNDLE", pso.fileSystemRepresentation, 1);
    setenv("DM_EVENTS", "events.jsonl", 1);
    setenv("DM_SAVE_FIRST_FRAME", "1", 1);
    NSString *env = [NSString stringWithContentsOfFile:[doc stringByAppendingPathComponent:@"env.txt"] encoding:NSUTF8StringEncoding error:nil];
    for (NSString *line in [env componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {   // the check's own switches: DM_SAVE_SYNC, DM_USER, DM_GLSLC_CAPTURE ...
        NSRange eq = [line rangeOfString:@"="];
        if (eq.location != NSNotFound && eq.location > 0 && ![line hasPrefix:@"#"]) setenv([line substringToIndex:eq.location].UTF8String, [line substringFromIndex:eq.location + 1].UTF8String, 1);
    }
    g.set_event_handler(on_event, NULL);
    const char *why = g.start();
    return why ? @(why) : nil;
}

@interface ShellScene : UIResponder <UIWindowSceneDelegate>
@property (strong, nonatomic) UIWindow *window;
@end
@implementation ShellScene
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session options:(UISceneConnectionOptions *)o {
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    NSString *why = load();
    note(why ? [@"not started: " stringByAppendingString:why] : @"started");
    if (why) {
        UIViewController *vc = [UIViewController new]; UILabel *l = [UILabel new];
        l.text = why; l.numberOfLines = 0; l.textAlignment = NSTextAlignmentCenter; l.frame = CGRectInset(UIScreen.mainScreen.bounds, 24, 24);
        [vc.view addSubview:l]; vc.view.backgroundColor = UIColor.systemBackgroundColor; self.window.rootViewController = vc;
    } else self.window.rootViewController = (__bridge UIViewController *)g.view_controller();
    [self.window makeKeyAndVisible];
}
- (void)sceneWillResignActive:(UIScene *)s { if (g.focus) g.focus(0); }
- (void)sceneDidEnterBackground:(UIScene *)s { if (g.focus) g.focus(1); }
- (void)sceneWillEnterForeground:(UIScene *)s { if (g.focus) g.focus(2); }
- (void)sceneDidBecomeActive:(UIScene *)s { if (g.focus) g.focus(3); }
@end

@interface ShellApp : UIResponder <UIApplicationDelegate>
@end
@implementation ShellApp
- (UISceneConfiguration *)application:(UIApplication *)a configurationForConnectingSceneSession:(UISceneSession *)s options:(UISceneConnectionOptions *)o {
    return [[UISceneConfiguration alloc] initWithName:@"Default" sessionRole:s.role];
}
@end

int main(int argc, char **argv) {
    @autoreleasepool { return UIApplicationMain(argc, argv, nil, NSStringFromClass(ShellApp.class)); }
}
