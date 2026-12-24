import Foundation

/// A set's weight, reps or seconds as the server sends it: a number, or "" when blank (a bodyweight set has no lbs).
/// A key that's missing altogether is `nil` where it's optional: then the exercise's default fills it in.
public enum Amount: Codable, Equatable, Sendable, CustomStringConvertible {
    case blank
    case number(Double)

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let n = try? c.decode(Double.self), n.isFinite {
            self = .number(n)
        } else if let s = try? c.decode(String.self) {
            let t = s.trimmingCharacters(in: .whitespaces)
            self = Amount(typed: t)
        } else if c.decodeNil() {
            self = .blank
        } else {
            throw DecodingError.dataCorruptedError(in: c, debugDescription: "a set value: a number or a string")
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .blank: try c.encode("")
        case .number(let n) where n == n.rounded() && abs(n) < 1e15: try c.encode(Int(n))
        case .number(let n): try c.encode(n)
        }
    }

    /// What was typed ("22.5", or "22,5" where that's the decimal sign); blank when it isn't a number.
    public init(typed text: String) {
        let n = Double(text.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: "."))
        self = n.flatMap { $0.isFinite ? .number($0) : nil } ?? .blank
    }

    public var value: Double? { if case .number(let n) = self { return n } else { return nil } }

    /// 225, 22.5, or "" when blank.
    public var description: String {
        switch self {
        case .blank: return ""
        // A number too long for an Int is shown as it is: converting it would crash.
        case .number(let n): return n == n.rounded() && abs(n) < 1e15 ? String(Int(n)) : String(n)
        }
    }
}

/// A form video or photo on an exercise (#152).
public struct Media: Codable, Equatable, Sendable {
    public var key: String
    public var type: String
    public var at: String?
}

/// One set as a plan or a log has it. Every field may be missing in a plan; makeExercise fills in defaults.
public struct SetDef: Codable, Equatable, Sendable {
    public var lbs: Amount?
    public var reps: Amount?
    public var done: Bool?
    public var custom: String?

    enum CodingKeys: String, CodingKey { case lbs, reps, done, custom }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        lbs = try c.decodeIfPresent(Amount.self, forKey: .lbs)
        reps = try c.decodeIfPresent(Amount.self, forKey: .reps)
        done = try? c.decodeIfPresent(Bool.self, forKey: .done)
        custom = lenientText(c, .custom)
    }
}

/// A free-form value the server may send as text or a number (a custom field like an incline height of 30).
func lenientText<K: CodingKey>(_ c: KeyedDecodingContainer<K>, _ key: K) -> String? {
    if let s = try? c.decodeIfPresent(String.self, forKey: key) { return s }
    if let n = try? c.decodeIfPresent(Double.self, forKey: key) { return Amount.number(n).description }
    if let b = try? c.decodeIfPresent(Bool.self, forKey: key) { return String(b) }
    return nil
}

/// The plan's sets: a count (an older plan) or a list.
public enum SetsDef: Codable, Equatable, Sendable {
    case count(Int)
    case list([SetDef])

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let n = try? c.decode(Int.self) { self = .count(n) } else { self = .list(try c.decode([SetDef].self)) }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .count(let n): try c.encode(n)
        case .list(let l): try c.encode(l)
        }
    }
}

public struct Target: Codable, Equatable, Sendable {
    public var reps: Int?
    public var duration_sec: [Int]?
}

/// An exercise as a workout doc has it, in the plan (`exercises`) or the log (`log`): what makeExercise reads.
public struct ExerciseDef: Codable, Equatable, Sendable {
    public var exId: String?
    public var name: String
    public var sets: SetsDef?
    public var target: Target?
    public var start_weight_lbs: Double?
    public var timed: Bool?
    public var cue: String?
    public var note: String?
    public var custom_name: String?
    public var removed: Bool?
    public var media: [Media]?
    /// Rest between sets, in seconds, when the coach set one in the plan (0: none).
    public var rest_seconds: Int?
}

/// A workout doc from GET /tracker/workouts: the coach's plan (`exercises`) and what was logged (`log`).
public struct Workout: Codable, Equatable, Sendable, Identifiable {
    public var docId: String
    public var name: String?
    public var status: String          // planned, in progress, done
    public var assignedFor: String?    // YYYY-MM-DD
    /// "bad", "good" or "great" (the faces on Finish); the server keeps it as text.
    public var rating: String?
    public var note: String?
    public var createdAt: String?
    public var startedAt: String?
    public var updatedAt: String?
    public var finishedAt: String?
    public var exercises: [ExerciseDef]
    public var log: [ExerciseDef]
    /// How many times the coach changed the plan, and how many of those the log has merged in.
    public var changes: Int?
    public var logBase: Int?

    public var id: String { docId }
    public var planVersion: Int { changes ?? 0 }
}

/// A set on screen.
public struct LoggedSet: Codable, Equatable, Sendable {
    public var lbs: Amount
    public var reps: Amount       // seconds, for a timed exercise
    public var done: Bool
    public var custom: String?
}

/// An exercise on screen, and in the log the tracker saves (buildLog). Keyed by exId only (#193).
public struct Exercise: Codable, Equatable, Sendable, Identifiable {
    public var exId: String
    public var name: String
    public var timed: Bool
    public var cue: String
    public var note: String
    public var custom_name: String?
    public var removed: Bool
    public var media: [Media]
    public var sets: [LoggedSet]

    public var id: String { exId }
}
