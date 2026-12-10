// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "NxNativeGUI",
    platforms: [
        .macOS(.v15)
    ],
    products: [
        .library(name: "NxNativeCore", targets: ["NxNativeCore"]),
        .executable(name: "NxNativeGUI", targets: ["NxNativeGUI"])
    ],
    targets: [
        .target(
            name: "NxNativeCore",
            path: "Sources/NxNativeCore"
        ),
        .executableTarget(
            name: "NxNativeGUI",
            dependencies: ["NxNativeCore"],
            path: "Sources/NxNativeGUI"
        ),
        .testTarget(
            name: "NxNativeCoreTests",
            dependencies: ["NxNativeCore"],
            path: "Tests/NxNativeCoreTests"
        )
    ]
)
