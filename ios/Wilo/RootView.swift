import SwiftUI
import AuthenticationServices

/// Signed out: the sign-in screen. Signed in: the workout, with live updates while the app is open.
struct RootView: View {
    @Environment(Session.self) private var session
    @Environment(TrackerModel.self) private var tracker
    @Environment(ChatModel.self) private var chat
    @Environment(\.scenePhase) private var phase

    var body: some View {
        if session.signedIn {
            WorkoutView()
                // Live updates run only while the app is in front; they reconnect when it comes back (#270).
                .task(id: LiveKey(active: phase == .active, local: session.useLocalServer)) {
                    guard phase == .active else { return }
                    await tracker.live()
                }
                .task(id: session.email) { await chat.checkAccess() }
                .task { RestAlert.askOnce() }
                // Another account than last time (signed out some other way than the menu, or a different person):
                // the last one's workout and chat don't show, and the AI notice is asked again.
                .onChange(of: session.uid, initial: true) { _, uid in
                    guard let uid else { return }
                    let d = UserDefaults.standard
                    let last = d.string(forKey: "lastUid")
                    if last != uid {
                        if last != nil {
                            tracker.signedOut()
                            chat.signedOut()
                            d.removeObject(forKey: "aiConsent")
                        }
                        d.set(uid, forKey: "lastUid")
                    }
                }
        } else {
            SignInView()
        }
    }

    private struct LiveKey: Equatable { var active: Bool; var local: Bool }
}

struct SignInView: View {
    @Environment(Session.self) private var session
    @State private var busy = false

    var body: some View {
        VStack(spacing: 24) {
            Spacer()
            Text("Wilo").font(.system(size: 48, weight: .bold, design: .rounded)).foregroundStyle(Theme.moss)
            Text("Your workout, checked off as you go.").foregroundStyle(.secondary)
            Spacer()
            Button {
                busy = true
                Task { await session.signIn(); busy = false }
            } label: {
                HStack {
                    if busy { ProgressView() }
                    Text("Sign in with Google").bold()
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 6)
            }
            .buttonStyle(.borderedProminent)
            .disabled(busy || !session.configured)
            SignInWithAppleButton(.signIn) { session.prepareApple($0) } onCompletion: { result in
                busy = true
                Task { await session.finishApple(result); busy = false }
            }
            .signInWithAppleButtonStyle(.black)
            .frame(height: 50)
            .clipShape(Capsule())
            .disabled(busy || !session.configured)
            if !session.configured {
                Text("Missing GoogleService-Info.plist: add it from the Firebase console.").font(.footnote).foregroundStyle(Theme.clay)
            }
            if let error = session.error {
                Text(error).font(.footnote).foregroundStyle(Theme.clay).multilineTextAlignment(.center)
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Theme.stone)
    }
}
