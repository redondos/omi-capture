import Foundation
import Observation

/// Capture as the app sees it: choose a pendant once, and from then on its live audio goes to the
/// journal whenever it is connected.
@MainActor
@Observable
public final class CaptureEngine {
    /// Capture is held while the phone has less free space than this.
    public static let freeSpaceFloor = ChunkJournal.freeSpaceFloor

    public private(set) var bluetooth = BluetoothAvailability.unknown
    public private(set) var phase = LinkPhase.idle
    public private(set) var discovered: [DiscoveredPendant] = []
    public private(set) var pendant: UUID?
    public private(set) var firmware: String?
    /// The pendant's charge in percent while it is connected.
    public private(set) var battery: Int?
    /// Whether the connected pendant is on its charger; nil until it says. While true, `battery` is not
    /// a live reading (see `PendantBattery.charging`).
    public private(set) var charging: Bool?
    public private(set) var clock: ClockSync?
    /// When the owner last tapped the pendant to bookmark a moment.
    public private(set) var lastBookmark: Date?
    /// The live session in progress, or the last one.
    public private(set) var session: SessionCounters?
    public private(set) var journal = JournalUsage()
    public private(set) var phoneFreeBytes: Int64?
    public private(set) var hold: CaptureHold?
    public private(set) var offline = OfflineStatus()
    public private(set) var upload = UploadStatus()
    public private(set) var interruption: Interruption?

    private static let pendantKey = "pendant"
    private static let firstRetry: Double = 30
    private static let lastRetry: Double = 900
    private static let idleRecheck: Double = 60
    /// The server alerts after 30 min without a heartbeat from a phone that said it was capturing.
    private static let heartbeatInterval: TimeInterval = 300

    private let link = PendantLink()
    private let chunks: ChunkJournal
    private let deviceID: String
    private let drain: OfflineDrain
    private let uploader: Uploader
    private let pairingStore: PairingStore
    private let marker = CaptureMarker(defaults: .standard)
    @ObservationIgnored private var uploadLoop: Task<Void, Never>?
    @ObservationIgnored private var uploadPause: Task<Void, Never>?
    @ObservationIgnored private var lastBeat: (at: Date, capturing: Bool)?
    @ObservationIgnored private var live: LiveSession?
    /// Taps waiting for live audio to carry them (see `LiveSession.pendingBookmarks`).
    @ObservationIgnored private var pendingBookmarks: [Date] = []
    @ObservationIgnored private var ticker: Task<Void, Error>?
    /// Whether this connection's storage has been dealt with: opened, or found to run firmware whose
    /// storage commands the app does not know.
    @ObservationIgnored private var storageIsSettled = false

    /// - Parameter deviceID: the `device_id` this phone's chunks are filed under by the ingest service.
    public convenience init(
        journalDirectory: URL, deviceID: String, pairingStore: PairingStore = KeychainPairingStore()
    ) throws {
        #if os(iOS)
            let transport = BackgroundTransport(bodies: journalDirectory.appending(path: "outbox"))
        #else
            let transport = URLSessionTransport()
        #endif
        try self.init(
            journalDirectory: journalDirectory, deviceID: deviceID, pairingStore: pairingStore, transport: transport)
        #if os(iOS)
            background = transport
            transport.onOrphan { [weak self] tag, reply in
                Task { @MainActor in self?.adopt(tag: tag, reply: reply) }
            }
        #endif
    }

    #if os(iOS)
        @ObservationIgnored private var background: BackgroundTransport?

        /// iOS launched the app with answers to uploads; `done` tells it they are handled.
        public func backgroundUploadsDelivered(_ done: @escaping @MainActor () -> Void) {
            guard let background else { return done() }
            background.whenEventsFinish(done)
        }
    #endif

    private func adopt(tag: String, reply: Result<(status: Int, body: Data), Error>) {
        uploader.adopt(tag: tag, reply: reply)
        upload = uploader.status
        refreshJournal()
    }

    init(journalDirectory: URL, deviceID: String, pairingStore: PairingStore, transport: ChunkTransport) throws {
        chunks = try ChunkJournal(directory: journalDirectory)
        uploader = Uploader(journal: chunks, transport: transport)
        self.pairingStore = pairingStore
        uploader.pairing = try pairingStore.load()
        upload = uploader.status
        drain = try OfflineDrain(
            spools: OfflineSpool(directory: journalDirectory.appending(path: "offline")), journal: chunks,
            deviceID: deviceID)
        self.deviceID = deviceID
        pendant = UserDefaults.standard.string(forKey: Self.pendantKey).flatMap(UUID.init(uuidString:))
        journal = try chunks.usage()
        offline = drain.status
        interruption = marker.lastAlive.map { Interruption(since: $0) }
    }

