import XCTest
@testable import WiloCore

/// What Siri says for "What's next" and "Log my set".
final class SpeechTests: XCTestCase {
    let squat = Speech.Set(exercise: "Squat", setLabel: "Set 2 of 3", weight: "205", amount: "5")
    let hang = Speech.Set(exercise: "Dead hang", setLabel: "Set 1 of 2", weight: nil, amount: "45", amountUnit: "s")

    func testNoWorkoutAndFinished() {
        XCTAssertEqual(Speech.noWorkout, "No workout for today yet. Ask Wilo to plan one.")
        XCTAssertEqual(Speech.finished, "Today's workout is finished. Nice work.")
    }

    func testNextSetWithWeight() {
        XCTAssertEqual(Speech.next(squat), "Squat, set 2 of 3: 205 pounds for 5 reps.")
    }

    func testNextTimedSet() {
        XCTAssertEqual(Speech.next(hang), "Dead hang, set 1 of 2: 45 seconds.")
        var weighted = hang
        weighted.weight = "20"
        XCTAssertEqual(Speech.next(weighted), "Dead hang, set 1 of 2: 20 pounds for 45 seconds.")
    }

    func testNextBodyweightAndOneRep() {
        let pushups = Speech.Set(exercise: "Push-up", setLabel: "Set 1 of 3", weight: "0", amount: "12")
        XCTAssertEqual(Speech.next(pushups), "Push-up, set 1 of 3: 12 reps.", "weight 0 isn't spoken")
        let single = Speech.Set(exercise: "Deadlift", setLabel: "Set 1 of 1", weight: "315", amount: "1")
        XCTAssertEqual(Speech.next(single), "Deadlift, set 1 of 1: 315 pounds for 1 rep.")
    }

    func testNextWithCue() {
        var s = squat
        s.cue = "Brace hard · Slow down"
        XCTAssertEqual(Speech.next(s), "Squat, set 2 of 3: 205 pounds for 5 reps. Brace hard. Slow down.")
        s.cue = "Go deep!"
        XCTAssertEqual(Speech.next(s), "Squat, set 2 of 3: 205 pounds for 5 reps. Go deep!", "no extra full stop")
    }

    func testNextWhileResting() {
        XCTAssertEqual(Speech.next(squat, restLeft: 90), "Rest 1 minute 30 seconds more. Squat, set 2 of 3: 205 pounds for 5 reps.")
        XCTAssertEqual(Speech.next(squat, restLeft: 45), "Rest 45 seconds more. Squat, set 2 of 3: 205 pounds for 5 reps.")
        XCTAssertEqual(Speech.next(squat, restLeft: 120), "Rest 2 minutes more. Squat, set 2 of 3: 205 pounds for 5 reps.")
        XCTAssertEqual(Speech.next(squat, restLeft: 0), "Squat, set 2 of 3: 205 pounds for 5 reps.", "a rest that's over")
        XCTAssertEqual(Speech.next(squat, restLeft: -5), "Squat, set 2 of 3: 205 pounds for 5 reps.")
    }

    func testNextAllDone() {
        XCTAssertEqual(Speech.next(nil), "That's every set. Finish the workout in the app when you're ready.")
        XCTAssertEqual(Speech.next(nil, restLeft: 60), Speech.allDone, "no rest talk once every set is done")
    }

    func testLoggedWithNextSetAndRest() {
        XCTAssertEqual(Speech.logged(pr: false, next: squat, restLeft: 90),
                       "Logged. Rest 1 minute 30 seconds. Next: Squat, set 2 of 3: 205 pounds for 5 reps.")
        XCTAssertEqual(Speech.logged(pr: false, next: hang, restLeft: nil), "Logged. Next: Dead hang, set 1 of 2: 45 seconds.")
        XCTAssertEqual(Speech.logged(pr: false, next: hang, restLeft: 0), "Logged. Next: Dead hang, set 1 of 2: 45 seconds.")
    }

    func testLoggedLastSet() {
        XCTAssertEqual(Speech.logged(pr: false, next: nil, restLeft: 90),
                       "Logged. That was the last set. Finish the workout in the app when you're ready.")
    }

    func testLoggedPR() {
        XCTAssertEqual(Speech.logged(pr: true, next: squat, restLeft: 120),
                       "Logged. New personal record! Rest 2 minutes. Next: Squat, set 2 of 3: 205 pounds for 5 reps.")
        XCTAssertEqual(Speech.logged(pr: true, next: nil),
                       "Logged. New personal record! That was the last set. Finish the workout in the app when you're ready.")
    }
}
