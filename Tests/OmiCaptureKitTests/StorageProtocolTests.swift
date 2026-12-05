import Foundation
import Testing

@testable import OmiCaptureKit

struct StorageProtocolTests {
    @Test(
        "commands are the bytes firmware 3.0.19 reads",
        arguments: [
            (StorageProtocol.Command.list, [0x10]),
            (.read(index: 3, offset: 0x0102_0304), [0x11, 3, 1, 2, 3, 4]),
            (.delete(index: 7), [0x12, 7]),
        ] as [(StorageProtocol.Command, [UInt8])])
    func commandBytes(command: StorageProtocol.Command, bytes: [UInt8]) {
        #expect([UInt8](command.bytes) == bytes)
    }

    @Test("a list gives each recording's timestamp and size")
    func list() {
        // Given a list of two recordings, the second made with the clock unset
        let notification = Data([2, 0x69, 0x1F, 0x5A, 0x10, 0x00, 0x01, 0xB5, 0x80, 0, 0, 0, 0, 0, 0, 0x2A, 0xF8])

        // When it is read
        let files = StorageProtocol.files(in: notification)

        // Then both come back with their big-endian numbers
        #expect(
            files
                == .success([
                    StorageProtocol.File(timestamp: 0x691F_5A10, size: 112_000),
                    StorageProtocol.File(timestamp: 0, size: 11_000),
                ]))
    }

    @Test(
        "one byte in answer to a list request means no recordings, or a refusal with its reason",
        arguments: [
            (UInt8(0), Result<[StorageProtocol.File], StorageProtocol.ListError>.success([])),
            (UInt8(9), .failure(.refused(9))),
        ])
    func shortList(byte: UInt8, files: Result<[StorageProtocol.File], StorageProtocol.ListError>) {
        #expect(StorageProtocol.files(in: Data([byte])) == files)
    }

    @Test(
        "a list whose length does not match its count is not trusted",
        arguments: [[], [2, 0, 0, 0, 1, 0, 0, 0, 1], [1, 0, 0, 0, 1, 0, 0, 0, 1, 0]] as [[UInt8]])
    func malformedList(bytes: [UInt8]) {
        #expect(StorageProtocol.files(in: Data(bytes)) == .failure(.malformed))
    }

    @Test(
        "a list holds 50 recordings at most, and fewer when one notification is too small for them",
        arguments: [(495, 50), (182, 22), (20, 2)])
    func listCapacity(notificationLength: Int, capacity: Int) {
        #expect(StorageProtocol.listCapacity(notificationLength: notificationLength) == capacity)
    }

    @Test(
        "a piece of a recording is the bytes after a four-byte timestamp, and nothing shorter is a piece",
        arguments: [
            ([0x69, 0x1F, 0x5A, 0x10, 1, 2, 3], Data([1, 2, 3])),
            ([0x69, 0x1F, 0x5A, 0x10], nil),
            ([100], nil),
        ] as [([UInt8], Data?)])
    func piece(notification: [UInt8], bytes: Data?) {
        #expect(StorageProtocol.piece(in: Data(notification)) == bytes)
    }
}
