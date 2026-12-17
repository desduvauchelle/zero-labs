import Foundation

/// Runs a child process, merging stdout+stderr into a line stream. Used for setup steps.
final class ProcessRunner: @unchecked Sendable {
    private let lock = NSLock()
    private var buffer = Data()
    private var process: Process?
    private var cancelled = false
    private let onLine: @Sendable (String) -> Void

    init(onLine: @escaping @Sendable (String) -> Void) { self.onLine = onLine }

    func run(executable: URL, arguments: [String], environment: [String: String]) async throws -> Int32 {
        let p = Process()
        p.executableURL = executable
        p.arguments = arguments
        p.environment = environment
        p.standardInput = FileHandle.nullDevice
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        let wasCancelled = register(p)
        if wasCancelled { throw CancellationError() }

        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }
            self?.feed(d)
        }
        return try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Int32, Error>) in
            p.terminationHandler = { [weak self] proc in
                pipe.fileHandleForReading.readabilityHandler = nil
                let rest = pipe.fileHandleForReading.readDataToEndOfFile()
                self?.feed(rest)
                self?.flush()
                cont.resume(returning: proc.terminationStatus)
            }
            do { try p.run() } catch {
                pipe.fileHandleForReading.readabilityHandler = nil
                cont.resume(throwing: error)
            }
        }
    }

    private func register(_ p: Process) -> Bool {
        lock.lock(); defer { lock.unlock() }
        process = p
        return cancelled
    }

    func cancel() {
        lock.lock(); cancelled = true; let p = process; lock.unlock()
        if let p, p.isRunning { p.terminate() }
    }

    private func feed(_ data: Data) {
        guard !data.isEmpty else { return }
        lock.lock(); defer { lock.unlock() }
        buffer.append(data)
        // uv draws progress with \r; treat \r and \n as line breaks.
        while let idx = buffer.firstIndex(where: { $0 == 0x0A || $0 == 0x0D }) {
            let lineData = buffer.subdata(in: buffer.startIndex..<idx)
            buffer.removeSubrange(buffer.startIndex...idx)
            if let s = String(data: lineData, encoding: .utf8), !s.trimmingCharacters(in: .whitespaces).isEmpty {
                onLine(s)
            }
        }
    }

    private func flush() {
        lock.lock(); defer { lock.unlock() }
        if !buffer.isEmpty, let s = String(data: buffer, encoding: .utf8), !s.trimmingCharacters(in: .whitespaces).isEmpty {
            onLine(s)
        }
        buffer.removeAll()
    }
}
