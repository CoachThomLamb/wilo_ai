import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

/// The lock screen and Dynamic Island (M2): the next set with − / + for weight and reps, Done, the coach's cue, and
/// the rest countdown after a set. Done and − / + run in the app, which saves at once. When every set is done it
/// says so, and tapping opens the app to finish.
struct WorkoutLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: WorkoutActivity.self) { context in
            LockScreenView(docId: context.attributes.docId, name: context.attributes.workoutName, state: context.state,
                           resting: Self.resting(context))
                .activityBackgroundTint(Theme.stone)
                .activitySystemActionForegroundColor(Theme.moss)
        } dynamicIsland: { context in
            let s = context.state
            let resting = Self.resting(context)
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Group {
                        if let until = resting {
                            RestClock(until: until, width: 36).foregroundStyle(Theme.moss)
                        } else {
                            Text(s.allDone ? "Done" : s.setLabel).foregroundStyle(.secondary)
                        }
                    }
                    .font(.caption.monospacedDigit())
                    .padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Text("\(s.done)/\(s.total)")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        .padding(.trailing, 4)
                }
                DynamicIslandExpandedRegion(.center) {
                    Text(s.allDone ? "All sets done" : s.exercise)
                        .font(.headline).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    if s.allDone {
                        Text("Open Wilo to finish.").font(.subheadline)
                    } else {
                        HStack(spacing: 10) {
                            Amounts(docId: context.attributes.docId, state: s)
                            Spacer(minLength: 4)
                            CheckBox(docId: context.attributes.docId, state: s, size: 44)
                        }
                        .padding(.horizontal, 4)
                    }
                }
            } compactLeading: {
                Image(systemName: resting == nil ? "dumbbell.fill" : "timer").foregroundStyle(Theme.moss)
            } compactTrailing: {
                if let until = resting {
                    RestClock(until: until, width: 36).font(.caption.monospacedDigit()).foregroundStyle(Theme.moss)
                } else {
                    Text(s.allDone ? "✓" : "\(s.done)/\(s.total)")
                        .font(.caption.monospacedDigit()).foregroundStyle(Theme.moss)
                }
            } minimal: {
                Image(systemName: s.allDone ? "checkmark" : resting == nil ? "dumbbell.fill" : "timer")
                    .foregroundStyle(Theme.moss)
            }
            .keylineTint(Theme.moss)
        }
    }

    /// When the rest ends: nil when not resting, or once the card has gone stale (the rest is over).
    static func resting(_ context: ActivityViewContext<WorkoutActivity>) -> Date? {
        guard !context.isStale, let until = context.state.restUntil, until > .now else { return nil }
        return until
    }
}

private struct LockScreenView: View {
    let docId: String
    let name: String
    let state: WorkoutActivity.ContentState
    let resting: Date?

