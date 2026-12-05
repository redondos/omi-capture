import Foundation

/// Header of one chunk, as upload contract v2 defines it (the deployment repo's `docs/services/omi.md` on `main`).
struct ChunkHeader: Equatable, Sendable {
    enum Source: String, Sendable {
        case live
        case offline
    }

    var deviceID: String
    /// A lowercase UUID; the ingest service refuses any other form.
    var sessionID: String
    var seq: Int
    var start: Date
    var source: Source
    /// When the owner tapped the pendant during this chunk's audio, or before it while no chunk was
    /// open. Optional in the contract; live chunks only.
    var bookmarks: [Date] = []
}

/// The plaintext of one upload under contract v2:
/// `OMI2 | u32be header length | header JSON | (u16be length | Opus packet)*`.
///
/// A journal file holds exactly these bytes, so uploading a chunk only has to encrypt the file.
enum ChunkFile {
    struct Extent: Equatable {
        var wholeLength: Int
        var packetCount: Int
    }

    static let maxPacketLength = Int(UInt16.max)
    /// The ingest service refuses a chunk that starts before 2025, or more than a day after the time
    /// it arrives (`decode` in its `wire.py`).
    static let earliestStart: TimeInterval = 1_735_689_600
    static let latestStartAhead: TimeInterval = 86_400
    /// The ingest service refuses a header longer than 4096 bytes (`MAX_HEADER` in `wire.py`); this many
    /// bookmarks stay well inside it.
    static let maxBookmarks = 100

    private static let magic = Array("OMI2".utf8)
    private static let prefixLength = magic.count + 4

    private struct WireHeader: Codable {
        var version = 2
        var deviceID: String
        var sessionID: String
        var seq: Int
        var startTS: Double
        var codec = "opus"
        var source: String
        var bookmarks: [Double]?

        enum CodingKeys: String, CodingKey {
            case version = "v"
            case deviceID = "device_id"
            case sessionID = "session_id"
            case seq
            case startTS = "start_ts"
            case codec
            case source
            case bookmarks
        }
    }

    static func encode(_ header: ChunkHeader) throws -> Data {
        let wire = WireHeader(
            deviceID: header.deviceID,
            sessionID: header.sessionID,
            seq: header.seq,
            startTS: seconds(header.start),
            source: header.source.rawValue,
            bookmarks: header.bookmarks.isEmpty ? nil : header.bookmarks.map(seconds))
        return try encode(wire)
    }

    private static func encode(_ wire: WireHeader) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let json = try encoder.encode(wire)
        return Data(magic) + bigEndian(UInt32(json.count)) + json
    }

    /// Arrival times are no finer than milliseconds.
    private static func seconds(_ date: Date) -> Double {
        (date.timeIntervalSince1970 * 1000).rounded() / 1000
    }

    /// `chunk` with `bookmarks` added to its header and its packets unchanged. Nil when the header is
    /// not one of this contract version, which cannot carry them.
    static func adding(bookmarks: [Date], to chunk: Data) throws -> Data? {
        let bytes = [UInt8](chunk.prefix(prefixLength))
        guard bytes.count == prefixLength, Array(bytes[0..<magic.count]) == magic else { return nil }
        let headerLength = bytes[magic.count..<prefixLength].reduce(0) { $0 << 8 | Int($1) }
        guard prefixLength + headerLength <= chunk.count else { return nil }
        let packetsStart = chunk.startIndex + prefixLength + headerLength
        let json = chunk.subdata(in: (chunk.startIndex + prefixLength)..<packetsStart)
        guard var wire = try? JSONDecoder().decode(WireHeader.self, from: json), wire.version == 2 else { return nil }
        let all = ((wire.bookmarks ?? []) + bookmarks.map(seconds)).sorted()
        wire.bookmarks = Array(all.prefix(maxBookmarks))
        return try encode(wire) + chunk.subdata(in: packetsStart..<chunk.endIndex)
    }

    /// The bookmarks of a chunk in progress, kept beside it until it is sealed.
    static func encode(bookmarks: [Date]) throws -> Data {
        try JSONEncoder().encode(bookmarks.map(seconds))
    }

    static func decodeBookmarks(_ data: Data) -> [Date]? {
        (try? JSONDecoder().decode([Double].self, from: data))?.map(Date.init(timeIntervalSince1970:))
    }

    /// One packet with its length prefix. `packet` must be 1 to `maxPacketLength` bytes long.
    static func encode(packet: Data) -> Data {
        bigEndian(UInt16(packet.count)) + packet
    }

    /// How much of `data` is whole: the header and every complete packet after it. Nil when the header
    /// itself is incomplete. The magic is not compared: a file written under another contract version
    /// has the same structure, and must not be mistaken for a file without audio.
    static func scan(_ data: Data) -> Extent? {
        let bytes = [UInt8](data)
        guard bytes.count >= prefixLength else { return nil }
        let headerLength = bytes[magic.count..<prefixLength].reduce(0) { $0 << 8 | Int($1) }
        var extent = Extent(wholeLength: prefixLength + headerLength, packetCount: 0)
        guard extent.wholeLength <= bytes.count else { return nil }

        while extent.wholeLength + 2 <= bytes.count {
            let length = Int(bytes[extent.wholeLength]) << 8 | Int(bytes[extent.wholeLength + 1])
            guard length > 0, extent.wholeLength + 2 + length <= bytes.count else { break }
            extent.wholeLength += 2 + length
            extent.packetCount += 1
        }
        return extent
    }

    struct Identity: Equatable {
        var deviceID: String
        var sessionID: String
        var seq: Int
    }

    /// Who a chunk file belongs to, read from its header. Nil when the header cannot be read.
    static func identity(of data: Data) -> Identity? {
        let bytes = [UInt8](data.prefix(prefixLength))
        guard bytes.count == prefixLength else { return nil }
        let headerLength = bytes[magic.count..<prefixLength].reduce(0) { $0 << 8 | Int($1) }
        guard prefixLength + headerLength <= data.count else { return nil }
        let json = data.subdata(in: (data.startIndex + prefixLength)..<(data.startIndex + prefixLength + headerLength))
        guard let header = try? JSONDecoder().decode(IdentityFields.self, from: json) else { return nil }
        return Identity(deviceID: header.device_id, sessionID: header.session_id, seq: header.seq)
    }

    private struct IdentityFields: Decodable {
        let device_id: String
        let session_id: String
        let seq: Int
    }

    private static func bigEndian<T: FixedWidthInteger>(_ value: T) -> Data {
        withUnsafeBytes(of: value.bigEndian) { Data($0) }
    }
}
