import Foundation

/// One stretch of live audio from a connected pendant, written to the journal as chunks.
///
/// A chunk is contiguous audio with a single start time. It ends when it holds `chunkDuration` of
/// audio, or when audio stops arriving for longer than `gapTolerance`: the pendant's microphone sleeps
/// during silence and a mute stops the stream, and what follows such a gap needs its own start time.
final class LiveSession {
    /// The upload contract asks for chunks of 30 to 60 s.
    static let chunkDuration: TimeInterval = 60
    /// How far a chunk's audio may trail the clock before the stretch counts as broken. Deliveries
    /// that Bluetooth merely delayed stay below this.
    static let gapTolerance: TimeInterval = 2

    private static let chunkSamples = Int(chunkDuration) * OpusPacket.sampleRate

    private struct OpenChunk {
        let writer: ChunkWriter
        let start: Date
        var samples = 0

        var end: Date { start + TimeInterval(samples) / TimeInterval(OpusPacket.sampleRate) }
    }

    let id = UUID().uuidString.lowercased()
    private(set) var counters = SessionCounters()

    private let journal: ChunkJournal
    private let deviceID: String
    private var assembler: AudioFrameAssembler
    private var nextSeq = 0
    private var open: OpenChunk?
    private var lastSealedEnd: Date?
    /// Taps made while no chunk was open: the pendant's microphone sleeps in silence. The next chunk
    /// carries them, or the next session if this one ends first.
    private(set) var pendingBookmarks: [Date]

    init(journal: ChunkJournal, deviceID: String, payloadCapacity: Int, pendingBookmarks: [Date] = []) {
        self.journal = journal
        self.deviceID = deviceID
        self.pendingBookmarks = pendingBookmarks
        assembler = AudioFrameAssembler(payloadCapacity: payloadCapacity)
    }

    /// The owner tapped the pendant at `date`.
    func bookmark(at date: Date) throws {
        if let chunk = open {
            try chunk.writer.mark(date)
        } else {
            pendingBookmarks.append(date)
        }
    }

    func receive(_ notification: Data, at now: Date) throws {
        let output = assembler.push(notification)
        counters.lostNotifications += output.lostNotifications
        for packet in output.frames {
            try record(packet, at: now)
        }
    }

    /// Ends the chunk in progress once audio has stopped for longer than the tolerance, so that it is
    /// ready for upload while the silence lasts.
    func sealIfIdle(at now: Date) throws {
        if let chunk = open, now.timeIntervalSince(chunk.end) > Self.gapTolerance {
            try seal()
        }
    }

    func finish() throws {
        try seal()
    }

    private func record(_ packet: Data, at now: Date) throws {
        // One packet the server refuses would cost the whole chunk at upload, so it is left out here.
        guard packet.count <= ChunkFile.maxPacketLength, let samples = OpusPacket.sampleCount(of: packet) else {
            counters.malformedPackets += 1
            return
        }

        var chunk: OpenChunk
        if let current = open, current.samples < Self.chunkSamples,
            now.timeIntervalSince(current.end) <= Self.gapTolerance
        {
            chunk = current
        } else {
            try seal()
            chunk = try beginChunk(at: now)
        }
        try chunk.writer.append(packet)
        chunk.samples += samples
        open = chunk

        counters.packets += 1
        counters.audioSamples += samples
    }

    private func beginChunk(at now: Date) throws -> OpenChunk {
        // Audio that follows the previous chunk without a break continues its timeline exactly.
        // After a break, the clock says when the new stretch started.
        var start = now
        if let previousEnd = lastSealedEnd, abs(now.timeIntervalSince(previousEnd)) <= Self.gapTolerance {
            start = previousEnd
        }
        let header = ChunkHeader(
            deviceID: deviceID, sessionID: id, seq: nextSeq, start: start, source: .live,
            bookmarks: Array(pendingBookmarks.prefix(ChunkFile.maxBookmarks)))
        let writer = try journal.begin(header)
        pendingBookmarks = []
        nextSeq += 1
        return OpenChunk(writer: writer, start: start)
    }

    private func seal() throws {
        guard let chunk = open else { return }
        try chunk.writer.seal()
        lastSealedEnd = chunk.end
        counters.sealedChunks += 1
        open = nil
    }
}
