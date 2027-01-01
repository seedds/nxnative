// Smoke test for web_apple.m's injected JS shim, DmWebBox script-message handler and page URLs, without a WKWebView: the page's view is the test's (TestWebView), so no
// result depends on the system's WebKit
#import <JavaScriptCore/JavaScriptCore.h>
#import <WebKit/WebKit.h>
static NSURLRequest *asked;   // the page front_web_open asked its view for
@interface TestWebView : NSView
@property (nonatomic, weak) id navigationDelegate;
@property (nonatomic, strong) WKWebViewConfiguration *configuration;
@property (nonatomic) CGFloat pageZoom;
@property (nonatomic) BOOL drawsBackground, canGoBack;
@end
@implementation TestWebView
- (instancetype)initWithFrame:(CGRect)f configuration:(WKWebViewConfiguration *)c { if ((self = [super initWithFrame:f])) _configuration = c; return self; }
- (void)loadRequest:(NSURLRequest *)q { asked = q; }
- (void)stopLoading {}
- (void)goBack {}
- (void)evaluateJavaScript:(NSString *)js completionHandler:(void (^)(id, NSError *))done { (void)js; (void)done; }
- (void)takeSnapshotWithConfiguration:(id)c completionHandler:(void (^)(NSImage *, NSError *))done { (void)c; (void)done; }
@end
#define WKWebView TestWebView
#import "../web_apple.m"
#undef WKWebView
#include <assert.h>
#include <stdio.h>

static int ended, failed, url_set;
static uint32_t last_reason;

void *front_metal_layer(void) { return (void *)1; }
void front_web_attach(DmView *box) { (void)box; }
void front_web_detach(DmView *box) { (void)box; }
void dm_input_peek(uint64_t *b, int32_t a[4]) { *b = 0; a[0] = a[1] = a[2] = a[3] = 0; }
void dm_web_message(const char *msg, size_t n) { (void)msg; (void)n; }
void dm_web_ended(uint32_t reason, const char *url) { ended++; last_reason = reason; url_set = url != NULL; }
void dm_web_failed(const char *why) { (void)why; failed++; }
int dm_audio_muted(void) { return 0; }

@interface FakeScriptMessage : NSObject
@property (nonatomic, strong) id body;
@end
@implementation FakeScriptMessage
@end

static void run_js_close(NSString *js, uint32_t want_reason) {
    DmWebBox *box = [DmWebBox new];
    box.shown = YES; g_touch = 1;
    ended = 0; last_reason = 999; url_set = 1;

    JSContext *ctx = [JSContext new];
    __block NSString *exc = nil;
    ctx.exceptionHandler = ^(JSContext *c, JSValue *e) { (void)c; exc = e.toString; };
    ctx[@"__post"] = ^(id body) {
        FakeScriptMessage *m = [FakeScriptMessage new];
        m.body = body;
        [box script:(WKScriptMessage *)m];
    };
    [ctx evaluateScript:
        @"var window = this;"
         "window.addEventListener = function () {};"
         "var document = {readyState: 'loading', addEventListener: function () {}, querySelector: function () { return null; },"
         "                createElement: function () { return {}; }, documentElement: {insertBefore: function () {}, firstChild: null}};"
         "var Navigator = {prototype: {}};"
         "var requestAnimationFrame = function () {};"
         "window.webkit = {messageHandlers: {dm: {postMessage: __post}}};"];
    [ctx evaluateScript:SHIM];
    assert(!exc);
    [ctx evaluateScript:js];
    assert(!exc);
    assert(ended == 1 && last_reason == want_reason && !url_set);
    assert(box.closed && !box.shown && !front_web_touch());
}

