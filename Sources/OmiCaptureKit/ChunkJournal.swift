import Foundation

/// Chunks on disk, waiting for upload.
///
/// One file per chunk, named `<session id>_<seq>.chunk`. A chunk that is still being written carries
/// an extra suffix, so a file without one is always complete: `.part` for live audio, `.copying` for
/// audio copied from a recording the pendant stored.
struct ChunkJournal: Sendable {
    /// Capture stops while the phone has less free space than this, so that the journal cannot fill it.
    static let freeSpaceFloor: Int64 = 2_000_000_000
    /// Once stopped, capture waits for this much more than the floor, so that it does not flip on and
    /// off at the edge.
    static let freeSpaceResumeMargin: Int64 = 500_000_000

    private static let sealedExtension = "chunk"
    private static let partExtension = "part"
    private static let copyExtension = "copying"
    /// Beside a `.part` file: the bookmarks its header gets when it is sealed.
    fileprivate static let bookmarksExtension = "bookmarks"
    /// A chunk with its bookmarks, being written before it replaces its `.part` file.
    fileprivate static let sealingExtension = "sealing"
    private static let setAsideDirectory = "rejected"

    let directory: URL

    init(directory: URL) throws {
        self.directory = directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // Recordings leave the phone only towards the owner's server: keep them out of device backups.
        var backup = URLResourceValues()
        backup.isExcludedFromBackup = true
        var url = directory
        try url.setResourceValues(backup)
        try sealLeftovers()
    }

    func begin(_ header: ChunkHeader) throws -> ChunkWriter {
        let sealedURL = sealedURL(for: header)
        return try ChunkWriter(
            header: header, partURL: sealedURL.appendingPathExtension(Self.partExtension), sealedURL: sealedURL)
    }

    /// Starts a chunk whose packets come from a spool file. Nil when the journal has that chunk
    /// already. Unlike a live chunk, one that was cut off is not kept: its spool file is still there
    /// and is copied again.
    func beginCopy(_ header: ChunkHeader) throws -> ChunkWriter? {
        let sealedURL = sealedURL(for: header)
        guard !FileManager.default.fileExists(atPath: sealedURL.path) else { return nil }
        let copyURL = sealedURL.appendingPathExtension(Self.copyExtension)
        if FileManager.default.fileExists(atPath: copyURL.path) {
            try FileManager.default.removeItem(at: copyURL)
        }
        return try ChunkWriter(header: header, partURL: copyURL, sealedURL: sealedURL)
    }

    private func sealedURL(for header: ChunkHeader) -> URL {
        let digits = String(header.seq)
        let seq = String(repeating: "0", count: max(0, 6 - digits.count)) + digits
        return directory.appending(path: "\(header.sessionID)_\(seq).\(Self.sealedExtension)")
    }

