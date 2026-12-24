import SwiftUI
import WiloCore

/// The Finish card, all on one screen: what you did, this workout's PRs (#236), the totals, a thank-you and the rating
/// faces (#237, #305). Done saves and closes it; Keep going just closes it, so a mis-tap costs nothing. No plan offer.
struct FinishSheet: View {
    @Environment(TrackerModel.self) private var tracker
    @Environment(\.dismiss) private var dismiss
    @State private var rating: String?
    @State private var saving = false

    private let faces = [("bad", "😞"), ("good", "🙂"), ("great", "🤩")]

    var body: some View {
        let st = tracker.stats
        VStack(spacing: 16) {
            Text(tracker.current?.name ?? "Workout").font(.title2.bold()).multilineTextAlignment(.center)
            if st.done == 0 {
                Spacer(minLength: 0)
                Text("Nothing checked. Finish it as skipped?").foregroundStyle(.secondary)
                Spacer(minLength: 0)
            } else {
                did
                Text(total(st)).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
                Text("Thank you, see you next time 🙂").font(.title3.weight(.semibold)).multilineTextAlignment(.center)
            }
            rate
            buttons
            if tracker.statusIsError { Text(tracker.status).font(.footnote).foregroundStyle(Theme.clay) }
        }
        .padding(24)
    }

    /// Each exercise with its ticked sets and the weight moved, then the PRs.
    private var did: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(whatYouDid(tracker.current?.exercises ?? []).enumerated()), id: \.offset) { _, d in
                    HStack(alignment: .firstTextBaseline) {
                        Text(d.name).font(.body.weight(.medium))
                        Spacer()
                        Text(line(d)).foregroundStyle(Theme.bark).monospacedDigit()
                    }
                }
                ForEach(Array(tracker.prs.enumerated()), id: \.offset) { _, pr in
                    Text("🏆 " + pr.line).font(.body.weight(.semibold))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollBounceBehavior(.basedOnSize)
    }

    private var rate: some View {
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
    }

    private var buttons: some View {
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
        }
        .disabled(saving)
    }

    private func line(_ d: DidLine) -> String {
        let sets = d.sets == 1 ? "1 set" : "\(d.sets) sets"
        return d.lbs > 0 ? sets + " · \(whole(d.lbs)) lbs" : sets
    }

    private func total(_ st: TrackerModel.Stats) -> String {
        var parts = ["\(st.done) of \(st.planned) sets"]
        if st.volume > 0 { parts.append("\(whole(st.volume)) lbs moved") }
        if let m = st.minutes, m > 0, m < 600 { parts.append(m >= 60 ? "\(m / 60) h \(m % 60) min" : "\(m) min") }
        return parts.joined(separator: " · ")
    }
}
