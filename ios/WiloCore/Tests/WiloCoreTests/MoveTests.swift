import Foundation
import XCTest
@testable import WiloCore

/// Reschedule: the day arithmetic, what's on a day, and the call to the server.
final class MoveTests: XCTestCase {
    private func workout(_ id: String, _ day: String, _ status: String = "planned") -> Workout {
        Workout(docId: id, name: id, status: status, assignedFor: day, exercises: [], log: [])
    }

    func testAPickedDayIsTheSameDayInEveryTimeZone() {
        for id in ["America/Toronto", "Pacific/Kiritimati", "Pacific/Pago_Pago", "Asia/Kolkata", "America/Sao_Paulo"] {
            let zone = TimeZone(identifier: id)!
            // The clock changes, a leap day, the year's end.
            for day in ["2026-03-08", "2026-11-01", "2028-02-29", "2026-12-31", "2027-01-01"] {
                XCTAssertEqual(dayDate(day, zone: zone).map { pickedDay($0, zone: zone) }, day, id)
            }
        }
        XCTAssertNil(dayDate(""))
        let late = ISO8601DateFormatter().date(from: "2026-12-24T03:30:00Z")!   // 10:30 pm on the 23rd in Toronto
        XCTAssertEqual(pickedDay(late, zone: TimeZone(identifier: "America/Toronto")!), "2026-12-23")
    }

    func testTheSuggestedDayIsTheNextOneOrTodayForAMissedWorkout() {
        XCTAssertEqual(suggestedDay(from: "2026-12-31", today: "2026-12-31"), "2027-01-01")
        XCTAssertEqual(suggestedDay(from: "2027-01-04", today: "2026-12-31"), "2027-01-05")
        XCTAssertEqual(suggestedDay(from: "2026-12-20", today: "2026-12-31"), "2026-12-31")
    }

    func testMovingOntoAnOccupiedDayKeepsBoth() {
        var ws = [workout("legs", "2026-12-23"), workout("push", "2026-12-24"), workout("pull", "2026-12-24", "done")]
        XCTAssertEqual(others(ws, on: "2026-12-24", except: "legs").map(\.docId), ["pull", "push"])
        XCTAssertEqual(others(ws, on: "2026-12-23", except: "legs"), [])
        ws[0].assignedFor = "2026-12-24"
        XCTAssertNil(todaysWorkout(ws, today: "2026-12-23"), "gone from its old day")
        XCTAssertEqual(timeline(ws).map(\.docId), ["pull", "legs", "push"], "all three on the new one")
    }

    func testAheadIsALaterDayWithNothingTicked() {
        var x = newExercise("Squat")
        XCTAssertTrue(isAhead(day: "2026-12-24", today: "2026-12-23", exercises: [x]))
        XCTAssertFalse(isAhead(day: "2026-12-23", today: "2026-12-23", exercises: [x]))
        XCTAssertFalse(isAhead(day: "2026-12-22", today: "2026-12-23", exercises: [x]))
        XCTAssertFalse(isAhead(day: nil, today: "2026-12-23", exercises: [x]))
        x.sets[0].done = true
        XCTAssertFalse(isAhead(day: "2026-12-24", today: "2026-12-23", exercises: [x]), "you're doing it today")
    }

    func testMoveSendsTheDayAndReportsARefusal() async throws {
        let c = URLSessionConfiguration.ephemeral
        c.protocolClasses = [StubServer.self]
        let api = WiloAPI(base: URL(string: "https://stub.invalid")!, session: URLSession(configuration: c)) { "tok" }
        StubServer.answer = (200, #"{"ok":true,"assignedFor":"2026-12-24"}"#)
        try await api.move(docId: "legs", to: "2026-12-24")
        XCTAssertEqual(StubServer.path, "/tracker/move")
        XCTAssertEqual(StubServer.auth, "Bearer tok")
        XCTAssertEqual(StubServer.sent, ["docId": "legs", "day": "2026-12-24"])
        for (status, error) in [(409, "not planned"), (404, "not found")] {   // finished or started; someone else's
            StubServer.answer = (status, #"{"ok":false,"error":"\#(error)"}"#)
            do {
                try await api.move(docId: "legs", to: "2026-12-24")
                XCTFail("refused moves throw")
            } catch let f as WiloAPI.Failure {
                XCTAssertEqual(f.status, status)
                XCTAssertEqual(f.message, error)
                XCTAssertFalse(f.stale)
            }
        }
    }
}

private final class StubServer: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var answer = (200, "{}")
    nonisolated(unsafe) static var path: String?
    nonisolated(unsafe) static var auth: String?
    nonisolated(unsafe) static var sent: [String: String]?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Self.path = request.url?.path
        Self.auth = request.value(forHTTPHeaderField: "Authorization")
        if let s = request.httpBodyStream {
            s.open()
            var buf = [UInt8](repeating: 0, count: 1024)
            let n = s.read(&buf, maxLength: buf.count)
            Self.sent = try? JSONDecoder().decode([String: String].self, from: Data(buf.prefix(max(n, 0))))
        }
        let r = HTTPURLResponse(url: request.url!, statusCode: Self.answer.0, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(Self.answer.1.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
