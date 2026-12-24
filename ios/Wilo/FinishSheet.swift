import SwiftUI
import WiloCore

/// The Finish card (#237, M1 part): sets done of planned, volume, time taken, and the rating faces. Done saves;
/// Keep going just closes it, so a mis-tap costs nothing. Lists this workout's PRs (#236), as the web's card does.
struct FinishSheet: View {
    @Environment(TrackerModel.self) private var tracker
    @Environment(\.dismiss) private var dismiss
    @State private var rating: String?
    @State private var saving = false
    /// Saved: the card becomes the end screen, what you did and a thank-you, and nothing else (#305).
    @State private var ended = false

    private let faces = [("bad", "😞"), ("good", "🙂"), ("great", "🤩")]

    var body: some View {
        if ended { endScreen } else { confirm }
    }

    /// What you did (exercises, sets ticked, weight moved), then "Thank you, see you next time". No plan offer.
    private var endScreen: some View {
        let st = tracker.stats
        let did = whatYouDid(tracker.current?.exercises ?? [])
        return VStack(spacing: 16) {
            Text(tracker.current?.name ?? "Workout").font(.title2.bold())
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(did.enumerated()), id: \.offset) { _, d in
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
            Text(total(st)).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
            Text("Thank you, see you next time 🙂").font(.title3.weight(.semibold)).multilineTextAlignment(.center)
            Button { dismiss() } label: { Text("Close").bold().frame(maxWidth: .infinity) }
                .buttonStyle(.borderedProminent)
        }
        .padding(24)
    }

    private func line(_ d: DidLine) -> String {
        let sets = d.sets == 1 ? "1 set" : "\(d.sets) sets"
        return d.lbs > 0 ? sets + " · \(Int(d.lbs.rounded()).formatted()) lbs" : sets
    }

    private func total(_ st: TrackerModel.Stats) -> String {
        var parts = [st.done == 1 ? "1 set ticked" : "\(st.done) sets ticked"]
        if st.volume > 0 { parts.append("\(Int(st.volume.rounded()).formatted()) lbs moved") }
        if let m = finishedMinutes, m > 0, m < 600 { parts.append(m >= 60 ? "\(m / 60) h \(m % 60) min" : "\(m) min") }
        return parts.joined(separator: " · ")
    }

    /// Start to finish, now that it's finished (the stats' clock keeps running).
    private var finishedMinutes: Int? {
        guard let c = tracker.current, let start = c.startedAt else { return nil }
        return Int((c.finishedAt ?? Date()).timeIntervalSince(start) / 60)
    }

    private var confirm: some View {
        let st = tracker.stats
        return VStack(spacing: 20) {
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
                        if await tracker.finish(rating: rating) {
                            withAnimation { ended = true }
                        }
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
