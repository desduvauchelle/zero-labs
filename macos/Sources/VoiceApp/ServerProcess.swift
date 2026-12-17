import Foundation

struct ServerStartError: Error {
    let message: String
    let tail: [String]
}

/// The Python server child process. Holds its stdin pipe open; closing it makes the server exit.
final class ServerProcess: @unchecked Sendable {
    private let lock = NSLock()
    private let process = Process()
    private let stdinPipe = Pipe()
    private let outPipe = Pipe()
    private let errPipe = Pipe()
    private var outBuf = Data()
    private var errBuf = Data()
    private var tailLines: [String] = []
    private var readyCont: CheckedContinuation<(Int, String), Error>?
    private var readyDone = false
    private(set) var intentionalStop = false
    /// The server's stderr is copied here (the last ~1 MB is kept). Set before start().
    var logFile: URL?
    private let logLock = NSLock()
    private var logHandle: FileHandle?
    private var logSize = 0
    private static let logKeep = 1_000_000
    private static let logMax = 2_000_000
    /// Called on an arbitrary thread when the process exits (not when we stopped it on purpose).
    var onExit: (@Sendable (Int32, [String]) -> Void)?

    var tail: [String] { lock.lock(); defer { lock.unlock() }; return tailLines }

    private func addTail(_ s: String) {
        lock.lock(); tailLines.append(s); if tailLines.count > 80 { tailLines.removeFirst(tailLines.count - 80) }; lock.unlock()
    }

