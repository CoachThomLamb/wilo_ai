import SwiftUI
import AuthenticationServices
import CryptoKit
import FirebaseAuth
import GoogleSignIn
import WiloCore

/// Who is signed in, and the server client that signs its calls with their Firebase ID token (chat.verified_uid).
@MainActor @Observable
final class Session {
    /// False when GoogleService-Info.plist is missing: sign-in can't work.
    let configured: Bool
    private(set) var email: String?
    /// The signed-in Firebase uid: RootView clears what the last account left on the phone when it changes.
    private(set) var uid: String?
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
            DemoServer.scheduleWebEdit()
            return
        }
        #endif
        guard configured else { return }
        let user = Auth.auth().currentUser
        signedIn = user != nil
        email = user?.email
        uid = user?.uid
        listener = Auth.auth().addStateDidChangeListener { [weak self] _, user in
            MainActor.assumeIsolated {
                self?.signedIn = user != nil
                self?.email = user?.email
                self?.uid = user?.uid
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

    // MARK: Sign in with Apple (App Store 4.8: an app with Google sign-in offers it too)

    /// The nonce for the Apple request in flight: Apple gets its SHA-256, Firebase the nonce itself.
    private var nonce: String?

    func prepareApple(_ request: ASAuthorizationAppleIDRequest) {
        let n = Self.randomNonce()
        nonce = n
        request.requestedScopes = [.email, .fullName]
        request.nonce = SHA256.hash(data: Data(n.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// The Sign in with Apple button's answer: on to Firebase, like the Google sign-in.
    func finishApple(_ result: Result<ASAuthorization, Error>) async {
        error = nil
        switch result {
        case .failure(let e as ASAuthorizationError) where e.code == .canceled:
            return
        case .failure(let e):
            error = e.localizedDescription
        case .success(let auth):
            guard let apple = auth.credential as? ASAuthorizationAppleIDCredential,
                  let token = apple.identityToken.flatMap({ String(data: $0, encoding: .utf8) }), let nonce else {
                error = "Apple didn't return a sign-in token."
                return
            }
            let credential = OAuthProvider.appleCredential(withIDToken: token, rawNonce: nonce, fullName: apple.fullName)
            do { try await Auth.auth().signIn(with: credential) } catch { self.error = error.localizedDescription }
        }
    }

    private static func randomNonce() -> String {
        let chars = Array("0123456789ABCDEFGHIJKLMNOPQRSTUVXYZabcdefghijklmnopqrstuvwxyz-._")
        var g = SystemRandomNumberGenerator()
        return String((0..<32).map { _ in chars.randomElement(using: &g)! })
    }

    // MARK: Delete account (App Store 5.1.1(v))

    /// Deletes the account on the server (every workout, chat and note, then the sign-in), then signs out here.
    /// Returns an error to show, or nil when it's gone.
    func deleteAccount() async -> String? {
        // Signed in with Apple: revoke Wilo's Apple token first (5.1.1(v)), while still signed in to Firebase.
        // Apple needs a fresh authorization code for that, so it asks once more. Cancelling it stops the delete;
        // a failed revoke doesn't: the account still goes.
        if Auth.auth().currentUser?.providerData.contains(where: { $0.providerID == "apple.com" }) == true {
            do {
                let code = try await AppleCode().request()
                do { try await Auth.auth().revokeToken(withAuthorizationCode: code) }
                catch { NSLog("Apple token revoke failed: \(error.localizedDescription)") }
            } catch let e as ASAuthorizationError where e.code == .canceled {
                return "Nothing was deleted."
            } catch {
                NSLog("Apple authorization for revoke failed: \(error.localizedDescription)")
            }
        }
        do {
            try await api.deleteAccount()
        } catch let f as WiloAPI.Failure where f.status == 403 {
            return "This account can't be deleted from the app."
        } catch let f as WiloAPI.Failure {
            return "Couldn't delete the account (\(f.message), HTTP \(f.status)). Try again."
        } catch {
            return "Couldn't delete the account (\(error.localizedDescription)). Try again."
        }
        signOut()
        return nil
    }
}

/// Asks Apple for a fresh authorization code (to revoke the token when the account is deleted).
@MainActor
private final class AppleCode: NSObject, ASAuthorizationControllerDelegate,
                               ASAuthorizationControllerPresentationContextProviding {
    private var done: CheckedContinuation<String, Error>?
    /// Held until Apple answers: a controller nobody holds goes away and reports a cancel at once.
    private var controller: ASAuthorizationController?

    func request() async throws -> String {
        let request = ASAuthorizationAppleIDProvider().createRequest()
        let controller = ASAuthorizationController(authorizationRequests: [request])
        self.controller = controller
        defer { self.controller = nil }
        controller.delegate = self
        controller.presentationContextProvider = self
        return try await withCheckedThrowingContinuation { c in
            done = c
            controller.performRequests()
        }
    }

    nonisolated func authorizationController(controller: ASAuthorizationController,
                                             didCompleteWithAuthorization authorization: ASAuthorization) {
        let code = (authorization.credential as? ASAuthorizationAppleIDCredential)?.authorizationCode
            .flatMap { String(data: $0, encoding: .utf8) }
        MainActor.assumeIsolated {
            if let code { done?.resume(returning: code) }
            else { done?.resume(throwing: ASAuthorizationError(.failed)) }
            done = nil
        }
    }

    nonisolated func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        MainActor.assumeIsolated { done?.resume(throwing: error); done = nil }
    }

    nonisolated func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow }.first ?? ASPresentationAnchor()
        }
    }
}
