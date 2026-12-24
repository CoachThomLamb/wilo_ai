import Foundation

// The tracker's logic, ported from fe/index.html. The cases both run are in tests/fixtures/ (#279): change one side,
// and the other side's tests say so.

/// An exercise from the plan or the log, ready to log (makeExercise). Sets come from the def's list, or `count` sets
/// of the plan's starting weight and reps (or seconds). A def with no exId is one you added: "u-" ids.
/// Unlike the web's makeExercise, `timed` from the server counts too: on Postgres a plan says `timed`, not `target`.
public func makeExercise(_ def: ExerciseDef, newId: () -> String = { "u-" + UUID().uuidString.prefix(8).lowercased() }) -> Exercise {
    let timed = def.timed == true || def.target?.duration_sec != nil
    let defaultLbs = Amount.number(def.start_weight_lbs ?? 0)
    let defaultReps = Amount.number(Double(timed ? (def.target?.duration_sec?.first ?? 0) : (def.target?.reps ?? 10)))
    let sets: [LoggedSet]
    switch def.sets {
    case .list(let l):
        sets = l.map { LoggedSet(lbs: $0.lbs ?? defaultLbs, reps: $0.reps ?? defaultReps, done: $0.done ?? false, custom: $0.custom) }
    case .count(let n):
        sets = Array(repeating: LoggedSet(lbs: defaultLbs, reps: defaultReps, done: false, custom: nil), count: max(n, 1))
    case nil:
        sets = [LoggedSet(lbs: defaultLbs, reps: defaultReps, done: false, custom: nil)]
    }
    return Exercise(exId: def.exId ?? newId(), name: def.name, timed: timed, cue: def.cue ?? "", note: def.note ?? "",
                    custom_name: def.custom_name, removed: def.removed ?? false, media: def.media ?? [], sets: sets)
}

/// The coach changed the workout you're on (#68, #145): merge the new plan into what you've logged (mergePlan).
/// - Logged (done) sets stay as logged; the sets still to do come from the new plan. The plan's done flags are ignored.
/// - Exercises match by exId. Your rename and your custom field stay unless this change set them (`prevPlan`: the plan before).
/// - Your note, deletion and form videos stay; the cue is the plan's.
/// - A started exercise the plan dropped keeps its logged sets, first. One you added ("u-") stays, at the end.
public func mergePlan(_ current: [Exercise], plan: [ExerciseDef], prevPlan: [ExerciseDef] = []) -> [Exercise] {
    var used = Set<Int>()
    let merged: [Exercise] = plan.map { def in
        var fresh = makeExercise(def)
        for i in fresh.sets.indices { fresh.sets[i].done = false }
        guard let j = current.indices.first(where: { !used.contains($0) && current[$0].exId == fresh.exId }) else { return fresh }
        used.insert(j)
        let old = current[j]
        let logged = old.sets.filter(\.done)
        let before = prevPlan.first { $0.exId == fresh.exId }
        // The coach renamed it, or set its custom field: theirs. Otherwise yours stays.
        if before == nil || before?.name == fresh.name { fresh.name = old.name }
        if before == nil || before?.custom_name == fresh.custom_name { fresh.custom_name = old.custom_name ?? (before == nil ? fresh.custom_name : nil) }
        fresh.note = old.note.isEmpty ? fresh.note : old.note
        fresh.removed = old.removed
        fresh.media = old.media
        fresh.sets = logged + fresh.sets.dropFirst(logged.count)
        return fresh
    }
    let rest = current.indices.filter { !used.contains($0) }.map { current[$0] }
    let dropped = rest.filter { !$0.exId.hasPrefix("u-") && !$0.removed && $0.sets.contains(where: \.done) }
        .map { x -> Exercise in var x = x; x.sets = x.sets.filter(\.done); return x }
    let added = rest.filter { $0.exId.hasPrefix("u-") }
    return dropped + merged + added
}

