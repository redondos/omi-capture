import Foundation

/// The pendant's charge, from the standard Battery Level characteristic (`2A19`): one byte, a
/// percentage. Firmware 3.0.19 notifies it every 5 s while connected (`broadcast_battery_level` in
/// `transport.c`).
enum PendantBattery {
    /// The percentage in `value`, or nil when it is not one.
    static func level(_ value: Data?) -> Int? {
        guard let value, value.count == 1, let percent = value.first, percent <= 100 else { return nil }
        return Int(percent)
    }

    /// Whether the pendant is on its charger, from the settings service's charging status: one byte,
    /// 1 or 0 (`notify_charging_status` in `transport.c`). While charging, firmware 3.0.19 stops updating
    /// the battery level above 4200 mV (`battery_get_percentage` returns `-ESPIPE`), so the level shown
    /// then is the last one from before the charger, or 100 after a restart.
    static func charging(_ value: Data?) -> Bool? {
        guard let value, value.count == 1, let byte = value.first, byte <= 1 else { return nil }
        return byte == 1
    }
}
