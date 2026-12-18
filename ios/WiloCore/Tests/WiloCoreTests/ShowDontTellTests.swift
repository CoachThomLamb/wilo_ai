import XCTest
@testable import WiloCore

/// #305: which cards light up after a coach change, when "Remove what I skipped" shows, and the end screen's lines.
final class ShowDontTellTests: XCTestCase {
    func set(_ lbs: Double, _ reps: Double, done: Bool = false) -> LoggedSet {
        LoggedSet(lbs: .number(lbs), reps: .number(reps), done: done, custom: nil)
    }

    func ex(_ id: String, _ name: String, _ sets: [LoggedSet], removed: Bool = false, timed: Bool = false) -> Exercise {
        Exercise(exId: id, name: name, timed: timed, cue: "", note: "", custom_name: nil, removed: removed, media: [], sets: sets)
    }

    func testNewExerciseNewSetAndNewWeightLightUp() {
        let old = [ex("a", "Bench", [set(135, 5)]), ex("b", "Row", [set(100, 8)]), ex("c", "Curl", [set(25, 12)])]
        let new = [ex("a", "Bench", [set(135, 5), set(135, 5)]), ex("b", "Row", [set(110, 8)]), ex("c", "Curl", [set(25, 12)]),
                   ex("d", "Fly", [set(30, 12)])]
        XCTAssertEqual(changedCards(old: old, new: new), ["a", "b", "d"])
    }

    func testTickingAndTakingOutDontLightUp() {
        let old = [ex("a", "Bench", [set(135, 5)]), ex("b", "Row", [set(100, 8)])]
        let new = [ex("a", "Bench", [set(135, 5, done: true)]), ex("b", "Row", [set(100, 8)], removed: true)]
        XCTAssertEqual(changedCards(old: old, new: new), [])
    }

    func testNearTheEnd() {
        let fresh = [ex("a", "Bench", [set(135, 5), set(135, 5)]), ex("b", "Row", [set(100, 8)])]
        XCTAssertFalse(nearTheEnd(fresh))
        // Skipped bench, on the last exercise: near the end.
        XCTAssertTrue(nearTheEnd([fresh[0], ex("b", "Row", [set(100, 8, done: true), set(100, 8)])]))
        // Everything ticked: nothing to remove.
        XCTAssertFalse(nearTheEnd([ex("a", "Bench", [set(135, 5, done: true)])]))
        // One of four, first exercise: not yet.
        XCTAssertFalse(nearTheEnd([ex("a", "Bench", [set(1, 1, done: true), set(1, 1), set(1, 1)]), ex("b", "Row", [set(1, 1)])]))
    }

    func testWhatYouDid() {
        let exs = [ex("a", "Bench", [set(135, 5, done: true), set(155, 5, done: true), set(165, 3)]),
                   ex("b", "Row", [set(100, 8)]),
                   ex("c", "Plank", [set(0, 45, done: true)], timed: true)]
        XCTAssertEqual(whatYouDid(exs), [DidLine(name: "Bench", sets: 2, lbs: 1450), DidLine(name: "Plank", sets: 1, lbs: 0)])
    }
}