/// The next set when you're at exercise `at` (the last one you ticked, or the one a skip put in front): the rest of it,
/// then the ones after it, then whatever is left from the top. With no `at`, by what's ticked alone (below).
public func nextSet(_ exercises: [Exercise], at: String?) -> (exercise: Int, set: Int)? {
    guard let at, let here = exercises.firstIndex(where: { $0.exId == at }) else { return nextSet(exercises) }
    func open(_ e: Int, onward: Bool = false) -> (exercise: Int, set: Int)? {
        let x = exercises[e]
        guard !x.removed else { return nil }
        let after = (x.sets.lastIndex(where: \.done) ?? -1) + 1
        return (x.sets[after...].firstIndex { !$0.done } ?? (onward ? nil : x.sets.firstIndex { !$0.done })).map { (e, $0) }
    }
    if let n = open(here, onward: true) { return n }
    for e in exercises.indices.dropFirst(here + 1) { if let n = open(e) { return n } }
    for e in exercises.indices { if let n = open(e) { return n } }
    return nil
}

/// Where the next set is: the first set not done, in order, skipping exercises you took out. Nil when every set is done.
/// The first set not done after the furthest one done, so a skipped set doesn't pull you back to it. When
/// nothing is left after that, the first set not done (the ones skipped).
public func nextSet(_ exercises: [Exercise]) -> (exercise: Int, set: Int)? {
    var open: [(exercise: Int, set: Int)] = []
    var furthest = -1
    for (e, x) in exercises.enumerated() where !x.removed {
        for (i, s) in x.sets.enumerated() {
            if s.done { furthest = max(furthest, e * 10_000 + i) }
            else { open.append((e, i)) }
        }
    }
    return open.first { $0.exercise * 10_000 + $0.set > furthest } ?? open.first
}

// MARK: Your order (Skip, Reorder)

private func hasOpen(_ x: Exercise) -> Bool { !x.removed && x.sets.contains { !$0.done } }

/// Skip: where exercise `e` goes, right after the next one with sets left. Nil when there's none.
public func skipPast(_ exercises: [Exercise], _ e: Int) -> Int? {
    exercises.indices.dropFirst(e + 1).first { hasOpen(exercises[$0]) }
}

/// The first exercise from the top with sets left.
public func firstOpen(_ exercises: [Exercise]) -> String? { exercises.first(where: hasOpen)?.exId }

/// `exercises` in the order of `ids`. One that isn't in `ids` (new, or taken out) stays after the one it followed.
public func ordered(_ exercises: [Exercise], like ids: [String]) -> [Exercise] {
    var out = ids.compactMap { id in exercises.first { $0.exId == id } }
    for (i, x) in exercises.enumerated() where !out.contains(where: { $0.exId == x.exId }) {
        let before = i == 0 ? nil : out.firstIndex { $0.exId == exercises[i - 1].exId }
        out.insert(x, at: before.map { $0 + 1 } ?? 0)
    }
    return out
}

/// mergePlan, keeping the order you put the exercises in, unless this change is the coach moving them.
public func mergeInYourOrder(_ current: [Exercise], plan: [ExerciseDef], prevPlan: [ExerciseDef] = []) -> [Exercise] {
    let merged = mergePlan(current, plan: plan, prevPlan: prevPlan)
    let new = plan.compactMap(\.exId), old = prevPlan.compactMap(\.exId)
    if old.filter(new.contains) != new.filter(old.contains) { return merged }
    // One put in place of another takes its place in your order too: the only one in and the only one out, or the same
    // place in the plan.
    var ids = current.map(\.exId)
    let gone = old.filter { !new.contains($0) }, came = new.filter { !old.contains($0) && !ids.contains($0) }
    for id in came {
        let i = new.firstIndex(of: id)!
        let out = gone.count == 1 && came.count == 1 ? gone[0] : old.indices.contains(i) && gone.contains(old[i]) ? old[i] : nil
        if let out, let at = ids.firstIndex(of: out) { ids.insert(id, at: at + 1) }
    }
    return ordered(merged, like: ids)
}

