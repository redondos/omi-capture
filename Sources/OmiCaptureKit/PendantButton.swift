import Foundation

/// The pendant's button events (`button.c`, tag `Omi_CV1_v3.0.19`). Each notification is two
/// little-endian int32; the first is the event: 1 single tap, 2 double tap, 3 long press, 4 press,
/// 5 release. The firmware itself does nothing on a single tap, and only notifies a connected app, so
/// a tap made while the phone is away is lost.
enum PendantButton {
    private static let singleTap: Int32 = 1

    /// A single tap is reported once no second tap has come, a little over 300 ms after the press
    /// (`TAP_THRESHOLD`), so the tap happened about this long before its notification.
    static let reportDelay: TimeInterval = 0.3

    static func isSingleTap(_ value: Data?) -> Bool {
        guard let value, value.count == 8 else { return false }
        let bytes = [UInt8](value)
        let event = Int32(bitPattern: bytes[0..<4].reversed().reduce(UInt32(0)) { $0 << 8 | UInt32($1) })
        return event == singleTap
    }
}
