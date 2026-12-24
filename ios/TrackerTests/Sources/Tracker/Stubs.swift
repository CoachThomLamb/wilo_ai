import Foundation
import Observation
import WiloCore

// Stand-ins for what needs an iPhone: haptics, the lock screen card, notifications, and sign-in.

struct UIImpactFeedbackGenerator {
    enum Style { case light, medium }
    init(style: Style) {}
    func impactOccurred() {}
}

struct UINotificationFeedbackGenerator {
    enum Kind { case success }
    func notificationOccurred(_ kind: Kind) {}
}

enum DemoServer { static let enabled = false }

@MainActor @Observable
final class Session {
    let api: WiloAPI
    init(api: WiloAPI) { self.api = api }
}

@MainActor
enum RestAlert {
    /// The workout whose next set the alert names; nil when there's none set.
    static var next: String?
    static func schedule(until: Date?, next c: TrackerModel.Current?) { next = until == nil ? nil : c?.docId }
    static func cancel() { next = nil }
}

enum WorkoutActivity {
    /// The part of the card's state Siri reads (Shared/WorkoutActivity.swift).
    struct ContentState {
        var exercise = "", setLabel = "", exId = "", set = 0
        var weight: String?
        var amount = "", amountUnit = "reps", cue = ""
        var restUntil: Date?
        var allDone: Bool { exercise.isEmpty }
    }
}

@MainActor
enum LiveActivity {
    static var justPR = ""
    /// The workout whose card is on the lock screen.
    static var card: String?

    static func sync(_ c: TrackerModel.Current?, restUntil: Date? = nil) { card = c?.isActive == true ? c?.docId : nil }
    static func end(_ docId: String) { if card == docId { card = nil } }

    static func state(_ c: TrackerModel.Current, restUntil: Date? = nil) -> WorkoutActivity.ContentState {
        guard let n = c.next else { return .init() }
        let x = c.exercises[n.exercise], s = x.sets[n.set]
        return .init(exercise: x.name, setLabel: "Set \(n.set + 1) of \(x.sets.count)", exId: x.exId, set: n.set,
                     weight: s.lbs.description, amount: s.reps.description, amountUnit: x.timed ? "s" : "reps",
                     restUntil: restUntil)
    }
}
