import AppKit
import WebKit

/// Off by default (VOICEAPP_TEST_HOOK=1). Polls <data>/test-hook/ for in.js and snap; writes out.json,
/// snapshot.png and state.json. For automated verification only.
@MainActor
final class TestHook {
    private let dir: URL
    private let model: AppModel
    private weak var window: NSWindow?
    private var timer: Timer?
    private var busy = false

    init(model: AppModel, window: NSWindow) {
        self.model = model
        self.window = window
        dir = model.paths.testHookDir
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        model.onPhaseChange = { [weak self] in DispatchQueue.main.async { MainActor.assumeIsolated { self?.writeState() } } }
        timer = Timer.scheduledTimer(withTimeInterval: 0.4, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
        writeState()
    }

    func writeState() {
        var s: [String: Any] = ["phase": model.phase.name, "windowNumber": window?.windowNumber ?? 0]
        if case let .problem(t, m, tail) = model.phase { s["title"] = t; s["message"] = m; s["tail"] = tail }
        if let f = model.setup.failure { s["setupFailure"] = ["step": f.stepTitle, "message": f.message, "tail": f.tail] }
        s["steps"] = model.setup.steps.map { "\($0.title): \($0.status)" }
        if let d = try? JSONSerialization.data(withJSONObject: s, options: [.prettyPrinted]) {
            try? d.write(to: dir.appendingPathComponent("state.json"))
        }
    }

    private func writeOut(_ obj: [String: Any]) {
        let safe = JSONSerialization.isValidJSONObject(obj) ? obj : ["ok": false, "error": "result not serialisable", "description": "\(obj)"]
        if let d = try? JSONSerialization.data(withJSONObject: safe, options: [.prettyPrinted]) {
            try? d.write(to: dir.appendingPathComponent("out.json"))
        }
    }

    private func poll() {
        guard !busy else { return }
        let fm = FileManager.default
        let inJS = dir.appendingPathComponent("in.js")
        let snap = dir.appendingPathComponent("snap")
        if fm.fileExists(atPath: inJS.path) {
            let code = (try? String(contentsOf: inJS, encoding: .utf8)) ?? ""
            try? fm.removeItem(at: inJS)
            try? fm.removeItem(at: dir.appendingPathComponent("out.json"))
            busy = true
            guard model.web.hasLoaded else { writeOut(["ok": false, "error": "web view not loaded"]); busy = false; return }
            model.web.webView.callAsyncJavaScript("return await eval(code)", arguments: ["code": code], in: nil, in: .page) { [weak self] result in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    switch result {
                    case .success(let v): self.writeOut(["ok": true, "result": v])
                    case .failure(let e): self.writeOut(["ok": false, "error": e.localizedDescription])
                    }
                    self.busy = false
                }
            }
        } else if fm.fileExists(atPath: snap.path) {
            try? fm.removeItem(at: snap)
            busy = true
            snapshot { [weak self] ok in self?.busy = false; if !ok { self?.writeOut(["ok": false, "error": "snapshot failed"]) } }
        }
    }

    private func snapshot(done: @escaping (Bool) -> Void) {
        let dest = dir.appendingPathComponent("snapshot.png")
        func save(_ rep: NSBitmapImageRep?) -> Bool {
            guard let png = rep?.representation(using: .png, properties: [:]) else { return false }
            return (try? png.write(to: dest)) != nil
        }
        if case .running = model.phase, model.web.hasLoaded {
            model.web.webView.takeSnapshot(with: nil) { image, _ in
                MainActor.assumeIsolated {
                    let rep = image.flatMap { $0.tiffRepresentation }.flatMap { NSBitmapImageRep(data: $0) }
                    done(save(rep))
                }
            }
        } else if let v = window?.contentView, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) {
            v.cacheDisplay(in: v.bounds, to: rep)
            done(save(rep))
        } else { done(false) }
    }
}
