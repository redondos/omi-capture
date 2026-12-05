import Foundation
import Testing

@testable import OmiCaptureKit

struct OpusPacketTests {
    @Test(
        "a packet's duration comes from its TOC byte",
        arguments: [
            ([0xF8, 0xFF, 0xFE], 960),  // CELT 20 ms, one frame: what the pendant sends
            ([0x00, 0x00], 480),  // SILK 10 ms, one frame
            ([0x61, 0x00], 960),  // hybrid 10 ms, two frames
            ([0xFB, 0x03, 0x00], 2880),  // CELT 20 ms, frame count 3 in the second byte
        ] as [([UInt8], Int)])
    func duration(bytes: [UInt8], samples: Int) {
        #expect(OpusPacket.sampleCount(of: Data(bytes)) == samples)
    }

    @Test(
        "a packet the ingest service would refuse has no duration",
        arguments: [
            [],  // empty
            [0xFB],  // frame count byte missing
            [0xFB, 0x00],  // frame count of zero
            [0x1B, 0x03],  // three 60 ms frames: over the 120 ms limit
        ] as [[UInt8]])
    func refused(bytes: [UInt8]) {
        #expect(OpusPacket.sampleCount(of: Data(bytes)) == nil)
    }
}