// A load error is the page's last report: what its scripts or WebKit still send belongs to no session of the game
static void load_error_reported_once(void) {
    DmWebBox *box = [DmWebBox new]; WKWebView *wv = (id)box.web; WKNavigation *nav = nil;
    ended = failed = 0;
    NSError *e = [NSError errorWithDomain:@"WebKitErrorDomain" code:102 userInfo:nil];
    [box webView:wv didFailProvisionalNavigation:nav withError:e];
    [box webView:wv didFailNavigation:nav withError:e];
    FakeScriptMessage *m = [FakeScriptMessage new]; m.body = @{@"k": @"end", @"r": @0};
    [box script:(WKScriptMessage *)m];
    assert(failed == 1 && ended == 0);
}

// front_web_open's request, answered by the page's own scheme handler
@interface FakeTask : NSObject <WKURLSchemeTask>
@property (nonatomic, copy) NSURLRequest *request;
@property (nonatomic) NSInteger status;
@property (nonatomic, strong) NSData *body;
@end
@implementation FakeTask
- (void)didReceiveResponse:(NSURLResponse *)r { _status = ((NSHTTPURLResponse *)r).statusCode; }
- (void)didReceiveData:(NSData *)d { _body = d; }
- (void)didFinish {}
- (void)didFailWithError:(NSError *)e { (void)e; assert(0); }
@end
static void opens(NSString *dir, const char *path, NSString *query, NSString *anchor) {
    asked = nil;
    assert(front_web_open(dir.fileSystemRepresentation, path, "http://localhost/", 1, NULL) == 0);
    while (!asked) [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    FakeTask *t = [FakeTask new]; t.request = asked;
    [g_box serve:t];
    NSURL *u = asked.URL;
    printf("%s: status %ld, query %s, anchor %s\n", path, (long)t.status, u.query.UTF8String ?: "(none)", u.fragment.UTF8String ?: "(none)");
    assert(t.status == 200 && [t.body isEqualToData:[@"<p id=part2>page</p>" dataUsingEncoding:NSUTF8StringEncoding]]);
    assert((u.query == query || [u.query isEqualToString:query]) && (u.fragment == anchor || [u.fragment isEqualToString:anchor]));
}
// The document path as the game gives it: a query and an anchor are the page's, not part of its file's name
static void document_paths(void) {
    char tmp[] = "/tmp/nxnative-web-apple-XXXXXX"; assert(mkdtemp(tmp));
    NSString *dir = @(tmp), *doc = [dir stringByAppendingPathComponent:@"help.htdocs"], *page = [doc stringByAppendingPathComponent:@"in dex.html"];
    assert([NSFileManager.defaultManager createDirectoryAtPath:doc withIntermediateDirectories:NO attributes:nil error:nil]);
    assert([@"<p id=part2>page</p>" writeToFile:page atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    opens(dir, "help.htdocs/in dex.html", nil, nil);
    opens(dir, "help.htdocs/in dex.html?tip=1", @"tip=1", nil);
    opens(dir, "help.htdocs/in dex.html#part2", nil, @"part2");
    opens(dir, "help.htdocs/in dex.html?tip=1#part2", @"tip=1", @"part2");
    front_web_close(); while (g_box) [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    assert([NSFileManager.defaultManager removeItemAtPath:dir error:nil]);
}

int main(void) {
    @autoreleasepool {
        run_js_close(@"close();", 4);
        run_js_close(@"window.close();", 4);
        run_js_close(@"close(); close();", 4);
        run_js_close(@"nx.endApplet();", 0);
        run_js_close(@"var performance = {now: function () { return 0; }};"
                      "var seen = '';"
                      "nx.footer.setAssign('L', 'Prev', function () { seen += 'L'; });"
                      "nx.footer.setAssign('R', 'Next', function () { seen += 'R'; });"
                      "nx.footer.setAssign('A', 'OK', function () { if (seen === 'LR') close(); });"
                      "__dm.pad(64,0,0,0,0); __dm.pad(128,0,0,0,0); __dm.pad(1,0,0,0,0);", 4);
        load_error_reported_once();
        document_paths();
        puts("t_web_apple: close(), window.close(), duplicate close, nx.endApplet(), footer assignments, load errors and document paths passed");
    }
    return 0;
}
