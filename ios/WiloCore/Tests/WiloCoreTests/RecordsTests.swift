import Foundation
import XCTest
@testable import WiloCore

/// Personal records (#236): the same cases the web tracker and wilo/data.py run (tests/fixtures/records_cases.json).
final class RecordsTests: XCTestCase {
    struct Case: Decodable {
        var name: String
        var records: Records
        var log: [ExerciseDef]
        var prs: [[Double]]
        var front: [String: [[Double]]]
    }

    func testSharedCases() throws {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().appendingPathComponent("../../../../tests/fixtures/records_cases.json").standardized
        struct File: Decodable { var cases: [Case] }
        let cases = try JSONDecoder().decode(File.self, from: Data(contentsOf: url)).cases
        XCTAssertFalse(cases.isEmpty)
        for c in cases {
            let (records, prs) = mergeRecords(c.records, c.log.map { makeExercise($0) })
            XCTAssertEqual(prs.map { [$0.lbs, $0.reps] }, c.prs, c.name + ": prs")
            for (k, pts) in c.front {
                XCTAssertEqual(records[k]?.map { [$0.lbs, $0.reps] }, pts, c.name + ": " + k)
            }
        }
    }

    func testRowFlagAndLine() {
        var squat = makeExercise(try! JSONDecoder().decode(ExerciseDef.self, from: Data(
            #"{"exId":"x1","name":"Squat","sets":[{"lbs":185,"reps":5,"done":true},{"lbs":205,"reps":5,"done":true},{"lbs":225,"reps":5}]}"#.utf8)))
        let records: Records = ["squat|": [RecordPoint(lbs: 195, reps: 5)]]
        var prs = mergeRecords(records, [squat]).prs
        XCTAssertEqual(prs.map(\.line), ["Squat: 205 × 5"])
        XCTAssertFalse(isPR(squat, squat.sets[0], in: prs))
        XCTAssertTrue(isPR(squat, squat.sets[1], in: prs))
        // Checking the heavier set moves the trophy to it.
        squat.sets[2].done = true
        prs = mergeRecords(records, [squat]).prs
        XCTAssertFalse(isPR(squat, squat.sets[1], in: prs))
        XCTAssertTrue(isPR(squat, squat.sets[2], in: prs))
    }
}
