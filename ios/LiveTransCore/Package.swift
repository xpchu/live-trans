// swift-tools-version: 5.10
import PackageDescription

// The parts of the app that need neither an iPhone nor a model, so they can be tested anywhere.
let package = Package(
    name: "LiveTransCore",
    platforms: [.iOS("18.0"), .macOS("15.0")],
    products: [.library(name: "LiveTransCore", targets: ["LiveTransCore"])],
    targets: [
        .target(name: "LiveTransCore"),
        .testTarget(name: "LiveTransCoreTests", dependencies: ["LiveTransCore"]),
    ]
)
