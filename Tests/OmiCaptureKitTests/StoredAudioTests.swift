import Foundation
import Testing

@testable import OmiCaptureKit

struct StoredAudioTests {
    @Test(
        "every stored packet comes back in order, however the pendant closed each block",
        arguments: [
            [80],  // five to a block, then a length byte whose packet no longer fits
            [80, 80, 80, 80, 80, 33],  // fills each block to byte 438 exactly
            [80, 80, 80, 80, 80, 34],  // one byte too long for that, so it opens the next block
            [1, 160, 37, 120, 2, 90],  // uneven sizes
        ])
    func roundTrip(sizes: [Int]) {
        // Given a recording of 400 packets whose sizes repeat this pattern
        var recorder = PendantRecorder()
        for index in 0..<400 {
            recorder.record(opusPacket(length: sizes[index % sizes.count], tag: index))
        }

        // When its bytes are read back
        let packets = StoredAudio.packets(in: recorder.file)

        // Then they are the packets that had reached the file
        #expect(packets == recorder.stored)
        #expect(recorder.stored.count > 300)
    }

    @Test("a block that was cut short gives its whole packets only")
    func cutBlock() {
        // Given a block of five packets and a second block that ends inside its second packet
        let recorder = recording(packets: 12)
        let cut = recorder.file.prefix(440 + 81 + 40)

        // When the bytes are read
        let packets = StoredAudio.packets(in: cut)

        // Then the five packets come back, and the one whole packet of the second block
        #expect(packets == Array(recorder.stored.prefix(6)))
    }

    @Test("an empty packet takes one byte and is left out")
    func emptyPacket() {
        // Given a block that starts with a zero length, followed by a three-byte packet
        let block = Data([0, 3, 0xF8, 1, 2] + [UInt8](repeating: 0, count: 435))

        // When the bytes are read
        let packets = StoredAudio.packets(in: block)

        // Then the packet after the zero comes back
        #expect(packets == [Data([0xF8, 1, 2])])
    }
}