// MARK: + Add Exercise

/// The exercises you've done, latest first, one per name (any case): each as you last did it, with those sets to do
/// again. For + Add Exercise to offer.
public func pastExercises(_ workouts: [Workout]) -> [Exercise] {
    var seen = Set<String>(), out: [Exercise] = []
    for w in timeline(workouts).reversed() {
        for x in w.log.map({ makeExercise($0) }) where !x.removed {
            let name = x.name.trimmingCharacters(in: .whitespaces), did = x.sets.filter(\.done)
            guard !name.isEmpty, !did.isEmpty, seen.insert(name.lowercased()).inserted else { continue }
            out.append(newExercise(name, like: x, sets: did))
        }
    }
    return out
}

/// An exercise you add yourself, with an id of its own ("u-", as on the web). One you've never done starts with a set
/// of 8 and no weight: you pick it.
public func newExercise(_ name: String, like x: Exercise? = nil, sets: [LoggedSet] = []) -> Exercise {
    let sets = sets.isEmpty ? [LoggedSet(lbs: .blank, reps: .number(8), done: false, custom: nil)] : sets
    return Exercise(exId: "u-" + UUID().uuidString.prefix(8).lowercased(), name: name, timed: x?.timed ?? false, cue: "",
                    note: "", custom_name: x?.custom_name, removed: false, media: [],
                    sets: sets.map { var s = $0; s.done = false; return s })
}

/// "Squat 225×5", "Push-up 12 reps", "Dead hang 45s": a set as the lock screen and the chat say it.
public func setText(_ x: Exercise, _ i: Int) -> String {
    let s = x.sets[i]
    let weighted = (s.lbs.value ?? 0) > 0
    if x.timed { return "\(x.name) " + (weighted ? "\(s.lbs) lbs × " : "") + "\(s.reps)s" }
    return weighted ? "\(x.name) \(s.lbs)×\(s.reps)" : "\(x.name) \(s.reps) reps"
}

/// The workout the app opens on (#181): today's, in progress before planned before done. Nil on a day with none.
public func todaysWorkout(_ workouts: [Workout], today: String) -> Workout? {
    let rank = ["in progress": 0, "planned": 1, "done": 2]
    return workouts.filter { $0.assignedFor?.prefix(10) == today.prefix(10) }
        .min { (rank[$0.status] ?? 3, $0.docId) < (rank[$1.status] ?? 3, $1.docId) }
}

/// What the screen starts from for a workout: its log if something was logged, else its plan.
public func exercises(of w: Workout) -> [Exercise] {
    (w.log.isEmpty ? w.exercises : w.log).map { makeExercise($0) }
}

// MARK: Timeline (‹ day ›), like the web's buildTimeline (fe/index.html)

/// A workout's day, YYYY-MM-DD: its assignedFor, or the day it was finished if it has none. Empty when neither.
public func dayKey(_ w: Workout) -> String {
    if let a = w.assignedFor, a.count >= 10 { return String(a.prefix(10)) }
    if let f = w.finishedAt, let d = parseISODate(f) { return localDay(d) }
    return ""
}

/// Every workout, oldest first. On the same day: done first (in the order finished), then in progress, then planned.
public func timeline(_ workouts: [Workout]) -> [Workout] {
    let rank = ["done": 0, "in progress": 1, "planned": 2]
    return workouts.sorted {
        let a = (dayKey($0), rank[$0.status] ?? 3, $0.finishedAt ?? "", $0.docId)
        let b = (dayKey($1), rank[$1.status] ?? 3, $1.finishedAt ?? "", $1.docId)
        return a < b
    }
}

