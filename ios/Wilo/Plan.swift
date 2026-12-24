import Foundation
import StoreKit
import WiloCore

/// The free week and the monthly subscription (#280), sold by Apple. The server decides whether a subscription is
/// needed (GET /plan) and checks Apple's signature on what this sends it; the phone only shows the paywall.
@MainActor @Observable
final class Plan {
    static let product = "com.hiwilo.wilo.monthly"

    /// A subscription is needed for this account, as the server last said. Kept on the phone, so no signal in the gym
    /// neither locks you out nor lets you in.
    private(set) var needed = UserDefaults.standard.bool(forKey: "planNeeded")
    /// Subscribed, by the server's word or, until it hears, Apple's on this phone.
    private(set) var active = UserDefaults.standard.bool(forKey: "planActive")
    /// False only right after a sign-in, before the server first answers: the paywall or the workout, not a flash of one.
    private(set) var known = UserDefaults.standard.object(forKey: "planNeeded") != nil
    /// Why the subscription didn't count, e.g. another Wilo account has it.
    private(set) var error: String?

    var locked: Bool { known && needed && !active }

    private let session: Session
    private var updates: Task<Void, Never>?

    init(session: Session) {
        self.session = session
        // Renewals, refunds, and purchases approved later (Ask to Buy) arrive here while the app runs.
        updates = Task { [weak self] in
            for await t in Transaction.updates {
                if case .verified(let v) = t { await v.finish() }
                await self?.sync()
            }
        }
    }

    /// Tells the server what this Apple account has, and hears what this Wilo account needs.
    func sync() async {
        guard session.signedIn else { return }
        let uid = session.uid
        var signed: [String] = []
        for await t in Transaction.currentEntitlements {
            if case .verified(let v) = t, v.productID == Self.product { signed.append(t.jwsRepresentation) }
        }
        do {
            let s = try await session.api.plan(signed)
            guard session.uid == uid else { return }   // signed out, or in as someone else, meanwhile
            error = nil
            keep(needed: s.needed, active: s.active || !signed.isEmpty)
        } catch let f as WiloAPI.Failure where f.status == 409 {
            guard session.uid == uid else { return }
            error = f.message
            keep(needed: true, active: false)
        } catch {
            // Couldn't ask: as it was. A new sign-in goes in; the coach's answer says if it needs a subscription.
            if !signed.isEmpty { active = true }
            known = true
        }
    }

    func bought(_ result: Result<Product.PurchaseResult, Error>) async {
        guard case .success(.success(let t)) = result, case .verified(let v) = t else { return }
        await v.finish()
        await sync()
    }

    func signedOut() {
        for k in ["planNeeded", "planActive"] { UserDefaults.standard.removeObject(forKey: k) }
        needed = false; active = false; known = false; error = nil
    }

    private func keep(needed: Bool, active: Bool) {
        self.needed = needed; self.active = active; known = true
        UserDefaults.standard.set(needed, forKey: "planNeeded")
        UserDefaults.standard.set(active, forKey: "planActive")
    }
}
