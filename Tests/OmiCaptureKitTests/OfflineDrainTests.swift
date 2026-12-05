import Foundation
import Testing

@testable import OmiCaptureKit

struct OfflineDrainTests {
    let now = Date(timeIntervalSince1970: 1_763_640_000)
    let earlier: UInt32 = 1_763_600_000
    let later: UInt32 = 1_763_603_600

    func newDrain(in directory: URL) throws -> OfflineDrain {
        try OfflineDrain(
            spools: OfflineSpool(directory: directory.appending(path: "spool")),
            journal: ChunkJournal(directory: directory.appending(path: "journal")), deviceID: "iphone")
    }

    func begin(_ drain: OfflineDrain) -> StorageProtocol.Command? {
        drain.begin(firmware: "3.0.19", notificationLength: 495)
    }

    /// Lets the drain and the pendant talk until neither has more to say, or the link drops.
    /// `beforeAnswer` sees each command before the pendant acts on it. Returns the commands sent.
    @discardableResult
    func converse(
        _ drain: OfflineDrain, _ pendant: PendantStorage, from first: StorageProtocol.Command?,
        beforeAnswer: (StorageProtocol.Command) throws -> Void = { _ in }
    ) throws -> [StorageProtocol.Command] {
        var sent: [StorageProtocol.Command] = []
        var next = first
        while let command = next, !pendant.linkDropped {
            guard sent.count < 40 else {
                Issue.record("the drain keeps sending commands: \(sent.suffix(4))")
                break
            }
            next = nil
            try beforeAnswer(command)
            sent.append(command)
            for notification in pendant.answer(command) {
                next = try drain.receive(notification, now: now) ?? next
            }
        }
        if pendant.linkDropped {
            try drain.linkLost()
        }
        return sent
    }

    /// The journal's chunks in the order their audio was recorded.
    func journalChunks(in directory: URL) throws -> [StoredChunk] {
        try storedChunks(in: directory.appending(path: "journal")).sorted {
            ($0.header.start_ts, $0.header.seq) < ($1.header.start_ts, $1.header.seq)
        }
    }

    func spoolFiles(in directory: URL) throws -> [String] {
        try FileManager.default.contentsOfDirectory(atPath: directory.appending(path: "spool").path).sorted()
    }

    func bigEndian(_ value: UInt32) -> [UInt8] {
        [24, 16, 8, 0].map { UInt8(truncatingIfNeeded: value >> $0) }
    }

    @Test("recordings are copied oldest first, as offline chunks dated by the pendant, and leave the pendant")
    func drainsAll() throws {
        try withJournalDirectory { directory in
            // Given a pendant with two recordings, the older one a little over a minute long
            let long = recording(packets: 3020)
            let short = recording(packets: 40)
            let pendant = PendantStorage([
                .init(timestamp: later, bytes: short.file), .init(timestamp: earlier, bytes: long.file),
            ])
            let drain = try newDrain(in: directory)

            // When the drain runs to its end
            try converse(drain, pendant, from: begin(drain))

            // Then the older recording is two chunks and the newer one chunk, each dated by its
            // recording's time plus the audio before it
            let chunks = try journalChunks(in: directory)
            #expect(chunks.map(\.header.start_ts) == [1_763_600_000, 1_763_600_060, 1_763_603_600])
            try #require(chunks.count == 3)
            #expect(chunks.map(\.header.seq) == [0, 1, 0])
            #expect(chunks.map(\.header.source) == ["offline", "offline", "offline"])
            #expect(chunks.map(\.header.device_id) == ["iphone", "iphone", "iphone"])
            #expect(chunks.map(\.packets.count) == [3000, 15, 35])
            #expect(chunks[0].packets + chunks[1].packets == long.stored)
            #expect(chunks[2].packets == short.stored)
            #expect(chunks[0].header.session_id == chunks[1].header.session_id)
            #expect(chunks[0].header.session_id != chunks[2].header.session_id)
            // and the pendant has let go of both, with nothing held back on the phone
            #expect(pendant.recordings.isEmpty)
            #expect(try spoolFiles(in: directory).isEmpty)
            #expect(drain.status.state == .upToDate)
            #expect(drain.status.copiedFiles == 2)
            #expect(drain.status.copiedSeconds == 61)
            #expect(drain.status.incompleteFiles == 0)
        }
    }

