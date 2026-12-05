import Foundation
import Testing

@testable import OmiCaptureKit

/// Stands in for the pendant: it numbers its notifications the way the firmware does.
private struct Pendant {
    static let celt20ms: [UInt8] = [0xF8, 0xFF, 0xFE]
    private var counter: UInt16 = 0

    mutating func next(_ payload: [UInt8] = celt20ms) -> Data {
        defer { counter &+= 1 }
        return notification(counter: counter, payload: payload)
    }

    /// Sends `count` packets of 20 ms, 20 ms apart, the first arriving at `first`.
    mutating func send(_ count: Int, to session: LiveSession, from first: Date) throws {
        for index in 0..<count {
            try session.receive(next(), at: first + Double(index) * 0.02)
        }
    }
}

struct LiveSessionTests {
    private let start = Date(timeIntervalSince1970: 1_763_629_200)

    private func newSession(in directory: URL) throws -> LiveSession {
        LiveSession(journal: try ChunkJournal(directory: directory), deviceID: "iphone", payloadCapacity: 179)
    }

    @Test("a full chunk is sealed and the next one continues where it ended")
    func fullChunk() throws {
        try withJournalDirectory { directory in
            // Given a session
            var pendant = Pendant()
            let session = try newSession(in: directory)

            // When 60 s of audio arrive, the next packet comes half a second late, and the session ends
            try pendant.send(3000, to: session, from: start)
            try pendant.send(1, to: session, from: start + 60.5)
            try session.finish()

            // Then there are two chunks of one session, and the second starts where the first ended
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.fileName) == ["\(session.id)_000000.chunk", "\(session.id)_000001.chunk"])
            #expect(chunks.map(\.packets.count) == [3000, 1])
            #expect(
                chunks.map(\.header) == [
                    StoredHeader(
                        v: 2, device_id: "iphone", session_id: session.id, seq: 0, start_ts: 1_763_629_200,
                        codec: "opus", source: "live"),
                    StoredHeader(
                        v: 2, device_id: "iphone", session_id: session.id, seq: 1, start_ts: 1_763_629_260,
                        codec: "opus", source: "live"),
                ])
            // The ingest service accepts a session id in this form only.
            #expect(session.id.wholeMatch(of: /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/) != nil)
        }
    }

    @Test("after audio that ran ahead of the clock, the next chunk starts at the clock again")
    func burst() throws {
        try withJournalDirectory { directory in
            // Given 60 s of audio that had piled up and was delivered in one instant
            var pendant = Pendant()
            let session = try newSession(in: directory)
            for _ in 0..<3000 {
                try session.receive(pendant.next(), at: start)
            }

            // When the next packet arrives a second later, and the session ends
            try session.receive(pendant.next(), at: start + 1)
            try session.finish()

            // Then its chunk starts at its arrival, not 60 s after the first chunk's start
            #expect(try storedChunks(in: directory).map(\.header.start_ts) == [1_763_629_200, 1_763_629_201])
        }
    }

    @Test("silence longer than the tolerance splits the chunk, and the next starts when audio returns")
    func silence() throws {
        try withJournalDirectory { directory in
            // Given a session with 200 ms of audio
            var pendant = Pendant()
            let session = try newSession(in: directory)
            try pendant.send(10, to: session, from: start)

            // When audio returns 30 s after the first packet, and the session ends
            try pendant.send(10, to: session, from: start + 30)
            try session.finish()

            // Then each stretch is its own chunk with its own start time
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.packets.count) == [10, 10])
            #expect(chunks.map(\.header.start_ts) == [1_763_629_200, 1_763_629_230])
            #expect(chunks.map(\.header.seq) == [0, 1])
        }
    }

    @Test(
        "a chunk in progress is sealed only once audio has been missing for longer than the tolerance",
        arguments: [(1.0, 0), (3.0, 1)])
    func idle(secondsAfterStart: Double, sealedChunks: Int) throws {
        try withJournalDirectory { directory in
            // Given a session with 200 ms of audio
            var pendant = Pendant()
            let session = try newSession(in: directory)
            try pendant.send(10, to: session, from: start)

            // When the idle check runs
            try session.sealIfIdle(at: start + secondsAfterStart)

            // Then the chunk is sealed only after the tolerance
            #expect(session.counters.sealedChunks == sealedChunks)
        }
    }

    @Test("a packet the ingest service would refuse is counted and left out of the chunk")
    func malformedPacket() throws {
        try withJournalDirectory { directory in
            // Given a session
            var pendant = Pendant()
            let session = try newSession(in: directory)

            // When a packet without its frame count arrives between two good ones
            try session.receive(pendant.next(), at: start)
            try session.receive(pendant.next([0xFB]), at: start + 0.02)
            try session.receive(pendant.next(), at: start + 0.04)
            try session.finish()

            // Then the chunk holds the good packets only
            let good = Data(Pendant.celt20ms)
            #expect(try storedChunks(in: directory).map(\.packets) == [[good, good]])
            #expect(session.counters.malformedPackets == 1)
            #expect(session.counters.packets == 2)
        }
    }
}
