import Foundation
import XCTest
@testable import WiloCore

final class TrackerTests: XCTestCase {
    /// A workout doc as GET /tracker/workouts sends it on Postgres: blank lbs as "", `timed` on the exercise.
    let json = """
    {"workouts": [
      {"docId": "11-dec-legs", "id": "11-dec-legs", "name": "Legs", "status": "in progress", "assignedFor": "2026-12-11",
       "changes": 1, "logBase": 1,
       "exercises": [{"exId": "x1", "name": "Squat", "sets": [{"lbs": 225, "reps": 5, "done": false}, {"lbs": 225, "reps": 5, "done": false}]},
                     {"exId": "x2", "name": "Dead hang", "timed": true, "sets": [{"lbs": "", "reps": 45, "done": false}]}],
       "log": [{"exId": "x1", "name": "Squat", "sets": [{"lbs": 225, "reps": 5, "done": true}, {"lbs": "235", "reps": 5, "done": false}]},
               {"exId": "x2", "name": "Dead hang", "timed": true, "sets": [{"lbs": "", "reps": 45, "done": false}]},
               {"exId": "u-ab12", "name": "Curls", "removed": true, "sets": [{"lbs": 30, "reps": 12, "done": true, "custom": "slow"}]}]},
      {"docId": "11-dec-old", "status": "done", "assignedFor": "2026-12-11", "rating": "good", "exercises": [],
       "log": [{"exId": "x1", "name": "Incline walk", "custom_name": "incline", "sets": [{"lbs": "", "reps": 600, "done": true, "custom": 12}]}]},
      {"docId": "broken", "exercises": "not a list"},
      {"docId": "12-dec-push", "status": "planned", "assignedFor": "2026-12-12", "exercises": [{"exId": "x1", "name": "Bench", "sets": 3}], "log": []}
    ]}
    """

    func workouts() throws -> [Workout] {
        try decodeWorkouts(Data(json.utf8))
    }

    func testDecodesTheServersDoc() throws {
        let ws = try workouts()
        XCTAssertEqual(ws.count, 3)
        let ex = exercises(of: ws[0])
        XCTAssertEqual(ex.map(\.exId), ["x1", "x2", "u-ab12"])
        XCTAssertEqual(ex[0].sets[1].lbs, .number(235), "a typed number as a string")
        XCTAssertEqual(ex[1].sets[0].lbs, .blank, "blank stays blank, not the default")
        XCTAssertTrue(ex[1].timed, "timed from the server's flag")
        XCTAssertEqual(ex[2].sets[0].custom, "slow")
        XCTAssertEqual(exercises(of: ws[2])[0].sets.count, 3, "a plan with a set count")
        XCTAssertEqual(ws[1].rating, "good", "the rating is text: bad, good or great")
        XCTAssertEqual(exercises(of: ws[1])[0].sets[0].custom, "12", "a custom value sent as a number")
        XCTAssertFalse(ws.contains { $0.docId == "broken" }, "a doc the app can't read is skipped, not the list")
    }

    func testTodaysWorkoutPrefersInProgress() throws {
        let ws = try workouts()
        XCTAssertEqual(todaysWorkout(ws, today: "2026-12-11")?.docId, "11-dec-legs")
        XCTAssertEqual(todaysWorkout(ws, today: "2026-12-12")?.docId, "12-dec-push")
        XCTAssertNil(todaysWorkout(ws, today: "2026-12-13"))
    }

    func testTimelineIsByDayThenDoneFirst() throws {
        let ws = try workouts()
        let t = timeline(ws)
        XCTAssertEqual(t.map(dayKey), t.map(dayKey).sorted(), "oldest first")
        let gmt = Calendar(identifier: .gregorian)
        var c = gmt; c.timeZone = TimeZone(identifier: "UTC")!
        XCTAssertEqual(dayLabel("2026-12-15", today: "2026-12-15", calendar: c), "Today")
        XCTAssertFalse(dayLabel("2026-12-14", today: "2026-12-15", calendar: c).contains("Yesterday"))
        XCTAssertTrue(dayLabel("2026-12-14", today: "2026-12-15", calendar: c).contains("14"))
        XCTAssertEqual(dayLabel("", today: "2026-12-15"), "No date")
    }

