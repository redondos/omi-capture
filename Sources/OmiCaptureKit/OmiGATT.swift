import CoreBluetooth

/// The part of the Omi pendant's GATT layout that capture uses (consumer "CV1"), from the firmware's
/// `omi/firmware/omi/src/lib/core/transport.c`.
@MainActor
enum OmiGATT {
    static let audioService = omi("19B10000")
    static let audioData = omi("19B10001")
    static let audioCodec = omi("19B10002")

    /// Present from firmware 3.0.17.
    static let timeService = omi("19B10030")
    static let timeSet = omi("19B10031")
    static let timeRead = omi("19B10032")

    /// Audio recorded while nothing was connected (`storage.c`). Commands are written to
    /// `storageCommand`, and every answer is a notification on that same characteristic.
    static let storageService = CBUUID(string: "30295780-4301-EABD-2904-2849ADFEAE43")
    static let storageCommand = CBUUID(string: "30295781-4301-EABD-2904-2849ADFEAE43")

    static let deviceInformationService = CBUUID(string: "180A")
    static let firmwareRevision = CBUUID(string: "2A26")

    /// Standard Battery Service (`CONFIG_BT_BAS` in the CV1 firmware).
    static let batteryService = CBUUID(string: "180F")
    static let batteryLevel = CBUUID(string: "2A19")

    /// Settings service; only its charging status is used: one byte, 1 while on the charger, read and
    /// notify (`settings_charging_status_characteristic_uuid` in `transport.c`, tag `Omi_CV1_v3.0.19`).
    static let settingsService = omi("19B10010")
    static let chargingStatus = omi("19B10013")

    /// The button (`button.c`, tag `Omi_CV1_v3.0.19`): read and notify; see `PendantButton`.
    static let buttonService = CBUUID(string: "23BA7924-0000-1000-7450-346EAC492E92")
    static let buttonEvent = CBUUID(string: "23BA7925-0000-1000-7450-346EAC492E92")

    /// Values of the codec characteristic that mean Opus at 16 kHz: 20 in Omi's protocol documentation,
    /// 21 in the CV1 firmware (`CODEC_ID`).
    static let opusCodecs: Set<UInt8> = [20, 21]

    static let characteristics: [CBUUID: [CBUUID]] = [
        audioService: [audioData, audioCodec],
        timeService: [timeSet, timeRead],
        storageService: [storageCommand],
        deviceInformationService: [firmwareRevision],
        batteryService: [batteryLevel],
        settingsService: [chargingStatus],
        buttonService: [buttonEvent],
    ]

    private static func omi(_ short: String) -> CBUUID {
        CBUUID(string: "\(short)-E8F2-537E-4F6C-D104768A1214")
    }
}
