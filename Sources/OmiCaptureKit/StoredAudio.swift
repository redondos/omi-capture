import Foundation

/// Audio as firmware 3.0.19 keeps it in a recording on the pendant (`write_to_storage` in the
/// firmware's `transport.c`).
///
/// A recording is a run of 440-byte blocks. In a block, packets lie back to back as `length (u8) |
/// Opus packet`, and none crosses into the next block. The pendant closes a block either after a
/// packet that ends at byte 438, or by writing the next packet's length where that packet no longer
/// fits; the bytes after such a length are left over from an earlier block.
enum StoredAudio {
    static let blockLength = 440
    /// No packet reaches the last byte of a block.
    private static let packetLimit = blockLength - 1

    /// The packets in `bytes`, which must start at a block boundary. A last block that was cut short
    /// gives the packets that are whole.
    static func packets(in bytes: Data) -> [Data] {
        var packets: [Data] = []
        for blockStart in stride(from: bytes.startIndex, to: bytes.endIndex, by: blockLength) {
            let limit = min(blockStart + packetLimit, bytes.endIndex)
            var position = blockStart
            while position < limit {
                let end = position + 1 + Int(bytes[position])
                guard end <= limit else { break }
                if end > position + 1 {
                    packets.append(Data(bytes[(position + 1)..<end]))
                }
                position = end
            }
        }
        return packets
    }
}
