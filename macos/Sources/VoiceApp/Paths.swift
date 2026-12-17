import Foundation
import CryptoKit

/// Contents of product.json (the only place the product name lives).
struct Product {
    let name: String
    let slug: String
    let bundleID: String
    let version: String

    static func load(from url: URL) throws -> Product {
        let data = try Data(contentsOf: url)
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let name = obj["name"] as? String, let slug = obj["slug"] as? String else {
            throw NSError(domain: "VoiceApp", code: 1, userInfo: [NSLocalizedDescriptionKey: "product.json is missing name/slug (\(url.path))"])
        }
        return Product(name: name, slug: slug,
                       bundleID: obj["bundle_id"] as? String ?? "",
                       version: obj["version"] as? String ?? "0")
    }
}

/// Every filesystem location the app uses. Debug overrides are env vars (see README).
struct AppPaths {
    let product: Product
    let resources: URL
    let dataDir: URL

    private static func env(_ k: String) -> String? {
        let v = ProcessInfo.processInfo.environment[k]
        return (v?.isEmpty ?? true) ? nil : v
    }

    static func resolve() throws -> AppPaths {
        let resources: URL
        if let r = env("VOICEAPP_RESOURCES") {
            resources = URL(fileURLWithPath: r, isDirectory: true)
        } else if let r = Bundle.main.resourceURL {
            resources = r
        } else {
            throw NSError(domain: "VoiceApp", code: 2, userInfo: [NSLocalizedDescriptionKey: "No Resources directory"])
        }
        let product = try Product.load(from: resources.appendingPathComponent("product.json"))
        let data: URL
        if let d = env("VOICEAPP_DATA_DIR") {
            data = URL(fileURLWithPath: (d as NSString).expandingTildeInPath, isDirectory: true)
        } else {
            data = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent(product.slug, isDirectory: true)
        }
        try FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        return AppPaths(product: product, resources: resources, dataDir: data)
    }

    var venv: URL { dataDir.appendingPathComponent("venv", isDirectory: true) }
    var venvPython: URL { venv.appendingPathComponent("bin/python") }
    var pythonInstallDir: URL { dataDir.appendingPathComponent("python", isDirectory: true) }
    var uvCacheDir: URL { dataDir.appendingPathComponent("uv-cache", isDirectory: true) }
    var setupOKFile: URL { venv.appendingPathComponent(".setup-ok") }
    var logsDir: URL { dataDir.appendingPathComponent("logs", isDirectory: true) }
    var serverLog: URL { logsDir.appendingPathComponent("server.log") }
    var testHookDir: URL { dataDir.appendingPathComponent("test-hook", isDirectory: true) }

    var uvBinary: URL {
        if let o = Self.env("VOICEAPP_UV") { return URL(fileURLWithPath: o) }
        return resources.appendingPathComponent("bin/uv")
    }

    /// The dependency file to install from, and whether it is the requirements-mlx.txt fallback.
    /// Debug override: VOICEAPP_REQUIREMENTS=/path/to/file.
    var requirements: (url: URL, isFallback: Bool) {
        if let o = Self.env("VOICEAPP_REQUIREMENTS") { return (URL(fileURLWithPath: o), false) }
        let lock = resources.appendingPathComponent("requirements-mlx.lock")
        if FileManager.default.fileExists(atPath: lock.path) { return (lock, false) }
        return (resources.appendingPathComponent("requirements-mlx.txt"), true)
    }

    var serverPythonPath: URL { resources.appendingPathComponent("server", isDirectory: true) }
    var webDir: URL { resources.appendingPathComponent("web", isDirectory: true) }
    var presetsDir: URL { resources.appendingPathComponent("voices/presets", isDirectory: true) }
    var productJSON: URL { resources.appendingPathComponent("product.json") }

    /// Debug override: run this Python script instead of `python -m voiceapp` (and skip setup).
    var fakeServer: URL? { Self.env("VOICEAPP_FAKE_SERVER").map { URL(fileURLWithPath: $0) } }
    var forceSetup: Bool { Self.env("VOICEAPP_FORCE_SETUP") == "1" }
    var debug: Bool { Self.env("VOICEAPP_DEBUG") == "1" }
    var testHook: Bool { Self.env("VOICEAPP_TEST_HOOK") == "1" }

    static func sha256(of url: URL) throws -> String {
        let data = try Data(contentsOf: url)
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// True when the venv exists and its marker matches the current dependency file.
    func setupIsCurrent() -> Bool {
        guard FileManager.default.isExecutableFile(atPath: venvPython.path),
              let marker = try? String(contentsOf: setupOKFile, encoding: .utf8),
              let hash = try? Self.sha256(of: requirements.url) else { return false }
        return marker.trimmingCharacters(in: .whitespacesAndNewlines) == hash
    }
}
