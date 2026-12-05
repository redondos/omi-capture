import CryptoKit
import Foundation
import Security

/// What the phone needs to upload to the owner's ingest service (the deployment repo's `docs/services/omi.md`,
/// "Owner setup", step 3). The owner pastes it as one JSON object:
///
/// `{"url": "https://omi.example.com", "public_key": "<base64>", "device_token": "<token>",
///   "access_client_id": "<id>", "access_client_secret": "<secret>"}`
///
/// The two Cloudflare Access fields go together and may be left out for the LAN address.
public struct Pairing: Equatable, Sendable {
    public let serverURL: URL
    public let publicKey: Data
    /// The HPKE pre-shared key. It never travels in a request.
    public let deviceToken: Data
    public let accessClientID: String?
    public let accessClientSecret: String?

    /// The ingest service refuses to start with a shorter token (`Config` in its `ingest.py`).
    static let minimumTokenLength = 32

    public init(json: Data) throws {
        guard let fields = try? JSONDecoder().decode(Fields.self, from: json) else {
            throw PairingError.notJSON
        }
        guard let url = URL(string: fields.url.trimmingCharacters(in: .whitespacesAndNewlines)),
            url.scheme == "https" || url.scheme == "http", url.host() != nil
        else { throw PairingError.badURL }
        guard let key = Data(base64Encoded: fields.public_key.trimmingCharacters(in: .whitespacesAndNewlines)),
            (try? Curve25519.KeyAgreement.PublicKey(rawRepresentation: key)) != nil
        else { throw PairingError.badPublicKey }
        // The server strips whitespace around the token it reads from its secret.
        let token = Data(fields.device_token.trimmingCharacters(in: .whitespacesAndNewlines).utf8)
        guard token.count >= Self.minimumTokenLength else { throw PairingError.shortToken }
        let id = fields.access_client_id?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let secret = fields.access_client_secret?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        guard (id == nil) == (secret == nil) else { throw PairingError.halfAccessToken }

        serverURL = url
        publicKey = key
        deviceToken = token
        accessClientID = id
        accessClientSecret = secret
    }

    var recipientKey: Curve25519.KeyAgreement.PublicKey {
        // Checked in `init`.
        try! Curve25519.KeyAgreement.PublicKey(rawRepresentation: publicKey)
    }

    func json() -> Data {
        let fields = Fields(
            url: serverURL.absoluteString, public_key: publicKey.base64EncodedString(),
            device_token: String(decoding: deviceToken, as: UTF8.self),
            access_client_id: accessClientID, access_client_secret: accessClientSecret)
        return try! JSONEncoder().encode(fields)
    }

    private struct Fields: Codable {
        let url: String
        let public_key: String
        let device_token: String
        let access_client_id: String?
        let access_client_secret: String?
    }
}

public enum PairingError: LocalizedError, Equatable {
    case notJSON
    case badURL
    case badPublicKey
    case shortToken
    case halfAccessToken

    public var errorDescription: String? {
        switch self {
        case .notJSON: "Not a pairing: expected one JSON object with url, public_key and device_token"
        case .badURL: "The url must be an http or https address"
        case .badPublicKey: "public_key must be the server's 32-byte key in base64"
        case .shortToken: "device_token is shorter than 32 characters"
        case .halfAccessToken: "access_client_id and access_client_secret go together"
        }
    }
}

public protocol PairingStore: Sendable {
    func load() throws -> Pairing?
    func save(_ pairing: Pairing) throws
    func remove() throws
}

/// The pairing lives in the Keychain, readable after the first unlock so that uploads go on while
/// the phone is locked, and never synced or backed up to another device.
public struct KeychainPairingStore: PairingStore {
    public init() {}

    private var query: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            // Derived from the app's bundle id (set in App/Local.xcconfig), so an installed build keeps
            // finding the Keychain item it stored before.
            kSecAttrService as String: (Bundle.main.bundleIdentifier ?? "omi-capture") + ".pairing",
            kSecAttrAccount as String: "ingest",
        ]
    }

    public func load() throws -> Pairing? {
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &item)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = item as? Data else { throw KeychainError(status: status) }
        return try Pairing(json: data)
    }

    public func save(_ pairing: Pairing) throws {
        try remove()
        var item = query
        item[kSecValueData as String] = pairing.json()
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(item as CFDictionary, nil)
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    public func remove() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw KeychainError(status: status) }
    }
}

struct KeychainError: LocalizedError {
    let status: OSStatus

    var errorDescription: String? {
        "Keychain error \(status): \(SecCopyErrorMessageString(status, nil) as String? ?? "unknown")"
    }
}

extension String {
    fileprivate var nilIfEmpty: String? { isEmpty ? nil : self }
}
