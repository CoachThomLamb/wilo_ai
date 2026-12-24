import Foundation
import XCTest
@testable import WiloCore

/// The web tracker's merge cases (tests/fixtures/merge_plan.json), run against the Swift port. The same file runs in
/// tests/fe/merge_test.mjs, so the web and the app can't drift apart.
final class MergePlanTests: XCTestCase {
    enum V: Decodable, Equatable {
        case n(Double), b(Bool)
        init(from d: Decoder) throws {
            let c = try d.singleValueContainer()
            if let b = try? c.decode(Bool.self) { self = .b(b) } else { self = .n(try c.decode(Double.self)) }
        }
    }

    struct Case: Decodable {
        var name: String
        var current: [ExerciseDef]
        var plan: [ExerciseDef]
        var prevPlan: [ExerciseDef]
        var expect: [String]
        var sets: [String: [[V]]]?
        var media: [String: [Media]]?
        var fields: [String: [String: String]]?
    }

    static var fixtures: URL {
        // ios/WiloCore/Tests/WiloCoreTests/ → the repo root
        URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../../../tests/fixtures").standardized
    }

    func view(_ m: [Exercise]) -> [String] {
        m.map { "\($0.exId):\($0.name):\($0.sets.filter(\.done).count)/\($0.sets.count)\($0.removed ? ":removed" : "")" }
    }

    func testFixtureCases() throws {
        struct File: Decodable { var cases: [Case] }
        let data = try Data(contentsOf: Self.fixtures.appendingPathComponent("merge_plan.json"))
        let cases = try JSONDecoder().decode(File.self, from: data).cases
        XCTAssertGreaterThan(cases.count, 5)
        for c in cases {
            let m = mergePlan(c.current.map { makeExercise($0) }, plan: c.plan, prevPlan: c.prevPlan)
            XCTAssertEqual(view(m), c.expect, c.name)
            let by = { (id: String) in m.first { $0.exId == id }! }
            for (id, sets) in c.sets ?? [:] {
                let got = by(id).sets.map { [V.n($0.lbs.value ?? -1), V.n($0.reps.value ?? -1), V.b($0.done)] }
                XCTAssertEqual(got, sets, c.name)
            }
            for (id, media) in c.media ?? [:] { XCTAssertEqual(by(id).media, media, c.name) }
            for (id, fields) in c.fields ?? [:] {
                if let note = fields["note"] { XCTAssertEqual(by(id).note, note, c.name) }
                if let field = fields["custom_name"] { XCTAssertEqual(by(id).custom_name, field, c.name) }
                if let cue = fields["cue"] { XCTAssertEqual(by(id).cue, cue, c.name) }
            }
        }
    }
}
