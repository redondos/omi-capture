#if os(iOS)
    import Foundation

    /// Uploads through a background `URLSession`: iOS carries a request on while the app is suspended or
    /// after it has been ended, waits for a network, and launches the app again with the answer. An
    /// answer with no caller left waiting (the app was ended meanwhile) goes to the orphan handler with
    /// the request's tag, which finds its ack key in `PendingAcks`.
    ///
    /// Background sessions follow redirects without asking. That stays safe: a Cloudflare Access login
    /// page is not a verified ack, so the chunk is kept.
    final class BackgroundTransport: NSObject, ChunkTransport, URLSessionDataDelegate, @unchecked Sendable {
        typealias Reply = Result<(status: Int, body: Data), Error>

        /// Derived from the app's bundle id, so iOS hands a relaunched app the same background session.
        static let identifier = (Bundle.main.bundleIdentifier ?? "omi-capture") + ".upload"

        private let bodies: URL
        private let lock = NSLock()
        private var waiting: [Int: CheckedContinuation<(status: Int, body: Data), Error>] = [:]
        private var received: [Int: Data] = [:]
        private var orphanHandler: (@Sendable (String, Reply) -> Void)?
        private var parkedOrphans: [(String, Reply)] = []
        private var eventsFinished: (@MainActor () -> Void)?
        private var session: URLSession!

        /// - Parameter bodies: where sealed bodies wait for iOS to send them; background uploads need a file.
        init(bodies: URL) {
            self.bodies = bodies
            super.init()
            let configuration = URLSessionConfiguration.background(withIdentifier: Self.identifier)
            configuration.sessionSendsLaunchEvents = true
            configuration.isDiscretionary = false
            session = URLSession(configuration: configuration, delegate: self, delegateQueue: nil)
        }

        /// Sets where answers without a waiting caller go, handing over those that arrived before.
        func onOrphan(_ handler: @escaping @Sendable (String, Reply) -> Void) {
            let parked = lock.withLock {
                orphanHandler = handler
                defer { parkedOrphans = [] }
                return parkedOrphans
            }
            for (tag, reply) in parked { handler(tag, reply) }
        }

        /// iOS launched the app for this session's events and waits for `done` once they are handled.
        func whenEventsFinish(_ done: @escaping @MainActor () -> Void) {
            lock.withLock { eventsFinished = done }
        }

        func post(_ request: URLRequest, body: Data, tag: String) async throws -> (status: Int, body: Data) {
            try FileManager.default.createDirectory(at: bodies, withIntermediateDirectories: true)
            let file = bodies.appending(path: tag)
            try body.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            return try await withCheckedThrowingContinuation { continuation in
                let task = session.uploadTask(with: request, fromFile: file)
                task.taskDescription = tag
                lock.withLock { waiting[task.taskIdentifier] = continuation }
                task.resume()
            }
        }

        func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
            lock.withLock { received[dataTask.taskIdentifier, default: Data()].append(data) }
        }

        func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
            let tag = task.taskDescription ?? ""
            if UUID(uuidString: tag) != nil {
                try? FileManager.default.removeItem(at: bodies.appending(path: tag))
            }
            let (continuation, data, handler) = lock.withLock {
                (
                    waiting.removeValue(forKey: task.taskIdentifier),
                    received.removeValue(forKey: task.taskIdentifier) ?? Data(), orphanHandler
                )
            }
            let reply: Reply
            if let error {
                reply = .failure(error)
            } else if let http = task.response as? HTTPURLResponse {
                reply = .success((http.statusCode, data))
            } else {
                reply = .failure(URLError(.badServerResponse))
            }
            if let continuation {
                continuation.resume(with: reply)
            } else if let handler {
                handler(tag, reply)
            } else {
                lock.withLock { parkedOrphans.append((tag, reply)) }
            }
        }

        func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
            let done = lock.withLock {
                defer { eventsFinished = nil }
                return eventsFinished
            }
            guard let done else { return }
            Task { @MainActor in done() }
        }
    }
#endif
