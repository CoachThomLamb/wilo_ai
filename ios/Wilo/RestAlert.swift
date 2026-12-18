import Foundation
import UserNotifications
import WiloCore

/// The beep when a rest ends: a local notification with sound, set for the end of the rest, so it goes off with the
/// phone locked or the app closed. It names the next set ("Rest done. Next: Squat, 205 lbs × 5"), which iOS reads
/// aloud on AirPods when Announce Notifications is on. Unchecking the set, or finishing, cancels it.
@MainActor
enum RestAlert {
    private static let id = "rest-done"
    private static var asked = false

    static func schedule(until: Date?, next c: TrackerModel.Current?) {
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: [id])
        guard let until, until > Date(), let c, !c.finished else { return }
        let content = UNMutableNotificationContent()
        content.title = "Rest done"
        let s = LiveActivity.state(c)
        content.body = s.allDone ? "That was the last set." : "Next: \(s.exercise), \(s.detail)"
        content.sound = .default
        content.interruptionLevel = .active
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: max(1, until.timeIntervalSinceNow), repeats: false)
        let request = UNNotificationRequest(identifier: id, content: content, trigger: trigger)
        Task {
            if !asked {
                asked = true
                _ = try? await center.requestAuthorization(options: [.alert, .sound])
            }
            try? await center.add(request)
        }
    }

    /// Asks for notifications once, when the app opens, so Wilo shows up in Settings → Notifications from the start.
    static func askOnce() {
        guard !asked else { return }
        asked = true
        Task { _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) }
    }

    static func cancel() {
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: [id])
    }
}

/// Lets the rest alert beep and show while the app is open too (iOS hides notifications from the app in front).
final class NotificationPresenter: NSObject, UNUserNotificationCenterDelegate {
    static let shared = NotificationPresenter()

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification)
        async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }
}
