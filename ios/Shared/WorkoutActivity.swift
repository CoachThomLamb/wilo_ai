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

        var allDone: Bool { exercise.isEmpty }
    }
}

/// Done on the lock screen: checks that set and saves it. Runs in the app's process (iOS wakes the app for it);
/// the app sets `handler` at launch.
struct DoneSetIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Done"
    static var description = IntentDescription("Check off the next set.")

    @Parameter(title: "Exercise") var exId: String
    @Parameter(title: "Set") var set: Int

    init() {}
    init(exId: String, set: Int) {
        self.exId = exId
        self.set = set
    }

    @MainActor static var handler: ((String, Int) async -> Void)?

    func perform() async throws -> some IntentResult {
        await DoneSetIntent.handler?(exId, set)
        return .result()
    }
}
