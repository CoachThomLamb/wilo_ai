import SwiftUI
import WiloCore

/// Today's workout (or the one in progress): check sets, edit lbs / reps / secs, + Add Set, Finish.
struct WorkoutView: View {
    @Environment(Session.self) private var session
    @Environment(TrackerModel.self) private var tracker
    @Environment(ChatModel.self) private var chat
    @State private var finishing = false
    @State private var chatting = false
    @State private var chatSize: PresentationDetent = .medium
    @State private var confirmReopen = false
    @FocusState private var typing: Bool

    var body: some View {
        NavigationStack {
            content
                .navigationTitle(tracker.current?.name ?? "Wilo")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { toolbar }
                .safeAreaInset(edge: .bottom) { VStack(spacing: 0) { statusBar; chatBar } }
                .refreshable { await tracker.refresh() }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Theme.stone)
                .toolbarBackground(Theme.stone, for: .navigationBar)
        }
        .sheet(isPresented: $chatting) {
            ChatSheet()
                .presentationDetents([.medium, .large], selection: $chatSize)
                .presentationBackgroundInteraction(.enabled(upThrough: .medium))
                .presentationBackground(Theme.stone)
        }
        // Chat-first (#222): a day with nothing on it opens with Wilo's chat, full, Wilo speaking first.
        .onChange(of: tracker.loaded) { _, loaded in
            if loaded && tracker.current == nil && chat.waitlist == nil && !chatting {
                chat.refreshDay()
                chat.greeting = chat.log.messages.isEmpty
                openChat(.large)
            }
        }
        // A workout for today just landed (the coach planned it): drop the chat to half so you see it.
        .onChange(of: tracker.current?.docId) { old, new in
            if chatting && old == nil && new != nil { chatSize = .medium }
        }
        .sheet(isPresented: $finishing) { FinishSheet().presentationDetents([.medium]).presentationBackground(Theme.stone) }
        .confirmationDialog("Reopen this workout?", isPresented: $confirmReopen, titleVisibility: .visible) {
            Button("Reopen") { Task { await tracker.reopen() } }
        } message: {
            Text("It goes back to in progress, so you can log more and finish again.")
        }
    }

    @ViewBuilder private var content: some View {
        if let c = tracker.current {
            let next = nextSet(c.exercises)
            List {
                ForEach(Array(c.exercises.enumerated()), id: \.element.id) { e, x in
                    if !x.removed {
                        ExerciseSection(exercise: x, index: e, next: next?.exercise == e ? next?.set : nil, typing: $typing)
                    }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(Theme.stone)
        } else if tracker.loaded {
            ContentUnavailableView {
                Label("No workout today", systemImage: "figure.walk")
            } description: {
                Text("Ask Wilo to plan one.")
            } actions: {
                Button("Ask Wilo") { chat.greeting = chat.log.messages.isEmpty; openChat(.large) }
                    .buttonStyle(.borderedProminent).tint(Theme.moss)
            }
        } else {
            VStack(spacing: 12) {
                ProgressView()
                Text("Loading today's workout…").foregroundStyle(.secondary)
                Text("The server can take a minute to wake up.").font(.footnote).foregroundStyle(.tertiary)
            }
        }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Menu {
                if let email = session.email { Text(email) }
                Button("Refresh", systemImage: "arrow.clockwise") { Task { await tracker.refresh() } }
                #if DEBUG
                if DemoServer.enabled {
                    Button("Demo: coach changes the plan", systemImage: "person.badge.clock") { DemoServer.coachChange() }
                }
                #endif
                #if DEBUG
                Toggle("Local server (localhost:8000)", isOn: Binding(get: { session.useLocalServer },
                                                                      set: { session.useLocalServer = $0 }))
                #endif
                Button("Rest timer: \(restLabel)", systemImage: "timer") {
                    let steps = TrackerModel.restSteps
                    tracker.restSeconds = steps[((steps.firstIndex(of: tracker.restSeconds) ?? 0) + 1) % steps.count]
                }
                Button("Sign out", systemImage: "rectangle.portrait.and.arrow.right", role: .destructive) {
                    tracker.signedOut()
                    chat.signedOut()
                    session.signOut()
                }
            } label: {
                Image(systemName: "person.crop.circle")
            }
        }
        if let c = tracker.current {
            ToolbarItem(placement: .topBarTrailing) {
                if c.finished {
                    Button("Done ✓") { confirmReopen = true }
                } else {
                    Button("Finish") { typing = false; finishing = true }.bold()
                }
            }
        }
        ToolbarItemGroup(placement: .keyboard) {
            Spacer()
            Button("Done") { typing = false }
        }
    }

    private var restLabel: String {
        tracker.restSeconds == 0 ? "off" : RestBar.clock(tracker.restSeconds)
    }

    /// The bar under the workout that opens the chat (the web's chat bar): half height, so the workout stays usable.
    private var chatBar: some View {
        Button { openChat(tracker.current == nil ? .large : .medium) } label: {
            HStack(spacing: 10) {
                Image(systemName: "bubble.left.and.text.bubble.right.fill")
                Text(chat.log.messages.last.map { $0.role == .coach ? $0.text : "Ask Wilo" } ?? "Ask Wilo")
                    .lineLimit(1)
                Spacer()
                Image(systemName: "chevron.up").font(.caption.weight(.semibold))
            }
            .foregroundStyle(Theme.moss)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .background(Theme.card, in: Capsule())
            .overlay(Capsule().stroke(Theme.bark.opacity(0.25)))
            .padding(.horizontal, 12)
            .padding(.bottom, 6)
        }
        .buttonStyle(.plain)
        .background(Theme.stone)
    }

    private func openChat(_ size: PresentationDetent) {
        typing = false
        chat.refreshDay()
        chatSize = size
        chatting = true
    }

    @ViewBuilder private var statusBar: some View {
        VStack(spacing: 0) {
            if let until = tracker.restUntil {
                RestBar(until: until)
            }
            status
        }
    }

    @ViewBuilder private var status: some View {
        if !tracker.status.isEmpty {
            Text(tracker.status)
                .font(.footnote)
                .foregroundStyle(tracker.statusIsError ? Theme.clay : .secondary)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .background(Theme.stone.opacity(0.95))
        }
    }
}

