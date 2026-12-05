import OmiCaptureKit
import SwiftUI
import UserNotifications

@main
struct OmiCaptureApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            switch delegate.engine {
            case .success(let engine):
                StatusView(engine: engine)
            case .failure(let error):
                ContentUnavailableView(
                    "The journal cannot be opened", systemImage: "externaldrive.badge.xmark",
                    description: Text(error.localizedDescription))
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active, case .success(let engine) = delegate.engine {
                engine.foregrounded()
            }
        }
    }
}

/// The engine starts with the process, not with a window: when iOS relaunches the app in the
/// background for the pendant, no window is created, and Bluetooth must be restored at once.
@MainActor
final class AppDelegate: NSObject, UIApplicationDelegate {
    static let stoppedNotification = "capture-stopped"

    let engine = Result { try CaptureEngine.forThisPhone() }

    func application(
        _ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        let center = UNUserNotificationCenter.current()
        center.removeDeliveredNotifications(withIdentifiers: [Self.stoppedNotification])
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
        return true
    }

    func application(
        _ application: UIApplication, handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        guard case .success(let engine) = engine else { return completionHandler() }
        // UIKit hands this over on the main thread, and the engine calls it back on the main actor.
        nonisolated(unsafe) let done = completionHandler
        engine.backgroundUploadsDelivered { done() }
    }

    /// Called when the owner swipes the app away while it runs in the background, which it does while
    /// the pendant is connected. iOS will not relaunch the app after that, so capture stays off until
    /// the owner opens it: say so while there is still time.
    func applicationWillTerminate(_ application: UIApplication) {
        guard case .success(let engine) = engine, engine.pendant != nil else { return }
        let content = UNMutableNotificationContent()
        content.title = "Capture stopped"
        content.body = "Omi Capture was closed, so the pendant's audio is no longer recorded. Open the app to start again."
        content.sound = .default
        let request = UNNotificationRequest(
            identifier: Self.stoppedNotification, content: content,
            trigger: UNTimeIntervalNotificationTrigger(timeInterval: 1, repeats: false))
        // The process ends when this method returns; wait briefly until iOS has the request.
        let added = DispatchSemaphore(value: 0)
        UNUserNotificationCenter.current().add(request) { _ in added.signal() }
        _ = added.wait(timeout: .now() + 2)
    }
}

extension CaptureEngine {
    /// The ingest service knows this phone as device `iphone` (the deployment repo's `docs/services/omi.md`, Pairing).
    static func forThisPhone() throws -> CaptureEngine {
        let support = try FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
        let engine = try CaptureEngine(journalDirectory: support.appending(path: "journal"), deviceID: "iphone")
        engine.start()
        return engine
    }
}
