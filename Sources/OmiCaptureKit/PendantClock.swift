import Foundation

/// The pendant's clock as the time service carries it: Unix seconds in four little-endian bytes.
///
/// The pendant stamps what it records while the phone is away with this clock, so the app sets it on
/// every connect (firmware: `time_sync_write_handler` in `transport.c`).
enum PendantClock {
    static func encode(_ date: Date) -> Data? {
        guard let seconds = UInt32(exactly: date.timeIntervalSince1970.rounded(.down)) else { return nil }
        return withUnsafeBytes(of: seconds.littleEndian) { Data($0) }
    }

    static func decode(_ value: Data) -> Date? {
        guard value.count == 4 else { return nil }
        let seconds = value.enumerated().reduce(UInt32(0)) { sum, byte in
            sum | UInt32(byte.element) << (8 * UInt32(byte.offset))
        }
        return Date(timeIntervalSince1970: TimeInterval(seconds))
    }
}