    func testNextSetSkipsDoneSetsAndRemovedExercises() throws {
        var ex = exercises(of: try workouts()[0])
        XCTAssertEqual(nextSet(ex)?.exercise, 0)
        XCTAssertEqual(nextSet(ex)?.set, 1)
        XCTAssertEqual(setText(ex[0], 1), "Squat 235×5")
        ex[0].sets[1].done = true
        XCTAssertEqual(nextSet(ex)?.exercise, 1)
        XCTAssertEqual(setText(ex[1], 0), "Dead hang 45s")
        ex[1].sets[0].done = true
        XCTAssertNil(nextSet(ex), "the removed exercise doesn't count")
    }

    func testNextSetGoesOnPastASkippedSet() throws {
        var ex = exercises(of: try workouts()[0])
        ex[0].sets[0].done = false
        ex[0].sets[1].done = true  // set 1 skipped, set 2 ticked
        let n = nextSet(ex)
        XCTAssertFalse(n?.exercise == 0 && n?.set == 0, "doesn't go back to the skipped set")
        for i in ex[0].sets.indices.dropFirst() { ex[0].sets[i].done = true }
        ex[1].sets[0].done = true
        XCTAssertEqual(nextSet(ex)?.exercise, 0, "nothing left after: back to the skipped set")
        XCTAssertEqual(nextSet(ex)?.set, 0)
    }

    /// "A B C" as exercises with two sets each; a digit is how many sets are done ("A1"), "-" is taken out.
    private func list(_ s: String) -> [Exercise] {
        s.split(separator: " ").map { t in
            let done = t.dropFirst().first.flatMap { Int(String($0)) } ?? 0
            let sets = (0..<2).map { LoggedSet(lbs: .number(100), reps: .number(8), done: $0 < done, custom: nil) }
            return Exercise(exId: String(t.first!), name: String(t.first!), timed: false, cue: "", note: "",
                            custom_name: nil, removed: t.hasSuffix("-"), media: [], sets: sets)
        }
    }
    private func ids(_ x: [Exercise]) -> String { x.map(\.exId).joined(separator: " ") }

    private func next(_ s: String, at: String?) -> String? {
        let x = list(s)
        return nextSet(x, at: at).map { x[$0.exercise].exId + "\($0.set + 1)" }
    }

    func testNextSetFollowsWhatYouTicked() {
        XCTAssertEqual(next("A2 B C1 D", at: "C"), "C2", "the one you're on")
        XCTAssertEqual(next("A2 B C2 D", at: "C"), "D1", "then the one after it")
        XCTAssertEqual(next("A2 B C2 D2", at: "D"), "B1", "then what you passed over")
        XCTAssertEqual(next("A2 C B1", at: "C"), "C1", "a started one you skipped waits its turn")
        XCTAssertEqual(next("A2 C2 B1", at: "C"), "B2")
        XCTAssertEqual(next("A2 B- C", at: "B"), "C1", "deleted the one you were on")
        XCTAssertEqual(next("A2 B C", at: "gone"), "B1")
        XCTAssertNil(next("A2 B2", at: "B"))
    }

    func testSkip() {
        XCTAssertEqual(skipPast(list("A B C"), 0), 1)
        XCTAssertEqual(skipPast(list("A B2 C- D"), 0), 3, "past the finished and deleted ones")
        XCTAssertNil(skipPast(list("A B2"), 0), "nothing left to do first")
    }

