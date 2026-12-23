import ActivityKit
import Foundation
import WiloCore

/// Keeps the lock screen card (WorkoutActivity) in step with the workout on screen (M2): it starts with Start workout (or
/// the first set checked), follows every change, and ends at Finish or when the workout goes away.
@MainActor
enum LiveActivity {
    private static var last: WorkoutActivity.ContentState?
    /// "🏆 New PR · Squat: 205 × 5" after checking a PR set; shown on the card while resting (TrackerModel.flagPR).
    static var justPR = ""

    static func sync(_ c: TrackerModel.Current?, restUntil: Date? = nil) {
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        let running = Activity<WorkoutActivity>.activities
        guard let c, !c.finished else { return endAll(running) }
        let started = c.isActive
        let mine = running.first { $0.attributes.docId == c.docId }
        endAll(running.filter { $0.attributes.docId != c.docId })
        guard started else { return endAll(mine.map { [$0] } ?? []) }
        let state = Self.state(c, restUntil: restUntil)
        // Stale when the rest ends: iOS redraws the card then, from the timer back to the set.
        let content = ActivityContent(state: state, staleDate: state.restUntil)
        if let mine {
            guard state != last else { return }
            last = state
            Task { await mine.update(content) }
        } else {
            last = state
            let attributes = WorkoutActivity(docId: c.docId, workoutName: c.name)
            _ = try? Activity.request(attributes: attributes, content: content)
        }
    }

    /// Takes one workout's card off the lock screen (it moved to another day); another workout's stays.
    static func end(_ docId: String) {
        endAll(Activity<WorkoutActivity>.activities.filter { $0.attributes.docId == docId })
    }

    private static func endAll(_ activities: [Activity<WorkoutActivity>]) {
        guard !activities.isEmpty else { return }
        last = nil
        for a in activities { Task { await a.end(nil, dismissalPolicy: .immediate) } }
    }

    static func state(_ c: TrackerModel.Current, restUntil: Date? = nil) -> WorkoutActivity.ContentState {
        let shown = c.exercises.filter { !$0.removed }
        let total = shown.reduce(0) { $0 + $1.sets.count }
        let done = shown.reduce(0) { $0 + $1.sets.filter(\.done).count }
        guard let n = c.next else {
            return .init(exercise: "", detail: "", setLabel: "", exId: "", set: 0, done: done, total: total, pr: justPR)
        }
        let x = c.exercises[n.exercise]
        let s = x.sets[n.set]
        let weighted = (s.lbs.value ?? 0) > 0 || !x.timed
        return .init(exercise: x.name, detail: detail(x, n.set), setLabel: "Set \(n.set + 1) of \(x.sets.count)",
                     exId: x.exId, set: n.set, done: done, total: total,
                     weight: weighted ? (s.lbs == .blank ? "0" : "\(s.lbs)") : nil,
                     amount: s.reps == .blank ? "0" : "\(s.reps)", amountUnit: x.timed ? "s" : "reps",
                     cue: [x.cue, x.note].filter { !$0.isEmpty }.joined(separator: " · "),
                     customName: x.custom_name ?? "", customValue: s.custom ?? "",
                     restUntil: restUntil.flatMap { $0 > Date() ? $0 : nil },
                     pr: restUntil.map { $0 > Date() } == true ? justPR : "",
                     setsDone: x.sets.map(\.done))
    }

    /// "205 lbs × 5", "12 reps", "45 s", "20 lbs × 45 s".
    static func detail(_ x: Exercise, _ i: Int) -> String {
        let s = x.sets[i]
        let weight = (s.lbs.value ?? 0) > 0 ? "\(s.lbs) lbs × " : ""
        if x.timed { return weight + "\(s.reps) s" }
        return weight.isEmpty ? "\(s.reps) reps" : weight + "\(s.reps)"
    }
}