    /// Open the log, first cutting an oversized file down to its last ~1 MB (starting at a line boundary).
    private func openLog() {
        guard let url = logFile else { return }
        logLock.lock(); defer { logLock.unlock() }
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if !fm.fileExists(atPath: url.path) { fm.createFile(atPath: url.path, contents: nil) }
            try trimLog(url)
            let h = try FileHandle(forWritingTo: url)
            logSize = Int(try h.seekToEnd())
            logHandle = h
            appendLogLocked(Data("---- speech engine started \(ISO8601DateFormatter().string(from: Date())) ----\n".utf8))
        } catch {
            FileHandle.standardError.write(Data("Could not open the server log \(url.path): \(error.localizedDescription)\n".utf8))
        }
    }

    private func trimLog(_ url: URL) throws {
        let size = (try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int) ?? 0
        guard size > Self.logKeep else { return }
        let r = try FileHandle(forReadingFrom: url)
        defer { try? r.close() }
        try r.seek(toOffset: UInt64(size - Self.logKeep))
        var data = try r.readToEnd() ?? Data()
        if let nl = data.firstIndex(of: 0x0A) { data = data.subdata(in: data.index(after: nl)..<data.endIndex) }
        try data.write(to: url, options: .atomic)
    }

    private func appendLogLocked(_ d: Data) {
        guard let h = logHandle else { return }
        do {
            try h.write(contentsOf: d)
            logSize += d.count
            if logSize > Self.logMax, let url = logFile {
                try? h.close()
                try trimLog(url)
                let n = try FileHandle(forWritingTo: url)
                logSize = Int(try n.seekToEnd())
                logHandle = n
            }
        } catch {
            logHandle = nil  // stop logging rather than crash the app; the overlay still shows the tail
            FileHandle.standardError.write(Data("Server log write failed: \(error.localizedDescription)\n".utf8))
        }
    }

    private func writeLog(_ d: Data) {
        logLock.lock(); defer { logLock.unlock() }
        appendLogLocked(d)
    }

    private func closeLog() {
        logLock.lock(); defer { logLock.unlock() }
        try? logHandle?.close(); logHandle = nil
    }

    private func settleReady(_ r: Result<(Int, String), Error>) {
        lock.lock()
        if readyDone { lock.unlock(); return }
        readyDone = true
        let c = readyCont; readyCont = nil
        lock.unlock()
        c?.resume(with: r)
    }

    func start(executable: URL, arguments: [String], environment: [String: String], timeout: TimeInterval = 60) async throws -> (port: Int, token: String) {
        process.executableURL = executable
        process.arguments = arguments
        process.environment = environment
        process.standardInput = stdinPipe
        process.standardOutput = outPipe
        process.standardError = errPipe
        openLog()

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }
            self?.consume(d, isOut: true)
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }
            self?.consume(d, isOut: false)
        }
        process.terminationHandler = { [weak self] p in
            guard let self else { return }
            self.outPipe.fileHandleForReading.readabilityHandler = nil
            self.errPipe.fileHandleForReading.readabilityHandler = nil
            self.consume(self.errPipe.fileHandleForReading.readDataToEndOfFile(), isOut: false)
            self.writeLog(Data("---- speech engine exited (status \(p.terminationStatus)) ----\n".utf8))
            self.closeLog()
            let code = p.terminationStatus
            self.lock.lock(); let stopped = self.intentionalStop; self.lock.unlock()
            // Exit before READY is reported through the start() error path.
            self.settleReady(.failure(ServerStartError(message: "The speech engine exited before it was ready (status \(code)).", tail: self.tail)))
            if !stopped { self.onExit?(code, self.tail) }
        }
        do { try process.run() } catch {
            throw ServerStartError(message: "Could not launch the speech engine: \(error.localizedDescription)\n\(executable.path)", tail: [])
        }

        let timeoutTask = Task { [weak self] in
            try await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
            guard let self else { return }
            self.settleReady(.failure(ServerStartError(message: "The speech engine did not report ready within \(Int(timeout)) seconds.", tail: self.tail)))
        }
        defer { timeoutTask.cancel() }
        do {
            let (port, token) = try await withCheckedThrowingContinuation { (c: CheckedContinuation<(Int, String), Error>) in
                lock.lock()
                if readyDone { lock.unlock(); c.resume(throwing: ServerStartError(message: "Server finished before start completed.", tail: tail)); return }
                readyCont = c
                lock.unlock()
            }
            return (port, token)
        } catch {
            stop()
            throw error
        }
    }

    private func consume(_ data: Data, isOut: Bool) {
        guard !data.isEmpty else { return }
        if !isOut { writeLog(data) }
        var lines: [String] = []
        lock.lock()
        if isOut { outBuf.append(data) } else { errBuf.append(data) }
        func drain(_ buf: inout Data) {
            while let idx = buf.firstIndex(of: 0x0A) {
                let d = buf.subdata(in: buf.startIndex..<idx)
                buf.removeSubrange(buf.startIndex...idx)
                lines.append(String(decoding: d, as: UTF8.self))
            }
        }
        if isOut { drain(&outBuf) } else { drain(&errBuf) }
        lock.unlock()
        for l in lines {
            if isOut, l.hasPrefix("READY ") {
                let json = l.dropFirst(6)
                if let obj = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any],
                   let port = obj["port"] as? Int, let token = obj["token"] as? String {
                    addTail("[out] \(l.replacingOccurrences(of: token, with: "<token>"))")
                    settleReady(.success((port, token)))
                } else {
                    addTail("[out] \(l)")
                    settleReady(.failure(ServerStartError(message: "Malformed READY line from the speech engine: \(l)", tail: tail)))
                }
            } else {
                addTail(isOut ? "[out] \(l)" : l)
            }
        }
    }

    var isRunning: Bool { process.isRunning }

    /// Close stdin (graceful exit), then SIGTERM, then SIGKILL. Blocks up to ~5 s.
    func stop() {
        lock.lock(); intentionalStop = true; lock.unlock()
        guard process.processIdentifier != 0 else { return }
        try? stdinPipe.fileHandleForWriting.close()
        func wait(_ seconds: Double) -> Bool {
            let end = Date().addingTimeInterval(seconds)
            while process.isRunning && Date() < end { usleep(50_000) }
            return !process.isRunning
        }
        if wait(2.0) { return }
        process.terminate()
        if wait(2.0) { return }
        kill(process.processIdentifier, SIGKILL)
        _ = wait(1.0)
    }
}
