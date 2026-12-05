import Foundation

public enum BluetoothAvailability: Equatable, Sendable {
    case unknown
    case poweredOff
    case unauthorized
    case unsupported
    case ready
}

public enum LinkPhase: Equatable, Sendable {
    case idle
    case scanning
    /// Waiting for the chosen pendant; iOS connects whenever it comes into range.
    case connecting
    case preparing
    case streaming
    /// Connected, but this pendant cannot be captured from; the text says why.
    case incompatible(String)
}

public struct DiscoveredPendant: Identifiable, Equatable, Sendable {
    public let id: UUID
    public let name: String
    public let rssi: Int
}

public enum ClockSync: Equatable, Sendable {
    case pending
    /// The firmware has no time service (it arrived in 3.0.17).
    case unavailable
    case failed(String)
    /// The pendant accepted the time. `deviceOffset` is its clock minus the phone's, read back after
    /// the write; nil when the firmware offers no way to read it.
    case set(deviceOffset: TimeInterval?)
}

/// Why capture is off although a pendant is chosen.
public enum CaptureHold: Equatable, Sendable {
    /// The phone is short of free space. Capture starts again by itself once there is room.
    case lowStorage
    /// Writing the journal failed; the text says how. Capture stays off until `resume()`.
    case fault(String)
}

/// Capture stopped because the app ended while capturing: swiped away, crashed, or ended by iOS.
public struct Interruption: Equatable, Sendable {
    /// When capture was last known to run.
    public let since: Date
    /// When live audio came back, if it has.
    public internal(set) var resumed: Date?
}

public struct SessionCounters: Equatable, Sendable {
    public internal(set) var packets = 0
    public internal(set) var audioSamples = 0
    public internal(set) var lostNotifications = 0
    public internal(set) var malformedPackets = 0
    public internal(set) var sealedChunks = 0

    public var audioSeconds: TimeInterval {
        TimeInterval(audioSamples) / TimeInterval(OpusPacket.sampleRate)
    }
}

public struct JournalUsage: Equatable, Sendable {
    public internal(set) var chunks = 0
    public internal(set) var bytes = 0
}

public struct UploadStatus: Equatable, Sendable {
    public enum State: Equatable, Sendable {
        case notPaired
        case idle
        case sending
        /// The last attempt did not store a chunk; the text says why. The app tries again by itself.
        case waiting(String)
        /// The server refused the pairing. Nothing is sent until the phone is paired again.
        case refused(String)
    }

    public internal(set) var state = State.notPaired
    public internal(set) var server: String?
    /// Chunks the server acknowledged since the app started, retries of already stored ones included.
    public internal(set) var uploaded = 0
    public internal(set) var duplicates = 0
    public internal(set) var lastUpload: Date?
    /// Chunks the server refused, kept in `journal/rejected/`.
    public internal(set) var setAside = 0
    public internal(set) var lastRejection: String?
    /// When the server last accepted a heartbeat from this run of the app.
    public internal(set) var lastHeartbeat: Date?
    public internal(set) var heartbeatProblem: String?
}

/// What is known about the audio the pendant recorded while the phone was away.
public struct OfflineStatus: Equatable, Sendable {
    public enum State: Equatable, Sendable {
        case idle
        /// The app does not know the storage commands of this firmware and sends it none.
        case unsupported
        case checking
        case copying
        case upToDate
    }

    public internal(set) var state = State.idle
    /// Dated recordings on the pendant when it was last asked, and their size.
    public internal(set) var filesWaiting = 0
    public internal(set) var bytesWaiting = 0
    /// Recordings the pendant made while its clock was unset. They carry no time and are left there.
    public internal(set) var untimedFiles = 0
    public internal(set) var receivedBytes = 0
    /// Recordings the pendant reported as sent although the bytes that arrived were not as many as
    /// it had listed.
    public internal(set) var incompleteFiles = 0
    /// Recordings whose audio is in the journal.
    public internal(set) var copiedFiles = 0
    public internal(set) var copiedSamples = 0
    public internal(set) var malformedPackets = 0
    public internal(set) var problem: String?

    public var copiedSeconds: TimeInterval {
        TimeInterval(copiedSamples) / TimeInterval(OpusPacket.sampleRate)
    }
}
