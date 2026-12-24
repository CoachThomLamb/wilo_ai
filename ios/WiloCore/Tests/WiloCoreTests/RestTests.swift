import XCTest
@testable import WiloCore

final class RestTests: XCTestCase {
    func testYoursThenTheCoachsThenTheDefault() {
        let mine = [restKey("Squat"): 180, restKey("Plank"): 0]
        XCTAssertEqual(restSeconds("Squat", chosen: mine, coach: 60, standard: 90), 180)
        XCTAssertEqual(restSeconds(" squat ", chosen: mine, coach: nil, standard: 90), 180)
        XCTAssertEqual(restSeconds("Plank", chosen: mine, coach: 60, standard: 90), 0)
        XCTAssertEqual(restSeconds("Leg curl", chosen: mine, coach: 60, standard: 90), 60)
        XCTAssertEqual(restSeconds("Leg curl", chosen: mine, coach: 0, standard: 90), 0)
        XCTAssertEqual(restSeconds("Leg curl", chosen: mine, coach: nil, standard: 90), 90)
    }

    func testTimerOffSilencesTheCoachsRestButNotYours() {
        XCTAssertEqual(restSeconds("Leg curl", chosen: [:], coach: 60, standard: 0), 0)
        XCTAssertEqual(restSeconds("Squat", chosen: ["squat": 120], coach: nil, standard: 0), 120)
    }

    func testChangingARestUnderWay() {
        let start = Date(timeIntervalSince1970: 1000), now = start.addingTimeInterval(70)
        XCTAssertEqual(restEnd(from: start, seconds: 120, now: now), start.addingTimeInterval(120))
        XCTAssertNil(restEnd(from: start, seconds: 60, now: now))
        XCTAssertNil(restEnd(from: start, seconds: 0, now: now))
    }

    func testReadsTheCoachsRest() throws {
        let x = try JSONDecoder().decode(ExerciseDef.self, from: Data(#"{"name": "Squat", "rest_seconds": 150}"#.utf8))
        XCTAssertEqual(x.rest_seconds, 150)
        XCTAssertNil(try JSONDecoder().decode(ExerciseDef.self, from: Data(#"{"name": "Squat"}"#.utf8)).rest_seconds)
    }
}
