import Foundation

/// Sends one HTTP request. A protocol so that tests can stand in for the server. `tag` names the
/// request's ack key in `PendingAcks`, for an answer that arrives after the app was ended.
protocol ChunkTransport: Sendable {
    func post(_ request: URLRequest, body: Data, tag: String) async throws -> (status: Int, body: Data)
}

/// The transport for the tests on macOS and for the end-to-end check. It does not follow redirects: Cloudflare Access answers a request without a
/// valid service token with a redirect to its login page, and following it would turn a refusal
/// into a `200` with HTML.
final class URLSessionTransport: NSObject, ChunkTransport, URLSessionTaskDelegate {
    private let session: URLSession

    override init() {
        let configuration = URLSessionConfiguration.default
        configuration.timeoutIntervalForRequest = 60
        configuration.waitsForConnectivity = false
        session = URLSession(configuration: configuration)
        super.init()
    }

    func post(_ request: URLRequest, body: Data, tag: String) async throws -> (status: Int, body: Data) {
        let (data, response) = try await session.upload(for: request, from: body, delegate: self)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        return (http.statusCode, data)
    }

    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest
    ) async -> URLRequest? {
        nil
    }
}

/// Uploads the journal's chunks one at a time, oldest first, and deletes a chunk only once the server
/// has acknowledged it with a verified ack.
@MainActor
final class Uploader {
    enum Step: Equatable {
        case idle
        /// One chunk is dealt with (uploaded or set aside); go on with the next.
        case sent
        case wait
        /// Uploads cannot go on until the owner pairs the phone again.
        case stop
    }

    private(set) var status = UploadStatus()
    var pairing: Pairing? {
        didSet {
            status.server = pairing?.serverURL.host()
            status.state = pairing == nil ? .notPaired : .idle
        }
    }

    private let journal: ChunkJournal
    private let transport: ChunkTransport
    let acks: PendingAcks

    init(journal: ChunkJournal, transport: ChunkTransport) {
        self.journal = journal
        self.transport = transport
        acks = PendingAcks(directory: journal.directory.appending(path: "acks"))
        status.setAside = (try? journal.setAsideCount()) ?? 0
    }

    /// The answer to a request sent by an earlier run of the app, which iOS finished after that run
    /// ended. It is checked with the ack key kept for it, exactly as a direct answer would be.
    func adopt(tag: String, reply: Result<(status: Int, body: Data), Error>) {
        guard let record = acks.take(tag), case .success(let answer) = reply else { return }
        let chunk = journal.directory.appending(path: record.chunk)
        guard FileManager.default.fileExists(atPath: chunk.path) else { return }
        _ = settle(
            chunk,
            UploadContract.outcome(
                status: answer.status, body: answer.body, ackKey: record.ackKey, sessionID: record.sessionID,
                seq: record.seq))
    }

    func step() async -> Step {
        guard let pairing else {
            status.state = .notPaired
            return .stop
        }
        let chunk: URL
        let plaintext: Data
        do {
            guard let next = try journal.waitingChunks().first else {
                status.state = .idle
                return .idle
            }
            chunk = next
            plaintext = try Data(contentsOf: chunk)
        } catch {
            status.state = .waiting(error.localizedDescription)
            return .wait
        }

        guard let identity = ChunkFile.identity(of: plaintext),
            plaintext.count + UploadContract.sealingOverhead <= UploadContract.maxBody
        else {
            return setAside(chunk, because: "A chunk in the journal cannot be sent as it is")
        }

        let sealed: UploadContract.Sealed
        do {
            sealed = try UploadContract.seal(
                plaintext, to: pairing.recipientKey, deviceID: identity.deviceID, token: pairing.deviceToken)
        } catch {
            status.state = .waiting(error.localizedDescription)
            return .wait
        }

        let tag: String
        do {
            tag = try acks.save(chunk: chunk, identity: identity, ackKey: sealed.ackKey)
        } catch {
            status.state = .waiting(error.localizedDescription)
            return .wait
        }
        status.state = .sending
        let reply: (status: Int, body: Data)
        do {
            reply = try await transport.post(request(for: identity, pairing: pairing), body: sealed.body, tag: tag)
        } catch {
            acks.discard(tag)
            status.state = .waiting(error.localizedDescription)
            return .wait
        }
        acks.discard(tag)

        return settle(
            chunk,
            UploadContract.outcome(
                status: reply.status, body: reply.body, ackKey: sealed.ackKey, sessionID: identity.sessionID,
                seq: identity.seq))
    }

    private func settle(_ chunk: URL, _ outcome: UploadContract.Outcome) -> Step {
        switch outcome {
        case .acknowledged(let result):
            do {
                // An earlier run's request for the same chunk may have been answered first.
                if FileManager.default.fileExists(atPath: chunk.path) {
                    try journal.remove(chunk)
                }
            } catch {
                status.state = .waiting(error.localizedDescription)
                return .wait
            }
            status.uploaded += 1
            if result == .duplicate { status.duplicates += 1 }
            status.lastUpload = Date()
            status.state = .idle
            return .sent
        case .rejected(let reason):
            return setAside(chunk, because: reason)
        case .unauthorized:
            status.state = .refused("The server does not accept this phone's pairing. Pair again.")
            return .stop
        case .retry(let reason):
            status.state = .waiting(reason)
            return .wait
        }
    }

    /// Tells the server whether capture runs, so that it can raise an alert when a phone that was
    /// capturing falls silent. Best effort: nothing on the phone depends on the answer.
    func heartbeat(
        capturing: Bool, battery: Int? = nil, charging: Bool? = nil, journal usage: JournalUsage, deviceID: String,
        now: Date = Date()
    ) async {
        guard let pairing else { return }
        let report = UploadContract.Heartbeat.Report(
            sent_at: now.timeIntervalSince1970, capturing: capturing, journal_chunks: usage.chunks,
            journal_bytes: usage.bytes, battery: battery, charging: charging)
        do {
            let body = try UploadContract.Heartbeat.seal(
                report, to: pairing.recipientKey, deviceID: deviceID, token: pairing.deviceToken)
            let reply = try await transport.post(
                request(path: UploadContract.Heartbeat.path, deviceID: deviceID, pairing: pairing), body: body,
                tag: UUID().uuidString)
            if reply.status == 204 {
                status.lastHeartbeat = now
                status.heartbeatProblem = nil
            } else {
                status.heartbeatProblem = "The server answered the heartbeat with HTTP \(reply.status)"
            }
        } catch {
            status.heartbeatProblem = error.localizedDescription
        }
    }

    private func request(for identity: ChunkFile.Identity, pairing: Pairing) -> URLRequest {
        request(path: UploadContract.path, deviceID: identity.deviceID, pairing: pairing)
    }

    private func request(path: String, deviceID: String, pairing: Pairing) -> URLRequest {
        var request = URLRequest(url: pairing.serverURL.appending(path: path))
        request.httpMethod = "POST"
        request.setValue(deviceID, forHTTPHeaderField: "Omi-Device")
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        if let id = pairing.accessClientID, let secret = pairing.accessClientSecret {
            request.setValue(id, forHTTPHeaderField: "CF-Access-Client-Id")
            request.setValue(secret, forHTTPHeaderField: "CF-Access-Client-Secret")
        }
        return request
    }

    private func setAside(_ chunk: URL, because reason: String) -> Step {
        do {
            try journal.setAside(chunk)
        } catch {
            status.state = .waiting(error.localizedDescription)
            return .wait
        }
        status.setAside += 1
        status.lastRejection = reason
        return .sent
    }
}
