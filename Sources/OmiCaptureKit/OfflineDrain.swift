import Foundation

/// Moves what the pendant recorded while the phone was away into the journal, one recording at a
/// time, oldest first (firmware 3.0.19 only, see `StorageProtocol`).
///
/// Each round starts with the pendant's list. A recording whose bytes have arrived and which is gone
/// from the list has changed hands: its audio is copied into the journal as chunks. One that is still
/// listed in full is the recording the pendant writes into, which it deletes only when told. Any other
/// is read from where the phone's copy ends.
final class OfflineDrain {
    private enum Step {
        case idle
        case listing
        /// `missing` is how many bytes of the recording the phone does not hold yet.
        case starting(SpoolWriter, missing: Int)
        case reading(SpoolWriter, missing: Int)
        case deleting(StorageProtocol.File)
        case waiting(until: Date)
        case finished
    }

    private struct OpenChunk {
        /// Nil when the journal has this chunk already.
        let writer: ChunkWriter?
        var samples = 0
    }

    /// How long a pendant that could not answer is left alone.
    static let retryDelay: TimeInterval = 10

    private static let chunkSamples = Int(LiveSession.chunkDuration) * OpusPacket.sampleRate
    private static let slabLength = StoredAudio.blockLength * 100

    private(set) var status = OfflineStatus()

    private let spools: OfflineSpool
    private let journal: ChunkJournal
    private let deviceID: String
    private var step = Step.idle
    private var listCapacity = 0
    private var confirmedDeleted: UInt32?

    init(spools: OfflineSpool, journal: ChunkJournal, deviceID: String) throws {
        self.spools = spools
        self.journal = journal
        self.deviceID = deviceID
        // What an earlier run of the app did not finish copying.
        for spool in try spools.files() where spool.isReady {
            try copy(spool)
        }
    }

    /// A pendant is connected and its storage answers. Returns the first command for it, or nil when
    /// the app does not know the storage commands of its firmware.
    func begin(firmware: String, notificationLength: Int) -> StorageProtocol.Command? {
        guard StorageProtocol.firmware.contains(firmware) else {
            step = .idle
            status.state = .unsupported
            return nil
        }
        listCapacity = StorageProtocol.listCapacity(notificationLength: notificationLength)
        confirmedDeleted = nil
        status.problem = nil
        return list()
    }

    /// Takes one notification from the pendant's storage. Returns the next command, if it is time for one.
    func receive(_ notification: Data, now: Date) throws -> StorageProtocol.Command? {
        switch step {
        case .idle, .waiting, .finished:
            return nil
        case .listing:
            guard case .success(let files) = StorageProtocol.files(in: notification) else { return wait(from: now) }
            return try next(after: files, now: now)
        case .starting(let spool, let missing):
            guard notification.count == 1 else { return nil }
            guard notification.first == StorageProtocol.ok else {
                try spool.close()
                return wait(from: now)
            }
            step = .reading(spool, missing: missing)
            return nil
        case .reading(let spool, let missing):
            if let piece = StorageProtocol.piece(in: notification) {
                try spool.append(piece)
                status.receivedBytes += piece.count
                step = .reading(spool, missing: missing - piece.count)
                return nil
            }
            guard notification.count == 1 else { return nil }
            try spool.close()
            // Any other status means the pendant broke the transfer off and kept the recording.
            guard notification.first == StorageProtocol.transferDone else { return wait(from: now) }
            if missing != 0 {
                status.incompleteFiles += 1
            }
            return list()
        case .deleting(let file):
            guard notification.count == 1 else { return nil }
            guard notification.first == StorageProtocol.ok else { return wait(from: now) }
            confirmedDeleted = file.timestamp
            return list()
        }
    }

    /// Call about once a second while connected.
    func tick(now: Date) -> StorageProtocol.Command? {
        guard case .waiting(let until) = step, now >= until else { return nil }
        return list()
    }

    /// The connection is gone. What has arrived stays in its spool file for the next connection.
    func linkLost() throws {
        defer {
            step = .idle
            if status.state != .unsupported {
                status.state = .idle
            }
        }
        try closeSpool()
    }

    /// The pendant did not accept a command. Nothing more is sent on this connection.
    func refused(_ reason: String) throws {
        defer {
            step = .finished
            status.state = .idle
            status.problem = reason
        }
        try closeSpool()
    }

    private func closeSpool() throws {
        switch step {
        case .starting(let spool, _), .reading(let spool, _): try spool.close()
        default: break
        }
    }

