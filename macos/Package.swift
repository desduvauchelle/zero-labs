// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "VoiceApp",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "VoiceApp",
            path: "Sources/VoiceApp"
        )
    ]
)
