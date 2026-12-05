// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "OmiCaptureKit",
    // iOS 17 is the floor the upload contract sets (CryptoKit HPKE). macOS is here to run the tests.
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [
        .library(name: "OmiCaptureKit", targets: ["OmiCaptureKit"])
    ],
    targets: [
        .target(name: "OmiCaptureKit"),
        .testTarget(name: "OmiCaptureKitTests", dependencies: ["OmiCaptureKit"]),
    ]
)