    private func list() -> StorageProtocol.Command {
        step = .listing
        status.state = .checking
        return .list
    }

    private func wait(from now: Date) -> StorageProtocol.Command? {
        step = .waiting(until: now + Self.retryDelay)
        status.state = .checking
        return nil
    }

    private func next(after files: [StorageProtocol.File], now: Date) throws -> StorageProtocol.Command? {
        // A list is cut off at its capacity. A recording missing from a cut-off list is still known
        // to be gone when the list goes past it, because the pendant sorts by timestamp.
        let listIsComplete = files.count < listCapacity
        var arriving: [UInt32: OfflineSpool.File] = [:]
        for spool in try spools.files() where !spool.isReady {
            guard let listed = files.first(where: { $0.timestamp == spool.timestamp }) else {
                if listIsComplete || files.contains(where: { $0.timestamp > spool.timestamp }) {
                    try copy(spools.markReady(spool))
                }
                continue
            }
            // A shorter recording under the same timestamp is not the one this spool file came from.
            if try Int(listed.size) < spools.size(of: spool) {
                try copy(spools.markReady(spool))
            } else {
                arriving[spool.timestamp] = spool
            }
        }

        let dated = files.enumerated().filter { isDated($0.element, now: now) }
        status.untimedFiles = files.count - dated.count
        status.filesWaiting = dated.count
        status.bytesWaiting = dated.reduce(0) { $0 + Int($1.element.size) }
        guard let (index, file) = dated.first else {
            step = .finished
            status.state = .upToDate
            return nil
        }

        status.state = .copying
        let spool = try arriving[file.timestamp] ?? spools.begin(timestamp: file.timestamp)
        let arrived = try spools.size(of: spool)
        guard arrived == Int(file.size) else {
            step = .starting(try SpoolWriter(spool), missing: Int(file.size) - arrived)
            return .read(index: UInt8(index), offset: UInt32(arrived))
        }
        // All of it is here and the pendant still has it: this is the recording it writes into.
        guard confirmedDeleted != file.timestamp else {
            step = .finished
            status.state = .idle
            status.problem = "The pendant kept a recording after confirming that it deleted it."
            return nil
        }
        step = .deleting(file)
        return .delete(index: UInt8(index))
    }

    /// Whether the pendant's clock was set when it made this recording, as far as the timestamp
    /// shows: 0 marks a recording made with the clock unset, and a time the ingest service would
    /// refuse is no better.
    private func isDated(_ file: StorageProtocol.File, now: Date) -> Bool {
        let time = TimeInterval(file.timestamp)
        return time >= ChunkFile.earliestStart && time <= now.timeIntervalSince1970 + ChunkFile.latestStartAhead
    }

    /// Writes a recording that has arrived in full to the journal as chunks, then drops its spool
    /// file. A chunk that an interrupted attempt already put in the journal stays as it is: the same
    /// spool file always gives the same chunks.
    private func copy(_ spool: OfflineSpool.File) throws {
        let bytes = try Data(contentsOf: spool.url, options: .mappedIfSafe)
        let recorded = Date(timeIntervalSince1970: TimeInterval(spool.timestamp))
        var seq = 0
        var samples = 0
        var chunk: OpenChunk?
        for slabStart in stride(from: 0, to: bytes.count, by: Self.slabLength) {
            let slab = bytes[slabStart..<min(slabStart + Self.slabLength, bytes.count)]
            for packet in StoredAudio.packets(in: slab) {
                guard let packetSamples = OpusPacket.sampleCount(of: packet) else {
                    status.malformedPackets += 1
                    continue
                }
                if chunk == nil {
                    // The pendant keeps one time per recording: a chunk starts at that time plus the
                    // audio before it.
                    let start = recorded + TimeInterval(samples) / TimeInterval(OpusPacket.sampleRate)
                    let header = ChunkHeader(
                        deviceID: deviceID, sessionID: spool.sessionID, seq: seq, start: start, source: .offline)
                    chunk = OpenChunk(writer: try journal.beginCopy(header))
                }
                try chunk?.writer?.append(packet)
                chunk?.samples += packetSamples
                samples += packetSamples
                if let full = chunk, full.samples >= Self.chunkSamples {
                    try full.writer?.seal()
                    chunk = nil
                    seq += 1
                }
            }
        }
        try chunk?.writer?.seal()
        try spools.remove(spool)
        status.copiedFiles += 1
        status.copiedSamples += samples
    }
}
