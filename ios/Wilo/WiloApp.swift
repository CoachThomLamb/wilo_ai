import SwiftUI
import FirebaseCore
import GoogleSignIn
import UserNotifications

/// The Wilo iPhone app (#279, docs/ios-app-plan.md). M1: Google sign-in, today's workout, check sets, save as you go,
/// a draft on the phone, coach changes merged in live, Finish and the rating.
@main
struct WiloApp: App {
    @State private var session: Session
    @State private var tracker: TrackerModel
    @State private var chat: ChatModel
    @State private var plan: Plan

    init() {
        let configured = Self.configureFirebase()
        let session = Session(configured: configured)
        _session = State(initialValue: session)
        let tracker = TrackerModel(session: session)
        _tracker = State(initialValue: tracker)
        _chat = State(initialValue: ChatModel(session: session, tracker: tracker))
        _plan = State(initialValue: Plan(session: session))
        DoneSetIntent.handler = { docId, exId, set in
            await tracker.checkFromLockScreen(docId: docId, exId: exId, set: set)
        }
        AdjustSetIntent.handler = { docId, exId, set, field, steps in
            await tracker.adjustFromLockScreen(docId: docId, exId: exId, set: set, field: field, steps: steps)
        }
        UNUserNotificationCenter.current().delegate = NotificationPresenter.shared
        WhatsNextIntent.handler = { await Spoken.next(tracker) }
        LogSetIntent.handler = { await Spoken.logged(tracker) }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(session)
                .environment(tracker)
                .environment(chat)
                .environment(plan)
                .tint(Theme.moss)
                .onOpenURL { _ = GIDSignIn.sharedInstance.handle($0) }
        }
    }

    /// Firebase needs GoogleService-Info.plist (from the Firebase console). Without it the app still opens and says so.
    private static func configureFirebase() -> Bool {
        guard Bundle.main.path(forResource: "GoogleService-Info", ofType: "plist") != nil else { return false }
        FirebaseApp.configure()
        if let id = FirebaseApp.app()?.options.clientID {
            GIDSignIn.sharedInstance.configuration = GIDConfiguration(clientID: id)
        }
        return true
    }
}
