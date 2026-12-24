import ActivityKit
import AppIntents
import Foundation

/// The Live Activity (M2): the next set on the lock screen and in the Dynamic Island, with a Done button.
/// Shared by the app (which starts and updates it) and the widget extension (which draws it).
struct WorkoutActivity: ActivityAttributes {
    var docId: String
    var workoutName: String

    struct ContentState: Codable, Hashable {
        /// The next set's exercise, e.g. "Squat". Empty when every set is done.
        var exercise: String
        /// The next set, e.g. "205 lbs × 5", "45 s", "12 reps".
        var detail: String
        /// Which set it is, e.g. "Set 2 of 3".
        var setLabel: String
        /// The set Done checks: its exercise id and index, so a stale tap can't check a different set.
        var exId: String
        var set: Int
        var done: Int
        var total: Int
        /// The weight to lift, e.g. "205"; nil when the set has none (bodyweight, most timed sets).
        var weight: String?
        /// Reps, or seconds for a timed exercise, e.g. "5" or "45".
        var amount: String = ""
        /// "reps" or "s".
        var amountUnit: String = "reps"
        /// The coach's cue and note for this exercise, joined; empty when there's none.
        var cue: String = ""
        /// The exercise's own field (e.g. "RPE") and this set's value; empty when the exercise has none.
        var customName: String = ""
        var customValue: String = ""
        /// Resting until then (the rest timer, started by Done); nil when not resting.
        var restUntil: Date?
        /// "🏆 New PR · Squat: 205 × 5" while resting after a PR set (#236); empty otherwise.
        var pr: String = ""
        /// This exercise's sets, done or not, for the row of marks on the card.
        var setsDone: [Bool] = []

        var allDone: Bool { exercise.isEmpty }
    }
}

/// − and + on the lock screen: change the next set's weight (5 lbs) or reps (1; 5 s when timed) before Done.
struct AdjustSetIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Change set"
    static var description = IntentDescription("Change the next set's weight or reps.")

    /// Which workout: exIds repeat from one to the next, and the app may be showing another day.
    @Parameter(title: "Workout") var docId: String
    @Parameter(title: "Exercise") var exId: String
    @Parameter(title: "Set") var set: Int
    /// "lbs" or "reps".
    @Parameter(title: "Field") var field: String
    /// +1 or −1 steps.
    @Parameter(title: "Steps") var steps: Int

    init() {}
    init(docId: String, exId: String, set: Int, field: String, steps: Int) {
        self.docId = docId
        self.exId = exId
        self.set = set
        self.field = field
        self.steps = steps
    }

    @MainActor static var handler: ((String, String, Int, String, Int) async -> Void)?

    func perform() async throws -> some IntentResult {
        await AdjustSetIntent.handler?(docId, exId, set, field, steps)
        return .result()
    }
}

/// Done on the lock screen: checks that set and saves it. Runs in the app's process (iOS wakes the app for it);
/// the app sets `handler` at launch.
struct DoneSetIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Done"
    static var description = IntentDescription("Check off the next set.")

    /// Which workout: exIds repeat from one to the next, and the app may be showing another day.
    @Parameter(title: "Workout") var docId: String
    @Parameter(title: "Exercise") var exId: String
    @Parameter(title: "Set") var set: Int

    init() {}
    init(docId: String, exId: String, set: Int) {
        self.docId = docId
        self.exId = exId
        self.set = set
    }

    @MainActor static var handler: ((String, String, Int) async -> Void)?

    func perform() async throws -> some IntentResult {
        await DoneSetIntent.handler?(docId, exId, set)
        return .result()
    }
}
