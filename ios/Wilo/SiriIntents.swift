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

/// What Siri says, from the same state the lock screen card shows.
@MainActor
enum Spoken {
    static func next(_ tracker: TrackerModel) async -> String {
        let (known, workout) = await tracker.todays()
        guard known else { return "I can't reach Wilo right now. Try again in a minute." }
        guard let c = workout else { return "No workout for today yet. Ask Wilo to plan one." }
        if c.finished { return "Today's workout is finished. Nice work." }
        let s = LiveActivity.state(c, restUntil: tracker.restUntil)
        if s.allDone { return "That's every set. Finish the workout in the app when you're ready." }
        var parts: [String] = []
        if let until = s.restUntil {
            let left = Int(until.timeIntervalSinceNow.rounded())
            if left > 0 { parts.append("Rest \(duration(left)) more.") }
        }
        parts.append("\(s.exercise), \(s.setLabel.lowercased()): \(amounts(s)).")
        if !s.cue.isEmpty {
            let cue = s.cue.replacingOccurrences(of: " · ", with: ". ")
            parts.append(".!?".contains(cue.last ?? ".") ? cue : cue + ".")
        }
        return parts.joined(separator: " ")
    }

    static func logged(_ tracker: TrackerModel) async -> String {
        // Another day's workout may be on screen: a set logged now goes on yours. Not loaded yet: open today's.
        guard let today = await tracker.todays().workout, !today.finished else { return await next(tracker) }
        if tracker.held(today.docId) == nil { await tracker.goToday() }
        guard let c = tracker.held(today.docId), !c.finished else { return await next(tracker) }
        let s = LiveActivity.state(c)
        guard !s.allDone else { return await next(tracker) }
        await tracker.checkFromLockScreen(docId: c.docId, exId: s.exId, set: s.set)
        let after = LiveActivity.state(tracker.held(c.docId) ?? c)
        // A personal record? Say so first (#236).
        let x = tracker.current?.docId == c.docId ? tracker.current?.exercises.first { $0.exId == s.exId } : nil
        let pr = x.map { x in s.set < x.sets.count && isPR(x, x.sets[s.set], in: tracker.prs) } == true
        let logged = pr ? "Logged. New personal record!" : "Logged."
        if after.allDone { return "\(logged) That was the last set. Finish the workout in the app when you're ready." }
        let rest = tracker.restUntil.map { Int($0.timeIntervalSinceNow.rounded()) }.flatMap { $0 > 0 ? $0 : nil }
        let restText = rest.map { " Rest \(duration($0))." } ?? ""
        return "\(logged)\(restText) Next: \(after.exercise), \(after.setLabel.lowercased()): \(amounts(after))."
    }

    /// "205 pounds for 5 reps", "45 seconds", "12 reps".
    private static func amounts(_ s: WorkoutActivity.ContentState) -> String {
        let unit = s.amountUnit == "s" ? "seconds" : (s.amount == "1" ? "rep" : "reps")
        let amount = "\(s.amount) \(unit)"
        guard let w = s.weight, w != "0" else { return amount }
        return "\(w) pounds for \(amount)"
    }

    private static func duration(_ seconds: Int) -> String {
        if seconds < 60 { return "\(seconds) seconds" }
        let m = seconds / 60, r = seconds % 60
        let mins = m == 1 ? "1 minute" : "\(m) minutes"
        return r == 0 ? mins : "\(mins) \(r) seconds"
    }
}