    /// One status line on top, so the card fits the height iOS allows: a new PR, else the exercise's custom field
    /// (seat 4, band) and the coach's cue. No "set done" line: the marks already show it (#315).
    private var status: (text: String, strong: Bool)? {
        if !state.pr.isEmpty && (resting != nil || state.allDone) { return (state.pr, true) }
        if state.allDone { return nil }
        let custom = state.customName.isEmpty ? "" : "\(state.customName) \(state.customValue.isEmpty ? "–" : state.customValue)"
        let line = [custom, state.cue].filter { !$0.isEmpty }.joined(separator: " · ")
        return line.isEmpty ? nil : (line, false)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let s = status {
                Text(s.text)
                    .font(s.strong ? .subheadline.weight(.semibold) : .caption)
                    .foregroundStyle(s.strong ? AnyShapeStyle(Theme.moss) : AnyShapeStyle(.secondary))
                    .lineLimit(1)
                    .id(s.text)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
            // The exercise and set; no workout name (#305). Resting: the countdown on the right, big enough to
            // read from the bench; otherwise the sets done.
            HStack(alignment: .center, spacing: 6) {
                VStack(alignment: .leading, spacing: 0) {
                    Text(state.allDone ? "All sets done" : state.exercise).font(.headline).lineLimit(1)
                    if !state.allDone {
                        if state.setsDone.isEmpty {
                            Text(state.setLabel).font(.subheadline).foregroundStyle(Theme.bark).lineLimit(1)
                        } else {
                            SetMarks(done: state.setsDone, current: state.set).padding(.top, 4)
                                .accessibilityLabel(state.setLabel)
                        }
                    }
                }
                .id("\(state.exId)-\(state.set)")
                .transition(.push(from: .bottom))
                Spacer(minLength: 4)
                if let until = resting {
                    RestClock(until: until, width: 96)
                        .font(.system(size: 36, weight: .bold).monospacedDigit())
                        .foregroundStyle(Theme.moss)
                } else {
                    Text("\(state.done)/\(state.total)").font(.subheadline.monospacedDigit()).foregroundStyle(Theme.bark)
                        .contentTransition(.numericText(value: Double(state.done)))
                }
            }
            if state.allDone {
                Text("Open Wilo to finish.").font(.subheadline).foregroundStyle(.secondary)
            } else {
                HStack(spacing: 8) {
                    Amounts(docId: docId, state: state)
                    Spacer(minLength: 0)
                    CheckBox(docId: docId, state: state)
                }
                .id("\(state.exId)-\(state.set)")
                .transition(.push(from: .bottom))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }
}

/// One mark per set of this exercise: filled when done, ringed for the one up next, faint for the rest.
private struct SetMarks: View {
    let done: [Bool]
    let current: Int

    var body: some View {
        HStack(spacing: 4) {
            ForEach(done.indices, id: \.self) { i in
                Capsule()
                    .fill(done[i] ? Theme.moss : Theme.bark.opacity(i == current ? 0 : 0.3))
                    .overlay(Capsule().stroke(Theme.moss, lineWidth: i == current && !done[i] ? 2 : 0))
                    .frame(width: done.count > 8 ? 10 : 18, height: 8)
            }
        }
    }
}

/// The weight and the reps (or seconds), each with − and +.
private struct Amounts: View {
    let docId: String
    let state: WorkoutActivity.ContentState

    var body: some View {
        HStack(spacing: 8) {
            if let w = state.weight {
                Adjuster(docId: docId, value: w, unit: "lbs", field: "lbs", state: state)
            }
            Adjuster(docId: docId, value: state.amount, unit: state.amountUnit, field: "reps", state: state)
        }
    }
}

private struct Adjuster: View {
    let docId: String
    let value: String
    let unit: String
    let field: String
    let state: WorkoutActivity.ContentState

    var body: some View {
        HStack(spacing: 4) {
            step(-1, "minus")
            VStack(spacing: -2) {
                Text(value).font(.title2.weight(.bold).monospacedDigit()).lineLimit(1).minimumScaleFactor(0.6)
                    .contentTransition(.numericText())
                Text(unit).font(.caption2).foregroundStyle(.secondary)
            }
            .frame(minWidth: 40)
            step(1, "plus")
        }
    }

    private func step(_ steps: Int, _ symbol: String) -> some View {
        Button(intent: AdjustSetIntent(docId: docId, exId: state.exId, set: state.set, field: field, steps: steps)) {
            // 48 pt: big enough to hit between sets, with gloves or sweaty hands.
            Image(systemName: symbol)
                .font(.title3.weight(.bold))
                .frame(width: 48, height: 48)
                .background(Theme.moss.opacity(0.18), in: Circle())
                .foregroundStyle(Theme.moss)
        }
        .buttonStyle(.plain)
    }
}

/// A countdown to the end of the rest, drawn by iOS: it keeps ticking with no updates from the app.
private struct RestClock: View {
    let until: Date
    var width: CGFloat = 52
    var alignment: Alignment = .trailing

    var body: some View {
        // A timer Text takes all the width it's offered: pin it to what "0:00" needs.
        Text(timerInterval: Date.now...max(until, .now), countsDown: true)
            .multilineTextAlignment(alignment == .leading ? .leading : .trailing)
            .frame(width: width, alignment: alignment)
    }
}

/// The set's check box, like the one in the app: tap to tick the set Done.
private struct CheckBox: View {
    let docId: String
    let state: WorkoutActivity.ContentState
    var size: CGFloat = 52

    var body: some View {
        Button(intent: DoneSetIntent(docId: docId, exId: state.exId, set: state.set)) {
            Image(systemName: "checkmark")
                .font(.system(size: size * 0.45, weight: .bold))
                .foregroundStyle(Theme.moss)
                .frame(width: size, height: size)
                .background(Theme.moss.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.moss, lineWidth: 2))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Check set")
    }
}
