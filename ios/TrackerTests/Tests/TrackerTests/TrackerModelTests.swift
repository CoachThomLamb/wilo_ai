import XCTest
@testable import Tracker
import WiloCore

/// The app's own TrackerModel against a server in memory. exIds repeat across the workouts, as the real ones do.
@MainActor
final class TrackerModelTests: XCTestCase {
    private var dir: URL!

    override func setUp() async throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("tracker-" + UUID().uuidString)
        TrackerModel.draftDir = dir
        LiveActivity.card = nil
        RestAlert.next = nil
    }

    override func tearDown() async throws { try? FileManager.default.removeItem(at: dir) }

    // MARK: Helpers

    private func day(_ n: Int) -> String { localDay(Calendar.current.date(byAdding: .day, value: n, to: Date())!) }

    private func ex(_ id: String, _ name: String, _ done: [Bool]) -> [String: Any] {
        ["exId": id, "name": name, "sets": done.map { ["lbs": 100, "reps": 5, "done": $0] as [String: Any] }]
    }

    private func doc(_ id: String, _ d: Int, _ status: String, _ xs: [[String: Any]]) -> [String: Any] {
        ["docId": id, "name": id, "status": status, "assignedFor": day(d), "exercises": xs,
         "log": status == "planned" ? [] : xs, "updatedAt": "2020-01-01T00:00:00.000Z"]
    }

    private var today: [String: Any] { doc("today", 0, "planned", [ex("x1", "Squat", [false, false, false]), ex("x2", "Row", [false, false])]) }
    private var past: [String: Any] { doc("past", -2, "done", [ex("x1", "Bench", [true, true])]) }
    private var missed: [String: Any] { doc("missed", -1, "planned", [ex("x1", "Deadlift", [false, false, false])]) }

    /// A phone on today's workout, started, with `sets` ticked and saved.
    private func training(_ docs: [[String: Any]], sets: Int = 1) async -> TrackerModel {
        FakeServer.reset(docs)
        let t = relaunch()
        await t.refresh()
        t.start()
        for s in 0..<sets { t.toggle(0, s) }
        return t
    }

    private func relaunch() -> TrackerModel { TrackerModel(session: Session(api: FakeServer.api)) }

    private func done(_ t: TrackerModel) -> Int { t.current?.exercises.flatMap(\.sets).filter(\.done).count ?? -1 }

    /// Sets ticked in the server's copy.
    private func onServer(_ id: String) -> Int {
        (FakeServer.doc(id)["log"] as? [[String: Any]] ?? []).flatMap { $0["sets"] as? [[String: Any]] ?? [] }
            .filter { $0["done"] as? Bool == true }.count
    }

    private func wait(_ seconds: Double = 5, _ what: String = "", until ok: () -> Bool) async {
        let end = Date().addingTimeInterval(seconds)
        while !ok(), Date() < end { try? await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(ok(), "timed out: " + what)
    }

    // MARK: Other days

    func testAnotherDayWithNoSignalKeepsTheSetsYouLogged() async {
        let t = await training([past, today], sets: 2)
        FakeServer.saveDown = true
        await t.go(-1)
        XCTAssertEqual(t.current?.docId, "past")
        await t.goToday()
        XCTAssertEqual(t.current?.docId, "today")
        XCTAssertEqual(done(t), 2)
        FakeServer.saveDown = false
        await t.refresh()
        await wait(5, "sent") { self.onServer("today") == 2 }
    }

    func testAnotherDayWithNoSignalSurvivesTheAppBeingClosed() async {
        let t = await training([past, today], sets: 2)
        FakeServer.saveDown = true
        await t.go(-1)
        let u = relaunch()
        XCTAssertEqual(u.current?.docId, "today")
        XCTAssertEqual(done(u), 2)
        XCTAssertTrue(u.current?.isActive == true)
        FakeServer.saveDown = false
        await u.refresh()
        await wait(5, "sent") { self.onServer("today") == 2 }
    }

    func testStaysOnAnotherDayWhoseEditsCantBeSaved() async {
        let open = doc("past", -2, "done", [ex("x1", "Bench", [true, false])])
        let t = await training([open, today])
        await t.go(-1)
        FakeServer.saveDown = true
        t.toggle(0, 1)
        await t.goToday()
        XCTAssertEqual(t.current?.docId, "past")
        XCTAssertTrue(t.statusIsError)
        FakeServer.saveDown = false
        await t.goToday()
        XCTAssertEqual(t.current?.docId, "today")
        XCTAssertEqual(onServer("past"), 2)
    }

    func testComingBackPicksUpTheWorkout() async {
        let t = await training([past, today])
        await t.go(-1)
        XCTAssertEqual(LiveActivity.card, "today")
        XCTAssertNotNil(t.restUntil, "looking at another day doesn't end the rest")
        await t.refresh()
        await t.goToday()
        XCTAssertTrue(t.current?.isActive == true)
        XCTAssertEqual(done(t), 1)
        XCTAssertEqual(LiveActivity.card, "today")
        XCTAssertFalse(t.browsing)
    }

    func testEditsBeforeTheFirstTickAreThereOnComingBack() async {
        FakeServer.reset([past, today])
        let t = relaunch()
        await t.refresh()
        t.setLbs(0, 0, .number(135))
        await t.go(-1)
        await t.goToday()
        XCTAssertEqual(t.current?.exercises[0].sets[0].lbs, .number(135))
    }

    func testACoachChangeWhileAwayIsMergedOnComingBack() async {
        let t = await training([past, today])
        await wait(5, "saved") { self.onServer("today") == 1 }
        await t.go(-1)
        FakeServer.change("today") { d in
            d["exercises"] = (d["exercises"] as! [[String: Any]]) + [["exId": "x3", "name": "Curl", "sets": [["lbs": 20, "reps": 10]]]]
            d["changes"] = 1
        }
        await t.refresh()
        await t.goToday()
        XCTAssertEqual(t.current?.exercises.map(\.name), ["Squat", "Row", "Curl"])
        XCTAssertEqual(done(t), 1)
        XCTAssertTrue(t.current?.isActive == true)
    }

    func testFixingAnotherDaysLastSetLeavesTheCardAndTheRest() async {
        let open = doc("past", -2, "done", [ex("x1", "Bench", [true, false])])
        let t = await training([open, today])
        let rest = t.restUntil
        await t.go(-1)
        t.toggle(0, 1)
        XCTAssertEqual(LiveActivity.card, "today")
        XCTAssertEqual(t.restUntil, rest)
        XCTAssertEqual(RestAlert.next, "today")
    }

    // MARK: Lock screen and Siri

    func testDoneOnTheLockScreenGoesToItsOwnWorkout() async {
        let t = await training([missed, today])
        await t.go(-1)
        XCTAssertEqual(t.current?.docId, "missed")
        await t.checkFromLockScreen(docId: "today", exId: "x1", set: 1)
        await t.adjustFromLockScreen(docId: "today", exId: "x1", set: 2, field: "lbs", steps: 1)
        XCTAssertEqual(done(t), 0)
        XCTAssertEqual(onServer("missed"), 0)
        XCTAssertEqual(onServer("today"), 2)
        await t.goToday()
        XCTAssertEqual(done(t), 2)
        XCTAssertEqual(t.current?.exercises[0].sets[2].lbs, .number(105))
    }

    func testSiriReadsTheWorkoutsWhenJustWoken() async {
        FakeServer.reset([past, today])
        let said = await Spoken.next(relaunch())
        XCTAssertTrue(said.hasPrefix("Squat, set 1 of 3"), said)
    }

    func testSiriSaysSoWhenItCantReachWilo() async {
        FakeServer.reset([past, today])
        FakeServer.down = true
        let said = await Spoken.next(relaunch())
        XCTAssertTrue(said.hasPrefix("I can't reach Wilo"), said)
    }

    func testSiriWithNothingPlanned() async {
        FakeServer.reset([past])
        let said = await Spoken.next(relaunch())
        XCTAssertTrue(said.hasPrefix("No workout for today"), said)
    }

    func testSiriStaysOnYourWorkoutWhileYouLookAtAnotherDay() async {
        let t = await training([missed, today])
        await t.go(-1)
        let next = await Spoken.next(t)
        XCTAssertTrue(next.contains("Squat, set 2 of 3"), next)
        let logged = await Spoken.logged(t)
        XCTAssertTrue(logged.contains("Next: Squat, set 3 of 3"), logged)
        XCTAssertEqual(onServer("today"), 2)
        XCTAssertEqual(onServer("missed"), 0)
        XCTAssertEqual(t.current?.docId, "missed", "the day on screen stays")
    }

    // MARK: Saving

    func testAFailedSaveGoesWhenWiloAnswersAgain() async {
        let t = await training([today], sets: 0)
        FakeServer.saveDown = true
        t.toggle(0, 0)
        await wait(5, "failed") { t.statusIsError }
        await t.refresh()
        XCTAssertTrue(t.statusIsError, "still not sent: still says so")
        FakeServer.saveDown = false
        await t.refresh()
        await wait(5, "sent") { self.onServer("today") == 1 && !t.statusIsError }
        XCTAssertEqual(t.current?.unsent, false)
    }

    func testAnEditDuringASaveIsntAnError() async {
        let t = await training([today], sets: 0)
        FakeServer.saveDelay = 0.6
        t.toggle(0, 0)
        try? await Task.sleep(for: .seconds(2.3))   // the quiet save is on its way
        t.toggle(0, 1)
        for _ in 0..<30 {
            XCTAssertFalse(t.statusIsError, t.status)
            try? await Task.sleep(for: .milliseconds(50))
        }
        await wait(5, "both sent") { self.onServer("today") == 2 }
        XCTAssertEqual(FakeServer.saves.count, 2)
    }

    func testUntickingYourOnlySetIsSaved() async {
        let t = await training([today])
        await wait(5, "ticked") { self.onServer("today") == 1 }
        t.toggle(0, 0)
        await wait(5, "unticked") { self.onServer("today") == 0 }
        await t.refresh()
        XCTAssertEqual(done(t), 0)
    }

    func testAStaleSaveKeepsBothAndWhatYouTypedMeanwhile() async {
        let t = await training([today])
        await wait(5, "saved") { self.onServer("today") == 1 }
        FakeServer.change("today") { d in
            var log = d["log"] as! [[String: Any]]
            log[1]["note"] = "from the web"
            d["log"] = log
        }
        FakeServer.saveDelay = 0.4
        t.toggle(0, 1)
        try? await Task.sleep(for: .seconds(2.2))   // refused, and going again with the web's note
        t.toggle(0, 2)
        await wait(8, "all three") { self.onServer("today") == 3 }
        XCTAssertEqual((FakeServer.doc("today")["log"] as! [[String: Any]])[1]["note"] as? String, "from the web")
        await wait(5, "settled") { t.current?.unsent == false }
        XCTAssertEqual(t.current?.exercises[1].note, "from the web")
    }

    func testAnOldCopyFetchedBeforeTheSaveDoesntUntickIt() async {
        let t = await training([today])
        await wait(5, "saved") { t.current?.unsent == false }
        t.apply(try! decodeWorkouts(JSONSerialization.data(withJSONObject: ["workouts": [today]])))
        XCTAssertEqual(done(t), 1)
    }

    func testAQuietSaveDoesntReopenAWorkoutFinishedOnTheWeb() async {
        let t = await training([today])
        await wait(5, "saved") { self.onServer("today") == 1 }
        FakeServer.change("today") { $0["status"] = "done" }
        t.toggle(0, 1)
        await wait(5, "saved") { self.onServer("today") == 2 }
        XCTAssertEqual(FakeServer.doc("today")["status"] as? String, "done")
    }

    func testSigningOutSendsWhatsLoggedFirst() async {
        let t = await training([past, today])
        FakeServer.saveDown = true
        await t.go(-1)
        let couldnt = await t.sendAll()
        XCTAssertFalse(couldnt)
        FakeServer.saveDown = false
        let sent = await t.sendAll()
        XCTAssertTrue(sent)
        XCTAssertEqual(onServer("today"), 1)
        t.signedOut()
        XCTAssertNil(relaunch().current)
    }

    // MARK: Finish

    func testTheEndScreenKeepsTheWorkoutYouFinished() async {
        let t = await training([today, doc("zsecond", 0, "planned", [ex("x1", "Curl", [false])])])
        let f = await t.finish(rating: "good")
        await t.refresh()
        XCTAssertEqual(t.current?.docId, "zsecond")
        XCTAssertEqual(f?.workout.docId, "today")
        XCTAssertEqual(f?.stats.done, 1)
        XCTAssertEqual(FakeServer.doc("today")["status"] as? String, "done")
    }

    func testFinishAndReopen() async {
        let t = await training([today])
        let failed = await { FakeServer.saveDown = true; return await t.finish(rating: nil) }()
        XCTAssertNil(failed)
        XCTAssertEqual(t.current?.finished, false)
        FakeServer.saveDown = false
        _ = await t.finish(rating: nil)
        await t.refresh()
        XCTAssertEqual(t.current?.finished, true)
        XCTAssertNil(LiveActivity.card)
        await t.reopen()
        await t.refresh()
        XCTAssertEqual(t.current?.finished, false)
        XCTAssertEqual(FakeServer.doc("today")["status"] as? String, "in progress")
        XCTAssertEqual(done(t), 1)
    }

    // MARK: A slip of the keypad

    func testAHugeNumberDoesntCrashNowOrOnTheNextLaunch() async {
        let t = await training([today])
        t.setLbs(0, 1, Amount(typed: "9999999999999999999"))
        XCTAssertFalse(LiveActivity.state(t.current!).weight!.isEmpty)
        XCTAssertFalse(LiveActivity.state(relaunch().current!).weight!.isEmpty)
    }
}
