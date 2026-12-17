import AppKit
import SwiftUI

// Headless check of the setup state machine: VoiceApp --selftest-setup (see README).
if CommandLine.arguments.contains("--selftest-setup") {
    Task { @MainActor in
        do {
            let paths = try AppPaths.resolve()
            let m = SetupModel(paths: paths)
            m.onEvent = { print($0); fflush(stdout) }
            if paths.setupIsCurrent() { print("setup already current: would be skipped"); exit(0) }
            let ok = await m.run()
            print(ok ? "SELFTEST OK" : "SELFTEST FAILED: \(m.failure?.message ?? "?")")
            exit(ok ? 0 : 1)
        } catch { print("SELFTEST ERROR: \(error)"); exit(2) }
    }
    dispatchMain()
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow?
    var model: AppModel?
    var hook: TestHook?
    var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ note: Notification) {
        let paths: AppPaths
        do { paths = try AppPaths.resolve() } catch {
            let a = NSAlert(); a.messageText = "Cannot start"; a.informativeText = "\(error.localizedDescription)"; a.runModal()
            NSApp.terminate(nil); return
        }
        let model = AppModel(paths: paths)
        self.model = model
        buildMenu(name: paths.product.name)

        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 980, height: 720),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        w.title = paths.product.name
        w.contentMinSize = NSSize(width: 720, height: 560)
        w.contentViewController = NSHostingController(rootView: RootView(model: model))
        w.setContentSize(NSSize(width: 980, height: 720))
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        model.web.window = w
        if paths.testHook { hook = TestHook(model: model, window: w) }
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let s = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            s.setEventHandler { [weak self] in
                // NSApp.terminate is ignored while a sheet (save/open panel) is open, so stop the server ourselves and
                // make sure the process really exits.
                self?.model?.shutdown()
                NSApp.terminate(nil)
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { exit(0) }
            }
            s.resume()
            signalSources.append(s)
        }
        model.boot()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ note: Notification) { model?.shutdown() }

    private func buildMenu(name: String) {
        let main = NSMenu()
        func add(_ title: String, _ build: (NSMenu) -> Void) {
            let item = NSMenuItem(); main.addItem(item)
            let m = NSMenu(title: title); build(m); item.submenu = m
        }
        add(name) { m in
            m.addItem(withTitle: "About \(name)", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
            m.addItem(.separator())
            m.addItem(withTitle: "Hide \(name)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
            let o = m.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
            o.keyEquivalentModifierMask = [.command, .option]
            m.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
            m.addItem(.separator())
            m.addItem(withTitle: "Quit \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        }
        add("Edit") { m in
            m.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
            let r = m.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
            r.keyEquivalentModifierMask = [.command, .shift]
            m.addItem(.separator())
            m.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
            m.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
            m.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
            m.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        }
        add("Window") { m in
            m.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
            m.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
            m.addItem(.separator())
            m.addItem(withTitle: "Bring All to Front", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: "")
            NSApp.windowsMenu = m
        }
        NSApp.mainMenu = main
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(.regular)
    app.run()
}