private struct ExerciseSection: View {
    @Environment(TrackerModel.self) private var tracker
    let exercise: Exercise
    let index: Int
    /// The set to do next, when it's in this exercise.
    let next: Int?
    var typing: FocusState<Bool>.Binding

    var body: some View {
        Section {
            header.listRowBackground(Theme.card)
            ForEach(exercise.sets.indices, id: \.self) { s in
                SetRow(exercise: exercise, e: index, s: s, isNext: next == s, typing: typing)
            }
            Button("+ Add Set") { tracker.addSet(index) }.font(.subheadline).listRowBackground(Theme.card)
        } header: {
            Text(exercise.name).font(.headline).foregroundStyle(.primary).textCase(nil)
        } footer: {
            let lines = [exercise.cue, exercise.note].filter { !$0.isEmpty }
            if !lines.isEmpty { Text(lines.joined(separator: "\n")) }
        }
    }

    private var header: some View {
        HStack {
            Text("Set").frame(width: 32, alignment: .leading)
            if !exercise.timed { Text("lbs").frame(maxWidth: .infinity) }
            Text(exercise.timed ? "secs" : "reps").frame(maxWidth: .infinity)
            if let f = exercise.custom_name, !f.isEmpty { Text(f).lineLimit(1).frame(maxWidth: .infinity) }
            Text("✓").frame(width: 36)
        }
        .font(.caption).foregroundStyle(.secondary)
    }
}

private struct SetRow: View {
    @Environment(TrackerModel.self) private var tracker
    let exercise: Exercise
    let e: Int
    let s: Int
    let isNext: Bool
    var typing: FocusState<Bool>.Binding

    var body: some View {
        let set = exercise.sets[s]
        HStack {
            Text("\(s + 1)").frame(width: 32, alignment: .leading).foregroundStyle(.secondary)
            if !exercise.timed {
                AmountField(value: set.lbs) { tracker.setLbs(e, s, $0) }.focused(typing)
            }
            AmountField(value: set.reps) { tracker.setReps(e, s, $0) }.focused(typing)
            if let f = exercise.custom_name, !f.isEmpty {
                TextField(f, text: Binding(get: { set.custom ?? "" }, set: { tracker.setCustom(e, s, $0) }))
                    .multilineTextAlignment(.center)
                    .modifier(FieldStyle())
                    .focused(typing)
            }
            Button {
                tracker.toggle(e, s)
            } label: {
                Image(systemName: set.done ? "checkmark.circle.fill" : "circle")
                    .font(.title2)
                    .foregroundStyle(set.done ? Theme.moss : Theme.bark)
            }
            .buttonStyle(.borderless)
            .frame(width: 36)
            .accessibilityLabel(set.done ? "Done, set \(s + 1)" : "Check set \(s + 1)")
        }
        .listRowBackground(isNext ? Theme.moss.opacity(0.14) : Theme.card)
    }
}

/// A weight, reps or seconds: a number, or blank. Keeps what you type ("22.") until it's a number.
private struct AmountField: View {
    let value: Amount
    let onChange: (Amount) -> Void
    @State private var text = ""

    var body: some View {
        TextField("", text: $text)
            .keyboardType(.decimalPad)
            .multilineTextAlignment(.center)
            .modifier(FieldStyle())
            .frame(maxWidth: .infinity)
            .onAppear { text = value.description }
            .onChange(of: text) { _, t in
                let parsed = Self.parse(t)
                if parsed != value { onChange(parsed) }
            }
            .onChange(of: value) { _, v in
                if Self.parse(text) != v { text = v.description }   // changed elsewhere (a coach change)
            }
    }

    static func parse(_ t: String) -> Amount {
        Double(t.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: ".")).map(Amount.number) ?? .blank
    }
}

/// Resting between sets: a countdown that counts from the clock, so it's right after the phone sleeps (#274).
private struct RestBar: View {
    let until: Date

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { ctx in
            let left = Int(until.timeIntervalSince(ctx.date).rounded(.up))
            Text(left > 0 ? "Rest \(Self.clock(left))" : "Rest done: next set")
                .font(.subheadline.weight(.semibold).monospacedDigit())
                .foregroundStyle(left > 0 ? Theme.moss : Theme.clay)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .background(Theme.moss.opacity(0.12))
        }
    }

    static func clock(_ secs: Int) -> String { "\(secs / 60):" + String(format: "%02d", secs % 60) }
}
