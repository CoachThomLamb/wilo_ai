import SwiftUI
import WiloCore

/// Reorder, from an exercise's menu: every exercise in the workout, dragged into the order you want.
struct ReorderSheet: View {
    @Environment(\.dismiss) private var dismiss
    @State var exercises: [Exercise]
    /// The new order, by exId.
    let done: ([String]) -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Button("Cancel") { dismiss() }
                Spacer()
                Text("Reorder").font(.headline).foregroundStyle(Color.primary)
                Spacer()
                Button("Done") { done(exercises.map(\.exId)); dismiss() }.bold()
            }
            .foregroundStyle(Theme.moss)
            .padding(.horizontal, 16)
            .padding(.top, 20)
            .padding(.bottom, 8)
            List {
                ForEach(exercises) { x in
                    HStack {
                        Text(x.name).font(.system(size: 17, weight: .medium))
                        Spacer()
                        Text(progress(x)).font(.system(size: 14)).foregroundStyle(Theme.bark)
                    }
                    .padding(.vertical, 6)
                    .listRowBackground(Theme.card)
                }
                .onMove { exercises.move(fromOffsets: $0, toOffset: $1) }
            }
            .environment(\.editMode, .constant(.active))   // the drag handles, always
            .scrollContentBackground(.hidden)
        }
    }

    private func progress(_ x: Exercise) -> String {
        let n = x.sets.filter(\.done).count
        return n == 0 ? "" : n == x.sets.count ? "Done" : "\(n) of \(x.sets.count)"
    }
}
