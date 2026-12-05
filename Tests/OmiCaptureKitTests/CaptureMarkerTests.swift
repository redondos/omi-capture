import Foundation
import Testing

@testable import OmiCaptureKit

struct CaptureMarkerTests {
    private func freshDefaults() -> UserDefaults {
        let suite = "omi-capture-tests-\(UUID().uuidString)"
        return UserDefaults(suiteName: suite)!
    }

    @Test("a launch finds when capture was last alive if the previous run ended while capturing")
    func endedWhileCapturing() {
        let defaults = freshDefaults()
        let previousRun = CaptureMarker(defaults: defaults)
        previousRun.alive(at: Date(timeIntervalSince1970: 1_000))
        previousRun.alive(at: Date(timeIntervalSince1970: 1_005))

        #expect(CaptureMarker(defaults: defaults).lastAlive == Date(timeIntervalSince1970: 1_005))
    }

    @Test("capture that stopped while the app ran leaves no interruption for the next launch")
    func stoppedCleanly() {
        let defaults = freshDefaults()
        let previousRun = CaptureMarker(defaults: defaults)
        previousRun.alive(at: Date(timeIntervalSince1970: 1_000))
        previousRun.stopped()

        #expect(CaptureMarker(defaults: defaults).lastAlive == nil)
    }

    @Test("reading the mark does not clear it, so a launch that dies before capture resumes still reports it")
    func readingKeepsTheMark() {
        let defaults = freshDefaults()
        CaptureMarker(defaults: defaults).alive(at: Date(timeIntervalSince1970: 1_000))
        _ = CaptureMarker(defaults: defaults).lastAlive

        #expect(CaptureMarker(defaults: defaults).lastAlive == Date(timeIntervalSince1970: 1_000))
    }
}
