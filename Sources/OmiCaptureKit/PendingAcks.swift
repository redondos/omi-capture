import CryptoKit
import Foundation

/// The ack key of each request in flight, kept on disk under a tag that travels with the request. A
/// background upload can finish after iOS has ended the app, and only this key can verify its answer.
struct PendingAcks {
    struct Record: Codable, Equatable {
        let chunk: String
        let sessionID: String
        let seq: Int
        let key: Data

        var ackKey: SymmetricKey { SymmetricKey(data: key) }
    }

    /// An upload that has not finished in a week will not: background sessions give up sooner.
    static let lifetime: TimeInterval = 7 * 24 * 3600

    let directory: URL

    init(directory: URL) {
        self.directory = directory
        discardExpired(now: Date())
    }

    func save(chunk: URL, identity: ChunkFile.Identity, ackKey: SymmetricKey) throws -> String {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let record = Record(
            chunk: chunk.lastPathComponent, sessionID: identity.sessionID, seq: identity.seq,
            key: ackKey.withUnsafeBytes { Data($0) })
        let tag = UUID().uuidString
        try JSONEncoder().encode(record).write(
            to: file(for: tag), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        return tag
    }

    /// The record for `tag`, removed from disk. Nil for a tag this phone did not issue.
    func take(_ tag: String) -> Record? {
        guard UUID(uuidString: tag) != nil else { return nil }
        let url = file(for: tag)
        defer { try? FileManager.default.removeItem(at: url) }
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Record.self, from: data)
    }

    func discard(_ tag: String) {
        guard UUID(uuidString: tag) != nil else { return }
        try? FileManager.default.removeItem(at: file(for: tag))
    }

    var count: Int {
        (try? FileManager.default.contentsOfDirectory(atPath: directory.path).count) ?? 0
    }

    private func discardExpired(now: Date) {
        let files =
            (try? FileManager.default.contentsOfDirectory(
                at: directory, includingPropertiesForKeys: [.creationDateKey])) ?? []
        for file in files {
            let created = (try? file.resourceValues(forKeys: [.creationDateKey]).creationDate) ?? .distantPast
            if now.timeIntervalSince(created) > Self.lifetime {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }

    private func file(for tag: String) -> URL {
        directory.appending(path: "\(tag).json")
    }
}
