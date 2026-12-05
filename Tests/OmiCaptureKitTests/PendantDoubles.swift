import Foundation

@testable import OmiCaptureKit

/// A 20 ms Opus packet of `length` bytes; `tag` tells packets apart.
func opusPacket(length: Int = 80, tag: Int) -> [UInt8] {
    [0xF8] + [UInt8](repeating: UInt8(tag % 251), count: length - 1)
}

/// Writes packets into a recording the way firmware 3.0.19 does (`write_to_storage` in its
/// `transport.c`), leftover bytes included. A packet reaches `file` only once its 440-byte block is
/// closed; `stored` lists the packets that have.
struct PendantRecorder {
    private(set) var file = Data()
    private(set) var stored: [Data] = []
    private var block = [UInt8](repeating: 0, count: 440)
    private var offset = 0
    private var held: [Data] = []

    mutating func record(_ packet: [UInt8]) {
        let entry = [UInt8(packet.count)] + packet
        if offset + entry.count > 439 {
            block[offset] = UInt8(packet.count)
            closeBlock()
            block.replaceSubrange(0..<entry.count, with: entry)
            offset = entry.count
            held = [Data(packet)]
        } else {
            block.replaceSubrange(offset..<(offset + entry.count), with: entry)
            offset += entry.count
            held.append(Data(packet))
            if offset == 439 {
                offset = 0
                closeBlock()
            }
        }
    }

    private mutating func closeBlock() {
        file.append(contentsOf: block)
        stored += held
        held = []
    }
}

/// A recording of `count` 80-byte packets, as the pendant would hold it.
func recording(packets count: Int) -> PendantRecorder {
    var recorder = PendantRecorder()
    for index in 0..<count {
        recorder.record(opusPacket(tag: index))
    }
    return recorder
}

/// Stands in for the storage service of a pendant on firmware 3.0.19, following its `storage.c`.
final class PendantStorage {
    struct Recording {
        var timestamp: UInt32
        var bytes: Data
    }

    var recordings: [Recording]
    /// The recording the pendant is writing into. It never deletes that one of its own accord.
    var current: UInt32?
    /// The link drops once the pendant has sent this many pieces of a recording.
    var dropsAfterPieces: Int?
    /// The pendant confirms a deletion and keeps the recording.
    var keepsDeleted = false
    /// The last piece of a recording never arrives, and the pendant reports the recording as sent.
    var losesLastPiece = false
    private(set) var linkDropped = false
    private var listed: [Recording] = []

    init(_ recordings: [Recording], current: UInt32? = nil) {
        self.recordings = recordings
        self.current = current
    }

    func reconnect() {
        linkDropped = false
    }

    /// What the pendant sends in answer to one command, read from its bytes as the firmware reads them.
    func answer(_ command: StorageProtocol.Command) -> [Data] {
        let bytes = [UInt8](command.bytes)
        switch bytes[0] {
        case 0x10:
            listed = recordings.sorted { $0.timestamp < $1.timestamp }
            guard !listed.isEmpty else { return [Data([0])] }
            let shown = listed.prefix(50)
            let entries = shown.flatMap { bigEndian($0.timestamp) + bigEndian(UInt32($0.bytes.count)) }
            return [Data([UInt8(shown.count)] + entries)]
        case 0x11:
            guard Int(bytes[1]) < listed.count else { return [Data([8])] }
            let recording = listed[Int(bytes[1])]
            let offset = bytes[2..<6].reduce(0) { $0 << 8 | Int($1) }
            let pieces = stride(from: offset, to: recording.bytes.count, by: 440).map { start in
                Data(bigEndian(recording.timestamp)) + recording.bytes[start..<min(start + 440, recording.bytes.count)]
            }
            // With nothing left to send, the firmware sends no end status and deletes nothing.
            guard !pieces.isEmpty else { return [Data([0])] }
            if let limit = dropsAfterPieces, pieces.count > limit {
                dropsAfterPieces = nil
                linkDropped = true
                return [Data([0])] + pieces.prefix(limit)
            }
            if recording.timestamp != current {
                recordings.removeAll { $0.timestamp == recording.timestamp }
            }
            return [Data([0])] + (losesLastPiece ? pieces.dropLast() : pieces) + [Data([100])]
        case 0x12:
            guard Int(bytes[1]) < listed.count else { return [Data([8])] }
            let timestamp = listed[Int(bytes[1])].timestamp
            if !keepsDeleted {
                recordings.removeAll { $0.timestamp == timestamp }
            }
            listed = recordings.sorted { $0.timestamp < $1.timestamp }
            return [Data([0])]
        default:
            return [Data([6])]
        }
    }

    private func bigEndian(_ value: UInt32) -> [UInt8] {
        withUnsafeBytes(of: value.bigEndian) { Array($0) }
    }
}
