import SwiftUI
import StoreKit

/// Shown instead of the workout when this account needs a subscription. Apple's own subscription view: it shows the
/// price, the free week when you can still have it, and the terms, in the user's language and currency.
struct PaywallView: View {
    @Environment(Session.self) private var session
    @Environment(Plan.self) private var plan
    let signOut: () -> Void
    let deleted: () -> Void
    @State private var confirmDelete = false
    @State private var deleteError: String?

    var body: some View {
        SubscriptionStoreView(productIDs: [Plan.product]) {
            VStack(alignment: .leading, spacing: 18) {
                Text("Wilo").font(.system(size: 40, weight: .bold, design: .rounded)).foregroundStyle(Theme.moss)
                Text("Your training, with a coach who knows it.").font(.title3.weight(.semibold))
                VStack(alignment: .leading, spacing: 12) {
                    point("calendar", "Workouts planned around what you've done")
                    point("arrow.triangle.2.circlepath", "Swap or change anything mid-workout")
                    point("trophy", "Every set logged, every record caught")
                    point("lock.iphone", "Your next set and rest timer on the Lock Screen")
                }
                if let error = plan.error { Text(error).font(.footnote).foregroundStyle(Theme.clay) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 24)
            .padding(.vertical, 28)
        }
        .subscriptionStoreControlStyle(.prominentPicker)
        .storeButton(.visible, for: .restorePurchases, .policies)
        .storeButton(.hidden, for: .cancellation)
        .subscriptionStorePolicyDestination(url: URL(string: "https://hiwilo.com/privacy.html")!, for: .privacyPolicy)
        .subscriptionStorePolicyDestination(url: URL(string: "https://www.apple.com/legal/internet-services/itunes/dev/stdeula/")!,
                                            for: .termsOfService)
        .onInAppPurchaseCompletion { _, result in await plan.bought(result) }
        // Restore, or a purchase made on another device.
        .currentEntitlementTask(for: Plan.product) { _ in await plan.sync() }
        .tint(Theme.moss)
        .background(Theme.stone)
        .safeAreaInset(edge: .top) {
            HStack {
                Spacer()
                Menu {
                    if let email = session.email { Text(email) }
                    Button("Sign out", systemImage: "rectangle.portrait.and.arrow.right", action: signOut)
                    Button("Delete account…", systemImage: "trash", role: .destructive) { confirmDelete = true }
                } label: {
                    Image(systemName: "person.crop.circle").font(.system(size: 22)).foregroundStyle(Theme.moss)
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("Account")
            }
            .padding(.horizontal, 12)
        }
        .modifier(DeleteAccountAlerts(confirm: $confirmDelete, error: $deleteError, deleted: deleted))
    }

    private func point(_ symbol: String, _ text: String) -> some View {
        Label { Text(text) } icon: { Image(systemName: symbol).foregroundStyle(Theme.moss).frame(width: 26) }
    }
}

/// App Store 5.1.1(v): the account and everything in it can be deleted from the app.
struct DeleteAccountAlerts: ViewModifier {
    @Environment(Session.self) private var session
    @Environment(Plan.self) private var plan
    @Binding var confirm: Bool
    @Binding var error: String?
    let deleted: () -> Void

    func body(content: Content) -> some View {
        content
            .alert("Delete your account?", isPresented: $confirm) {
                Button("Delete everything", role: .destructive) {
                    Task {
                        error = await session.deleteAccount()
                        if error == nil { deleted() }
                    }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("This deletes your workouts, your chats with Wilo and your coaching notes, then your sign-in. It can't be undone."
                     + (plan.active && plan.needed ? " It doesn't cancel your subscription: do that in Settings, under your name, Subscriptions." : ""))
            }
            .alert("Account not deleted", isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(error ?? "")
            }
    }
}
