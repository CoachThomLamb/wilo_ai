import SwiftUI
import WiloCore

/// + Add Exercise: pick one you've done before (it comes with last time's sets), or type a new name.
struct AddExerciseSheet: View {
    @Environment(TrackerModel.self) private var tracker
    @Environment(\.dismiss) private var dismiss
    var title = "Add exercise"
    let add: (Exercise) -> Void
    @State private var name = ""
    @State private var past: [Exercise] = []
    @FocusState private var typing: Bool

    private var typed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var known: Exercise? { past.first { $0.name.lowercased() == typed.lowercased() } }
    /// Every word typed is in the name.
    private var found: [Exercise] {
        let words = typed.lowercased().split(separator: " ")
        return past.filter { x in words.allSatisfy { x.name.lowercased().contains($0) } }
    }

    var body: some View {
        VStack(spacing: 12) {
            HStack {
                Text(title).font(.title3.bold())
                Spacer()
                Button("Cancel") { dismiss() }.foregroundStyle(Theme.moss)
            }
            TextField("Exercise name", text: $name)
                .font(.system(size: 17))
                .textInputAutocapitalization(.sentences)
                .submitLabel(.done)
                .focused($typing)
                .onSubmit { if !typed.isEmpty { pick(known ?? newExercise(typed)) } }
                .padding(12)
                .background(Theme.field, in: RoundedRectangle(cornerRadius: 10))
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if !typed.isEmpty && known == nil {
                        row("Add \u{201C}\(typed)\u{201D}", "New") { pick(newExercise(typed)) }
                    }
                    ForEach(found) { x in row(x.name, last(x)) { pick(x) } }
                }
            }
            .scrollDismissesKeyboard(.interactively)
        }
        .padding(.horizontal, 16)
        .padding(.top, 20)
        .onAppear {
            let here = Set((tracker.current?.exercises ?? []).filter { !$0.removed }.map { $0.name.lowercased() })
            past = pastExercises(tracker.workouts).filter { !here.contains($0.name.lowercased()) }
            typing = true
        }
    }

    private func pick(_ x: Exercise) { add(x); dismiss() }

    /// "2 sets · 130×8": last time's sets, by the last of them.
    private func last(_ x: Exercise) -> String {
        let n = x.sets.count
        let set = setText(x, n - 1).dropFirst(x.name.count + 1)
        return (n == 1 ? "1 set" : "\(n) sets") + " · " + set
    }

    private func row(_ title: String, _ detail: String, _ tap: @escaping () -> Void) -> some View {
        Button(action: tap) {
            HStack(alignment: .firstTextBaseline) {
                Text(title).font(.system(size: 17))
                Spacer()
                Text(detail).font(.system(size: 14)).foregroundStyle(Theme.bark)
            }
            .padding(.vertical, 13)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.bark.opacity(0.2)).frame(height: 1) }
    }
}
