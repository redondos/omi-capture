import Foundation

/// The offline-storage commands of firmware 3.0.19 (`omi/firmware/omi/src/lib/core/storage.c` at tag
/// `Omi_CV1_v3.0.19`).
///
/// Other firmware gives the same bytes other meanings: from 3.0.20 on, `0x12` advances a ring buffer
/// instead of deleting a file. A command from here may only go to a pendant whose firmware revision
/// is in `firmware`.
enum StorageProtocol {
    static let firmware: Set<String> = ["3.0.19"]

    static let ok: UInt8 = 0
    /// Ends a read once the whole recording has been sent. The pendant then deletes the recording of
    /// its own accord, unless it is the one it records into.
    static let transferDone: UInt8 = 100

    struct File: Equatable, Sendable {
        /// When the pendant created it, by its own clock, in Unix seconds. 0 when that clock was unset.
        var timestamp: UInt32
        var size: UInt32
    }

    /// `index` is a recording's position in the list the pendant sent last.
    enum Command: Equatable, Sendable {
        case list
        case read(index: UInt8, offset: UInt32)
        case delete(index: UInt8)

        var bytes: Data {
            switch self {
            case .list: Data([0x10])
            case .read(let index, let offset): Data([0x11, index]) + withUnsafeBytes(of: offset.bigEndian) { Data($0) }
            case .delete(let index): Data([0x12, index])
            }
        }
    }

    enum ListError: Error, Equatable {
        /// The pendant could not list its recordings; the code is its reason (9: storage not ready).
        case refused(UInt8)
        case malformed
    }

    /// How many recordings one list holds at most. A list with fewer is complete.
    static func listCapacity(notificationLength: Int) -> Int {
        min(50, (notificationLength - 1) / 8)
    }

    /// The answer to `list`: `count (u8) | (timestamp u32 | size u32)*`, big-endian, oldest first. A
    /// single 0 means no recordings; any other single byte is a refusal.
    static func files(in notification: Data) -> Result<[File], ListError> {
        let bytes = [UInt8](notification)
        guard let count = bytes.first else { return .failure(.malformed) }
        if bytes.count == 1 {
            return count == 0 ? .success([]) : .failure(.refused(count))
        }
        guard bytes.count == 1 + 8 * Int(count) else { return .failure(.malformed) }
        return .success(
            (0..<Int(count)).map { index in
                File(timestamp: word(bytes, at: 1 + 8 * index), size: word(bytes, at: 5 + 8 * index))
            })
    }

    /// The bytes in one piece of a recording being read: `the recording's timestamp (u32) | bytes`.
    /// Nil for a notification too short to be a piece; a single byte is a status instead. The
    /// timestamp is not compared: the pendant sends one recording at a time, and bytes turned away
    /// here would be gone for good once it deletes that recording.
    static func piece(in notification: Data) -> Data? {
        notification.count > 4 ? Data(notification.dropFirst(4)) : nil
    }

    private static func word(_ bytes: [UInt8], at offset: Int) -> UInt32 {
        bytes[offset..<(offset + 4)].reduce(0) { $0 << 8 | UInt32($1) }
    }
}
