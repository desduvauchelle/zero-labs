import Foundation
import AppKit

/// First-run environment setup state machine: venv -> pip install -> marker file.
@MainActor
final class SetupModel: ObservableObject {
    enum Status { case pending, running, done, failed }

    struct Step: Identifiable {
        let id: Int
        let title: String
        var status: Status = .pending
    }

    struct Failure {
        let stepTitle: String
        let command: String
        let exitCode: Int32?
        let message: String
        let tail: [String]
    }

    @Published private(set) var steps: [Step] = []
    @Published private(set) var log: [String] = []
    @Published private(set) var failure: Failure?
    @Published private(set) var running = false

    let paths: AppPaths
    private var runner: ProcessRunner?
    private var cancelled = false
    /// Mirror of every event, used by the headless self-test and the test hook.
    var onEvent: ((String) -> Void)?

    init(paths: AppPaths) {
        self.paths = paths
        resetSteps()
    }

    private func resetSteps() {
        steps = [
            Step(id: 0, title: "Create the Python environment"),
            Step(id: 1, title: "Install the speech engine"),
            Step(id: 2, title: "Finish up"),
        ]
    }

    private func append(_ line: String) {
        log.append(line)
        if log.count > 3000 { log.removeFirst(log.count - 3000) }
        onEvent?("log: \(line)")
    }

    private func setStatus(_ i: Int, _ s: Status) {
        steps[i].status = s
        onEvent?("step \(i) \(steps[i].title): \(s)")
    }

    func cancel() {
        cancelled = true
        runner?.cancel()
    }

    func copyableDetails() -> String {
        var out = "\(paths.product.name) setup failure\n"
        if let f = failure {
            out += "Step: \(f.stepTitle)\nCommand: \(f.command)\n"
            out += "Exit code: \(f.exitCode.map(String.init) ?? "n/a")\nMessage: \(f.message)\n"
        }
        out += "macOS: \(ProcessInfo.processInfo.operatingSystemVersionString)\n"
        out += "Data dir: \(paths.dataDir.path)\n\nLast log lines:\n"
        out += log.suffix(100).joined(separator: "\n")
        return out
    }

    private func childEnvironment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["UV_PYTHON_INSTALL_DIR"] = paths.pythonInstallDir.path
        env["UV_CACHE_DIR"] = paths.uvCacheDir.path
        // Keep everything inside the data dir: never adopt a system/Homebrew Python, ignore user uv config.
        env["UV_PYTHON_PREFERENCE"] = "only-managed"
        env["UV_NO_CONFIG"] = "1"
        env["NO_COLOR"] = "1"
        env.removeValue(forKey: "VIRTUAL_ENV")
        env.removeValue(forKey: "PYTHONPATH")
        return env
    }

    private func fail(step: Int, command: String, code: Int32?, message: String) {
        setStatus(step, .failed)
        failure = Failure(stepTitle: steps[step].title, command: command, exitCode: code,
                          message: message, tail: Array(log.suffix(20)))
        onEvent?("FAILED step \(step): \(message) (exit \(code.map(String.init) ?? "n/a"))")
    }

    private func runStep(_ i: Int, args: [String]) async -> Bool {
        let uv = paths.uvBinary
        let command = ([uv.path] + args).joined(separator: " ")
        setStatus(i, .running)
        append("$ \(command)")
        guard FileManager.default.isExecutableFile(atPath: uv.path) else {
            fail(step: i, command: command, code: nil, message: "The bundled uv tool is missing or not executable: \(uv.path)")
            return false
        }
        let (stream, cont) = AsyncStream<String>.makeStream()
        let runner = ProcessRunner { line in cont.yield(line) }
        self.runner = runner
        let consumer = Task { @MainActor [weak self] in
            for await line in stream { self?.append(line) }
        }
        let code: Int32
        do {
            code = try await runner.run(executable: uv, arguments: args, environment: childEnvironment())
        } catch {
            cont.finish(); await consumer.value
            if cancelled { return false }
            fail(step: i, command: command, code: nil, message: "Could not run uv: \(error.localizedDescription)")
            return false
        }
        cont.finish(); await consumer.value  // all log lines are in before we decide
        if cancelled { return false }
        if code != 0 {
            fail(step: i, command: command, code: code, message: "uv exited with status \(code)")
            return false
        }
        setStatus(i, .done)
        return true
    }

    /// Runs the whole setup. Returns true on success.
    func run() async -> Bool {
        guard !running else { return false }
        running = true; cancelled = false; failure = nil
        defer { running = false }
        resetSteps()
        log.removeAll()
        let fm = FileManager.default
        let req = paths.requirements
        if req.isFallback {
            append("NOTE: requirements-mlx.lock is not in this build; falling back to requirements-mlx.txt (versions are not pinned).")
        }
        guard fm.fileExists(atPath: req.url.path) else {
            fail(step: 0, command: "(read dependency file)", code: nil,
                 message: "Dependency file not found: \(req.url.path)")
            return false
        }
        try? fm.removeItem(at: paths.setupOKFile)

        // a. venv
        var venvArgs = ["venv", "--python", "3.12"]
        if fm.fileExists(atPath: paths.venv.path) { venvArgs.append("--clear") }  // stale/partial venv: rebuild cleanly
        venvArgs.append(paths.venv.path)
        guard await runStep(0, args: venvArgs) else { return false }

        // b. install
        let installArgs = ["pip", "install", "--python", paths.venvPython.path, "-r", req.url.path]
        guard await runStep(1, args: installArgs) else { return false }

        // c. marker
        setStatus(2, .running)
        do {
            let hash = try AppPaths.sha256(of: req.url)
            try hash.write(to: paths.setupOKFile, atomically: true, encoding: .utf8)
            append("Wrote \(paths.setupOKFile.path) (\(hash))")
            setStatus(2, .done)
        } catch {
            fail(step: 2, command: "write .setup-ok", code: nil, message: "Could not write the setup marker: \(error.localizedDescription)")
            return false
        }
        return true
    }
}
