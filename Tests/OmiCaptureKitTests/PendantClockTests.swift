import Foundation
import Testing

@testable import OmiCaptureKit

struct PendantClockTests {
    @Test("the time is Unix seconds in four little-endian bytes")
    func wireFormat() {
        // Given a time with a fraction of a second, which the field cannot carry
        let date = Date(timeIntervalSince1970: 0x6920_A1B2 + 0.9)

        // When it is encoded, and the same bytes are decoded
        let encoded = PendantClock.encode(date)
        let decoded = PendantClock.decode(Data([0xB2, 0xA1, 0x20, 0x69]))

        // Then the low byte comes first and the fraction is dropped
        #expect(encoded == Data([0xB2, 0xA1, 0x20, 0x69]))
        #expect(decoded == Date(timeIntervalSince1970: 0x6920_A1B2))
    }

    @Test("a time before 1970 cannot be written")
    func outOfRange() {
        #expect(PendantClock.encode(Date(timeIntervalSince1970: -1)) == nil)
    }
}
