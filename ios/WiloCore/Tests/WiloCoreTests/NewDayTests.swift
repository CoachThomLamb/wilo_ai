import XCTest
@testable import WiloCore

final class NewDayTests: XCTestCase {
    private func w(_ id: String, _ day: String, _ status: String = "planned") throws -> Workout {
        try JSONDecoder().decode(Workout.self, from: Data(
            #"{"docId": "\#(id)", "status": "\#(status)", "assignedFor": "\#(day)", "exercises": [], "log": []}"#.utf8))
    }

    func testLeftOpen() {
        let now = Date(timeIntervalSince1970: 1_000_000), hour: TimeInterval = 3600
        func open(_ day: String?, _ ago: TimeInterval?) -> Bool {
            leftOpen(day: day, today: "2026-12-24", lastLogged: ago.map { now.addingTimeInterval(-$0) }, now: now)
        }
        XCTAssertTrue(open("2026-12-22", 40 * hour))
        XCTAssertTrue(open("2026-12-23", nil))
        XCTAssertFalse(open("2026-12-23", 1 * hour), "training past midnight")
        XCTAssertFalse(open("2026-12-24", 9 * hour), "today's stays open all day")
        XCTAssertFalse(open("2026-12-25", 9 * hour))
        XCTAssertFalse(open(nil, 9 * hour))
    }

    func testWhatToOfferOnAnEmptyDay() throws {
        let all = [try w("later", "2026-12-28"), try w("next", "2026-12-26"), try w("done", "2026-12-25", "done"),
                   try w("missed", "2026-12-22"), try w("older", "2026-12-20"), try w("ancient", "2026-11-01")]
        XCTAssertEqual(nextPlanned(all, today: "2026-12-24")?.docId, "next")
        XCTAssertEqual(missed(all, today: "2026-12-24")?.docId, "missed")
        XCTAssertNil(missed([all[5]], today: "2026-12-24"), "too long ago")
        XCTAssertNil(nextPlanned([all[2], all[3]], today: "2026-12-24"))
    }
}
