import Foundation
import Testing

@testable import OmiCaptureKit

struct ChunkFileTests {
    private let header = ChunkHeader(
        deviceID: "iphone", sessionID: "0b2d6c1e-5f0a-4c3b-9a7e-2f1d4c6b8a90", seq: 7,
        start: Date(timeIntervalSince1970: 1_763_629_200.25), source: .live)

    @Test("a chunk's bytes follow upload contract v2")
    func contractLayout() throws {
        // When a header and one packet are encoded
        let encoded = try ChunkFile.encode(header) + ChunkFile.encode(packet: Data([0xF8, 0xFF, 0xFE]))
        let bytes = [UInt8](encoded)

        // Then: the magic, a big-endian header length, the header as JSON, the length-prefixed packet
        #expect(Array(bytes[0..<4]) == Array("OMI2".utf8))
        let headerLength = Int(bytes[4]) << 24 | Int(bytes[5]) << 16 | Int(bytes[6]) << 8 | Int(bytes[7])
        try #require(8 + headerLength < bytes.count)
        let json = try JSONSerialization.jsonObject(with: Data(bytes[8..<(8 + headerLength)])) as? NSDictionary
        let expected: NSDictionary = [
            "v": 2, "device_id": "iphone", "session_id": "0b2d6c1e-5f0a-4c3b-9a7e-2f1d4c6b8a90", "seq": 7,
            "start_ts": 1_763_629_200.25, "codec": "opus", "source": "live",
        ]
        #expect(json == expected)
        #expect(Array(bytes[(8 + headerLength)...]) == [0x00, 0x03, 0xF8, 0xFF, 0xFE])
    }

    @Test(
        "bytes at the end of a file that do not make a packet are not counted as whole",
        arguments: [
            [0x00],  // half a length prefix
            [0x00, 0x05, 9, 9],  // a packet shorter than its length says
            [0x00, 0x00],  // a length of zero, which no packet has
        ] as [[UInt8]])
    func tornTail(tail: [UInt8]) throws {
        // Given a header and two whole packets
        let whole =
            try ChunkFile.encode(header) + ChunkFile.encode(packet: Data([1, 2, 3]))
            + ChunkFile.encode(packet: Data([4]))

        // When the tail follows them
        let extent = ChunkFile.scan(whole + Data(tail))

        // Then the whole part ends where the tail begins
        #expect(extent == ChunkFile.Extent(wholeLength: whole.count, packetCount: 2))
    }

    @Test("bytes that end inside the header are not a chunk")
    func incompleteHeader() throws {
        let opening = try ChunkFile.encode(header)

        #expect(ChunkFile.scan(opening.dropLast()) == nil)
    }
}
