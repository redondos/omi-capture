import Foundation

/// Remembers, across launches, that live audio was being captured. A launch that finds the mark knows
/// the previous run ended while capturing: swiped away, crashed, or ended by iOS.
struct CaptureMarker {
    static let key = "capturingAt"

    let defaults: UserDefaults

    func alive(at date: Date) {
        defaults.set(date.timeIntervalSince1970, forKey: Self.key)
    }

    /// Capture ended on purpose or because the pendant went away, with the app still running.
    func stopped() {
        defaults.removeObject(forKey: Self.key)
    }

    /// When capture was last known to run, if it never stopped.
    var lastAlive: Date? {
        guard let seconds = defaults.object(forKey: Self.key) as? Double else { return nil }
        return Date(timeIntervalSince1970: seconds)
    }
}
