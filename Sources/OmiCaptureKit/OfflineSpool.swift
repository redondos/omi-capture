import Foundation

/// The phone's copies of pendant recordings that have not reached the journal yet.
///
/// Firmware 3.0.19 deletes a recording of its own accord once it has sent the last byte, so the bytes
/// go to disk here as they arrive. One file per recording, named `<its timestamp, 8 hex
/// digits>_<session id>`: `.spool` while bytes may still follow, `.ready` once none will. The length
/// of a `.spool` file is where a transfer that was cut off resumes.
struct OfflineSpool: Sendable {
    struct File: Equatable, Sendable {
        var url: URL
        var timestamp: UInt32
        /// The session its chunks get in the journal. It is fixed here so that copying the same file
        /// twice writes the same chunks.
        var sessionID: String
        var isReady: Bool
    }

    private static let arrivingExtension = "spool"
    private static let readyExtension = "ready"

    let directory: URL

    init(directory: URL) throws {
        self.directory = directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var backup = URLResourceValues()
        backup.isExcludedFromBackup = true
        var url = directory
        try url.setResourceValues(backup)
    }

    func files() throws -> [File] {
        try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
            .compactMap { url in
                let name = url.deletingPathExtension().lastPathComponent.split(separator: "_")
                let isReady = url.pathExtension == Self.readyExtension
                guard name.count == 2, let timestamp = UInt32(name[0], radix: 16),
                    isReady || url.pathExtension == Self.arrivingExtension
                else { return nil }
                return File(url: url, timestamp: timestamp, sessionID: String(name[1]), isReady: isReady)
            }
    }

    func begin(timestamp: UInt32) throws -> File {
        let sessionID = UUID().uuidString.lowercased()
        let hex = String(timestamp, radix: 16)
        let name = String(repeating: "0", count: 8 - hex.count) + hex + "_" + sessionID
        let url = directory.appending(path: name).appendingPathExtension(Self.arrivingExtension)
        try Data().write(to: url, options: .withoutOverwriting)
        return File(url: url, timestamp: timestamp, sessionID: sessionID, isReady: false)
    }

    func size(of file: File) throws -> Int {
        let size = try FileManager.default.attributesOfItem(atPath: file.url.path)[.size] as? NSNumber
        guard let size else { throw CocoaError(.fileReadUnknown) }
        return size.intValue
    }

    func markReady(_ file: File) throws -> File {
        var ready = file
        ready.url = file.url.deletingPathExtension().appendingPathExtension(Self.readyExtension)
        ready.isReady = true
        try FileManager.default.moveItem(at: file.url, to: ready.url)
        return ready
    }

    func remove(_ file: File) throws {
        try FileManager.default.removeItem(at: file.url)
    }
}

final class SpoolWriter {
    private let handle: FileHandle

    init(_ file: OfflineSpool.File) throws {
        handle = try FileHandle(forWritingTo: file.url)
        try handle.seekToEnd()
    }

    func append(_ bytes: Data) throws {
        try handle.write(contentsOf: bytes)
    }

    /// Returns once everything appended is on disk.
    func close() throws {
        try handle.synchronize()
        try handle.close()
    }
}
