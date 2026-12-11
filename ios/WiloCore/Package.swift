// swift-tools-version:5.9
// WiloCore: the iPhone app's logic with no UI (#279). The workout doc as the server sends it, the coach-plan merge,
// the next set, the log the tracker saves, and the server client. Plain Swift, so `swift test` runs it on Linux too;
// the app target (SwiftUI, Live Activity) adds it as a local package in Xcode.
import PackageDescription

let package = Package(
    name: "WiloCore",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "WiloCore", targets: ["WiloCore"])],
    targets: [
        .target(name: "WiloCore"),
        .testTarget(name: "WiloCoreTests", dependencies: ["WiloCore"]),
    ]
)
