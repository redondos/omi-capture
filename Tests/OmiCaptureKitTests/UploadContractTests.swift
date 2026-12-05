import CryptoKit
import Foundation
import Testing

@testable import OmiCaptureKit

struct UploadContractTests {
    private let session = "0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b"
    private let key = SymmetricKey(data: Data(0..<32))

    @Test("ack MACs match the ingest service's own (vectors from wire.ack_mac at deployment repo 88f219a)")
    func macMatchesServer() {
        #expect(
            UploadContract.mac(ackKey: key, ack: "\(session)/3", result: "stored").base64EncodedString()
                == "mVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0=")
        #expect(
            UploadContract.mac(ackKey: key, ack: "\(session)/3", result: "duplicate").base64EncodedString()
                == "FOzm4eFkHEdTJ+bPPZHUGuYFpJYFYkSokoLdMBYE7+0=")
    }

    @Test("a genuine ack for this chunk verifies, as stored or duplicate")
    func genuineAck() {
        let stored = #"{"ack":"\#(session)/3","result":"stored","mac":"mVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0="}"#
        let duplicate =
            #"{"ack":"\#(session)/3","result":"duplicate","mac":"FOzm4eFkHEdTJ+bPPZHUGuYFpJYFYkSokoLdMBYE7+0="}"#
        #expect(UploadContract.verifiedAck(Data(stored.utf8), ackKey: key, sessionID: session, seq: 3) == .stored)
        #expect(UploadContract.verifiedAck(Data(duplicate.utf8), ackKey: key, sessionID: session, seq: 3) == .duplicate)
    }

    @Test(
        "an ack that names another chunk, another result, or carries a wrong MAC is not accepted",
        arguments: [
            // MAC of "stored" under the right key, but the answer claims another sequence number
            #"{"ack":"0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b/4","result":"stored","mac":"mVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0="}"#,
            // the MAC of "stored" relabelled as a duplicate
            #"{"ack":"0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b/3","result":"duplicate","mac":"mVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0="}"#,
            // a result that means nothing was stored
            #"{"ack":"0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b/3","result":"error","mac":"mVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0="}"#,
            // no MAC at all
            #"{"ack":"0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b/3","result":"stored"}"#,
            // a MAC one bit off (the first character; the last one partly encodes padding bits)
            #"{"ack":"0f8e9b6c-1d2e-4f30-9a1b-2c3d4e5f6a7b/3","result":"stored","mac":"nVw4R97SnQFUvO50EvwHrLY0EPgagr/6hGyzZD2c5M0="}"#,
            // not an ack: what Cloudflare's login page would be
            "<html>sign in</html>",
        ])
    func forgedAck(_ answer: String) {
        #expect(UploadContract.verifiedAck(Data(answer.utf8), ackKey: key, sessionID: session, seq: 3) == nil)
    }

    @Test(
        "only a verified ack deletes; refusals keep the chunk aside, everything else retries",
        arguments: [
            (400, "rejected"), (413, "rejected"), (401, "unauthorized"), (201, "retry"), (200, "retry"),
            (302, "retry"), (403, "retry"), (404, "retry"), (500, "retry"), (503, "retry"),
        ])
    func outcomes(_ example: (status: Int, kind: String)) {
        // The body is an error, never a verified ack, whatever the status claims
        let outcome = UploadContract.outcome(
            status: example.status, body: Data(#"{"error":"x"}"#.utf8), ackKey: key, sessionID: session, seq: 3)
        let kind: String
        switch outcome {
        case .acknowledged: kind = "acknowledged"
        case .rejected: kind = "rejected"
        case .unauthorized: kind = "unauthorized"
        case .retry: kind = "retry"
        }
        #expect(kind == example.kind)
    }
}

struct PairingTests {
    private let key = Curve25519.KeyAgreement.PrivateKey().publicKey.rawRepresentation.base64EncodedString()
    private let token = String(repeating: "k", count: 32)

    @Test("a pairing keeps the token's bytes without surrounding whitespace, and the Access token is optional")
    func accepted() throws {
        let full = try Pairing(json: Data(
            #"{"url":"https://omi.example.com","public_key":"\#(key)","device_token":" \#(token)\n","access_client_id":"a","access_client_secret":"b"}"#.utf8))
        #expect(full.deviceToken == Data(token.utf8))
        #expect(full.accessClientID == "a" && full.accessClientSecret == "b")
        #expect(try Pairing(json: full.json()) == full)

        let lan = try Pairing(json: Data(
            #"{"url":"http://omi.example.home","public_key":"\#(key)","device_token":"\#(token)"}"#.utf8))
        #expect(lan.accessClientID == nil && lan.accessClientSecret == nil)
    }

    @Test(
        "a pairing the server could not use is refused",
        arguments: [
            ("{}", PairingError.notJSON),
            (#"{"url":"ftp://x","public_key":"K","device_token":"T"}"#, .badURL),
            (#"{"url":"https://x","public_key":"AAAA","device_token":"T"}"#, .badPublicKey),
            (#"{"url":"https://x","public_key":"K","device_token":"short"}"#, .shortToken),
            (#"{"url":"https://x","public_key":"K","device_token":"T","access_client_id":"a"}"#, .halfAccessToken),
        ])
    func refused(_ example: (json: String, error: PairingError)) {
        let json = example.json
            .replacingOccurrences(of: #""K""#, with: "\"\(key)\"")
            .replacingOccurrences(of: #""T""#, with: "\"\(token)\"")
        #expect(throws: example.error) { try Pairing(json: Data(json.utf8)) }
    }
}