    func usage() throws -> JournalUsage {
        var usage = JournalUsage()
        let files = try FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: [.fileSizeKey])
        for file in files where file.pathExtension == Self.sealedExtension {
            usage.chunks += 1
            usage.bytes += try file.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        }
        return usage
    }

    /// Complete chunks, oldest first.
    func waitingChunks() throws -> [URL] {
        let files = try FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: [.creationDateKey])
        let chunks = try files.filter { $0.pathExtension == Self.sealedExtension }.map { file in
            (file, try file.resourceValues(forKeys: [.creationDateKey]).creationDate ?? .distantPast)
        }
        return chunks.sorted { ($0.1, $0.0.lastPathComponent) < ($1.1, $1.0.lastPathComponent) }.map(\.0)
    }

    /// Call only once the server has acknowledged the chunk.
    func remove(_ chunk: URL) throws {
        try FileManager.default.removeItem(at: chunk)
    }

    /// Moves a chunk the server refused out of the upload queue. It is kept, never deleted.
    func setAside(_ chunk: URL) throws {
        let rejected = directory.appending(path: Self.setAsideDirectory)
        try FileManager.default.createDirectory(at: rejected, withIntermediateDirectories: true)
        try FileManager.default.moveItem(at: chunk, to: rejected.appending(path: chunk.lastPathComponent))
    }

    func setAsideCount() throws -> Int {
        let rejected = directory.appending(path: Self.setAsideDirectory)
        guard FileManager.default.fileExists(atPath: rejected.path) else { return 0 }
        return try FileManager.default.contentsOfDirectory(atPath: rejected.path).count
    }

    static func hasRoom(freeBytes: Int64, afterRunningLow: Bool) -> Bool {
        freeBytes >= (afterRunningLow ? freeSpaceFloor + freeSpaceResumeMargin : freeSpaceFloor)
    }

    /// Free space on the journal's volume, counting what iOS would clear to make room for data the
    /// user asked to keep.
    func freeBytes() throws -> Int64 {
        let values = try directory.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
        guard let free = values.volumeAvailableCapacityForImportantUsage else {
            throw CocoaError(.fileReadUnknown)
        }
        return free
    }

    /// Seals a finished `.part` file, with its bookmarks in the header when it has any. The `.part` file
    /// goes only once the sealed chunk exists, so a crash in between leaves both, never neither.
    fileprivate static func seal(part: URL, as sealed: URL, bookmarks: [Date]) throws {
        let fileManager = FileManager.default
        if !bookmarks.isEmpty, let chunk = try ChunkFile.adding(bookmarks: bookmarks, to: Data(contentsOf: part)) {
            let sealing = sealed.appendingPathExtension(sealingExtension)
            try chunk.write(to: sealing)
            try fileManager.moveItem(at: sealing, to: sealed)
            try fileManager.removeItem(at: part)
        } else {
            try fileManager.moveItem(at: part, to: sealed)
        }
        let bookmarksFile = part.appendingPathExtension(bookmarksExtension)
        if fileManager.fileExists(atPath: bookmarksFile.path) {
            try fileManager.removeItem(at: bookmarksFile)
        }
    }

    /// A process that died mid-chunk leaves a `.part` file. Its whole packets are audio worth keeping:
    /// cut off a half-written last packet and seal the rest, with the bookmarks kept beside it. A file
    /// without any packet holds no audio. A `.part` file whose sealed chunk exists already is a
    /// leftover of sealing. A `.copying` file is dropped instead, because its spool file still has that
    /// audio.
    private func sealLeftovers() throws {
        let fileManager = FileManager.default
        let files = try fileManager.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        for file in files where [Self.copyExtension, Self.sealingExtension].contains(file.pathExtension) {
            try fileManager.removeItem(at: file)
        }
        for file in files where file.pathExtension == Self.partExtension {
            let sealed = file.deletingPathExtension()
            if fileManager.fileExists(atPath: sealed.path) {
                try fileManager.removeItem(at: file)
                continue
            }
            let data = try Data(contentsOf: file)
            guard let extent = ChunkFile.scan(data), extent.packetCount > 0 else {
                try fileManager.removeItem(at: file)
                continue
            }
            if extent.wholeLength < data.count {
                let handle = try FileHandle(forWritingTo: file)
                try handle.truncate(atOffset: UInt64(extent.wholeLength))
                try handle.close()
            }
            // The sidecar is written atomically, so an unreadable one was never a list of taps.
            let bookmarks = (try? Data(contentsOf: file.appendingPathExtension(Self.bookmarksExtension)))
                .flatMap(ChunkFile.decodeBookmarks) ?? []
            try Self.seal(part: file, as: sealed, bookmarks: bookmarks)
        }
        for file in files where file.pathExtension == Self.bookmarksExtension
            && fileManager.fileExists(atPath: file.path)
        {
            try fileManager.removeItem(at: file)
        }
    }
}

final class ChunkWriter {
    private let handle: FileHandle
    private let partURL: URL
    private let sealedURL: URL
    private var bookmarks: [Date] = []

    fileprivate init(header: ChunkHeader, partURL: URL, sealedURL: URL) throws {
        self.partURL = partURL
        self.sealedURL = sealedURL
        try ChunkFile.encode(header).write(to: partURL, options: .withoutOverwriting)
        handle = try FileHandle(forWritingTo: partURL)
        try handle.seekToEnd()
    }

    func append(_ packet: Data) throws {
        try handle.write(contentsOf: ChunkFile.encode(packet: packet))
    }

    /// Adds a bookmark to the header this chunk gets when it is sealed. It is kept on disk at once, so
    /// that a process ended mid-chunk keeps it too.
    func mark(_ date: Date) throws {
        bookmarks.append(date)
        try ChunkFile.encode(bookmarks: bookmarks).write(
            to: partURL.appendingPathExtension(ChunkJournal.bookmarksExtension), options: .atomic)
    }

    func seal() throws {
        try handle.synchronize()
        try handle.close()
        try ChunkJournal.seal(part: partURL, as: sealedURL, bookmarks: bookmarks)
    }
}
