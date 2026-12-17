import AppKit
import SwiftUI

@MainActor
final class AppModel: ObservableObject {
    enum Phase {
        case checking
        case setup
        case starting
        case running
        case problem(title: String, message: String, tail: [String])

        var name: String {
            switch self {
            case .checking: return "checking"
            case .setup: return "setup"
            case .starting: return "starting"
            case .running: return "running"
            case .problem: return "problem"
            }
        }
    }

    @Published private(set) var phase: Phase = .checking { didSet { onPhaseChange?() } }
    let paths: AppPaths
    let setup: SetupModel
    let web: WebHost
    private var server: ServerProcess?
    private var booting = false
    var onPhaseChange: (() -> Void)?

    init(paths: AppPaths) {
        self.paths = paths
        self.setup = SetupModel(paths: paths)
        self.web = WebHost(debug: paths.debug)
        web.onLoadFailure = { [weak self] msg in
            guard let self else { return }
            self.phase = .problem(title: "The page could not be loaded", message: msg, tail: self.server?.tail ?? [])
        }
    }

    var problemText: String {
        if case let .problem(t, m, tail) = phase {
            return "\(t)\n\(m)\n\nLast output:\n" + tail.suffix(60).joined(separator: "\n")
        }
        return ""
    }

    func boot() {
        guard !booting else { return }
        booting = true
        Task {
            defer { booting = false }
            let skipSetup = paths.fakeServer != nil && !paths.forceSetup
            if !skipSetup && !paths.setupIsCurrent() {
                phase = .setup
                let ok = await setup.run()
                if !ok { return }  // SetupView shows the failure with Try again
            }
            await startServer()
        }
    }

    func retrySetup() { boot() }

    func restartServer() {
        server?.stop(); server = nil
        booting = true
        Task { defer { booting = false }; await startServer() }
    }

    private func startServer() async {
        phase = .starting
        let exe: URL
        var args: [String]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONPATH"] = paths.serverPythonPath.path
        env["HF_HOME"] = paths.dataDir.appendingPathComponent("models").path
        env.removeValue(forKey: "VIRTUAL_ENV")
        let common = ["--port", "0", "--data-dir", paths.dataDir.path, "--web-dir", paths.webDir.path,
                      "--presets-dir", paths.presetsDir.path, "--product", paths.productJSON.path]
        if let fake = paths.fakeServer {
            exe = URL(fileURLWithPath: ProcessInfo.processInfo.environment["VOICEAPP_FAKE_PYTHON"] ?? "/usr/bin/python3")
            args = [fake.path] + common
        } else {
            exe = paths.venvPython
            args = ["-m", "voiceapp"] + common
        }
        let sp = ServerProcess()
        sp.logFile = paths.serverLog
        let logHint = "\nThe engine's log is saved at \((paths.serverLog.path as NSString).abbreviatingWithTildeInPath)"
        sp.onExit = { [weak self] code, tail in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.server === sp else { return }
                    self.phase = .problem(title: "The speech engine stopped",
                                          message: "The background process exited unexpectedly (status \(code))." + logHint, tail: tail)
                }
            }
        }
        server = sp
        do {
            let r = try await sp.start(executable: exe, arguments: args, environment: env)
            web.load(port: r.port, token: r.token)
            phase = .running
        } catch let e as ServerStartError {
            server = nil
            phase = .problem(title: "The speech engine did not start", message: e.message + logHint, tail: e.tail)
        } catch {
            server = nil
            phase = .problem(title: "The speech engine did not start", message: error.localizedDescription, tail: [])
        }
    }

    func shutdown() {
        setup.cancel()
        let s = server; server = nil
        s?.stop()
    }
}
