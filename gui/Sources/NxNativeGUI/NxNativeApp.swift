import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

@main
struct NxNativeApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @State private var state = AppState()

    var body: some Scene {
        WindowGroup("nxnative") {
            ContentView(state: state)
                .frame(minWidth: 740, minHeight: 560)
                // a pull, branch switch, or Finder delete happens in another app: refresh on coming back
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    state.refreshFreshness()
                    state.refreshCleanableBuildFolders()
                }
        }
        .defaultSize(width: 900, height: 740)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Check for Updates…") {
                    state.checkForUpdates(userInitiated: true)
                }
                .disabled(state.updateStatus.isBusy)
            }

            CommandGroup(replacing: .newItem) {
                Button("Rescan Games") {
                    state.refreshLibrary()
                }
                .keyboardShortcut("r", modifiers: .command)

                Button("Check Environment") {
                    state.showEnvironmentPanel = true
                    state.runHealthCheck()
                }
                .keyboardShortcut("e", modifiers: [.command, .shift])
            }
        }
    }
}
