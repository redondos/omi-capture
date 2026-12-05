import Foundation

enum OpusPacket {
    /// Opus counts durations in samples at this rate, whatever rate the audio was recorded at.
    static let sampleRate = 48_000

    /// Duration of one packet in 48 kHz samples, read from its TOC byte (RFC 6716, section 3.1).
    ///
    /// Returns nil for a packet the ingest service would refuse: empty, missing its frame count, or
    /// longer than 120 ms. Same rules as `opus_packet_samples` in the server's `oggopus.py`.
    static func sampleCount(of packet: Data) -> Int? {
        guard let toc = packet.first else { return nil }
        let config = Int(toc >> 3)
        let frameSamples: Int
        switch config {
        case 0..<12: frameSamples = [480, 960, 1920, 2880][config % 4]  // SILK: 10, 20, 40, 60 ms
        case 12..<16: frameSamples = [480, 960][config % 2]  // hybrid: 10, 20 ms
        default: frameSamples = [120, 240, 480, 960][config % 4]  // CELT: 2.5, 5, 10, 20 ms
        }

        let frameCount: Int
        switch toc & 0x03 {
        case 0:
            frameCount = 1
        case 1, 2:
            frameCount = 2
        default:
            guard packet.count >= 2 else { return nil }
            frameCount = Int(packet[packet.startIndex + 1] & 0x3F)
            guard frameCount > 0 else { return nil }
        }

        let total = frameSamples * frameCount
        return total <= 5760 ? total : nil
    }
}
