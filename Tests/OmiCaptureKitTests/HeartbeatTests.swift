import CryptoKit
import Foundation
import Testing

@testable import OmiCaptureKit

@MainActor
struct HeartbeatTests {
    private func withUploader(_ body: (Uploader, FakeIngest) async throws -> Void) async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: "omi-heartbeat-tests-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: directory) }
        let ingest = FakeIngest()
        let uploader = Uploader(journal: try ChunkJournal(directory: directory), transport: ingest)
        uploader.pairing = try Pairing(json: ingest.pairingJSON)
        try await body(uploader, ingest)
    }

    @Test("a heartbeat tells the server whether capture runs and how much waits, sealed under its own labels")
    func sealedReport() async throws {
        try await withUploader { uploader, ingest in
            var usage = JournalUsage()
            usage.chunks = 3
            usage.bytes = 4096
            let now = Date(timeIntervalSince1970: 1_796_184_000)

            await uploader.heartbeat(capturing: true, journal: usage, deviceID: "iphone", now: now)

            let sent = try #require(ingest.heartbeats.first)
            #expect(
                sent.report
                    == .init(sent_at: 1_796_184_000, capturing: true, journal_chunks: 3, journal_bytes: 4096))
            #expect(uploader.status.lastHeartbeat == now)
            #expect(uploader.status.heartbeatProblem == nil)
            // A heartbeat cannot be opened as a chunk
            var asChunk = try HPKE.Recipient(
                privateKey: ingest.privateKey, ciphersuite: .Curve25519_SHA256_ChachaPoly,
                info: Data("omi-ingest/v2".utf8), encapsulatedKey: sent.body.prefix(32),
                presharedKey: SymmetricKey(data: Data(ingest.token.utf8)), presharedKeyIdentifier: Data("iphone".utf8))
            #expect(throws: (any Error).self) {
                try asChunk.open(sent.body.dropFirst(32), authenticating: Data("omi-chunk".utf8))
            }
        }
    }

    @Test("a server without the heartbeat endpoint is shown, and chunk uploads are not affected")
    func serverWithoutHeartbeat() async throws {
        try await withUploader { uploader, ingest in
            ingest.heartbeatStatus = 404

            await uploader.heartbeat(capturing: false, journal: JournalUsage(), deviceID: "iphone")

            #expect(ingest.heartbeats.first?.report.capturing == false)
            #expect(uploader.status.lastHeartbeat == nil)
            #expect(uploader.status.heartbeatProblem == "The server answered the heartbeat with HTTP 404")
            #expect(uploader.status.state == .idle)
        }
    }

    @Test("the pendant's battery travels in the heartbeat, and is left out when there is no reading")
    func battery() async throws {
        try await withUploader { uploader, ingest in
            await uploader.heartbeat(capturing: true, battery: 42, journal: JournalUsage(), deviceID: "iphone")
            await uploader.heartbeat(capturing: false, journal: JournalUsage(), deviceID: "iphone")

            #expect(ingest.heartbeats.map(\.report.battery) == [42, nil])
            let withoutReading = try JSONEncoder().encode(
                UploadContract.Heartbeat.Report(sent_at: 1, capturing: false, journal_chunks: 0, journal_bytes: 0))
            #expect(!String(decoding: withoutReading, as: UTF8.self).contains("battery"))
        }
    }

    @Test("whether the pendant is charging travels in the heartbeat, and is left out when there is no reading")
    func charging() async throws {
        try await withUploader { uploader, ingest in
            await uploader.heartbeat(
                capturing: true, battery: 74, charging: true, journal: JournalUsage(), deviceID: "iphone")
            await uploader.heartbeat(
                capturing: true, battery: 73, charging: false, journal: JournalUsage(), deviceID: "iphone")
            await uploader.heartbeat(capturing: false, journal: JournalUsage(), deviceID: "iphone")

            #expect(ingest.heartbeats.map(\.report.charging) == [true, false, nil])
            #expect(ingest.heartbeats.map(\.report.battery) == [74, 73, nil])
            let withoutReading = try JSONEncoder().encode(
                UploadContract.Heartbeat.Report(sent_at: 1, capturing: false, journal_chunks: 0, journal_bytes: 0))
            #expect(!String(decoding: withoutReading, as: UTF8.self).contains("charging"))
        }
    }

    @Test(
        "a charging status is one byte, 1 on the charger and 0 off it",
        arguments: [
            (Data([1]), true), (Data([0]), false), (Data([2]), nil), (Data([255]), nil), (Data(), nil),
            (Data([1, 0]), nil),
        ] as [(Data, Bool?)])
    func chargingStatus(value: Data, charging: Bool?) {
        #expect(PendantBattery.charging(value) == charging)
    }

    @Test(
        "a battery level is one byte of percent",
        arguments: [
            (Data([0]), 0), (Data([57]), 57), (Data([100]), 100), (Data([101]), nil), (Data([255]), nil),
            (Data(), nil), (Data([50, 0]), nil),
        ] as [(Data, Int?)])
    func batteryLevel(value: Data, percent: Int?) {
        #expect(PendantBattery.level(value) == percent)
    }

    @Test("an unpaired phone sends no heartbeat")
    func unpaired() async throws {
        try await withUploader { uploader, ingest in
            uploader.pairing = nil

            await uploader.heartbeat(capturing: true, journal: JournalUsage(), deviceID: "iphone")

            #expect(ingest.heartbeats.isEmpty)
        }
    }
}
