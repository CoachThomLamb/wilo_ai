import Foundation

// Personal records (#236), the same rule as the web tracker's mergeRecords (fe/index.html) and wilo/data.py
// merge_records, checked against the same cases (tests/fixtures/records_cases.json):
// - A set is a PR unless an earlier set of the same exercise was at least as heavy AND at least as many reps
//   (best 20x10: then 20x11 and 25x10 are PRs, 20x9 isn't). Bodyweight and timed work the same.
// - Left and right are separate (a custom value of l / left / r / right); other custom values are ignored.
// - A weighted set of over 100 reps is a typo ("45x703") and skipped.
// - First time doing an exercise: recorded, no PR.
// The app compares the sets on screen with GET /tracker/records?exclude=<this workout>, so a PR shows the moment
// its set is checked, not only on Finish.

/// One record: a weight and reps (or seconds) that no other set of the exercise beats.
public struct RecordPoint: Codable, Equatable, Sendable {
    public var lbs: Double
    public var reps: Double
    public init(lbs: Double, reps: Double) { self.lbs = lbs; self.reps = reps }
}

/// The records per exercise key ("bench|", "meadows row|left"), as GET /tracker/records sends them.
public typealias Records = [String: [RecordPoint]]

/// A new personal record in a workout.
public struct PR: Equatable, Sendable {
    public var key: String
    public var name: String
    public var custom: String
    public var timed: Bool
    public var lbs: Double
    public var reps: Double

    /// "Squat: 205 × 5", "Pull up: 9 reps", "Plank: 60s", "Row (left): 55 × 10".
    public var line: String {
        let who = name + (custom.isEmpty ? "" : " (\(custom))")
        let l = Amount.number(lbs).description, r = Amount.number(reps).description
        if timed { return "\(who): " + (lbs > 0 ? "\(l) lbs × " : "") + "\(r)s" }
        return "\(who): " + (lbs > 0 ? "\(l) × \(r)" : "\(r) reps")
    }
}

/// Exercise name (+ custom value), case and spacing ignored.
public func recordKey(_ name: String, _ custom: String = "") -> String {
    func norm(_ s: String) -> String {
        s.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }
    return norm(name) + "|" + norm(custom)
}

/// "left" / "right" for a side-like custom value, else "".
func side(_ custom: String?) -> String {
    switch (custom ?? "").trimmingCharacters(in: .whitespaces).lowercased() {
    case "l", "left": return "left"
    case "r", "right": return "right"
    default: return ""
    }
}

/// The key a set's record is kept under: the side only when the exercise has a custom field.
public func recordKey(_ x: Exercise, _ s: LoggedSet) -> String {
    recordKey(x.name, x.custom_name == nil ? "" : side(s.custom))
}

private func beats(_ a: RecordPoint, _ b: RecordPoint) -> Bool { a.lbs >= b.lbs && a.reps >= b.reps }

/// The points no other point beats, lightest first.
func front(_ points: [RecordPoint]) -> [RecordPoint] {
    var out: [RecordPoint] = []
    for p in points where !out.contains(where: { beats($0, p) }) {
        out = out.filter { !beats(p, $0) } + [p]
    }
    return out.sorted { ($0.lbs, $0.reps) < ($1.lbs, $1.reps) }
}

/// Fold one workout's log into the records: the new records and this workout's PRs.
public func mergeRecords(_ records: Records, _ log: [Exercise]) -> (records: Records, prs: [PR]) {
    var groups: [String: (name: String, custom: String, timed: Bool, pts: [RecordPoint])] = [:]
    var order: [String] = []
    for x in log where !x.removed {
        for s in x.sets {
            let lbs = s.lbs.value ?? 0, reps = s.reps.value ?? 0
            guard s.done, reps > 0, !(lbs > 0 && reps > 100) else { continue }
            let custom = x.custom_name == nil ? "" : side(s.custom)
            let k = recordKey(x.name, custom)
            if groups[k] == nil { groups[k] = (x.name, custom, x.timed, []); order.append(k) }
            groups[k]!.pts.append(RecordPoint(lbs: lbs, reps: reps))
        }
    }
    var out = records, prs: [PR] = []
    for k in order {
        let g = groups[k]!, old = records[k] ?? []
        if !old.isEmpty {
            for p in front(g.pts) where !old.contains(where: { beats($0, p) }) {
                prs.append(PR(key: k, name: g.name, custom: g.custom, timed: g.timed, lbs: p.lbs, reps: p.reps))
            }
        }
        out[k] = front(old + g.pts)
    }
    return (out, prs)
}

/// Whether set `s` of `x` is one of `prs` (so its row gets the trophy).
public func isPR(_ x: Exercise, _ s: LoggedSet, in prs: [PR]) -> Bool {
    guard s.done, !x.removed else { return false }
    let k = recordKey(x, s), lbs = s.lbs.value ?? 0, reps = s.reps.value ?? 0
    return prs.contains { $0.key == k && $0.lbs == lbs && $0.reps == reps }
}

/// The body of GET /tracker/records.
public func decodeRecords(_ data: Data) throws -> Records {
    struct Body: Decodable { var exercises: Records? }
    return try JSONDecoder().decode(Body.self, from: data).exercises ?? [:]
}
