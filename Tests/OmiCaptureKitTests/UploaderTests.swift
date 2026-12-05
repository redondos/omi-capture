import Foundation
import Testing

@testable import OmiCaptureKit

@MainActor
struct UploaderTests {
    private let older = "11111111-1111-4111-8111-111111111111"
    private let newer = "22222222-2222-4222-8222-222222222222"

    private func withUploader(
        _ body: (Uploader, FakeIngest, ChunkJournal) async throws -> Void
    ) async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: "omi-upload-tests-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: directory) }
        let journal = try ChunkJournal(directory: directory)
        let ingest = FakeIngest()
        let uploader = Uploader(journal: journal, transport: ingest)
        uploader.pairing = try Pairing(json: ingest.pairingJSON)
        try await body(uploader, ingest, journal)
    }

    @Test("chunks go oldest first, sealed for the server with the device token, and each is deleted on its ack")
    func uploadsInOrder() async throws {
        try await withUploader { uploader, ingest, journal in
            // Given two chunks, the newer one written to disk first
            let second = try addChunk(to: journal, session: newer, seq: 0, created: Date(timeIntervalSince1970: 2000))
            let first = try addChunk(to: journal, session: older, seq: 5, created: Date(timeIntervalSince1970: 1000))
            let firstBytes = try Data(contentsOf: first)
            let secondBytes = try Data(contentsOf: second)

            // When the uploader runs until nothing is left
            #expect(await uploader.step() == .sent)
            #expect(await uploader.step() == .sent)
            #expect(await uploader.step() == .idle)

            // Then the server opened both, the older first, byte for byte as the journal held them
            #expect(ingest.received.map(\.plaintext) == [firstBytes, secondBytes])
            let request = try #require(ingest.received.first?.request)
            #expect(request.url?.absoluteString == "https://omi.example.test/v2/chunks")
            #expect(request.httpMethod == "POST")
            #expect(request.value(forHTTPHeaderField: "Omi-Device") == "iphone")
            #expect(request.value(forHTTPHeaderField: "CF-Access-Client-Id") == "id.access")
            #expect(request.value(forHTTPHeaderField: "CF-Access-Client-Secret") == "secret")
            #expect(request.value(forHTTPHeaderField: "Authorization") == nil)
            // And the journal is empty
            #expect(try journal.waitingChunks().isEmpty)
            #expect(uploader.status.uploaded == 2)
            #expect(uploader.status.state == .idle)
        }
    }

    @Test("a duplicate ack also means the server has the chunk")
    func duplicate() async throws {
        try await withUploader { uploader, ingest, journal in
            try addChunk(to: journal, session: older, seq: 0, created: .now)
            ingest.replies = [.duplicate]

            #expect(await uploader.step() == .sent)

            #expect(try journal.waitingChunks().isEmpty)
            #expect(uploader.status.duplicates == 1)
        }
    }

    @Test(
        "without a verified ack the chunk stays in the journal and the uploader waits",
        arguments: [
            FakeIngest.Reply.forgedMAC, .ackForAnotherChunk, .status(503), .status(500), .status(302),
            .networkDown,
        ])
    func keptWithoutAck(_ reply: FakeIngest.Reply) async throws {
        try await withUploader { uploader, ingest, journal in
            let chunk = try addChunk(to: journal, session: older, seq: 0, created: .now)
            ingest.replies = [reply]

            #expect(await uploader.step() == .wait)

            #expect(try journal.waitingChunks().map(\.lastPathComponent) == [chunk.lastPathComponent])
            #expect(uploader.status.uploaded == 0)
            guard case .waiting = uploader.status.state else {
                Issue.record("state is \(uploader.status.state)")
                return
            }
        }
    }

    @Test("a chunk the server refuses is set aside, kept, and the next one goes on")
    func refusedChunk() async throws {
        try await withUploader { uploader, ingest, journal in
            let refused = try addChunk(to: journal, session: older, seq: 0, created: Date(timeIntervalSince1970: 1000))
            try addChunk(to: journal, session: newer, seq: 0, created: Date(timeIntervalSince1970: 2000))
            ingest.replies = [.status(400), .store]

            #expect(await uploader.step() == .sent)
            #expect(await uploader.step() == .sent)

            #expect(try journal.waitingChunks().isEmpty)
            let kept = journal.directory.appending(path: "rejected").appending(path: refused.lastPathComponent)
            #expect(FileManager.default.fileExists(atPath: kept.path))
            #expect(uploader.status.setAside == 1)
            #expect(uploader.status.uploaded == 1)
        }
    }

    @Test("when the server refuses the pairing, nothing more is sent and the chunk is kept")
    func unauthorized() async throws {
        try await withUploader { uploader, ingest, journal in
            let chunk = try addChunk(to: journal, session: older, seq: 0, created: .now)
            ingest.replies = [.status(401)]

            #expect(await uploader.step() == .stop)

            #expect(try journal.waitingChunks().map(\.lastPathComponent) == [chunk.lastPathComponent])
            guard case .refused = uploader.status.state else {
                Issue.record("state is \(uploader.status.state)")
                return
            }
        }
    }

    @Test("an unpaired phone sends nothing")
    func unpaired() async throws {
        try await withUploader { uploader, ingest, journal in
            try addChunk(to: journal, session: older, seq: 0, created: .now)
            uploader.pairing = nil

            #expect(await uploader.step() == .stop)

            #expect(ingest.received.isEmpty)
            #expect(uploader.status.state == .notPaired)
        }
    }
}
