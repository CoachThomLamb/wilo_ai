// swift-tools-version:5.9
// Tests for the app's TrackerModel and what Siri says, on the Mac with no simulator: `swift test` in this folder.
// The two files are links to the app's own (ios/Wilo); Stubs.swift stands in for the parts that need an iPhone.
import PackageDescription

let package = Package(
    name: "TrackerTests",
    platforms: [.macOS(.v14)],
    dependencies: [.package(path: "../WiloCore")],
    targets: [
        .target(name: "Tracker", dependencies: ["WiloCore"]),
        .testTarget(name: "TrackerTests", dependencies: ["Tracker", "WiloCore"]),
    ]
)
