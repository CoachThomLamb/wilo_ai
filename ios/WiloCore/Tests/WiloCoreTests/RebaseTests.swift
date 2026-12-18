import XCTest
@testable import WiloCore

/// A save refused as stale (409): the phone's unsent edits go on top of the newer server copy.
final class RebaseTests: XCTestCase {
    func set(_ lbs: Double, _ reps: Double, done: Bool = false) -> LoggedSet {
        LoggedSet(lbs: .number(lbs), reps: .number(reps), done: done, custom: nil)
    }

    func ex(_ id: String, _ name: String, _ sets: [LoggedSet]) -> Exercise {
        Exercise(exId: id, name: name, timed: false, cue: "", note: "", custom_name: nil, removed: false, media: [], sets: sets)
    }

    func testKeepsTheServersEditsAndThePhonesUnsentOnes() {
        let sent = [ex("x1", "Bench", [set(135, 5), set(155, 5)]), ex("x2", "Row", [set(100, 8)])]
        // The web changed set 2's weight and renamed Row; the phone checked set 1 and added a set to Row.
        let server = [ex("x1", "Bench", [set(135, 5), set(165, 5)]), ex("x2", "Cable row", [set(100, 8)])]
        let local = [ex("x1", "Bench", [set(135, 5, done: true), set(155, 5)]), ex("x2", "Row", [set(100, 8), set(100, 8)])]
        let out = rebase(local: local, sent: sent, server: server)
        XCTAssertEqual(out[0].sets, [set(135, 5, done: true), set(165, 5)])
        XCTAssertEqual(out[1].name, "Cable row")
        XCTAssertEqual(out[1].sets.count, 2)
    }

    func testNothingUnsentIsTheServerCopy() {
        let sent = [ex("x1", "Bench", [set(135, 5)])]
        let server = [ex("x1", "Bench", [set(185, 3, done: true)])]
        XCTAssertEqual(rebase(local: sent, sent: sent, server: server), server)
    }

    func testAnExerciseAddedOnThePhoneIsAppended() {
        let sent = [ex("x1", "Bench", [set(135, 5)])]
        let added = ex("x2", "Curl", [set(25, 12, done: true)])
        let out = rebase(local: sent + [added], sent: sent, server: sent)
        XCTAssertEqual(out.map(\.exId), ["x1", "x2"])
    }
}
