import CryptoKit
import Foundation
import Testing

@testable import OmiCaptureKit

/// A transport whose requests never come back in this run, as when iOS ends the app while a
/// background upload is under way. It reports each request it was handed.
final class StallingTransport: ChunkTransport, @unchecked Sendable {
    struct Sent {
        let request: URLRequest
        let body: Data
        let tag: String
    }

    let sent: AsyncStream<Sent>
    private let report: AsyncStream<Sent>.Continuation
    private let lock = NSLock()
    private var held: CheckedContinuation<(status: Int, body: Data), Error>?

    init() {
        (sent, report) = AsyncStream.makeStream()
    }

    func post(_ request: URLRequest, body: Data, tag: String) async throws -> (status: Int, body: Data) {
        try await withCheckedThrowingContinuation { continuation in
            lock.withLock { held = continuation }
            report.yield(Sent(request: request, body: body, tag: tag))
        }
    }

    func endRun() {
        lock.withLock { held }?.resume(throwing: CancellationError())
    }
}

@MainActor
struct UploaderRelaunchTests {
    private let session = "33333333-3333-4333-8333-333333333333"

    private func withJournal(_ body: (ChunkJournal) async throws -> Void) async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: "omi-relaunch-tests-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: directory) }
        try await body(try ChunkJournal(directory: directory))
    }

    @Test(
        "an answer that iOS delivers after the app was ended deletes the chunk only if it verifies",
        arguments: [
            (FakeIngest.Reply.store, true), (.duplicate, true), (.forgedMAC, false), (.ackForAnotherChunk, false),
            (.status(503), false),
        ])
    func answerAfterRelaunch(reply: FakeIngest.Reply, deletes: Bool) async throws {
        try await withJournal { journal in
            // Given a run of the app that sent a chunk and was ended before the answer came
            let chunk = try addChunk(to: journal, session: session, seq: 0, created: .now)
            let ingest = FakeIngest()
            let stalling = StallingTransport()
            let endedRun = Uploader(journal: journal, transport: stalling)
            endedRun.pairing = try Pairing(json: ingest.pairingJSON)
            let sending = Task { await endedRun.step() }
            var requests = stalling.sent.makeAsyncIterator()
            let sent = try #require(await requests.next())
            #expect(endedRun.acks.count == 1)

            // When iOS finishes the request and the next run of the app receives the answer
            ingest.replies = [reply]
            let answer = try await ingest.post(sent.request, body: sent.body, tag: sent.tag)
            let nextRun = Uploader(journal: journal, transport: ingest)
            nextRun.adopt(tag: sent.tag, reply: .success(answer))

            // Then the chunk is gone only after a verified ack, and the kept key is used up either way
            #expect(try journal.waitingChunks().map(\.lastPathComponent) == (deletes ? [] : [chunk.lastPathComponent]))
            #expect(nextRun.status.uploaded == (deletes ? 1 : 0))
            #expect(nextRun.acks.count == 0)

            stalling.endRun()
            _ = await sending.value
        }
    }

    @Test("an answer under a tag the phone did not issue is ignored", arguments: ["../planted", UUID().uuidString])
    func unknownTag(tag: String) async throws {
        try await withJournal { journal in
            // Given a well-formed record and a matching ack that sit outside the folder of kept keys,
            // which exists as it does after the first upload
            let chunk = try addChunk(to: journal, session: session, seq: 0, created: .now)
            try FileManager.default.createDirectory(
                at: journal.directory.appending(path: "acks"), withIntermediateDirectories: true)
            let key = SymmetricKey(size: .bits256)
            let planted = PendingAcks.Record(
                chunk: chunk.lastPathComponent, sessionID: session, seq: 0, key: key.withUnsafeBytes { Data($0) })
            try JSONEncoder().encode(planted).write(to: journal.directory.appending(path: "planted.json"))
            let ack = "\(session)/0"
            let mac = UploadContract.mac(ackKey: key, ack: ack, result: "stored").base64EncodedString()
            let answer = Data(#"{"ack":"\#(ack)","result":"stored","mac":"\#(mac)"}"#.utf8)
            let uploader = Uploader(journal: journal, transport: FakeIngest())

            // When an answer arrives under a tag that is not one the phone issued
            uploader.adopt(tag: tag, reply: .success((201, answer)))

            // Then the chunk stays

            #expect(try journal.waitingChunks().map(\.lastPathComponent) == [chunk.lastPathComponent])
        }
    }

    @Test("a request answered while the app runs leaves no ack key behind")
    func keyRemovedAfterDirectAnswer() async throws {
        try await withJournal { journal in
            try addChunk(to: journal, session: session, seq: 0, created: .now)
            let ingest = FakeIngest()
            ingest.replies = [.status(503)]
            let uploader = Uploader(journal: journal, transport: ingest)
            uploader.pairing = try Pairing(json: ingest.pairingJSON)

            #expect(await uploader.step() == .wait)
            #expect(await uploader.step() == .sent)

            #expect(uploader.acks.count == 0)
        }
    }
}