    public func dismissInterruption() {
        interruption = nil
    }

    public func start() {
        link.onEvent = { [weak self] event in self?.handle(event) }
        checkRoom()
        link.start()
        runUploads()
        beat()
    }

    /// Sends a heartbeat now: at launch, when capture starts or stops, and every 5 min while it runs.
    private func beat() {
        let capturing = live != nil
        // Launch, coming to the front and capture starting often fall in the same moment.
        if let lastBeat, lastBeat.capturing == capturing, Date().timeIntervalSince(lastBeat.at) < 60 { return }
        lastBeat = (Date(), capturing)
        let usage = journal
        let battery = battery
        let charging = charging
        Task { [weak self] in
            guard let self else { return }
            await self.uploader.heartbeat(
                capturing: capturing, battery: battery, charging: charging, journal: usage, deviceID: self.deviceID)
            self.upload = self.uploader.status
        }
    }

    /// Checks and stores a pairing pasted by the owner, then starts uploading with it.
    public func pair(json: Data) throws {
        let pairing = try Pairing(json: json)
        try pairingStore.save(pairing)
        stopUploads()
        uploader.pairing = pairing
        upload = uploader.status
        runUploads()
        beat()
    }

    public func unpair() throws {
        try pairingStore.remove()
        stopUploads()
        uploader.pairing = nil
        upload = uploader.status
    }

    public func scan() {
        link.scan()
    }

    public func stopScan() {
        link.stopScan()
    }

    public func choose(_ id: UUID) {
        pendant = id
        UserDefaults.standard.set(id.uuidString, forKey: Self.pendantKey)
        discovered = []
        connect()
    }

    public func forget() {
        setPendantUnknown()
        link.disconnect()
        firmware = nil
        battery = nil
        charging = nil
        clock = nil
        session = nil
        hold = nil
    }

    public func resume() {
        hold = nil
        connect()
    }

    /// Call when the app comes to the front. Nothing wakes the app while capture is held for lack of
    /// room, so this is when it finds out that there is room again.
    public func foregrounded() {
        if hold == .lowStorage {
            connect()
        }
        kickUploads()
        beat()
    }

    /// One chunk at a time. After a failure the wait doubles from 30 s up to 15 min; a new chunk or
    /// bringing the app to the front cuts the wait short.
    private func runUploads() {
        guard uploadLoop == nil, uploader.pairing != nil else { return }
        uploadLoop = Task { [weak self] in
            var retry = Self.firstRetry
            while !Task.isCancelled {
                guard let self else { return }
                let step = await self.uploader.step()
                self.upload = self.uploader.status
                switch step {
                case .sent:
                    retry = Self.firstRetry
                    self.refreshJournal()
                case .idle:
                    retry = Self.firstRetry
                    await self.pause(seconds: Self.idleRecheck)
                case .wait:
                    await self.pause(seconds: retry)
                    retry = min(retry * 2, Self.lastRetry)
                case .stop:
                    self.uploadLoop = nil
                    return
                }
            }
        }
    }

    private func stopUploads() {
        uploadLoop?.cancel()
        uploadLoop = nil
        uploadPause?.cancel()
    }

    private func kickUploads() {
        if let uploadPause {
            uploadPause.cancel()
        } else {
            runUploads()
        }
    }

    private func pause(seconds: Double) async {
        guard !Task.isCancelled else { return }
        let sleep = Task { _ = try? await Task.sleep(for: .seconds(seconds)) }
        uploadPause = sleep
        await sleep.value
        uploadPause = nil
    }

    private func refreshJournal() {
        do {
            journal = try chunks.usage()
        } catch {
            fail(error)
        }
    }

    private func connect() {
        guard bluetooth == .ready, let pendant else { return }
        if case .fault = hold { return }
        guard checkRoom() else { return }
        link.connect(to: pendant)
    }

    /// Measures the phone's free space and holds or releases capture by it. Returns whether capture
    /// may run.
    @discardableResult
    private func checkRoom() -> Bool {
        do {
            let free = try chunks.freeBytes()
            phoneFreeBytes = free
            let hasRoom = ChunkJournal.hasRoom(freeBytes: free, afterRunningLow: hold == .lowStorage)
            hold = hasRoom ? nil : .lowStorage
            return hasRoom
        } catch {
            fail(error)
            return false
        }
    }

    private func setPendantUnknown() {
        pendant = nil
        UserDefaults.standard.removeObject(forKey: Self.pendantKey)
    }

