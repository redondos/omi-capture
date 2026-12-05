import CoreBluetooth
import Foundation

/// The Bluetooth side of capture: finds the pendant, keeps it connected, sets its clock and hands over
/// its audio notifications. Runs on the main queue.
@MainActor
final class PendantLink: NSObject {
    enum Event {
        case availability(BluetoothAvailability)
        case phase(LinkPhase)
        case discovered([DiscoveredPendant])
        /// iOS no longer knows the pendant it was asked to connect to; it has to be found by scanning.
        case pendantUnknown
        case firmware(String)
        /// The pendant's charge in percent.
        case battery(Int)
        /// Whether the pendant is on its charger.
        case charging(Bool)
        /// The owner tapped the pendant's button once.
        case tap
        case clock(ClockSync)
        case streamStarted(payloadCapacity: Int)
        case audio(Data)
        case streamEnded
        /// The pendant has the storage service, so `openStorage()` can succeed from now on.
        case storageFound
        /// Storage answers commands. `notificationLength` is the most that one answer carries.
        case storageOpened(notificationLength: Int)
        case storage(Data)
        case storageRefused(String)
    }

    var onEvent: (Event) -> Void = { _ in }

    private var central: CBCentralManager?
    private var peripheral: CBPeripheral?
    private var audioData: CBCharacteristic?
    private var timeRead: CBCharacteristic?
    private var storageCommand: CBCharacteristic?
    private var discovered: [UUID: DiscoveredPendant] = [:]
    private var isStreaming = false

    /// With a restore identifier, iOS keeps the connection and the pending connect request when it ends
    /// the app in the background, and launches the app again for the pendant's next event. It does not
    /// do this after the owner swipes the app away.
    func start() {
        #if os(iOS)
            let options: [String: Any] = [CBCentralManagerOptionRestoreIdentifierKey: "omi-capture-central"]
        #else
            let options: [String: Any] = [:]
        #endif
        central = CBCentralManager(delegate: self, queue: nil, options: options)
    }

    func scan() {
        guard let central, central.state == .poweredOn else { return }
        discovered = [:]
        onEvent(.discovered([]))
        central.scanForPeripherals(withServices: [OmiGATT.audioService])
        onEvent(.phase(.scanning))
    }

    func stopScan() {
        guard let central, central.state == .poweredOn, central.isScanning else { return }
        central.stopScan()
        onEvent(.phase(.idle))
    }

    func connect(to id: UUID) {
        guard let central, central.state == .poweredOn else { return }
        // A connection that iOS kept for this launch is used as it is.
        if let held = peripheral, held.identifier == id {
            switch held.state {
            case .connected:
                if audioData == nil, !isStreaming {
                    setUp(held)
                }
                return
            case .connecting:
                return onEvent(.phase(.connecting))
            default:
                break
            }
        }
        guard let known = central.retrievePeripherals(withIdentifiers: [id]).first else {
            return onEvent(.pendantUnknown)
        }
        if central.isScanning {
            central.stopScan()
        }
        release()
        peripheral = known
        known.delegate = self
        // No timeout: the request stays pending and iOS connects whenever the pendant is in range.
        central.connect(known)
        onEvent(.phase(.connecting))
    }

    func disconnect() {
        release()
        onEvent(.phase(.idle))
    }

    /// Asks the pendant's storage to answer commands. False when this connection has not found the
    /// storage service.
    func openStorage() -> Bool {
        guard let peripheral, let storageCommand else { return false }
        peripheral.setNotifyValue(true, for: storageCommand)
        return true
    }

    func sendStorage(_ command: Data) {
        guard let peripheral, let storageCommand else { return }
        peripheral.writeValue(command, for: storageCommand, type: .withResponse)
    }

    private func release() {
        guard let held = peripheral else { return }
        peripheral = nil
        endStream()
        central?.cancelPeripheralConnection(held)
    }

    private func setUp(_ peripheral: CBPeripheral) {
        onEvent(.phase(.preparing))
        onEvent(.clock(.pending))
        peripheral.discoverServices(Array(OmiGATT.characteristics.keys))
    }

