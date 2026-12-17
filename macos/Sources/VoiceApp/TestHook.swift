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
    private var burstTimer: Timer?
    private var burstInFlight = false
    private var burstIndex = 0
    private var burstLeft = 0
    private var burstDir: URL?
    private let burstQueue = DispatchQueue(label: "burst-writer")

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
        let fm = FileManager.default
        // `burst.json` (JSON {"name","count","interval_ms","width"}) -> frames burst/<name>/f00001.png + index.txt ("n epoch_ms"),
        // taken on a timer independent of this 0.4 s poll; `burst-stop` ends it early. Used to record real UI animation.
        let burst = dir.appendingPathComponent("burst.json")
        if fm.fileExists(atPath: burst.path) {
            if let d = try? Data(contentsOf: burst), let cfg = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { startBurst(cfg) }
            try? fm.removeItem(at: burst)
        }
        let stop = dir.appendingPathComponent("burst-stop")
        if fm.fileExists(atPath: stop.path) { burstTimer?.invalidate(); burstTimer = nil; try? fm.removeItem(at: stop) }
        guard !busy else { return }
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

    private func startBurst(_ cfg: [String: Any]) {
        guard case .running = model.phase, model.web.hasLoaded else { return }
        let name = (cfg["name"] as? String) ?? "run"
        let out = dir.appendingPathComponent("burst").appendingPathComponent(name)
        try? FileManager.default.removeItem(at: out)
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        burstDir = out; burstIndex = 0; burstLeft = (cfg["count"] as? Int) ?? 100
        let interval = Double((cfg["interval_ms"] as? Int) ?? 100) / 1000
        let width = Double((cfg["width"] as? Int) ?? 980)
        burstTimer?.invalidate()
        burstTimer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] t in
            MainActor.assumeIsolated {
                guard let self, let out = self.burstDir else { t.invalidate(); return }
                if self.burstLeft <= 0 { t.invalidate(); self.burstTimer = nil; return }
                if self.burstInFlight { return }
                self.burstInFlight = true
                let cfg = WKSnapshotConfiguration(); cfg.snapshotWidth = NSNumber(value: width)
                let stamp = Int64(Date().timeIntervalSince1970 * 1000)
                self.model.web.webView.takeSnapshot(with: cfg) { image, _ in
                    MainActor.assumeIsolated {
                        self.burstInFlight = false
                        guard let tiff = image?.tiffRepresentation else { return }
                        self.burstIndex += 1; self.burstLeft -= 1
                        let n = self.burstIndex
                        self.burstQueue.async {
                            if let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) {
                                try? png.write(to: out.appendingPathComponent(String(format: "f%05d.png", n)))
                                if let h = try? FileHandle(forWritingTo: out.appendingPathComponent("index.txt")) { h.seekToEndOfFile(); h.write("\(n) \(stamp)\n".data(using: .utf8)!); try? h.close() }
                                else { try? "\(n) \(stamp)\n".write(to: out.appendingPathComponent("index.txt"), atomically: true, encoding: .utf8) }
                            }
                        }
                    }
                }
            }
        }
    }

    private func snapshot(done: @escaping (Bool) -> Void) {
        let dest = dir.appendingPathComponent("snapshot.png")
        func save(_ rep: NSBitmapImageRep?) -> Bool {
            guard let png = rep?.representation(using: .png, properties: [:]) else { return false }
            return (try? png.write(to: dest)) != nil
        }
        if case .running = model.phase, model.web.hasLoaded {
            let cfg = WKSnapshotConfiguration()
            cfg.snapshotWidth = NSNumber(value: Double(model.web.webView.bounds.width) * 2)  // retina-quality pixels
            model.web.webView.takeSnapshot(with: cfg) { image, _ in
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
