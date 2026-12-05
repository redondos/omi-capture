import Foundation
import Testing

func notification(counter: UInt16, fragment: UInt8 = 0, payload: [UInt8]) -> Data {
    Data([UInt8(counter & 0xFF), UInt8(counter >> 8), fragment] + payload)
}

struct StoredHeader: Decodable, Equatable {
    let v: Int
    let device_id: String
    let session_id: String
    let seq: Int
    let start_ts: Double
    let codec: String
    let source: String
    var bookmarks: [Double]? = nil
}

struct StoredChunk {
    let fileName: String
    let header: StoredHeader
    let packets: [Data]
}

/// Reads every file of a journal directory the way the ingest service reads an upload (`wire.py`),
/// independently of the code under test. A file that is not a whole chunk fails the test.
func storedChunks(in directory: URL) throws -> [StoredChunk] {
    try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted().map { fileName in
        let bytes = [UInt8](try Data(contentsOf: directory.appending(path: fileName)))
        try #require(bytes.count >= 8 && Array(bytes[0..<4]) == Array("OMI2".utf8))
        let headerLength = bytes[4..<8].reduce(0) { $0 << 8 | Int($1) }
        try #require(8 + headerLength <= bytes.count)
        let header = try JSONDecoder().decode(StoredHeader.self, from: Data(bytes[8..<(8 + headerLength)]))

        var packets: [Data] = []
        var offset = 8 + headerLength
        while offset < bytes.count {
            try #require(offset + 2 <= bytes.count)
            let length = Int(bytes[offset]) << 8 | Int(bytes[offset + 1])
            try #require(length > 0 && offset + 2 + length <= bytes.count)
            packets.append(Data(bytes[(offset + 2)..<(offset + 2 + length)]))
            offset += 2 + length
        }
        return StoredChunk(fileName: fileName, header: header, packets: packets)
    }
}

func withJournalDirectory(_ body: (URL) throws -> Void) throws {
    let directory = FileManager.default.temporaryDirectory.appending(path: "omi-capture-tests-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    let outcome = Result { try body(directory) }
    try FileManager.default.removeItem(at: directory)
    try outcome.get()
}
