import SwiftUI
import FirebaseAuth
import GoogleSignIn
import WiloCore

/// Who is signed in, and the server client that signs its calls with their Firebase ID token (chat.verified_uid).
@MainActor @Observable
final class Session {
    /// False when GoogleService-Info.plist is missing: sign-in can't work.
    let configured: Bool
    private(set) var email: String?
    private(set) var signedIn = false
    var error: String?

    /// Debug builds can point at a server on this Mac (`localhost:8000`); release builds always use production.
    var useLocalServer: Bool {
        didSet { UserDefaults.standard.set(useLocalServer, forKey: "useLocalServer") }
    }

    private var listener: AuthStateDidChangeListenerHandle?

    init(configured: Bool) {
        self.configured = configured
        #if DEBUG
        useLocalServer = UserDefaults.standard.bool(forKey: "useLocalServer")
        #else
        useLocalServer = false
        #endif
        #if DEBUG
        if DemoServer.enabled {
            signedIn = true
            email = "demo (no sign-in)"
            DemoServer.scheduleCoachChange()
            return
        }
        #endif
        guard configured else { return }
        let user = Auth.auth().currentUser
        signedIn = user != nil
        email = user?.email
        listener = Auth.auth().addStateDidChangeListener { [weak self] _, user in
            MainActor.assumeIsolated {
                self?.signedIn = user != nil
                self?.email = user?.email
            }
        }
    }

    var api: WiloAPI {
        #if DEBUG
        if DemoServer.enabled { return WiloAPI(base: DemoServer.base, session: DemoServer.session) { "demo" } }
        #endif
        return WiloAPI(base: useLocalServer ? WiloAPI.local : WiloAPI.production) {
            guard let user = await MainActor.run(body: { Auth.auth().currentUser }) else {
                throw WiloAPI.Failure(status: 401, message: "not signed in")
            }
            return try await user.getIDToken()
        }
    }

    func signIn() async {
        error = nil
        guard configured else { error = "GoogleService-Info.plist is missing from the app."; return }
        guard let root = UIApplication.shared.connectedScenes.compactMap({ ($0 as? UIWindowScene)?.keyWindow }).first?
            .rootViewController else { return }
        do {
            let result = try await GIDSignIn.sharedInstance.signIn(withPresenting: root)
            guard let idToken = result.user.idToken?.tokenString else { error = "Google didn't return a sign-in token."; return }
            let credential = GoogleAuthProvider.credential(withIDToken: idToken, accessToken: result.user.accessToken.tokenString)
            try await Auth.auth().signIn(with: credential)
        } catch let e as GIDSignInError where e.code == .canceled {
            return
        } catch {
            self.error = error.localizedDescription
        }
    }

    func signOut() {
        GIDSignIn.sharedInstance.signOut()
        try? Auth.auth().signOut()
    }
}
