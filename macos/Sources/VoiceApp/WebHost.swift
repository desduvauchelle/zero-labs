import AppKit
import WebKit

/// Owns the WKWebView and all its delegates (navigation policy, panels, downloads, native bridge).
@MainActor
final class WebHost: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate {
    let webView: WKWebView
    private(set) var origin: (port: Int, token: String)?
    var onLoadFailure: ((String) -> Void)?
    weak var window: NSWindow?
    private(set) var hasLoaded = false
    private var testActivity: NSObjectProtocol?

    init(debug: Bool) {
        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []
        if ProcessInfo.processInfo.environment["VOICEAPP_TEST_HOOK"] == "1" {
            // Test hook only: the app is driven while its window is in the background (occluded), where WebKit would throttle
            // page timers to ~1 Hz and App Nap would slow the process. Keep timers real-time so recorded UI timings are real.
            let sel = NSSelectorFromString("_setHiddenPageDOMTimerThrottlingEnabled:")
            if cfg.preferences.responds(to: sel) {
                typealias SetBool = @convention(c) (AnyObject, Selector, Bool) -> Void
                unsafeBitCast(cfg.preferences.method(for: sel), to: SetBool.self)(cfg.preferences, sel, false)
            }
            testActivity = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .latencyCritical], reason: "ZeroLabs test hook")
        }
        webView = WKWebView(frame: .zero, configuration: cfg)
        super.init()
        if ProcessInfo.processInfo.environment["VOICEAPP_TEST_HOOK"] == "1" {
            // Test hook only: do not treat a covered window as hidden (WebKit SPI), so the page keeps real-time timers and painting.
            let sel = NSSelectorFromString("_setWindowOcclusionDetectionEnabled:")
            if webView.responds(to: sel) {
                typealias SetBool = @convention(c) (AnyObject, Selector, Bool) -> Void
                unsafeBitCast(webView.method(for: sel), to: SetBool.self)(webView, sel, false)
            }
        }
        cfg.userContentController.add(WeakHandler(self), name: "native")
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        if debug { webView.isInspectable = true }
    }

    func load(port: Int, token: String) {
        origin = (port, token)
        hasLoaded = true
        webView.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/?token=\(token)")!))
    }

    private func isLocal(_ url: URL) -> Bool {
        guard let o = origin, url.scheme == "http", let host = url.host else { return false }
        return (host == "127.0.0.1" || host == "localhost") && url.port == o.port
    }

    // MARK: Navigation

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if isLocal(url) || ["about", "blob", "data"].contains(url.scheme ?? "") {
            decisionHandler(action.shouldPerformDownload ? .download : .allow)
        } else {
            if ["http", "https", "mailto"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping @MainActor (WKNavigationResponsePolicy) -> Void) {
        if let http = response.response as? HTTPURLResponse,
           (http.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased().hasPrefix("attachment") || !response.canShowMIMEType {
            decisionHandler(.download)
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if isLocal(url) { webView.load(action.request) } else if ["http", "https", "mailto"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { navFailed(error) }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { navFailed(error) }
    private func navFailed(_ error: Error) {
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain && ns.code == NSURLErrorCancelled { return }
        if ns.domain == "WebKitErrorDomain" && ns.code == 102 { return }  // frame load interrupted (download)
        onLoadFailure?("The page failed to load: \(ns.localizedDescription) (\(ns.domain) \(ns.code))")
    }

    // MARK: Downloads

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping @MainActor (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        let finish: (NSApplication.ModalResponse) -> Void = { r in
            completionHandler(r == .OK ? panel.url : nil)
        }
        if let w = window { panel.beginSheetModal(for: w, completionHandler: finish) } else { finish(panel.runModal()) }
    }

    // MARK: Panels

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        let finish: (NSApplication.ModalResponse) -> Void = { r in completionHandler(r == .OK ? panel.urls : nil) }
        if let w = window { panel.beginSheetModal(for: w, completionHandler: finish) } else { finish(panel.runModal()) }
    }

    private func alert(_ message: String, buttons: [String], input: NSTextField? = nil, done: @escaping (NSApplication.ModalResponse) -> Void) {
        let a = NSAlert()
        a.messageText = message
        buttons.forEach { a.addButton(withTitle: $0) }
        if let input { a.accessoryView = input }
        if let w = window { a.beginSheetModal(for: w, completionHandler: done) } else { done(a.runModal()) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor () -> Void) {
        alert(message, buttons: ["OK"]) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor (Bool) -> Void) {
        alert(message, buttons: ["OK", "Cancel"]) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor (String?) -> Void) {
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = defaultText ?? ""
        alert(prompt, buttons: ["OK", "Cancel"], input: field) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    // MARK: Native bridge

    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
        if type == "export", let id = body["id"] as? String {
            Task { await self.handleExport(id: id) }
        }
    }

    private func reportExport(ok: Bool, path: String?, cancelled: Bool, error: String? = nil) {
        var obj: [String: Any] = ["ok": ok, "path": path as Any? ?? NSNull(), "cancelled": cancelled]
        if let path { obj["display"] = (path as NSString).abbreviatingWithTildeInPath }  // "~/Music/x.wav" instead of the full home path
        if let error { obj["error"] = error }
        let json = (try? JSONSerialization.data(withJSONObject: obj)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
        webView.evaluateJavaScript("window.nativeExportResult && window.nativeExportResult(\(json))", completionHandler: nil)
    }

    private func handleExport(id: String) async {
        guard let o = origin,
              let encoded = id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "http://127.0.0.1:\(o.port)/api/outputs/\(encoded)/path") else {
            reportExport(ok: false, path: nil, cancelled: false, error: "Invalid output id"); return
        }
        var req = URLRequest(url: url)
        req.setValue(o.token, forHTTPHeaderField: "X-Token")
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let path = obj["path"] as? String else {
                let body = String(data: data, encoding: .utf8) ?? ""
                reportExport(ok: false, path: nil, cancelled: false, error: "Server refused the export: \(body)"); return
            }
            let suggested = (obj["suggested_name"] as? String) ?? ((path as NSString).lastPathComponent)
            // Test-only: with VOICEAPP_TEST_HOOK=1 and VOICEAPP_TEST_EXPORT_DIR set, skip the save panel and copy
            // into that directory (same copy + nativeExportResult path as a real export).
            let env = ProcessInfo.processInfo.environment
            if env["VOICEAPP_TEST_HOOK"] == "1", let dir = env["VOICEAPP_TEST_EXPORT_DIR"], !dir.isEmpty {
                let fm = FileManager.default
                try fm.createDirectory(atPath: dir, withIntermediateDirectories: true)
                let dest = URL(fileURLWithPath: dir).appendingPathComponent(suggested.lowercased().hasSuffix(".wav") ? suggested : suggested + ".wav")
                if fm.fileExists(atPath: dest.path) { try fm.removeItem(at: dest) }
                try fm.copyItem(at: URL(fileURLWithPath: path), to: dest)
                reportExport(ok: true, path: dest.path, cancelled: false)
                return
            }
            let panel = NSSavePanel()
            panel.nameFieldStringValue = suggested.lowercased().hasSuffix(".wav") ? suggested : suggested + ".wav"
            panel.allowedContentTypes = [.wav]
            panel.canCreateDirectories = true
            let r: NSApplication.ModalResponse = await withCheckedContinuation { c in
                if let w = window { panel.beginSheetModal(for: w) { c.resume(returning: $0) } } else { c.resume(returning: panel.runModal()) }
            }
            guard r == .OK, let dest = panel.url else { reportExport(ok: false, path: nil, cancelled: true); return }
            let fm = FileManager.default
            if fm.fileExists(atPath: dest.path) { try fm.removeItem(at: dest) }
            try fm.copyItem(at: URL(fileURLWithPath: path), to: dest)
            reportExport(ok: true, path: dest.path, cancelled: false)
        } catch {
            reportExport(ok: false, path: nil, cancelled: false, error: error.localizedDescription)
        }
    }
}

/// WKUserContentController retains its handlers; avoid a retain cycle.
final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ t: WKScriptMessageHandler) { target = t }
    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(ucc, didReceive: message)
    }
}
