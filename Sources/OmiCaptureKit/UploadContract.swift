import CryptoKit
import Foundation

/// Sealing a chunk and checking the server's answer under upload contract v2 (the deployment repo's
/// `docs/services/omi.md`, "Upload contract v2"; server side `docker/omi-ingest/wire.py`).
enum UploadContract {
    static let path = "v2/chunks"
    static let info = Data("omi-ingest/v2".utf8)
    static let aad = Data("omi-chunk".utf8)
    static let ackLabel = "omi-ack/v2"
    /// The ingest service refuses larger bodies before reading them.
    static let maxBody = 4 * 1024 * 1024
    /// HPKE adds the encapsulated key in front and the AEAD tag behind.
    static let sealingOverhead = 32 + 16

    struct Sealed {
        let body: Data
        /// Only the phone and the ingest service can derive this key: it depends on this request's
        /// encapsulated key and on the device token.
        let ackKey: SymmetricKey
    }

    enum AckResult: String, Equatable, Sendable {
        case stored
        case duplicate
    }

    enum Outcome: Equatable {
        /// A genuine ack for this chunk: the server has it, and the phone may delete its copy.
        case acknowledged(AckResult)
        /// The server will not take this chunk as it is. Sending it again unchanged would not help.
        case rejected(String)
        /// The server does not accept this phone's token, or the chunk was sealed to an old key.
        case unauthorized
        /// Not stored, as far as the phone can tell. Keep the chunk and try again later.
        case retry(String)
    }

    /// HPKE PSK mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, ChaCha20-Poly1305, with the device
    /// token as the pre-shared key and the device id as its identifier. Body = `enc` || ciphertext.
    static func seal(
        _ plaintext: Data, to recipient: Curve25519.KeyAgreement.PublicKey, deviceID: String, token: Data
    ) throws -> Sealed {
        var sender = try HPKE.Sender(
            recipientKey: recipient, ciphersuite: .Curve25519_SHA256_ChachaPoly, info: info,
            presharedKey: SymmetricKey(data: token), presharedKeyIdentifier: Data(deviceID.utf8))
        let ciphertext = try sender.seal(plaintext, authenticating: aad)
        let ackKey = try sender.exportSecret(context: Data(ackLabel.utf8), outputByteCount: 32)
        return Sealed(body: sender.encapsulatedKey + ciphertext, ackKey: ackKey)
    }

    /// What the phone tells the server about itself, sealed like a chunk but under its own labels, so
    /// that neither can be taken for the other (the deployment repo's `docs/services/omi.md`, "Heartbeat").
    enum Heartbeat {
        static let path = "v2/heartbeat"
        static let info = Data("omi-heartbeat/v2".utf8)
        static let aad = Data("omi-heartbeat".utf8)

        struct Report: Codable, Equatable {
            let sent_at: Double
            let capturing: Bool
            let journal_chunks: Int
            let journal_bytes: Int
            /// The pendant's charge in percent; left out of the JSON when the app has no reading.
            var battery: Int? = nil
            /// Whether the pendant is on its charger; left out when the app has no reading.
            var charging: Bool? = nil
        }

        static func seal(
            _ report: Report, to recipient: Curve25519.KeyAgreement.PublicKey, deviceID: String, token: Data
        ) throws -> Data {
            var sender = try HPKE.Sender(
                recipientKey: recipient, ciphersuite: .Curve25519_SHA256_ChachaPoly, info: info,
                presharedKey: SymmetricKey(data: token), presharedKeyIdentifier: Data(deviceID.utf8))
            return sender.encapsulatedKey + (try sender.seal(JSONEncoder().encode(report), authenticating: aad))
        }
    }

    static func outcome(status: Int, body: Data, ackKey: SymmetricKey, sessionID: String, seq: Int) -> Outcome {
        switch status {
        case 200, 201:
            guard let result = verifiedAck(body, ackKey: ackKey, sessionID: sessionID, seq: seq) else {
                return .retry("The server's answer did not prove it stored the chunk")
            }
            return .acknowledged(result)
        case 400:
            return .rejected("The server refused a chunk as malformed")
        case 413:
            return .rejected("The server refused a chunk as too large")
        case 401:
            return .unauthorized
        case 300..<400, 403:
            return .retry("Refused before reaching the server (HTTP \(status)); check the Cloudflare Access token")
        case 503:
            return .retry("The server's storage is unavailable")
        default:
            return .retry("HTTP \(status)")
        }
    }

    /// The result of the ack, if it names exactly this chunk and its MAC verifies. Errors from the
    /// server are not authenticated, so nothing but a verified ack may lead to a deletion.
    static func verifiedAck(_ body: Data, ackKey: SymmetricKey, sessionID: String, seq: Int) -> AckResult? {
        guard let reply = try? JSONDecoder().decode(AckReply.self, from: body),
            reply.ack == "\(sessionID)/\(seq)",
            let result = AckResult(rawValue: reply.result),
            let mac = Data(base64Encoded: reply.mac)
        else { return nil }
        let message = macMessage(ack: reply.ack, result: reply.result)
        guard HMAC<SHA256>.isValidAuthenticationCode(mac, authenticating: message, using: ackKey) else { return nil }
        return result
    }

    static func mac(ackKey: SymmetricKey, ack: String, result: String) -> Data {
        Data(HMAC<SHA256>.authenticationCode(for: macMessage(ack: ack, result: result), using: ackKey))
    }

    private static func macMessage(ack: String, result: String) -> Data {
        Data("\(ackLabel)\n\(ack)\n\(result)".utf8)
    }

    private struct AckReply: Decodable {
        let ack: String
        let result: String
        let mac: String
    }
}
