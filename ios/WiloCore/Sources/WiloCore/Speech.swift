import Foundation

/// What Siri says for "What's next" and "Log my set" (SiriIntents.swift), as plain text from plain values, so
/// `swift test` covers it. The app's `Spoken` reads the tracker and the lock screen card's state and passes them in.
public enum Speech {
    /// The next set, as the lock screen card shows it.
    public struct Set: Equatable, Sendable {
        public var exercise: String
        /// "Set 2 of 3".
        public var setLabel: String
        /// "205"; nil or "0" when the set has no weight.
        public var weight: String?
        /// Reps, or seconds when `amountUnit` is "s".
        public var amount: String
        public var amountUnit: String
        /// The coach's cue and note, joined with " · "; empty when there's none.
        public var cue: String

        public init(exercise: String, setLabel: String, weight: String?, amount: String, amountUnit: String = "reps",
                    cue: String = "") {
            self.exercise = exercise
            self.setLabel = setLabel
            self.weight = weight
            self.amount = amount
            self.amountUnit = amountUnit
            self.cue = cue
        }
    }

    public static let noWorkout = "No workout for today yet. Ask Wilo to plan one."
    public static let finished = "Today's workout is finished. Nice work."
    public static let allDone = "That's every set. Finish the workout in the app when you're ready."

    /// "What's next": `next` is nil when every set is done; `restLeft` is the rest timer's seconds left.
    public static func next(_ next: Set?, restLeft: Int? = nil) -> String {
        guard let s = next else { return allDone }
        var parts: [String] = []
        if let left = restLeft, left > 0 { parts.append("Rest \(duration(left)) more.") }
        parts.append("\(s.exercise), \(s.setLabel.lowercased()): \(amounts(s)).")
        if !s.cue.isEmpty {
            let cue = s.cue.replacingOccurrences(of: " · ", with: ". ")
            parts.append(".!?".contains(cue.last ?? ".") ? cue : cue + ".")
        }
        return parts.joined(separator: " ")
    }

    /// "Log my set", after the set is checked: `next` is the set after it, nil when that was the last one.
    public static func logged(pr: Bool, next: Set?, restLeft: Int? = nil) -> String {
        let logged = pr ? "Logged. New personal record!" : "Logged."
        guard let after = next else {
            return "\(logged) That was the last set. Finish the workout in the app when you're ready."
        }
        let restText = restLeft.flatMap { $0 > 0 ? " Rest \(duration($0))." : nil } ?? ""
        return "\(logged)\(restText) Next: \(after.exercise), \(after.setLabel.lowercased()): \(amounts(after))."
    }

    /// "205 pounds for 5 reps", "45 seconds", "12 reps".
    static func amounts(_ s: Set) -> String {
        let unit = s.amountUnit == "s" ? "seconds" : (s.amount == "1" ? "rep" : "reps")
        let amount = "\(s.amount) \(unit)"
        guard let w = s.weight, w != "0" else { return amount }
        return "\(w) pounds for \(amount)"
    }

    /// "45 seconds", "1 minute", "2 minutes 30 seconds".
    static func duration(_ seconds: Int) -> String {
        if seconds < 60 { return "\(seconds) seconds" }
        let m = seconds / 60, r = seconds % 60
        let mins = m == 1 ? "1 minute" : "\(m) minutes"
        return r == 0 ? mins : "\(mins) \(r) seconds"
    }
}
