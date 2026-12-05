import Foundation
import Testing

@testable import OmiCaptureKit

/// What the drain does when a transfer, a deletion or its own copy does not go to plan.
extension OfflineDrainTests {
    @Test("a pendant whose storage is not ready is asked again after a pause")
    func retriesList() throws {
        try withJournalDirectory { directory in
            // Given a drain whose list request was refused with "storage not ready"
            let drain = try newDrain(in: directory)
            #expect(begin(drain) == .list)
            #expect(try drain.receive(Data([9]), now: now) == nil)

            // When time passes
            let early = drain.tick(now: now + OfflineDrain.retryDelay - 1)
            let due = drain.tick(now: now + OfflineDrain.retryDelay)

            // Then the list is asked for again, and only once the pause is over
            #expect(early == nil)
            #expect(due == .list)
        }
    }

    @Test("after a refusal, or a transfer the pendant broke off, the drain pauses and then asks for the list again")
    func pausesAfterRefusal() throws {
        try withJournalDirectory { directory in
            // Given a pendant whose one recording, of two blocks, is the one it is writing into
            let audio = recording(packets: 12)
            let list = Data([1] + bigEndian(earlier) + bigEndian(UInt32(audio.file.count)))
            let blocks = [audio.file.prefix(440), audio.file.suffix(440)].map { Data(bigEndian(earlier)) + $0 }
            let drain = try newDrain(in: directory)
            func pauses(after notification: [UInt8]) throws -> Bool {
                let answer = try drain.receive(Data(notification), now: now)
                let early = drain.tick(now: now + OfflineDrain.retryDelay - 1)
                return answer == nil && early == nil && drain.tick(now: now + OfflineDrain.retryDelay) == .list
            }

            // When it refuses a read, Then the drain pauses
            #expect(begin(drain) == .list)
            #expect(try drain.receive(list, now: now) == .read(index: 0, offset: 0))
            #expect(try pauses(after: [8]))

            // When it breaks the next read off after one block, Then the drain pauses
            #expect(try drain.receive(list, now: now) == .read(index: 0, offset: 0))
            #expect(try drain.receive(Data([0]), now: now) == nil)
            #expect(try drain.receive(blocks[0], now: now) == nil)
            #expect(try pauses(after: [7]))

            // When it sends the rest and then refuses the deletion, Then the drain pauses
            #expect(try drain.receive(list, now: now) == .read(index: 0, offset: 440))
            #expect(try drain.receive(Data([0]), now: now) == nil)
            #expect(try drain.receive(blocks[1], now: now) == nil)
            #expect(try drain.receive(Data([100]), now: now) == .list)
            #expect(try drain.receive(list, now: now) == .delete(index: 0))
            #expect(try pauses(after: [9]))

            // Then nothing has reached the journal, because the pendant still has the recording
            #expect(try journalChunks(in: directory).isEmpty)
            #expect(drain.status.incompleteFiles == 0)
        }
    }