/// YYYY-MM-DD in the phone's time zone.
public func localDay(_ d: Date, calendar: Calendar = .current) -> String {
    let c = calendar.dateComponents([.year, .month, .day], from: d)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

/// "Today", or the day itself ("Mon, Dec 14"): short, to fit the one top bar. "No date" for an empty key.
public func dayLabel(_ key: String, today: String, calendar: Calendar = .current) -> String {
    let f = DateFormatter()
    f.calendar = calendar
    f.timeZone = calendar.timeZone
    f.dateFormat = "yyyy-MM-dd"
    guard let d = f.date(from: key), let t = f.date(from: today) else { return "No date" }
    let diff = calendar.dateComponents([.day], from: t, to: d).day ?? 0
    f.setLocalizedDateFormatFromTemplate("EEEMMMd")
    let date = f.string(from: d)
    return diff == 0 ? "Today" : date
}

// MARK: Reschedule

private func gregorian(_ zone: TimeZone) -> Calendar {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = zone
    return c
}

/// Noon on a YYYY-MM-DD day in the phone's time zone, for a date picker: noon exists on every day, so a clock change
/// can't push it to the day before or after. Nil for anything else.
public func dayDate(_ key: String, zone: TimeZone = .current) -> Date? {
    let p = key.prefix(10).split(separator: "-").compactMap { Int($0) }
    guard p.count == 3 else { return nil }
    return gregorian(zone).date(from: DateComponents(year: p[0], month: p[1], day: p[2], hour: 12))
}

/// The day a picked date is on, YYYY-MM-DD, whatever calendar the phone is set to (assignedFor is always Gregorian).
public func pickedDay(_ d: Date, zone: TimeZone = .current) -> String { localDay(d, calendar: gregorian(zone)) }

/// The day Reschedule starts on: the day after the workout's, or today for one whose day has passed.
public func suggestedDay(from day: String, today: String) -> String {
    guard day >= today, let d = dayDate(day), let next = gregorian(.current).date(byAdding: .day, value: 1, to: d) else { return today }
    return pickedDay(next)
}

/// The other workouts on a day. Moving one there leaves them alone: a day can hold several.
public func others(_ workouts: [Workout], on day: String, except docId: String) -> [Workout] {
    timeline(workouts).filter { $0.docId != docId && dayKey($0) == day }
}

/// A workout for a later day with nothing ticked: not today's, so today's screen, the lock screen and Siri leave it out.
public func isAhead(day: String?, today: String, exercises: [Exercise]) -> Bool {
    guard let day, day.count >= 10 else { return false }
    return day.prefix(10) > today.prefix(10) && !exercises.contains { $0.sets.contains(where: \.done) }
}

// MARK: A new day

/// No set logged for this long, and a workout from an earlier day is over (training past midnight isn't).
public let quietAfter: TimeInterval = 4 * 3600

/// Whether an unfinished workout was left open: its day has passed and nothing was logged for a while. A workout
/// belongs to its day.
public func leftOpen(day: String?, today: String, lastLogged: Date?, now: Date = Date()) -> Bool {
    guard let day, day.count >= 10, day.prefix(10) < today.prefix(10) else { return false }
    return lastLogged.map { now.timeIntervalSince($0) >= quietAfter } ?? true
}

/// The next planned workout after today, to offer on a day with none.
public func nextPlanned(_ workouts: [Workout], today: String) -> Workout? {
    timeline(workouts).first { $0.status == "planned" && dayKey($0) > today }
}

/// The latest planned workout you didn't get to, from the last week.
public func missed(_ workouts: [Workout], today: String) -> Workout? {
    guard let d = dayDate(today), let from = gregorian(.current).date(byAdding: .day, value: -7, to: d) else { return nil }
    return timeline(workouts).last { $0.status == "planned" && dayKey($0) < today && dayKey($0) >= pickedDay(from) }
}

/// Whether the server time `a` is before `b`: a copy fetched before the last save landed. False when either is missing.
public func isOlder(_ a: String?, than b: String?) -> Bool {
    guard let a = a.flatMap(parseISODate), let b = b.flatMap(parseISODate) else { return false }
    return a < b
}

private func parseISODate(_ s: String) -> Date? {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = f.date(from: s) { return d }
    f.formatOptions = [.withInternetDateTime]
    return f.date(from: s)
}

// MARK: Rebase (a stale save, 409)

/// The phone's unsent edits put on top of a newer server copy: what changed between `sent` (the log as the server
/// last had it) and `local` is applied to `server`, set by set and field by field; everything else is the server's.
/// An exercise added on the phone (not in `sent`) is appended. Used when a save is refused as stale.
public func rebase(local: [Exercise], sent: [Exercise], server: [Exercise]) -> [Exercise] {
    var out = server
    for l in local {
        guard let s = sent.first(where: { $0.exId == l.exId }) else {
            if !out.contains(where: { $0.exId == l.exId }) { out.append(l) }
            continue
        }
        if l == s { continue }
        guard let i = out.firstIndex(where: { $0.exId == l.exId }) else { out.append(l); continue }
        if l.name != s.name { out[i].name = l.name }
        if l.timed != s.timed { out[i].timed = l.timed }
        if l.cue != s.cue { out[i].cue = l.cue }
        if l.note != s.note { out[i].note = l.note }
        if l.custom_name != s.custom_name { out[i].custom_name = l.custom_name }
        if l.removed != s.removed { out[i].removed = l.removed }
        if l.media != s.media { out[i].media = l.media }
        // Cut down to the sets you'd done (Replace): yours, not the server's longer list by position, plus any set
        // ticked somewhere else meanwhile.
        if l.sets.count < s.sets.count {
            let ticked = out[i].sets.enumerated().filter { k, set in set.done && !(k < s.sets.count && s.sets[k].done) }
            out[i].sets = l.sets + ticked.map(\.element)
            continue
        }
        for (k, set) in l.sets.enumerated() where k >= s.sets.count || set != s.sets[k] {
            if k < out[i].sets.count { out[i].sets[k] = set } else { out[i].sets.append(set) }
        }
    }
    return out
}

// MARK: Show, don't tell (#305)

/// The cards that changed from `old` to `new`, by exId, for a short highlight: a new exercise, or one whose name,
/// cue, sets, weights or reps changed. Ticking (done) doesn't count, nor does an exercise taken out.
public func changedCards(old: [Exercise], new: [Exercise]) -> Set<String> {
    func shape(_ x: Exercise) -> Exercise {
        var x = x
        for i in x.sets.indices { x.sets[i].done = false }
        return x
    }
    var out = Set<String>()
    for x in new where !x.removed {
        guard let was = old.first(where: { $0.exId == x.exId }), !was.removed else { out.insert(x.exId); continue }
        if shape(was) != shape(x) { out.insert(x.exId) }
    }
    return out
}

/// Near the end, with sets left unticked: the last exercise is started, or three quarters of the sets are done.
/// That's when "Remove what I skipped" is worth a button.
public func nearTheEnd(_ exercises: [Exercise]) -> Bool {
    let shown = exercises.filter { !$0.removed }
    let sets = shown.flatMap(\.sets)
    let done = sets.filter(\.done).count
    guard done > 0, done < sets.count else { return false }
    return shown.last?.sets.contains(where: \.done) == true || done * 4 >= sets.count * 3
}

/// A total for the screen, "12,345". Safe for any number typed: converting one too long for an Int would crash.
public func whole(_ n: Double) -> String { n.rounded().formatted(.number.precision(.fractionLength(0))) }

/// One line of the end screen: an exercise you did, its sets ticked and the weight moved (lbs × reps).
public struct DidLine: Equatable, Sendable {
    public var name: String
    public var sets: Int
    public var lbs: Double
}

/// What you did, for the end screen: each exercise with a set ticked, in order.
public func whatYouDid(_ exercises: [Exercise]) -> [DidLine] {
    exercises.filter { !$0.removed }.compactMap { x in
        let done = x.sets.filter(\.done)
        guard !done.isEmpty else { return nil }
        let lbs = x.timed ? 0 : done.reduce(0) { $0 + ($1.lbs.value ?? 0) * ($1.reps.value ?? 0) }
        return DidLine(name: x.name, sets: done.count, lbs: lbs)
    }
}
