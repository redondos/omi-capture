import Foundation
import Testing

@testable import OmiCaptureKit

/// A button notification as firmware 3.0.19 sends it: two little-endian int32, the event first.
private func buttonNotification(_ event: Int32) -> Data {
    withUnsafeBytes(of: event.littleEndian) { Data($0) } + Data(count: 4)
}

struct BookmarkTests {
    private let start = Date(timeIntervalSince1970: 1_763_629_200)
    private let session = "0b2d6c1e-5f0a-4c3b-9a7e-2f1d4c6b8a90"
    private let celt20ms: [UInt8] = [0xF8, 0xFF, 0xFE]

    private func send(_ count: Int, to live: LiveSession, from first: Date, counter: inout UInt16) throws {
        for index in 0..<count {
            try live.receive(notification(counter: counter, payload: celt20ms), at: first + Double(index) * 0.02)
            counter &+= 1
        }
    }

    private func newSession(in directory: URL, pending: [Date] = []) throws -> LiveSession {
        LiveSession(
            journal: try ChunkJournal(directory: directory), deviceID: "iphone", payloadCapacity: 179,
            pendingBookmarks: pending)
    }

    @Test(
        "only a single tap is a bookmark",
        arguments: [
            (buttonNotification(1), true), (buttonNotification(2), false), (buttonNotification(3), false),
            (buttonNotification(4), false), (buttonNotification(5), false), (Data([1, 0, 0, 0]), false),
        ])
    func singleTap(_ example: (value: Data, isTap: Bool)) {
        #expect(PendantButton.isSingleTap(example.value) == example.isTap)
    }

    @Test("a tap during a chunk is in that chunk's header once it is sealed, and its audio is unchanged")
    func tapDuringChunk() throws {
        try withJournalDirectory { directory in
            // Given a session with audio flowing
            let live = try newSession(in: directory)
            var counter: UInt16 = 0
            try send(100, to: live, from: start, counter: &counter)

            // When the owner taps 1.5 s in, more audio arrives, and the session ends
            try live.bookmark(at: start + 1.5)
            try send(100, to: live, from: start + 2, counter: &counter)
            try live.finish()

            // Then the one chunk carries the tap and all 200 packets, and nothing else is left beside it
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.fileName) == ["\(live.id)_000000.chunk"])
            #expect(chunks.first?.header.bookmarks == [1_763_629_201.5])
            #expect(chunks.first?.header.start_ts == 1_763_629_200)
            #expect(chunks.first?.packets.count == 200)
        }
    }

    @Test("a chunk without a tap has no bookmarks in its header")
    func noTap() throws {
        try withJournalDirectory { directory in
            let live = try newSession(in: directory)
            var counter: UInt16 = 0
            try send(10, to: live, from: start, counter: &counter)
            try live.finish()

            let header = try String(contentsOf: directory.appending(path: "\(live.id)_000000.chunk"), encoding: .isoLatin1)
            #expect(!header.contains("bookmarks"))
        }
    }

    @Test("a tap made while no chunk is open travels in the next chunk")
    func tapBetweenChunks() throws {
        try withJournalDirectory { directory in
            // Given a session whose first stretch of audio ended in silence
            let live = try newSession(in: directory)
            var counter: UInt16 = 0
            try send(10, to: live, from: start, counter: &counter)
            try live.sealIfIdle(at: start + 5)

            // When the owner taps in the silence and audio returns later
            try live.bookmark(at: start + 20)
            try send(10, to: live, from: start + 40, counter: &counter)
            try live.finish()

            // Then the second chunk carries the tap, the first does not
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.header.bookmarks) == [nil, [1_763_629_220]])
            #expect(live.pendingBookmarks.isEmpty)
        }
    }

    @Test("a tap that no audio followed is handed to the next session, which puts it in its first chunk")
    func tapAcrossSessions() throws {
        try withJournalDirectory { directory in
            // Given a session that ends with a tap still waiting for audio
            let first = try newSession(in: directory)
            try first.bookmark(at: start)
            try first.finish()
            #expect(first.pendingBookmarks == [start])

            // When the next session starts with it and audio arrives
            let second = try newSession(in: directory, pending: first.pendingBookmarks)
            var counter: UInt16 = 0
            try send(10, to: second, from: start + 30, counter: &counter)
            try second.finish()

            // Then its first chunk carries the tap
            #expect(try storedChunks(in: directory).map(\.header.bookmarks) == [[1_763_629_200]])
        }
    }

    @Test("reopening the journal after a crash seals the chunk in progress with the taps kept beside it")
    func tapSurvivesCrash() throws {
        try withJournalDirectory { directory in
            // Given a chunk in progress with a packet and a tap, whose process ends before sealing it
            let header = ChunkHeader(deviceID: "iphone", sessionID: session, seq: 3, start: start, source: .live)
            let writer = try ChunkJournal(directory: directory).begin(header)
            try writer.append(Data([0xF8, 1]))
            try writer.mark(start + 0.25)

            // When the journal is opened again
            _ = try ChunkJournal(directory: directory)

            // Then the sealed chunk has the tap and the packet, and the file that kept the tap is gone
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.fileName) == ["\(session)_000003.chunk"])
            #expect(chunks.first?.header.bookmarks == [1_763_629_200.25])
            #expect(chunks.first?.packets == [Data([0xF8, 1])])
        }
    }

    @Test("reopening the journal after a crash during sealing keeps the sealed chunk and drops the rest")
    func crashWhileSealing() throws {
        try withJournalDirectory { directory in
            // Given a chunk already sealed with its tap, whose in-progress file and taps were not yet removed
            let header = ChunkHeader(deviceID: "iphone", sessionID: session, seq: 3, start: start, source: .live)
            let writer = try ChunkJournal(directory: directory).begin(header)
            try writer.append(Data([0xF8, 1]))
            try writer.mark(start + 1)
            let part = directory.appending(path: "\(session)_000003.chunk.part")
            let taps = directory.appending(path: "\(session)_000003.chunk.part.bookmarks")
            let partBytes = try Data(contentsOf: part)
            let tapBytes = try Data(contentsOf: taps)
            try writer.seal()
            let sealed = try Data(contentsOf: directory.appending(path: "\(session)_000003.chunk"))
            try partBytes.write(to: part)
            try tapBytes.write(to: taps)

            // When the journal is opened again
            _ = try ChunkJournal(directory: directory)

            // Then only the sealed chunk is left, unchanged
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["\(session)_000003.chunk"])
            #expect(try Data(contentsOf: directory.appending(path: "\(session)_000003.chunk")) == sealed)
        }
    }
}
