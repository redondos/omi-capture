import Foundation
import Testing

@testable import OmiCaptureKit

struct ChunkJournalTests {
    private let session = "0b2d6c1e-5f0a-4c3b-9a7e-2f1d4c6b8a90"
    private var header: ChunkHeader {
        ChunkHeader(
            deviceID: "iphone", sessionID: session, seq: 3, start: Date(timeIntervalSince1970: 1_763_629_200),
            source: .live)
    }

    @Test(
        "capture is held below the free-space floor and released only once free space clears the margin",
        arguments: [
            (free: 1_999_999_999, afterRunningLow: false, hasRoom: false),  // just under the floor
            (free: 2_000_000_000, afterRunningLow: false, hasRoom: true),  // at the floor
            (free: 2_499_999_999, afterRunningLow: true, hasRoom: false),  // above the floor, short of the margin
            (free: 2_500_000_000, afterRunningLow: true, hasRoom: true),  // past the margin
        ] as [(free: Int64, afterRunningLow: Bool, hasRoom: Bool)])
    func room(_ example: (free: Int64, afterRunningLow: Bool, hasRoom: Bool)) {
        #expect(
            ChunkJournal.hasRoom(freeBytes: example.free, afterRunningLow: example.afterRunningLow)
                == example.hasRoom)
    }

    @Test("a sealed chunk is one file named by session and sequence number, with its packets in order")
    func sealedChunk() throws {
        try withJournalDirectory { directory in
            // Given a chunk with two packets
            let journal = try ChunkJournal(directory: directory)
            let writer = try journal.begin(header)
            try writer.append(Data([0xF8, 1]))
            try writer.append(Data([0xF8, 2, 3]))

            // When it is sealed
            try writer.seal()

            // Then the journal holds that one chunk and counts it
            let chunk = try #require(try storedChunks(in: directory).first)
            #expect(chunk.fileName == "\(session)_000003.chunk")
            #expect(chunk.header.seq == 3)
            #expect(chunk.packets == [Data([0xF8, 1]), Data([0xF8, 2, 3])])
            let size = try Data(contentsOf: directory.appending(path: chunk.fileName)).count
            #expect(try journal.usage() == JournalUsage(chunks: 1, bytes: size))
        }
    }

    @Test("a chunk in progress is not counted as waiting for upload")
    func chunkInProgress() throws {
        try withJournalDirectory { directory in
            // Given a journal
            let journal = try ChunkJournal(directory: directory)

            // When a chunk has a packet but is not sealed
            let writer = try journal.begin(header)
            try writer.append(Data([0xF8, 1]))

            // Then it is on disk under its in-progress name only
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["\(session)_000003.chunk.part"])
            #expect(try journal.usage() == JournalUsage(chunks: 0, bytes: 0))
        }
    }

    @Test("reopening the journal seals an interrupted chunk without its half-written packet")
    func interruptedChunk() throws {
        try withJournalDirectory { directory in
            // Given a chunk whose process died while writing its second packet
            let interrupted = try ChunkJournal(directory: directory).begin(header)
            try interrupted.append(Data([0xF8, 1]))
            let handle = try FileHandle(forWritingTo: directory.appending(path: "\(session)_000003.chunk.part"))
            try handle.seekToEnd()
            try handle.write(contentsOf: Data([0x00, 0x09, 0xF8]))
            try handle.close()

            // When the journal is opened again
            _ = try ChunkJournal(directory: directory)

            // Then the chunk is final and holds the whole packet only
            let chunks = try storedChunks(in: directory)
            #expect(chunks.map(\.fileName) == ["\(session)_000003.chunk"])
            #expect(chunks.first?.packets == [Data([0xF8, 1])])
        }
    }

    @Test("reopening the journal seals an interrupted chunk of an earlier contract version untouched")
    func interruptedChunkOfEarlierVersion() throws {
        try withJournalDirectory { directory in
            // Given a chunk in progress that an earlier app version wrote, with one packet
            let header = Data(#"{"v":1}"#.utf8)
            let earlier =
                Data("OMI1".utf8) + Data([0, 0, 0, UInt8(header.count)]) + header + Data([0x00, 0x02, 0xF8, 0x01])
            try earlier.write(to: directory.appending(path: "\(session)_000003.chunk.part"))

            // When the journal is opened
            _ = try ChunkJournal(directory: directory)

            // Then the chunk is final and its bytes are the same
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["\(session)_000003.chunk"])
            #expect(try Data(contentsOf: directory.appending(path: "\(session)_000003.chunk")) == earlier)
        }
    }

    @Test("reopening the journal drops a chunk whose copy from a spool file was cut off")
    func interruptedCopy() throws {
        try withJournalDirectory { directory in
            // Given a chunk that was being copied from a spool file when the process died
            let copy = try #require(try ChunkJournal(directory: directory).beginCopy(header))
            try copy.append(Data([0xF8, 1]))

            // When the journal is opened again
            _ = try ChunkJournal(directory: directory)

            // Then nothing is left of it: the spool file still has that audio
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path).isEmpty)
        }
    }

    @Test("a chunk that the journal already has is not copied a second time")
    func copyOfSealedChunk() throws {
        try withJournalDirectory { directory in
            // Given a sealed chunk
            let journal = try ChunkJournal(directory: directory)
            let writer = try journal.begin(header)
            try writer.append(Data([0xF8, 1]))
            try writer.seal()

            // When a copy of the same chunk is started
            let copy = try journal.beginCopy(header)

            // Then there is nothing to write
            #expect(copy == nil)
        }
    }

    @Test("reopening the journal removes an interrupted chunk that holds no audio")
    func interruptedChunkWithoutAudio() throws {
        try withJournalDirectory { directory in
            // Given a chunk that was started and never got a packet
            _ = try ChunkJournal(directory: directory).begin(header)

            // When the journal is opened again
            _ = try ChunkJournal(directory: directory)

            // Then nothing is left of it
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path).isEmpty)
        }
    }
}
