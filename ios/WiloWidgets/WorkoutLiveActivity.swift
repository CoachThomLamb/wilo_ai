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
            LockScreenView(name: context.attributes.workoutName, state: context.state,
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
                    Text(s.allDone ? context.attributes.workoutName : s.exercise)
                        .font(.headline).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    if s.allDone {
                        Text("All sets done. Open Wilo to finish.").font(.subheadline)
                    } else {
                        HStack(spacing: 10) {
                            Amounts(state: s)
                            Spacer(minLength: 4)
                            DoneButton(state: s)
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
    let name: String
    let state: WorkoutActivity.ContentState
    let resting: Date?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // One line on top: the exercise and set (the workout's name only once it's all done), then the clock.
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                if state.allDone {
                    Text(name).font(.headline).lineLimit(1)
                } else {
                    Text(state.exercise).font(.headline).lineLimit(1)
                    Text(state.setLabel).font(.caption).foregroundStyle(Theme.bark).lineLimit(1).layoutPriority(1)
                }
                Spacer(minLength: 4)
                if let until = resting {
                    HStack(spacing: 4) {
                        Image(systemName: "timer")
                        RestClock(until: until)
                    }
                    .font(.title3.weight(.bold).monospacedDigit())
                    .foregroundStyle(Theme.moss)
                } else {
                    Text("\(state.done)/\(state.total)").font(.caption.monospacedDigit()).foregroundStyle(Theme.bark)
                }
            }
            // The PR you just set, while you rest (#236).
            if !state.pr.isEmpty && (resting != nil || state.allDone) {
                Text(state.pr).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.moss).lineLimit(1)
            }
            if state.allDone {
                Text("All sets done. Open Wilo to finish.").font(.subheadline).foregroundStyle(.secondary)
            } else {
                HStack(spacing: 8) {
                    Amounts(state: state)
                    Spacer(minLength: 0)
                    DoneButton(state: state)
                }
                // The exercise's own field and the cue, each only when there is one.
                if !state.customName.isEmpty || !state.cue.isEmpty {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        if !state.customName.isEmpty {
                            (Text(state.customName + " ").foregroundStyle(Theme.bark)
                             + Text(state.customValue.isEmpty ? "–" : state.customValue).fontWeight(.semibold))
                                .font(.caption)
                                .lineLimit(1)
                                .fixedSize()
                        }
                        if !state.cue.isEmpty {
                            Text(state.cue).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        }
                    }
                }
            }
            ProgressView(value: Double(state.done), total: Double(max(state.total, 1)))
                .tint(Theme.moss)
        }
        .padding(14)
    }
}

/// The weight and the reps (or seconds), each with − and +.
private struct Amounts: View {
    let state: WorkoutActivity.ContentState

    var body: some View {
        HStack(spacing: 8) {
            if let w = state.weight {
                Adjuster(value: w, unit: "lbs", field: "lbs", state: state)
            }
            Adjuster(value: state.amount, unit: state.amountUnit, field: "reps", state: state)
        }
    }
}

private struct Adjuster: View {
    let value: String
    let unit: String
    let field: String
    let state: WorkoutActivity.ContentState

    var body: some View {
        HStack(spacing: 4) {
            step(-1, "minus")
            VStack(spacing: -2) {
                Text(value).font(.title3.weight(.semibold).monospacedDigit()).lineLimit(1).minimumScaleFactor(0.6)
                Text(unit).font(.caption2).foregroundStyle(.secondary)
            }
            .frame(minWidth: 36)
            step(1, "plus")
        }
    }

    private func step(_ steps: Int, _ symbol: String) -> some View {
        Button(intent: AdjustSetIntent(exId: state.exId, set: state.set, field: field, steps: steps)) {
            // 40 pt: big enough to hit between sets, with gloves or sweaty hands.
            Image(systemName: symbol)
                .font(.body.weight(.bold))
                .frame(width: 40, height: 40)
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

    var body: some View {
        // A timer Text takes all the width it's offered: pin it to what "0:00" needs.
        Text(timerInterval: Date.now...max(until, .now), countsDown: true)
            .multilineTextAlignment(.trailing)
            .frame(width: width, alignment: .trailing)
    }
}

private struct DoneButton: View {
    let state: WorkoutActivity.ContentState

    var body: some View {
        Button(intent: DoneSetIntent(exId: state.exId, set: state.set)) {
            Text("Done")
                .font(.headline)
                .lineLimit(1)
                .padding(.horizontal, 14)
                .frame(height: 44)
                .background(Theme.moss, in: Capsule())
                .foregroundStyle(.white)
        }
        .buttonStyle(.plain)
    }
}
