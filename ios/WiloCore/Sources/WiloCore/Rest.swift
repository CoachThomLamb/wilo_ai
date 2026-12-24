import Foundation

// Rest between sets, per exercise: what you chose for it, else what the coach planned, else the phone's default.

/// How an exercise's rest is remembered: by name, so it holds in every workout that has the exercise.
public func restKey(_ name: String) -> String {
    name.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
}

/// Seconds to rest after a set; 0 is no rest. A phone with the timer off stays quiet whatever the coach planned, but
/// not for an exercise you gave a rest yourself.
public func restSeconds(_ name: String, chosen: [String: Int], coach: Int?, standard: Int) -> Int {
    if let mine = chosen[restKey(name)] { return max(0, mine) }
    return standard == 0 ? 0 : max(0, coach ?? standard)
}

/// The end of a rest under way when its length changes: counted from when it began. Nil once that has passed.
public func restEnd(from start: Date, seconds: Int, now: Date = Date()) -> Date? {
    let end = start.addingTimeInterval(TimeInterval(seconds))
    return seconds > 0 && end > now ? end : nil
}
