import CryptoKit
import Foundation

@testable import OmiCaptureKit

/// Stands in for `omi-ingest`. It opens each body with its own HPKE recipient and computes acks with
/// its own HMAC, independently of the code under test, and answers as scripted.
final class FakeIngest: ChunkTransport, @unchecked Sendable {
    enum Reply {
        case store
        case duplicate
        case status(Int)
        case forgedMAC
        case ackForAnotherChunk
        case networkDown
    }

    struct Received {
        let request: URLRequest
        let plaintext: Data
    }

    let privateKey = Curve25519.KeyAgreement.PrivateKey()
    let token = String(repeating: "t", count: 64)
    var replies: [Reply] = []
    var heartbeatStatus = 204
    private(set) var received: [Received] = []
    private(set) var heartbeats: [(body: Data, report: UploadContract.Heartbeat.Report)] = []

    var pairingJSON: Data {
        let key = privateKey.publicKey.rawRepresentation.base64EncodedString()
        return Data(
            """
            {"url": "https://omi.example.test", "public_key": "\(key)", "device_token": "\(token)",
             "access_client_id": "id.access", "access_client_secret": "secret"}
            """.utf8)
    }

    func post(_ request: URLRequest, body: Data, tag: String) async throws -> (status: Int, body: Data) {
        if request.url?.path == "/v2/heartbeat" {
            let device = request.value(forHTTPHeaderField: "Omi-Device") ?? ""
            var recipient = try HPKE.Recipient(
                privateKey: privateKey, ciphersuite: .Curve25519_SHA256_ChachaPoly,
                info: Data("omi-heartbeat/v2".utf8), encapsulatedKey: body.prefix(32),
                presharedKey: SymmetricKey(data: Data(token.utf8)), presharedKeyIdentifier: Data(device.utf8))
            let plaintext = try recipient.open(body.dropFirst(32), authenticating: Data("omi-heartbeat".utf8))
            heartbeats.append((body, try JSONDecoder().decode(UploadContract.Heartbeat.Report.self, from: plaintext)))
            return (heartbeatStatus, Data())
        }
        let reply = replies.isEmpty ? .store : replies.removeFirst()
        if case .networkDown = reply { throw URLError(.notConnectedToInternet) }

        let device = request.value(forHTTPHeaderField: "Omi-Device") ?? ""
        var recipient = try HPKE.Recipient(
            privateKey: privateKey, ciphersuite: .Curve25519_SHA256_ChachaPoly, info: Data("omi-ingest/v2".utf8),
            encapsulatedKey: body.prefix(32), presharedKey: SymmetricKey(data: Data(token.utf8)),
            presharedKeyIdentifier: Data(device.utf8))
        let plaintext = try recipient.open(body.dropFirst(32), authenticating: Data("omi-chunk".utf8))
        let ackKey = try recipient.exportSecret(context: Data("omi-ack/v2".utf8), outputByteCount: 32)
        received.append(Received(request: request, plaintext: plaintext))

        let header = try JSONSerialization.jsonObject(with: plaintext.subdata(in: 8..<(8 + headerLength(plaintext))))
            as! [String: Any]
        let ack = "\(header["session_id"]!)/\(header["seq"]!)"
        switch reply {
        case .store: return (201, answer(ack, "stored", key: ackKey))
        case .duplicate: return (200, answer(ack, "duplicate", key: ackKey))
        case .status(let status): return (status, Data(#"{"error": "scripted"}"#.utf8))
        case .forgedMAC:
            return (201, answer(ack, "stored", key: SymmetricKey(size: .bits256)))
        case .ackForAnotherChunk:
            let other = "\(header["session_id"]!)/\((header["seq"] as! Int) + 1)"
            return (201, answer(other, "stored", key: ackKey))
        case .networkDown: fatalError("handled above")
        }
    }

    private func headerLength(_ plaintext: Data) -> Int {
        plaintext[4..<8].reduce(0) { $0 << 8 | Int($1) }
    }

    private func answer(_ ack: String, _ result: String, key: SymmetricKey) -> Data {
        let mac = HMAC<SHA256>.authenticationCode(for: Data("omi-ack/v2\n\(ack)\n\(result)".utf8), using: key)
        let object = ["ack": ack, "result": result, "mac": Data(mac).base64EncodedString()]
        return try! JSONSerialization.data(withJSONObject: object)
    }
}

/// Writes one sealed chunk with `packets` into the journal and dates its file `created`.
@discardableResult
func addChunk(
    to journal: ChunkJournal, session: String, seq: Int, created: Date, packets: [Data] = [Data([0xB8, 1, 2])]
) throws -> URL {
    let header = ChunkHeader(
        deviceID: "iphone", sessionID: session, seq: seq, start: Date(timeIntervalSince1970: 1_796_181_567),
        source: .live)
    let writer = try journal.begin(header)
    for packet in packets { try writer.append(packet) }
    try writer.seal()
    let digits = String(seq)
    let url = journal.directory.appending(
        path: "\(session)_\(String(repeating: "0", count: 6 - digits.count) + digits).chunk")
    try FileManager.default.setAttributes([.creationDate: created], ofItemAtPath: url.path)
    return url
}
