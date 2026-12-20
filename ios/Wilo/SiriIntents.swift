import AppIntents
import WiloCore
import Foundation

/// Siri: "What's next in Wilo" reads out the next set; "Log my set in Wilo" checks it off and says what's after it.
/// Both run in the app's process without opening it; the app sets `handler` at launch, as for the lock screen intents.
struct WhatsNextIntent: AppIntent {
    static var title: LocalizedStringResource = "What's next"
    static var description = IntentDescription("Hear the next set of today's workout.")
    static var openAppWhenRun = false

    @MainActor static var handler: (() async -> String)?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let text = await Self.handler?() ?? "Open Wilo once, then ask again."
        return .result(dialog: IntentDialog(stringLiteral: text))
    }
}

struct LogSetIntent: AppIntent {
    static var title: LocalizedStringResource = "Log my set"
    static var description = IntentDescription("Check off the next set of today's workout.")
    static var openAppWhenRun = false

    @MainActor static var handler: (() async -> String)?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let text = await Self.handler?() ?? "Open Wilo once, then ask again."
        return .result(dialog: IntentDialog(stringLiteral: text))
    }
}

struct WiloShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: WhatsNextIntent(), phrases: [
            "What's next in \(.applicationName)",
            "What's my next set in \(.applicationName)",
            "Next set in \(.applicationName)",
            "\(.applicationName) what's next",
        ], shortTitle: "What's next", systemImageName: "figure.strengthtraining.traditional")
        AppShortcut(intent: LogSetIntent(), phrases: [
            "Log my set in \(.applicationName)",
            "Log set in \(.applicationName)",
            "Set done in \(.applicationName)",
            "\(.applicationName) log my set",
        ], shortTitle: "Log my set", systemImageName: "checkmark.circle")
    }
}

/// What Siri says, from the same state the lock screen card shows. The wording is WiloCore's `Speech` (tested there).
@MainActor
enum Spoken {
    static func next(_ tracker: TrackerModel) -> String {
        guard let c = tracker.current else { return Speech.noWorkout }
        if c.finished { return Speech.finished }
        let s = LiveActivity.state(c, restUntil: tracker.restUntil)
        let left = s.restUntil.map { Int($0.timeIntervalSinceNow.rounded()) }
        return Speech.next(speech(s), restLeft: left)
    }

    static func logged(_ tracker: TrackerModel) async -> String {
        guard let c = tracker.current, !c.finished else { return next(tracker) }
        let s = LiveActivity.state(c)
        guard !s.allDone else { return next(tracker) }
        await tracker.checkFromLockScreen(exId: s.exId, set: s.set)
        let after = LiveActivity.state(tracker.current ?? c)
        // A personal record? Say so first (#236).
        let x = tracker.current?.exercises.first { $0.exId == s.exId }
        let pr = x.map { x in s.set < x.sets.count && isPR(x, x.sets[s.set], in: tracker.prs) } == true
        let rest = tracker.restUntil.map { Int($0.timeIntervalSinceNow.rounded()) }
        return Speech.logged(pr: pr, next: speech(after), restLeft: rest)
    }

    /// The card's next set, or nil when every set is done.
    private static func speech(_ s: WorkoutActivity.ContentState) -> Speech.Set? {
        guard !s.allDone else { return nil }
        return Speech.Set(exercise: s.exercise, setLabel: s.setLabel, weight: s.weight, amount: s.amount,
                          amountUnit: s.amountUnit, cue: s.cue)
    }
}
