import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

/// The lock screen and Dynamic Island: the next set and Done (M2). Done checks it in the app and saves it; when every
/// set is done it says so and tapping opens the app to finish.
struct WorkoutLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: WorkoutActivity.self) { context in
            LockScreenView(name: context.attributes.workoutName, state: context.state)
                .activityBackgroundTint(Theme.stone)
                .activitySystemActionForegroundColor(Theme.moss)
        } dynamicIsland: { context in
            let s = context.state
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Text(s.allDone ? "Done" : s.setLabel)
                        .font(.caption).foregroundStyle(.secondary)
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
                    HStack {
                        Text(s.allDone ? "All sets done. Open Wilo to finish." : s.detail)
                            .font(.title3.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.7)
                        Spacer()
                        if !s.allDone { DoneButton(state: s) }
                    }
                    .padding(.horizontal, 4)
                }
            } compactLeading: {
                Image(systemName: "dumbbell.fill").foregroundStyle(Theme.moss)
            } compactTrailing: {
                Text(s.allDone ? "✓" : "\(s.done)/\(s.total)")
                    .font(.caption.monospacedDigit()).foregroundStyle(Theme.moss)
            } minimal: {
                Image(systemName: s.allDone ? "checkmark" : "dumbbell.fill").foregroundStyle(Theme.moss)
            }
            .keylineTint(Theme.moss)
        }
    }
}

private struct LockScreenView: View {
    let name: String
    let state: WorkoutActivity.ContentState

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.allDone ? name : "\(name) · \(state.setLabel)")
                        .font(.caption).foregroundStyle(Theme.bark).lineLimit(1)
                    Text(state.allDone ? "All sets done" : state.exercise)
                        .font(.headline).lineLimit(1)
                    if state.allDone {
                        Text("Open Wilo to finish").font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        Text(state.detail).font(.title2.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.7)
                    }
                }
                Spacer(minLength: 8)
                if !state.allDone { DoneButton(state: state) }
            }
            ProgressView(value: Double(state.done), total: Double(max(state.total, 1)))
                .tint(Theme.moss)
        }
        .padding(16)
    }
}

private struct DoneButton: View {
    let state: WorkoutActivity.ContentState

    var body: some View {
        Button(intent: DoneSetIntent(exId: state.exId, set: state.set)) {
            Text("Done").font(.headline).padding(.horizontal, 10).padding(.vertical, 4)
        }
        .buttonStyle(.borderedProminent)
        .buttonBorderShape(.capsule)
        .tint(Theme.moss)
    }
}