    @Test("what had arrived of a recording that is gone from the pendant goes into the journal")
    func copiesOrphan() throws {
        try withJournalDirectory { directory in
            // Given a recording of which two blocks arrived before the link dropped
            let audio = recording(packets: 40)
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: audio.file)])
            pendant.dropsAfterPieces = 2
            let drain = try newDrain(in: directory)
            try converse(drain, pendant, from: begin(drain))

            // When the pendant comes back without that recording
            pendant.recordings = []
            pendant.reconnect()
            try converse(drain, pendant, from: begin(drain))

            // Then the ten packets of those two blocks are in the journal, and nothing is held back
            #expect(try journalChunks(in: directory).flatMap(\.packets) == Array(audio.stored.prefix(10)))
            #expect(try spoolFiles(in: directory).isEmpty)
        }
    }

    @Test(
        "a recording missing from a list is taken as gone only when the list could have shown it",
        arguments: [
            (listed: 50, held: UInt32(1_763_600_100), isCopied: false),  // full list that ends before it
            (listed: 50, held: UInt32(1_763_599_999), isCopied: true),  // full list that goes past it
            (listed: 49, held: UInt32(1_763_600_100), isCopied: true),  // list with room to spare
        ])
    func cutOffList(_ example: (listed: Int, held: UInt32, isCopied: Bool)) throws {
        try withJournalDirectory { directory in
            // Given a block that arrived earlier for a recording with the held timestamp
            let spools = try OfflineSpool(directory: directory.appending(path: "spool"))
            let writer = try SpoolWriter(spools.begin(timestamp: example.held))
            try writer.append(recording(packets: 10).file)
            try writer.close()
            let drain = try newDrain(in: directory)
            #expect(begin(drain) == .list)

            // When the pendant lists that many other recordings, one second apart
            let entries = (0..<example.listed).flatMap { bigEndian(earlier + UInt32($0)) + bigEndian(440) }
            _ = try drain.receive(Data([UInt8(example.listed)] + entries), now: now)

            // Then the block went into the journal only if the list showed that its recording is gone
            #expect(try journalChunks(in: directory).isEmpty != example.isCopied)
            let heldName = String(example.held, radix: 16)
            #expect(try spoolFiles(in: directory).contains { $0.hasPrefix(heldName) } != example.isCopied)
        }
    }

    @Test("a copy into the journal that died halfway starts over and leaves each packet there once")
    func restartsCopy() throws {
        try withJournalDirectory { directory in
            // Given a recording that had arrived in full, and a copy of it that died inside its second chunk
            let audio = recording(packets: 3020)
            let spools = try OfflineSpool(directory: directory.appending(path: "spool"))
            let spool = try spools.begin(timestamp: earlier)
            let writer = try SpoolWriter(spool)
            try writer.append(audio.file)
            try writer.close()
            _ = try spools.markReady(spool)
            let journal = try ChunkJournal(directory: directory.appending(path: "journal"))
            let start = Date(timeIntervalSince1970: TimeInterval(earlier))
            let first = try #require(
                try journal.beginCopy(
                    ChunkHeader(deviceID: "iphone", sessionID: spool.sessionID, seq: 0, start: start, source: .offline)))
            for packet in audio.stored.prefix(3000) {
                try first.append(packet)
            }
            try first.seal()
            let second = try #require(
                try journal.beginCopy(
                    ChunkHeader(deviceID: "iphone", sessionID: spool.sessionID, seq: 1, start: start + 60, source: .offline)))
            try second.append(audio.stored[3000])

            // When the app starts again
            let drain = try newDrain(in: directory)

            // Then both chunks are whole and the spool file is gone
            let chunks = try journalChunks(in: directory)
            #expect(chunks.map(\.packets.count) == [3000, 15])
            #expect(chunks.flatMap(\.packets) == audio.stored)
            #expect(chunks.map(\.header.start_ts) == [1_763_600_000, 1_763_600_060])
            #expect(try spoolFiles(in: directory).isEmpty)
            #expect(drain.status.copiedFiles == 1)
        }
    }

    @Test("a recording that arrives short of its listed size is counted, and what arrived is kept")
    func shortRecording() throws {
        try withJournalDirectory { directory in
            // Given a pendant that reports a recording as sent although its last block never arrived
            let audio = recording(packets: 40)
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: audio.file)])
            pendant.losesLastPiece = true
            let drain = try newDrain(in: directory)

            // When the drain runs to its end
            try converse(drain, pendant, from: begin(drain))

            // Then the packets of the blocks that arrived are in the journal, and the loss shows
            #expect(try journalChunks(in: directory).flatMap(\.packets) == Array(audio.stored.dropLast(5)))
            #expect(drain.status.incompleteFiles == 1)
        }
    }

    @Test("a pendant that keeps a recording after confirming its deletion is not asked again and again")
    func deletionIgnored() throws {
        try withJournalDirectory { directory in
            // Given a pendant that confirms the deletion of its current recording and keeps it
            let audio = recording(packets: 40)
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: audio.file)], current: earlier)
            pendant.keepsDeleted = true
            let drain = try newDrain(in: directory)

            // When the drain runs
            let sent = try converse(drain, pendant, from: begin(drain))

            // Then it stops after one attempt and says so, and the audio waits on the phone: copying it
            // now would copy it again from the pendant later
            #expect(sent == [.list, .read(index: 0, offset: 0), .list, .delete(index: 0), .list])
            #expect(drain.status.problem != nil)
            #expect(try journalChunks(in: directory).isEmpty)
            #expect(try spoolFiles(in: directory).count == 1)
        }
    }
}
