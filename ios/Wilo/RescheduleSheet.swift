import SwiftUI
import WiloCore

/// Reschedule, by a planned workout's name: pick another day for it. The day may have a workout already; it says so, and
/// both stay.
struct RescheduleSheet: View {
    @Environment(TrackerModel.self) private var tracker
    @Environment(\.dismiss) private var dismiss
    let docId: String
    let name: String
    /// Its day now, YYYY-MM-DD.
    let day: String
    @State private var picked: Date
    @State private var saving = false
    @State private var error: String?

    init(docId: String, name: String, day: String) {
        self.docId = docId
        self.name = name
        self.day = day
        _picked = State(initialValue: dayDate(suggestedDay(from: day, today: TrackerModel.today())) ?? Date())
    }

    var body: some View {
        let today = TrackerModel.today()
        let to = pickedDay(picked)
        let there = others(tracker.workouts, on: to, except: docId).map { $0.name ?? "Workout" }
        VStack(spacing: 12) {
            HStack {
                Text("Move \(name)").font(.title3.bold()).lineLimit(1)
                Spacer()
                Button("Cancel") { dismiss() }.foregroundStyle(Theme.moss).disabled(saving)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    DatePicker("New day", selection: $picked, in: Calendar.current.startOfDay(for: Date())..., displayedComponents: .date)
                        .datePickerStyle(.graphical)
                        .tint(Theme.moss)
                        .disabled(saving)
                    Text("Now on \(dayLabel(day, today: today)).").foregroundStyle(Theme.bark)
                    if !there.isEmpty {
                        Text("\(there.formatted(.list(type: .and))) \(there.count == 1 ? "is" : "are") already on that day. You'll have both.")
                    }
                    if let error { Text(error).foregroundStyle(Theme.clay) }
                }
                .font(.system(size: 15))
            }
            Button {
                saving = true
                error = nil
                Task {
                    error = await tracker.reschedule(docId, to: to)
                    saving = false
                    if error == nil { dismiss() }
                }
            } label: {
                Group {
                    if saving { ProgressView().tint(.white) } else { Text("Move to \(dayLabel(to, today: today))") }
                }
                .font(.system(size: 18, weight: .medium))
                .frame(maxWidth: .infinity)
                .padding(.vertical, 14)
                .background(Theme.moss, in: Capsule())
                .foregroundStyle(.white)
            }
            .buttonStyle(.plain)
            .disabled(saving || to == day)
            .opacity(to == day ? 0.4 : 1)
            .padding(.bottom, 12)
        }
        .padding(.horizontal, 16)
        .padding(.top, 20)
        .interactiveDismissDisabled(saving)
        .onChange(of: to) { error = nil }
    }
}
