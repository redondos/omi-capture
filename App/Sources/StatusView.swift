import OmiCaptureKit
import SwiftUI

struct StatusView: View {
    let engine: CaptureEngine
    @State private var pairing = false
    @State private var unpairError: String?
    // Both actions sit in a scrolling list and are easy to hit by mistake, so each asks first.
    @State private var confirmingForget = false
    @State private var confirmingUnpair = false

    var body: some View {
        NavigationStack {
            List {
                if let interruption = engine.interruption {
                    Section("Capture was interrupted") {
                        Text(text(for: interruption))
                        Button("Dismiss") { engine.dismissInterruption() }
                    }
                }

                if let hold = engine.hold {
                    Section("Capture paused") {
                        Text(text(for: hold))
                        Button("Try again") { engine.resume() }
                    }
                }

                Section {
                    LabeledContent("Status", value: status)
                    if let firmware = engine.firmware {
                        LabeledContent("Firmware", value: firmware)
                    }
                    // On the charger the pendant's level is frozen (firmware 3.0.19), so it is not shown.
                    if engine.charging == true {
                        LabeledContent("Battery", value: "Charging")
                    } else if let battery = engine.battery {
                        LabeledContent("Battery", value: "\(battery)%")
                    }
                    if let clock = engine.clock {
                        LabeledContent("Clock", value: text(for: clock))
                    }
                    if let bookmark = engine.lastBookmark {
                        LabeledContent("Last bookmark", value: bookmark.formatted(date: .omitted, time: .standard))
                    }
                    if engine.pendant != nil {
                        Button("Forget this pendant", role: .destructive) { confirmingForget = true }
                            .confirmationDialog("Forget this pendant?", isPresented: $confirmingForget, titleVisibility: .visible) {
                                Button("Forget Pendant", role: .destructive) { engine.forget() }
                            } message: {
                                Text("Capture stops until you scan and choose a pendant again. Audio already on the phone stays and keeps uploading.")
                            }
                    }
                } footer: {
                    if engine.pendant != nil {
                        Text("Tap the pendant once to bookmark a moment in the transcript. Leave Omi Capture in the app switcher. Swiping it away stops capture until you open it again.")
                    }
                }

                if engine.pendant == nil, engine.bluetooth == .ready {
                    Section("Find a pendant") {
                        if engine.phase == .scanning {
                            Button("Stop scanning") { engine.stopScan() }
                        } else {
                            Button("Scan") { engine.scan() }
                        }
                        ForEach(engine.discovered) { pendant in
                            Button {
                                engine.choose(pendant.id)
                            } label: {
                                LabeledContent(pendant.name, value: "\(pendant.rssi) dBm")
                            }
                        }
                    }
                }

                if let session = engine.session {
                    Section("Live audio") {
                        LabeledContent(
                            "Recorded",
                            value: Duration.seconds(session.audioSeconds).formatted(.time(pattern: .hourMinuteSecond)))
                        LabeledContent("Packets", value: session.packets.formatted())
                        LabeledContent("Lost notifications", value: session.lostNotifications.formatted())
                        LabeledContent("Malformed packets", value: session.malformedPackets.formatted())
                        LabeledContent("Chunks sealed", value: session.sealedChunks.formatted())
                    }
                }

                if showsOffline {
                    Section("Pendant storage") {
                        if let state = text(for: engine.offline.state) {
                            LabeledContent("Status", value: state)
                        }
                        if engine.offline.filesWaiting > 0 {
                            LabeledContent(
                                "Waiting",
                                value: recordings(engine.offline.filesWaiting)
                                    + ", " + Int64(engine.offline.bytesWaiting).formatted(.byteCount(style: .file)))
                        }
                        if engine.offline.receivedBytes > 0 {
                            LabeledContent(
                                "Received",
                                value: Int64(engine.offline.receivedBytes).formatted(.byteCount(style: .file)))
                        }
                        LabeledContent(
                            "Copied to the journal",
                            value: recordings(engine.offline.copiedFiles) + ", "
                                + Duration.seconds(engine.offline.copiedSeconds).formatted(.time(pattern: .hourMinuteSecond)))
                        if engine.offline.untimedFiles > 0 {
                            LabeledContent("Without a time, left there", value: engine.offline.untimedFiles.formatted())
                        }
                        if engine.offline.incompleteFiles > 0 {
                            LabeledContent("Arrived incomplete", value: recordings(engine.offline.incompleteFiles))
                        }
                        if engine.offline.malformedPackets > 0 {
                            LabeledContent("Malformed packets", value: engine.offline.malformedPackets.formatted())
                        }
                        if let problem = engine.offline.problem {
                            Text(problem)
                        }
                    }
                }

                Section("Upload") {
                    LabeledContent("Status", value: text(for: engine.upload.state))
                    if let server = engine.upload.server {
                        LabeledContent("Server", value: server)
                    }
                    if engine.upload.uploaded > 0 {
                        LabeledContent("Uploaded since launch", value: engine.upload.uploaded.formatted())
                    }
                    if let last = engine.upload.lastUpload {
                        LabeledContent("Last upload", value: last.formatted(date: .omitted, time: .standard))
                    }
                    if engine.upload.setAside > 0 {
                        LabeledContent("Refused, kept on the phone", value: engine.upload.setAside.formatted())
                    }
                    if let rejection = engine.upload.lastRejection {
                        Text(rejection)
                    }
                    if let beat = engine.upload.lastHeartbeat {
                        LabeledContent("Last heartbeat", value: beat.formatted(date: .omitted, time: .standard))
                    }
                    if let problem = engine.upload.heartbeatProblem {
                        LabeledContent("Heartbeat", value: problem)
                    }
                    Button(engine.upload.server == nil ? "Pair with the server" : "Pair again") { pairing = true }
                    if engine.upload.server != nil {
                        Button("Remove pairing", role: .destructive) { confirmingUnpair = true }
                            .confirmationDialog("Remove the pairing?", isPresented: $confirmingUnpair, titleVisibility: .visible) {
                                Button("Remove Pairing", role: .destructive) {
                                    do {
                                        try engine.unpair()
                                    } catch {
                                        unpairError = error.localizedDescription
                                    }
                                }
                            } message: {
                                Text("Uploads stop until you paste the pairing again. Recordings stay on the phone and upload once it is paired.")
                            }
                    }
                    if let unpairError {
                        Text(unpairError)
                    }
                }

                Section("Journal") {
                    LabeledContent("Chunks waiting", value: engine.journal.chunks.formatted())
                    LabeledContent("Size", value: Int64(engine.journal.bytes).formatted(.byteCount(style: .file)))
                    if let free = engine.phoneFreeBytes {
                        LabeledContent("Free on phone", value: free.formatted(.byteCount(style: .file)))
                    }
                }
            }
            .navigationTitle("Omi Capture")
            .sheet(isPresented: $pairing) {
                PairingView(engine: engine)
            }
        }
    }