    private func beginStream(_ peripheral: CBPeripheral) {
        isStreaming = true
        // The pendant fills a notification up to the ATT MTU, less the 3-byte ATT header and its own
        // 3-byte header. iOS reports the MTU less the ATT header.
        onEvent(.streamStarted(payloadCapacity: peripheral.maximumWriteValueLength(for: .withoutResponse) - 3))
        onEvent(.phase(.streaming))
    }

    /// Setup did not complete. Dropping the connection makes the reconnect that follows start over.
    private func restart(_ peripheral: CBPeripheral) {
        central?.cancelPeripheralConnection(peripheral)
    }

    private func endStream() {
        audioData = nil
        timeRead = nil
        storageCommand = nil
        guard isStreaming else { return }
        isStreaming = false
        onEvent(.streamEnded)
    }
}

extension PendantLink: @preconcurrency CBCentralManagerDelegate {
    /// Called before `centralManagerDidUpdateState` when iOS launched the app for the pendant. The
    /// engine's `connect` then takes the connection over instead of starting a new one.
    func centralManager(_ central: CBCentralManager, willRestoreState dict: [String: Any]) {
        let restored = dict[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral] ?? []
        guard let pendant = restored.first else { return }
        peripheral = pendant
        pendant.delegate = self
    }

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        let availability: BluetoothAvailability
        switch central.state {
        case .poweredOn: availability = .ready
        case .poweredOff: availability = .poweredOff
        case .unauthorized: availability = .unauthorized
        case .unsupported: availability = .unsupported
        case .unknown, .resetting: availability = .unknown
        @unknown default: availability = .unknown
        }
        if availability != .ready {
            // iOS reports no disconnect when Bluetooth goes away, and peripherals from before are void.
            endStream()
            peripheral = nil
            onEvent(.phase(.idle))
        }
        onEvent(.availability(availability))
    }

    func centralManager(
        _ central: CBCentralManager, didDiscover peripheral: CBPeripheral, advertisementData: [String: Any],
        rssi RSSI: NSNumber
    ) {
        let name = advertisementData[CBAdvertisementDataLocalNameKey] as? String ?? peripheral.name ?? "Omi"
        discovered[peripheral.identifier] = DiscoveredPendant(
            id: peripheral.identifier, name: name, rssi: RSSI.intValue)
        onEvent(.discovered(discovered.values.sorted { $0.rssi > $1.rssi }))
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        guard peripheral === self.peripheral else { return }
        setUp(peripheral)
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral, error: Error?) {
        guard peripheral === self.peripheral else { return }
        central.connect(peripheral)
    }

    func centralManager(
        _ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: Error?
    ) {
        guard peripheral === self.peripheral else { return }
        endStream()
        central.connect(peripheral)
        onEvent(.phase(.connecting))
    }
}

extension PendantLink: @preconcurrency CBPeripheralDelegate {
    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        guard peripheral === self.peripheral else { return }
        guard error == nil, let services = peripheral.services else { return restart(peripheral) }
        guard services.contains(where: { $0.uuid == OmiGATT.audioService }) else {
            return onEvent(.phase(.incompatible("no audio service")))
        }
        if !services.contains(where: { $0.uuid == OmiGATT.timeService }) {
            onEvent(.clock(.unavailable))
        }
        for service in services {
            peripheral.discoverCharacteristics(OmiGATT.characteristics[service.uuid], for: service)
        }
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        guard peripheral === self.peripheral else { return }
        guard error == nil, let characteristics = service.characteristics else { return restart(peripheral) }
        func find(_ uuid: CBUUID) -> CBCharacteristic? {
            characteristics.first { $0.uuid == uuid }
        }

