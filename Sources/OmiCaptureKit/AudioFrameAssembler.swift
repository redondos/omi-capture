import Foundation

/// Rebuilds codec frames from the pendant's audio notifications.
///
/// Each notification is `counter (u16, little-endian) | fragment index (u8) | payload`. The counter
/// advances by one per notification and wraps at 65536. A frame larger than one notification's payload
/// is sent as consecutive notifications with fragment indexes 0, 1, 2, ..., each of them full except
/// the last (firmware: `push_to_gatt` in `omi/firmware/omi/src/lib/core/transport.c`).
struct AudioFrameAssembler: Sendable {
    struct Output: Equatable, Sendable {
        var frames: [Data] = []
        var lostNotifications = 0
    }

    private static let headerLength = 3

    private let payloadCapacity: Int
    private var nextCounter: UInt16?
    private var partial: Data?

    /// - Parameter payloadCapacity: the largest payload the pendant puts in one notification on this
    ///   link (ATT MTU minus 6). A shorter payload ends its frame at once. A full one may be followed
    ///   by another fragment, so that frame is held until the next frame starts. A value below the real
    ///   one only delays frames by a notification; a value above it would cut frames short.
    init(payloadCapacity: Int) {
        self.payloadCapacity = payloadCapacity
    }

    mutating func push(_ notification: Data) -> Output {
        guard notification.count > Self.headerLength else { return Output() }
        let start = notification.startIndex
        let counter = UInt16(notification[start]) | UInt16(notification[start + 1]) << 8
        let fragment = notification[start + 2]
        let payload = notification[(start + Self.headerLength)...]

        var output = Output()
        if let expected = nextCounter {
            output.lostNotifications = Int(counter &- expected)
        }
        nextCounter = counter &+ 1
        let isInSequence = output.lostNotifications == 0

        if fragment == 0 {
            // A frame that starts right after a held one proves the held one was complete.
            if isInSequence, let held = partial {
                output.frames.append(held)
            }
            partial = Data(payload)
        } else if isInSequence {
            // With no notification lost, this is the next fragment of the frame in progress, if there is one.
            partial?.append(payload)
        } else {
            partial = nil
        }

        if let frame = partial, payload.count < payloadCapacity {
            output.frames.append(frame)
            partial = nil
        }
        return output
    }
}