    private func text(for interruption: Interruption) -> String {
        let since = interruption.since.formatted(date: .abbreviated, time: .shortened)
        if let resumed = interruption.resumed {
            return "Nothing was captured from \(since) to \(resumed.formatted(date: .omitted, time: .shortened)) because the app was not running."
        }
        return "Capture stopped at \(since) because the app was closed, crashed, or was ended by iOS. It starts again once the pendant connects."
    }

    private func text(for state: UploadStatus.State) -> String {
        switch state {
        case .notPaired: "Not paired"
        case .idle: "Up to date"
        case .sending: "Sending"
        case .waiting(let reason): "Will retry: \(reason)"
        case .refused(let reason): reason
        }
    }

    private var status: String {
        switch engine.bluetooth {
        case .unknown: return "Starting Bluetooth"
        case .poweredOff: return "Bluetooth is off"
        case .unauthorized: return "Bluetooth access is not allowed"
        case .unsupported: return "This device has no Bluetooth"
        case .ready: break
        }
        switch engine.phase {
        case .idle: return engine.pendant == nil ? "No pendant chosen" : "Not connected"
        case .scanning: return "Scanning"
        case .connecting: return "Waiting for the pendant"
        case .preparing: return "Connected, preparing"
        case .streaming: return "Capturing"
        case .incompatible(let reason): return "Cannot capture: \(reason)"
        }
    }

    private var showsOffline: Bool {
        let offline = engine.offline
        return offline.state != .idle || offline.copiedFiles > 0 || offline.untimedFiles > 0 || offline.problem != nil
    }

    private func recordings(_ count: Int) -> String {
        count == 1 ? "1 recording" : "\(count.formatted()) recordings"
    }

    private func text(for state: OfflineStatus.State) -> String? {
        switch state {
        case .idle: nil
        case .unsupported: "Not read: the app does not know this firmware's storage"
        case .checking: "Checking"
        case .copying: "Copying"
        case .upToDate: "Nothing left to copy"
        }
    }

    private func text(for hold: CaptureHold) -> String {
        switch hold {
        case .lowStorage:
            let floor = CaptureEngine.freeSpaceFloor.formatted(.byteCount(style: .file))
            return "The phone has less than \(floor) free. Capture starts again when there is room."
        case .fault(let reason):
            return reason
        }
    }

    private func text(for clock: ClockSync) -> String {
        switch clock {
        case .pending: "Setting"
        case .unavailable: "Not supported by this firmware"
        case .failed(let reason): "Failed: \(reason)"
        case .set(let offset?): "Set (pendant \(String(format: "%+.0f", offset)) s against the phone)"
        case .set(nil): "Set"
        }
    }
}