        switch service.uuid {
        case OmiGATT.audioService:
            guard let codec = find(OmiGATT.audioCodec), let data = find(OmiGATT.audioData) else {
                return onEvent(.phase(.incompatible("audio characteristics missing")))
            }
            audioData = data
            // Subscribing waits for the codec, so that only audio known to be Opus is recorded.
            peripheral.readValue(for: codec)
        case OmiGATT.timeService:
            guard let timeSet = find(OmiGATT.timeSet) else { return onEvent(.clock(.unavailable)) }
            guard let now = PendantClock.encode(Date()) else {
                return onEvent(.clock(.failed("the phone's clock is out of range")))
            }
            timeRead = find(OmiGATT.timeRead)
            peripheral.writeValue(now, for: timeSet, type: .withResponse)
        case OmiGATT.deviceInformationService:
            if let firmware = find(OmiGATT.firmwareRevision) {
                peripheral.readValue(for: firmware)
            }
        case OmiGATT.batteryService:
            if let level = find(OmiGATT.batteryLevel) {
                peripheral.readValue(for: level)
                if level.properties.contains(.notify) {
                    peripheral.setNotifyValue(true, for: level)
                }
            }
        case OmiGATT.settingsService:
            if let status = find(OmiGATT.chargingStatus) {
                peripheral.readValue(for: status)
                if status.properties.contains(.notify) {
                    peripheral.setNotifyValue(true, for: status)
                }
            }
        case OmiGATT.buttonService:
            // Notify only: a read returns the last event again, which would repeat an old tap.
            if let button = find(OmiGATT.buttonEvent), button.properties.contains(.notify) {
                peripheral.setNotifyValue(true, for: button)
            }
        case OmiGATT.storageService:
            storageCommand = find(OmiGATT.storageCommand)
            if storageCommand != nil {
                onEvent(.storageFound)
            }
        default:
            break
        }
    }

    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: Error?) {
        guard peripheral === self.peripheral else { return }
        if characteristic.uuid == OmiGATT.storageCommand, let error {
            return onEvent(.storageRefused(error.localizedDescription))
        }
        guard characteristic.uuid == OmiGATT.timeSet else { return }
        if let error {
            return onEvent(.clock(.failed(error.localizedDescription)))
        }
        // The pendant accepted the time. Reading it back shows what its clock now holds.
        if let timeRead {
            peripheral.readValue(for: timeRead)
        } else {
            onEvent(.clock(.set(deviceOffset: nil)))
        }
    }

    func peripheral(
        _ peripheral: CBPeripheral, didUpdateNotificationStateFor characteristic: CBCharacteristic, error: Error?
    ) {
        guard peripheral === self.peripheral else { return }
        if characteristic.uuid == OmiGATT.storageCommand {
            // Capture does not depend on the pendant's storage, so a refusal here does not restart it.
            guard error == nil, characteristic.isNotifying else {
                return onEvent(.storageRefused(error?.localizedDescription ?? "the pendant closed its storage"))
            }
            return onEvent(
                .storageOpened(notificationLength: peripheral.maximumWriteValueLength(for: .withoutResponse)))
        }
        guard characteristic.uuid == OmiGATT.audioData else { return }
        guard error == nil, characteristic.isNotifying else { return restart(peripheral) }
        beginStream(peripheral)
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic, error: Error?) {
        guard peripheral === self.peripheral else { return }
        switch characteristic.uuid {
        case OmiGATT.audioData:
            if isStreaming, error == nil, let notification = characteristic.value {
                onEvent(.audio(notification))
            }
        case OmiGATT.storageCommand:
            if error == nil, let notification = characteristic.value {
                onEvent(.storage(notification))
            }
        case OmiGATT.audioCodec:
            guard error == nil, let codec = characteristic.value?.first else { return restart(peripheral) }
            guard OmiGATT.opusCodecs.contains(codec), let audioData else {
                return onEvent(.phase(.incompatible("codec \(codec) is not Opus")))
            }
            // A restored connection can still be subscribed from before the app was ended.
            if audioData.isNotifying {
                beginStream(peripheral)
            } else {
                peripheral.setNotifyValue(true, for: audioData)
            }
        case OmiGATT.firmwareRevision:
            if let value = characteristic.value, let revision = String(data: value, encoding: .utf8) {
                onEvent(.firmware(revision))
            }
        case OmiGATT.batteryLevel:
            if error == nil, let percent = PendantBattery.level(characteristic.value) {
                onEvent(.battery(percent))
            }
        case OmiGATT.chargingStatus:
            if error == nil, let charging = PendantBattery.charging(characteristic.value) {
                onEvent(.charging(charging))
            }
        case OmiGATT.buttonEvent:
            if error == nil, PendantButton.isSingleTap(characteristic.value) {
                onEvent(.tap)
            }
        case OmiGATT.timeRead:
            let pendantTime = error == nil ? characteristic.value.flatMap(PendantClock.decode) : nil
            onEvent(.clock(.set(deviceOffset: pendantTime?.timeIntervalSinceNow)))
        default:
            break
        }
    }
}
