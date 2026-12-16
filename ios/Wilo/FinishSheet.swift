import SwiftUI

/// The Finish card (#237, M1 part): sets done of planned, volume, time taken, and the rating faces. Done saves;
/// Keep going just closes it, so a mis-tap costs nothing. Lists this workout's PRs (#236), as the web's card does.
struct FinishSheet: View {
    @Environment(TrackerModel.self) private var tracker
    @Environment(\.dismiss) private var dismiss
    @State private var rating: String?
    @State private var saving = false

    private let faces = [("bad", "😞"), ("good", "🙂"), ("great", "🤩")]

    var body: some View {
        let st = tracker.stats
        VStack(spacing: 20) {
            Text(st.done == 0 ? "Nothing checked" : "Nice work").font(.title2.bold())
            VStack(spacing: 4) {
                Text("\(st.done) of \(st.planned) sets · \(tracker.current?.name ?? "workout")")
                Text(more(st)).foregroundStyle(.secondary)
                if st.done == 0 {
                    Text("Finish it as skipped?").foregroundStyle(.secondary)
                }
            }
            .font(.subheadline)
            .multilineTextAlignment(.center)
            if !tracker.prs.isEmpty {
                VStack(spacing: 4) {
                    ForEach(Array(tracker.prs.enumerated()), id: \.offset) { _, pr in
                        Text("🏆 " + pr.line).font(.body.weight(.semibold))
                    }
                }
            }
            HStack(spacing: 28) {
                ForEach(faces, id: \.0) { f in
                    let (key, face) = f
                    Button {
                        rating = rating == key ? nil : key   // tap again to clear
                    } label: {
                        Text(face).font(.system(size: 40))
                            .padding(8)
                            .background(Circle().fill(rating == key ? Theme.moss.opacity(0.2) : .clear))
                    }
                    .accessibilityLabel(key.capitalized)
                }
            }
            HStack {
                Button("Keep going") { dismiss() }
                    .buttonStyle(.bordered)
                    .frame(maxWidth: .infinity)
                Button {
                    saving = true
                    Task {
                        if await tracker.finish(rating: rating) { dismiss() }
                        saving = false
                    }
                } label: {
                    HStack { if saving { ProgressView() }; Text("Done").bold() }.frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(saving)
            }
            if tracker.statusIsError { Text(tracker.status).font(.footnote).foregroundStyle(Theme.clay) }
        }
        .padding(24)
    }

    private func more(_ st: TrackerModel.Stats) -> String {
        var parts: [String] = []
        if st.volume > 0 { parts.append("\(Int(st.volume.rounded()).formatted()) lbs lifted") }
        if let m = st.minutes, m < 600 { parts.append(m >= 60 ? "\(m / 60) h \(m % 60) min" : "\(m) min") }
        return parts.joined(separator: " · ")
    }
}