    @Test("the recording the pendant writes into is deleted on command, and only once the phone holds all of it")
    func deletesCurrentRecording() throws {
        try withJournalDirectory { directory in
            // Given a pendant whose one recording is the one it is writing into
            let audio = recording(packets: 40)
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: audio.file)], current: earlier)
            let drain = try newDrain(in: directory)

            // When the drain runs, noting what the phone holds when it sends the delete command
            var heldAtDelete: [Int] = []
            let sent = try converse(drain, pendant, from: begin(drain)) { command in
                guard case .delete = command else { return }
                let spool = directory.appending(path: "spool")
                for name in try spoolFiles(in: directory) {
                    heldAtDelete.append(try Data(contentsOf: spool.appending(path: name)).count)
                }
            }

            // Then it deleted the recording after finding it still listed, with every byte on the phone
            #expect(sent == [.list, .read(index: 0, offset: 0), .list, .delete(index: 0), .list])
            #expect(heldAtDelete == [audio.file.count])
            #expect(pendant.recordings.isEmpty)
            #expect(try journalChunks(in: directory).flatMap(\.packets) == audio.stored)
        }
    }

    @Test("a transfer that was cut off resumes where the phone's copy ends")
    func resumes() throws {
        try withJournalDirectory { directory in
            // Given a transfer that the link cut after two pieces of 440 bytes
            let audio = recording(packets: 40)
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: audio.file)])
            pendant.dropsAfterPieces = 2
            let drain = try newDrain(in: directory)
            try converse(drain, pendant, from: begin(drain))
            #expect(try journalChunks(in: directory).isEmpty)

            // When the pendant is back
            pendant.reconnect()
            let sent = try converse(drain, pendant, from: begin(drain))

            // Then the read starts at byte 880, and each packet is in the journal once
            #expect(sent == [.list, .read(index: 0, offset: 880), .list])
            let chunks = try journalChunks(in: directory)
            #expect(chunks.map(\.packets) == [audio.stored])
            #expect(chunks.map(\.header.start_ts) == [1_763_600_000])
        }
    }

    @Test(
        "a recording without a usable time stays on the pendant and is counted",
        arguments: [0, 1_700_000_000, 1_763_640_000 + 2 * 86_400] as [UInt32])
    func leavesUntimed(timestamp: UInt32) throws {
        try withJournalDirectory { directory in
            // Given a pendant with one such recording and a dated one
            let untimed = recording(packets: 40)
            let dated = recording(packets: 20)
            let pendant = PendantStorage([
                .init(timestamp: timestamp, bytes: untimed.file), .init(timestamp: earlier, bytes: dated.file),
            ])
            let drain = try newDrain(in: directory)

            // When the drain runs to its end
            let sent = try converse(drain, pendant, from: begin(drain))

            // Then only the dated recording was read and left the pendant
            #expect(sent.count == 3)
            #expect(pendant.recordings.map(\.timestamp) == [timestamp])
            #expect(try journalChunks(in: directory).flatMap(\.packets) == dated.stored)
            #expect(drain.status.untimedFiles == 1)
            #expect(drain.status.state == .upToDate)
        }
    }

    @Test(
        "a pendant on other firmware is sent no storage command",
        arguments: ["3.0.18", "3.0.20", "3.0.24", "3.0.19-rc1", ""])
    func otherFirmware(firmware: String) throws {
        try withJournalDirectory { directory in
            // Given a drain
            let drain = try newDrain(in: directory)

            // When a pendant on that firmware connects, sends what looks like a list, and time passes
            let first = drain.begin(firmware: firmware, notificationLength: 495)
            let afterList = try drain.receive(Data([1, 0x69, 0x1F, 0x5A, 0x10, 0, 0, 0x2A, 0xF8]), now: now)
            let afterWait = drain.tick(now: now + 3600)

            // Then nothing is ever sent
            #expect(first == nil)
            #expect(afterList == nil)
            #expect(afterWait == nil)
            #expect(drain.status.state == .unsupported)
        }
    }

    @Test("a stored packet the ingest service would refuse is counted and left out")
    func malformedPacket() throws {
        try withJournalDirectory { directory in
            // Given a recording with a packet that lacks its frame count among good ones
            var recorder = PendantRecorder()
            recorder.record(opusPacket(tag: 1))
            recorder.record([0xFB])
            for tag in 2..<12 {
                recorder.record(opusPacket(tag: tag))
            }
            let pendant = PendantStorage([.init(timestamp: earlier, bytes: recorder.file)])
            let drain = try newDrain(in: directory)

            // When the drain runs to its end
            try converse(drain, pendant, from: begin(drain))

            // Then the journal has the good packets only
            let good = recorder.stored.filter { $0 != Data([0xFB]) }
            #expect(good.count == recorder.stored.count - 1)
            #expect(try journalChunks(in: directory).flatMap(\.packets) == good)
            #expect(drain.status.malformedPackets == 1)
        }
    }
}