    private func handle(_ event: PendantLink.Event) {
        switch event {
        case .availability(let availability):
            bluetooth = availability
            connect()
        case .phase(let phase):
            self.phase = phase
            openStorageIfReady()
        case .discovered(let pendants):
            discovered = pendants
        case .pendantUnknown:
            setPendantUnknown()
        case .firmware(let revision):
            firmware = revision
            openStorageIfReady()
        case .battery(let percent):
            battery = percent
        case .charging(let onCharger):
            charging = onCharger
        case .tap:
            let at = Date() - PendantButton.reportDelay
            lastBookmark = at
            if live != nil {
                write { try $0.bookmark(at: at) }
            } else {
                pendingBookmarks.append(at)
            }
        case .clock(let sync):
            clock = sync
        case .streamStarted(let payloadCapacity):
            live = LiveSession(
                journal: chunks, deviceID: deviceID, payloadCapacity: payloadCapacity,
                pendingBookmarks: pendingBookmarks)
            pendingBookmarks = []
            session = live?.counters
            marker.alive(at: Date())
            if interruption != nil, interruption?.resumed == nil {
                interruption?.resumed = Date()
            }
            beat()
            ticker = Task { [weak self] in
                while true {
                    try await Task.sleep(for: .seconds(1))
                    guard let self else { return }
                    self.tick()
                }
            }
        case .audio(let notification):
            write { try $0.receive(notification, at: Date()) }
        case .streamEnded:
            write { try $0.finish() }
            publish()
            endSession()
            battery = nil
            charging = nil
            beat()
            storageIsSettled = false
            drainStep {
                try drain.linkLost()
                return nil
            }
            publishOffline()
        case .storageFound:
            openStorageIfReady()
        case .storageOpened(let notificationLength):
            drainStep { drain.begin(firmware: firmware ?? "", notificationLength: notificationLength) }
        case .storage(let notification):
            drainStep { try drain.receive(notification, now: Date()) }
        case .storageRefused(let reason):
            drainStep {
                try drain.refused(reason)
                return nil
            }
        }
    }

    /// Runs once a second while audio is live. Publishing at the rate of the audio itself, 50 times a
    /// second, would redraw the screen that often.
    private func tick() {
        marker.alive(at: Date())
        if let lastBeat, Date().timeIntervalSince(lastBeat.at) >= Self.heartbeatInterval {
            beat()
        }
        write { try $0.sealIfIdle(at: Date()) }
        drainStep { drain.tick(now: Date()) }
        let sealedChunk = publish()
        let receivedStoredAudio = publishOffline()
        // Letting go of the pendant makes it keep its audio in its own storage until there is room.
        if sealedChunk || receivedStoredAudio, !checkRoom() {
            link.disconnect()
        }
    }

    /// Storage is opened once live audio flows: until then a connected pendant throws away what it
    /// hears (`pusher` in the firmware's `transport.c`), and a transfer can take minutes.
    private func openStorageIfReady() {
        guard !storageIsSettled, phase == .streaming, let firmware else { return }
        if StorageProtocol.firmware.contains(firmware) {
            storageIsSettled = link.openStorage()
        } else {
            storageIsSettled = true
            drainStep { drain.begin(firmware: firmware, notificationLength: 0) }
            publishOffline()
        }
    }

    private func drainStep(_ step: () throws -> StorageProtocol.Command?) {
        do {
            if let command = try step() {
                link.sendStorage(command.bytes)
            }
        } catch {
            fail(error)
        }
    }

    /// Shows how far the pendant's stored audio has come. Returns whether more of it has arrived since
    /// the last time. Like `publish`, this runs once a second and not once per notification.
    @discardableResult
    private func publishOffline() -> Bool {
        let shown = offline
        guard drain.status != shown else { return false }
        offline = drain.status
        if offline.copiedFiles != shown.copiedFiles {
            refreshJournal()
            kickUploads()
        }
        return offline.receivedBytes != shown.receivedBytes
    }

    /// Shows the session's counters. Returns whether a chunk was sealed since the last time.
    @discardableResult
    private func publish() -> Bool {
        guard let live else { return false }
        let sealedBefore = session?.sealedChunks
        session = live.counters
        guard live.counters.sealedChunks != sealedBefore else { return false }
        refreshJournal()
        kickUploads()
        return true
    }

    private func write(_ step: (LiveSession) throws -> Void) {
        guard let live else { return }
        do {
            try step(live)
        } catch {
            fail(error)
        }
    }

    /// The journal cannot be written. Letting go of the pendant makes it keep its audio in its own
    /// storage; staying subscribed would take audio that the phone then drops.
    private func fail(_ error: Error) {
        hold = .fault(error.localizedDescription)
        endSession()
        link.disconnect()
    }

    private func endSession() {
        marker.stopped()
        ticker?.cancel()
        ticker = nil
        pendingBookmarks += live?.pendingBookmarks ?? []
        live = nil
    }
}
