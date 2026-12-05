import Foundation
import Testing

@testable import OmiCaptureKit

struct AudioFrameAssemblerTests {
    @Test("a notification that carries a whole frame yields it at once, across the counter's wrap")
    func wholeFrames() {
        // Given a link whose notifications are larger than any frame
        var assembler = AudioFrameAssembler(payloadCapacity: 179)

        // When two frames arrive around counter 65535
        let first = assembler.push(notification(counter: 65535, payload: [1, 2, 3]))
        let second = assembler.push(notification(counter: 0, payload: [4, 5]))

        // Then each is complete on arrival and the wrap is not a loss
        #expect(first == .init(frames: [Data([1, 2, 3])], lostNotifications: 0))
        #expect(second == .init(frames: [Data([4, 5])], lostNotifications: 0))
    }

    @Test("a notification lost across the counter's wrap is counted once")
    func lossAcrossWrap() {
        // Given the notification before the counter's last value
        var assembler = AudioFrameAssembler(payloadCapacity: 179)
        _ = assembler.push(notification(counter: 65534, payload: [1]))

        // When the one numbered 65535 is lost and the count restarts at 0
        let afterWrap = assembler.push(notification(counter: 0, payload: [2]))

        // Then one loss is reported
        #expect(afterWrap == .init(frames: [Data([2])], lostNotifications: 1))
    }

    @Test("fragments of one frame are joined, and the short last fragment completes it")
    func fragmentedFrame() {
        // Given a link that fits 4 payload bytes per notification
        var assembler = AudioFrameAssembler(payloadCapacity: 4)

        // When a 9-byte frame arrives as three fragments
        let outputs = [
            assembler.push(notification(counter: 10, fragment: 0, payload: [1, 2, 3, 4])),
            assembler.push(notification(counter: 11, fragment: 1, payload: [5, 6, 7, 8])),
            assembler.push(notification(counter: 12, fragment: 2, payload: [9])),
        ]

        // Then the frame appears once, with the last fragment
        #expect(outputs.map(\.frames) == [[], [], [Data([1, 2, 3, 4, 5, 6, 7, 8, 9])]])
    }

    @Test("a frame that ends on a full fragment is held until the next frame starts")
    func frameEndingOnFullFragment() {
        // Given a link that fits 4 payload bytes per notification
        var assembler = AudioFrameAssembler(payloadCapacity: 4)

        // When a frame of exactly 4 bytes is followed by the start of another
        let held = assembler.push(notification(counter: 0, fragment: 0, payload: [1, 2, 3, 4]))
        let next = assembler.push(notification(counter: 1, fragment: 0, payload: [5]))

        // Then the first frame is released by the second
        #expect(held.frames.isEmpty)
        #expect(next.frames == [Data([1, 2, 3, 4]), Data([5])])
    }

    @Test("a lost fragment is counted and its frame is dropped instead of emitted short")
    func lostFragment() {
        // Given the first fragment of a three-fragment frame
        var assembler = AudioFrameAssembler(payloadCapacity: 4)
        _ = assembler.push(notification(counter: 0, fragment: 0, payload: [1, 2, 3, 4]))

        // When the middle fragment never arrives
        let tail = assembler.push(notification(counter: 2, fragment: 2, payload: [9]))
        let nextFrame = assembler.push(notification(counter: 3, fragment: 0, payload: [7]))

        // Then the loss is reported, nothing is emitted for that frame, and the next frame is whole
        #expect(tail == .init(frames: [], lostNotifications: 1))
        #expect(nextFrame == .init(frames: [Data([7])], lostNotifications: 0))
    }

    @Test("a held frame is dropped when a notification is lost before the next frame")
    func heldFrameAcrossLoss() {
        // Given a held frame that may still have had a fragment to come
        var assembler = AudioFrameAssembler(payloadCapacity: 4)
        _ = assembler.push(notification(counter: 0, fragment: 0, payload: [1, 2, 3, 4]))

        // When the notification after it is lost
        let next = assembler.push(notification(counter: 2, fragment: 0, payload: [5]))

        // Then only the new frame comes out
        #expect(next == .init(frames: [Data([5])], lostNotifications: 1))
    }
}