    func testYourOrderSurvivesACoachChange() {
        func plan(_ s: String) -> [ExerciseDef] { s.split(separator: " ").map { ExerciseDef(exId: String($0), name: String($0)) } }
        XCTAssertEqual(ids(ordered(list("A B N C"), like: ["C", "B", "A"])), "C B N A", "a new one stays after the one it followed")
        XCTAssertEqual(ids(mergeInYourOrder(list("C1 A B"), plan: plan("A B N C"), prevPlan: plan("A B C"))), "C A B N")
        XCTAssertEqual(ids(mergeInYourOrder(list("C A B"), plan: plan("B A C"), prevPlan: plan("A B C"))), "B A C", "the coach moved them")
        XCTAssertEqual(ids(mergeInYourOrder(list("C A B"), plan: plan("A C"), prevPlan: plan("A B C"))), "C A", "one dropped")
        XCTAssertEqual(ids(mergeInYourOrder(list("C B A"), plan: plan("A N C"), prevPlan: plan("A B C"))), "C N A", "B swapped for N")
        XCTAssertEqual(ids(mergeInYourOrder(list("C B A"), plan: plan("A C N"), prevPlan: plan("A B C"))), "C N A", "wherever the coach put it")
        XCTAssertEqual(ids(mergeInYourOrder(list("C B1 A"), plan: plan("A N C"), prevPlan: plan("A B C"))), "C B N A", "after what you'd done of B")
    }

    func testPastExercisesForAddExercise() throws {
        let w = try decodeWorkouts(Data(#"""
        {"workouts": [
         {"docId": "a", "status": "done", "assignedFor": "2026-12-01", "exercises": [], "log": [
           {"exId": "1", "name": "Squat", "sets": [{"lbs": 185, "reps": 5, "done": true}]},
           {"exId": "2", "name": "Dead hang", "timed": true, "sets": [{"lbs": "", "reps": 40, "done": true}]}]},
         {"docId": "b", "status": "done", "assignedFor": "2026-12-08", "exercises": [], "log": [
           {"exId": "3", "name": "squat ", "note": "sore", "sets": [{"lbs": 205, "reps": 5, "done": true}, {"lbs": 225, "reps": 5}]},
           {"exId": "4", "name": "Lunge", "sets": [{"lbs": 40, "reps": 8}]}]}]}
        """#.utf8))
        let past = pastExercises(w)
        XCTAssertEqual(past.map(\.name), ["squat", "Dead hang"], "latest first, once each, only what was done")
        XCTAssertEqual(past[0].sets, [LoggedSet(lbs: .number(205), reps: .number(5), done: false, custom: nil)])
        XCTAssertEqual(past[0].note, "")
        XCTAssertTrue(past[1].timed)
        XCTAssertTrue(past.allSatisfy { $0.exId.hasPrefix("u-") })
        let new = newExercise("Goblet squat")
        XCTAssertEqual(new.sets, [LoggedSet(lbs: .blank, reps: .number(8), done: false, custom: nil)], "you pick the weight")
        XCTAssertEqual(ids(mergePlan(list("A1") + [new], plan: [ExerciseDef(exId: "A", name: "A")])), "A " + new.exId,
                       "a coach change keeps it")
    }

    func testSaveSendsWhatTheWebSends() throws {
        let ex = exercises(of: try workouts()[0])
        let save = WiloAPI.Save(docId: "11-dec-legs", log: ex, logBase: 1, status: "in progress",
                                updatedAt: Date(timeIntervalSince1970: 0))
        let out = try JSONSerialization.jsonObject(with: JSONEncoder().encode(save)) as! [String: Any]
        XCTAssertEqual(out["docId"] as? String, "11-dec-legs")
        XCTAssertEqual(out["updatedAt"] as? String, "1970-01-01T00:00:00.000Z")
        XCTAssertNil(out["finishedAt"], "nothing sent for what isn't set")
        let log = out["log"] as! [[String: Any]]
        let sets = log[1]["sets"] as! [[String: Any]]
        XCTAssertEqual(sets[0]["lbs"] as? String, "", "blank goes back as \"\"")
        XCTAssertEqual((log[0]["sets"] as! [[String: Any]])[1]["lbs"] as? Int, 235)
        XCTAssertEqual(log[2]["removed"] as? Bool, true)
    }

    func testChangeEvents() {
        XCTAssertTrue(isChangeEvent("data: changed"))
        XCTAssertFalse(isChangeEvent(": ping"))
        XCTAssertFalse(isChangeEvent(""))
    }
}
