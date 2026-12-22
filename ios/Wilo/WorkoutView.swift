import SwiftUI
import WiloCore

/// Today's workout (or the one in progress): Start workout, check sets, edit lbs / reps / secs,
/// + Add Set, Finish.
struct WorkoutView: View {
    @Environment(Session.self) private var session
    @Environment(TrackerModel.self) private var tracker
    @Environment(ChatModel.self) private var chat
    @State private var finishing = false
    @State private var adding = false
    /// The exercise you just added, to scroll to it.
    @State private var added: String?
    @State private var chatting = false
    @State private var chatSize: PresentationDetent = .medium
    @State private var confirmReopen = false
    @State private var confirmDelete = false
    @State private var deleteError: String?
    @FocusState private var typing: Bool
    @Environment(\.scenePhase) private var phase
    /// Bumped to scroll the workout to the set you're on: opening the app (or its lock screen card), a new workout,
    /// the chat opening over the bottom half.
    @State private var jump = 0
    /// Where each card is on screen, read only when one moves (not observed: scrolling mustn't redraw the workout).
    @State private var places = Places()
    /// While an exercise moves up: how far each card still is from its new place, and the one that moved, lifted.
    @State private var slides: [String: CGFloat] = [:]
    @State private var lifted: String?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        NavigationStack {
            content
                .toolbar { toolbar }
                // One bar on top (#305): account, ‹ day ›, Done. No navigation bar above it.
                .toolbar(.hidden, for: .navigationBar)
                // Under the day bar and rest countdown, so the PR banner never hides them.
                .overlay(alignment: .top) { PRBanner() }
                .safeAreaInset(edge: .top, spacing: 0) { topBar }
                .safeAreaInset(edge: .bottom) { VStack(spacing: 0) { statusBar; chatBar } }
                .refreshable { await tracker.refresh() }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Theme.stone)
        }
        .sheet(isPresented: $chatting) {
            ChatSheet(size: $chatSize)
                // The moss outline marks where the chat ends and the workout begins. Over the header, which is opaque.
                .overlay {
                    RoundedRectangle(cornerRadius: 28, style: .continuous)
                        .strokeBorder(Theme.moss.opacity(0.7), lineWidth: 2)
                        .ignoresSafeArea()
                        .allowsHitTesting(false)
                }
                .presentationCornerRadius(28)
                // Full or half; pulling down from half closes it. The chat bar under the workout opens it again.
                .presentationDetents([.medium, .tall], selection: $chatSize)
                .presentationBackgroundInteraction(.enabled(upThrough: .medium))
                // A swipe in the messages scrolls them; the sheet resizes from its header (ChatSheet.header) and grabber.
                // (#313 had swipes resize everywhere, which took the scroll away at half height.)
                .presentationContentInteraction(.scrolls)
                .presentationDragIndicator(.hidden)
                // See-through, so the workout shows under the chat while you talk.
                .presentationBackground(Theme.stone.opacity(0.55))
        }
        .onChange(of: phase) { _, now in if now == .active { jump += 1 } }
        // Chat-first (#222): a day with nothing on it opens with Wilo's chat, full, Wilo speaking first.
        .onChange(of: tracker.loaded) { _, loaded in
            if loaded && tracker.current == nil && chat.waitlist == nil && !chatting {
                chat.refreshDay()
                chat.greeting = chat.log.messages.isEmpty
                openChat(.tall)
            }
        }
        // A workout for today just landed (the coach planned it): drop the chat to half so you see it.
        .onChange(of: tracker.current?.docId) { old, new in
            if chatting && old == nil && new != nil { chatSize = .medium }
            jump += 1
        }
        .sheet(isPresented: $adding) {
            AddExerciseSheet { tracker.addExercise($0); added = $0.exId }
                .presentationDetents([.large])
                .presentationBackground(Theme.stone)
        }
        .sheet(isPresented: $finishing) { FinishSheet().presentationDetents([.medium, .large]).presentationBackground(Theme.stone) }
        // App Store 5.1.1(v): the account and everything in it can be deleted from the app.
        .alert("Delete your account?", isPresented: $confirmDelete) {
            Button("Delete everything", role: .destructive) {
                Task {
                    deleteError = await session.deleteAccount()
                    if deleteError == nil { tracker.signedOut(); chat.signedOut() }
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This deletes your workouts, your chats with Wilo and your coaching notes, then your sign-in. It can't be undone.")
        }
        .alert("Account not deleted", isPresented: Binding(get: { deleteError != nil }, set: { if !$0 { deleteError = nil } })) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(deleteError ?? "")
        }
        .confirmationDialog("Reopen this workout?", isPresented: $confirmReopen, titleVisibility: .visible) {
            Button("Reopen") { Task { await tracker.reopen() } }
        } message: {
            Text("It goes back to in progress, so you can log more and finish again.")
        }
    }

    @ViewBuilder private var content: some View {
        if let c = tracker.current {
            let next = nextSet(c.exercises)
            ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    titleBlock(c)
                        .offset(y: slides[Places.titleId] ?? 0)
                        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { places.title = $0 }
                    // Keyed by exId, removed ones left out, so a coach change (an exercise added, removed, moved)
                    // can't leave the lazy list holding a card under another one's place (#316).
                    ForEach(Shown.rows(c.exercises)) { r in
                        ExerciseSection(exercise: r.exercise, index: r.index,
                                        next: next?.exercise == r.index ? next?.set : nil, typing: $typing)
                            // The others pass behind the one that moved.
                            .background(Theme.stone)
                            .scaleEffect(lifted == r.id ? 1.02 : 1)
                            .shadow(color: .black.opacity(lifted == r.id ? 0.35 : 0), radius: 14, y: 4)
                            .offset(y: slides[r.id] ?? 0)
                            .onGeometryChange(for: CGRect.self) { $0.frame(in: .scrollView) } action: { places.cards[r.id] = $0 }
                            .zIndex(lifted == r.id ? 1 : 0)
                    }
                    if !c.finished && !tracker.browsing {
                        Button { typing = false; adding = true } label: {
                            Text("+ Add Exercise")
                                .font(.system(size: 16, weight: .medium))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 13)
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.moss.opacity(0.6)))
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(Theme.moss)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 14)
                    }
                    if c.isActive {
                        Button { typing = false; finishing = true } label: {
                            Text("Finish")
                                .font(.system(size: 18, weight: .medium))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 14)
                                .background(Theme.moss, in: Capsule())
                                .foregroundStyle(.white)
                        }
                        .buttonStyle(.plain)
                        .padding(.horizontal, 16)
                        .padding(.top, 8)
                        .padding(.bottom, 24)
                    }
                }
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .scrollView) } action: { places.list = $0 }
            }
            .scrollDismissesKeyboard(.interactively)
            .background(Theme.stone)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { places.height = $0 }
            // You did a later exercise first and it moved up: scroll with it, so it stays under your finger, and
            // slide the others from where they were to their new places behind it.
            .onChange(of: tracker.move) { _, m in
                let after = Shown.rows(tracker.current?.exercises ?? []).map(\.id)
                guard let m, let to = places.move(m.exId, before: m.before.filter(after.contains), after: after)
                else { return }
                proxy.scrollTo(m.exId, anchor: to.anchor)
                guard !reduceMotion else { return }
                slides = to.slides
                lifted = m.exId
                Task { @MainActor in
                    try? await Task.sleep(for: .milliseconds(20))   // once they're drawn where they were
                    withAnimation(.spring(duration: 0.55, bounce: 0.12)) { slides = [:] }
                    try? await Task.sleep(for: .milliseconds(450))
                    if tracker.move == m { withAnimation(.easeOut(duration: 0.25)) { lifted = nil } }
                }
            }
            .onAppear { goToNext(proxy, c, animated: false) }
            .onChange(of: added) { _, id in
                guard let id else { return }
                added = nil
                Task { @MainActor in
                    try? await Task.sleep(for: .milliseconds(350))   // the sheet is on its way down
                    withAnimation(.easeInOut(duration: 0.3)) { proxy.scrollTo(id, anchor: .center) }
                }
            }
            .onChange(of: jump) { goToNext(proxy, c, animated: true) }
            // Show, don't tell (#305): bring the card the chat just changed into the half the chat leaves.
            .onChange(of: tracker.flashed) { _, lit in
                // The coach changed the workout while the chat is full: drop it to half so the change shows.
                if !lit.isEmpty && chatting && chatSize == .tall { chatSize = .medium }
                guard let id = tracker.current?.exercises.first(where: { lit.contains($0.exId) && !$0.removed })?.exId
                else { return }
                withAnimation(.easeInOut(duration: 0.3)) { proxy.scrollTo(id, anchor: .top) }
            }
            }
        } else if tracker.loaded {
            ContentUnavailableView {
                Label("No workout today", systemImage: "figure.walk")
            } description: {
                Text("Ask Wilo to plan one.")
            } actions: {
                Button("Ask Wilo") { chat.greeting = chat.log.messages.isEmpty; openChat(.tall) }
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
        ToolbarItemGroup(placement: .keyboard) {
            Spacer()
            Button("Done") { typing = false }
        }
    }

    /// The account menu: the person icon at the right end of the day bar.
    private var accountMenu: some View {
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
            Button("Sign out", systemImage: "rectangle.portrait.and.arrow.right") {
                tracker.signedOut()
                chat.signedOut()
                session.signOut()
            }
            Button("Delete account…", systemImage: "trash", role: .destructive) { confirmDelete = true }
        } label: {
            Image(systemName: "person.crop.circle")
        }
        .font(.system(size: 22))
        .foregroundStyle(Theme.moss)
        .frame(width: 40, height: 40)
        .accessibilityLabel("Account")
    }

    /// "Done ✓" under the day on a finished workout: tap to reopen it.
    @ViewBuilder private var doneBadge: some View {
        if let c = tracker.current, c.finished {
            Button("Done ✓") { confirmReopen = true }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Theme.moss)
        }
    }

    private var restLabel: String {
        tracker.restSeconds == 0 ? "off" : RestBar.clock(tracker.restSeconds)
    }

    /// The bar under the workout that opens the chat (the web's chat bar): half height, so the workout stays usable.
    private var chatBar: some View {
        Button { openChat(tracker.current == nil ? .tall : .medium) } label: {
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
        if size != .tall { jump += 1 }  // the set you're on, in the half the chat leaves
    }

    /// Scroll so the exercise with the next set to do sits at the top. Not on a finished workout or another day.
    private func goToNext(_ proxy: ScrollViewProxy, _ c: TrackerModel.Current, animated: Bool) {
        guard !c.finished, !tracker.browsing, let n = nextSet(c.exercises), n.exercise > 0 else { return }
        let id = c.exercises[n.exercise].exId
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(150))  // after the list lays out
            if animated { withAnimation(.easeInOut(duration: 0.3)) { proxy.scrollTo(id, anchor: .top) } }
            else { proxy.scrollTo(id, anchor: .top) }
        }
    }

    /// ‹ day › and, while resting, the rest countdown right under it: readable at a glance.
    private var topBar: some View {
        VStack(spacing: 0) {
            if tracker.loaded { DayBar(account: accountMenu, badge: doneBadge) }
            if tracker.restUntil != nil || tracker.restPaused != nil {
                RestBar(until: tracker.restUntil, paused: tracker.restPaused) {
                    withAnimation(.spring(duration: 0.35)) { tracker.toggleRestPause() }
                }
                .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
    }

    @ViewBuilder private var statusBar: some View {
        if tracker.current == nil { status }
        // Opening Wilo just shows the day: the workout (lock screen card, rest timer, clock) starts here,
        // or when you check a set.
        if let c = tracker.current, !c.finished, !c.isActive, !tracker.browsing {
            Button { typing = false; tracker.start() } label: {
                Label("Start workout", systemImage: "play.fill")
                    .font(.system(size: 18, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 14)
                    .background(Theme.moss, in: Capsule())
                    .foregroundStyle(.white)
            }
            .buttonStyle(.plain)
            .padding(.horizontal, 12)
            .padding(.bottom, 8)
            .background(Theme.stone)
        }
    }

    /// The workout's name, big, with the save status under it (the web's header).
    private func titleBlock(_ c: TrackerModel.Current) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(c.name.isEmpty ? "Workout" : c.name)
                .font(.system(size: 28, weight: .bold))
            if !tracker.status.isEmpty {
                Text(tracker.status)
                    .font(.system(size: 12))
                    .foregroundStyle(tracker.statusIsError ? Theme.clay : Theme.bark)
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 2)
        .padding(.bottom, 6)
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

/// ‹ day ›: step through other days' workouts, like the web's timeline bar. Tap the day to come back to today.
/// ‹ at the far left, › next to the account menu at the far right; "Done ✓" sits under the day.
private struct DayBar<Account: View, Badge: View>: View {
    @Environment(TrackerModel.self) private var tracker
    @State private var moving = false
    let account: Account
    let badge: Badge

    var body: some View {
        let today = TrackerModel.today()
        HStack(spacing: 6) {
            step(-1, "chevron.left", "Earlier workout")
            VStack(spacing: 0) {
            Button { move { await tracker.goToday() } } label: {
                VStack(spacing: 2) {
                    Text(dayLabel(tracker.dayShown, today: today))
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.primary)
                    // "Done" is its own button under the day (tap to reopen); the other states go here.
                    if (!tracker.dayState.isEmpty && tracker.dayState != "Done") || (tracker.dayShown != today && tracker.dayState.isEmpty) {
                        Text(tracker.dayState.isEmpty ? "Tap for today" : tracker.dayState)
                            .font(.system(size: 12))
                            .foregroundStyle(tracker.dayState == "Done" ? Theme.moss : Theme.bark)
                    }
                }
                .frame(maxWidth: .infinity, minHeight: 34)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(tracker.dayShown == today ? "" : "Goes back to today")
            badge
            }
            step(1, "chevron.right", "Later workout")
            account
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Theme.stone)
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.bark.opacity(0.2)).frame(height: 1) }
    }

    private func step(_ delta: Int, _ symbol: String, _ label: String) -> some View {
        Button { move { await tracker.go(delta) } } label: {
            Image(systemName: symbol)
                .font(.system(size: 18, weight: .semibold))
                .frame(width: 40, height: 36)
                .background(Theme.field, in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.bark.opacity(0.25)))
        }
        .buttonStyle(.plain)
        .foregroundStyle(.primary)
        .disabled(moving || tracker.neighbour(delta) == nil)
        .opacity(tracker.neighbour(delta) == nil ? 0.25 : 1)
        .accessibilityLabel(label)
    }

    private func move(_ action: @escaping () async -> Void) {
        guard !moving else { return }
        moving = true
        Task { await action(); moving = false }
    }
}

/// The cards' places in the scroll view, and its height, to keep a card where it is when the list changes order.
private final class Places {
    var cards: [String: CGRect] = [:]
    /// All of the list: its top is above 0 once you've scrolled.
    var list = CGRect.zero
    var height: CGFloat = 0
    var title: CGFloat = 0

    private func top(_ id: String, _ order: [String]) -> CGFloat {
        title + order.prefix { $0 != id }.reduce(0) { $0 + (cards[$1]?.height ?? 0) }
    }

    /// A card moved from its place in `before` to its place in `after`. The anchor that scrollTo needs to leave it
    /// where it was on screen (it lines up the same fraction of the card and of the screen), or as near as the list's
    /// top and bottom allow: scrollTo itself would go past them. And how far each card, and the title, is then from
    /// where it was, to slide it from there.
    func move(_ id: String, before: [String], after: [String]) -> (anchor: UnitPoint, slides: [String: CGFloat])? {
        guard let card = cards[id], height > 0 else { return nil }
        let fromTop = top(id, after)
        let furthest = max(0, list.height - height)   // how far the list can scroll
        let y = min(max(card.minY, fromTop - furthest), fromTop)
        let was = card.minY - top(id, before), now = y - fromTop   // the list's top on screen
        var slides = [Self.titleId: was - now]
        for k in after { slides[k] = max(-height, min(height, was + top(k, before) - now - top(k, after))) }
        let room = height - card.height
        return (abs(room) < 1 ? .top : UnitPoint(x: 0, y: y / room), slides)
    }
    static let titleId = "title"
}

/// The exercises on screen (not removed), with their place in the log, keyed by exId.
private struct Shown: Identifiable {
    let index: Int
    let exercise: Exercise
    var id: String { exercise.exId }

    static func rows(_ exercises: [Exercise]) -> [Shown] {
        exercises.indices.filter { !exercises[$0].removed }.map { Shown(index: $0, exercise: exercises[$0]) }
    }
}

/// One exercise, laid out like the web tracker (fe/index.html): name, note, coach cue, then a compact set table.
/// Flat on the page with a hairline under it; the note and cue take no room when there's none.
private struct ExerciseSection: View {
    @Environment(TrackerModel.self) private var tracker
    let exercise: Exercise
    let index: Int
    /// The set to do next, when it's in this exercise.
    let next: Int?
    var typing: FocusState<Bool>.Binding

    private var custom: String? { exercise.custom_name.flatMap { $0.isEmpty ? nil : $0 } }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text(exercise.name)
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(Theme.moss)
                Spacer()
                // One you added by mistake: out again, until you've done a set of it.
                if exercise.exId.hasPrefix("u-") && !exercise.sets.contains(where: \.done) {
                    Button { tracker.removeAdded(exercise.exId) } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 14, weight: .semibold))
                            .padding(.horizontal, 13)
                            .padding(.vertical, 6)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Theme.bark)
                    .accessibilityLabel("Remove \(exercise.name)")
                }
            }
            .padding(.bottom, 4)
            // Your note, typed while you train (the web's "Add note"); one quiet line when empty.
            TextField("Add note", text: Binding(get: { exercise.note }, set: { tracker.setNote(index, $0) }), axis: .vertical)
                .font(.system(size: 15))
                .foregroundStyle(Theme.bark)
                .focused(typing)
                .padding(.bottom, 6)
            if !exercise.cue.isEmpty {
                (Text("Coach  ").foregroundStyle(Theme.moss).fontWeight(.medium) + Text(exercise.cue))
                    .font(.system(size: 13))
                    .foregroundStyle(Theme.bark)
                    .padding(.bottom, 6)
            }
            Grid(horizontalSpacing: 10, verticalSpacing: 6) {
                GridRow {
                    Text("Set").frame(width: 28)
                    if !exercise.timed { Text("lbs") }
                    Text(exercise.timed ? "secs" : "reps")
                    if let custom { Text(custom).lineLimit(1) }
                    Text("✓").frame(width: 40)
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Theme.bark)
                ForEach(exercise.sets.indices, id: \.self) { s in
                    SetRow(exercise: exercise, custom: custom, e: index, s: s, isNext: next == s, typing: typing)
                }
            }
            .padding(.top, 2)
            Button { tracker.addSet(index) } label: {
                Text("+ Add Set")
                    .font(.system(size: 16))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 13)
                    .background(Theme.field, in: RoundedRectangle(cornerRadius: 10))
            }
            .buttonStyle(.plain)
            .foregroundStyle(.primary)
            .padding(.top, 14)
        }
        .padding(.horizontal, 16)
        .padding(.top, 14)
        .padding(.bottom, 10)
        // Just changed by the coach (or the web): a short glow, then it fades (#305).
        .background(Theme.moss.opacity(tracker.flashed.contains(exercise.exId) ? 0.18 : 0))
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.bark.opacity(0.2)).frame(height: 1) }
    }
}

private struct SetRow: View {
    @Environment(TrackerModel.self) private var tracker
    let exercise: Exercise
    let custom: String?
    let e: Int
    let s: Int
    let isNext: Bool
    var typing: FocusState<Bool>.Binding

    var body: some View {
        let set = exercise.sets[s]
        let done = set.done
        let pr = isPR(exercise, set, in: tracker.prs)
        GridRow {
            // A personal record shows its trophy in place of the set number, the moment it's checked (#236).
            Text(pr ? "🏆" : "\(s + 1)")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(isNext ? Theme.moss : .primary)
                .frame(width: 28)
                .accessibilityLabel(pr ? "Set \(s + 1), personal record" : "Set \(s + 1)")
            if !exercise.timed {
                AmountField(value: set.lbs, done: done) { tracker.setLbs(e, s, $0) }.focused(typing)
            }
            AmountField(value: set.reps, done: done) { tracker.setReps(e, s, $0) }.focused(typing)
            if let custom {
                TextField(custom, text: Binding(get: { set.custom ?? "" }, set: { tracker.setCustom(e, s, $0) }))
                    .multilineTextAlignment(.center)
                    .modifier(CellStyle(done: done))
                    .focused(typing)
            }
            Button { tracker.toggle(e, s) } label: {
                Image(systemName: "checkmark")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(done ? Color.white : Theme.bark.opacity(0.6))
                    .frame(width: 36, height: 32)
                    .background(done ? Theme.moss : Theme.field, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(done ? Theme.moss : Theme.bark.opacity(0.25)))
            }
            .buttonStyle(.plain)
            .frame(width: 40)
            .accessibilityLabel(done ? "Done, set \(s + 1)" : "Check set \(s + 1)")
        }
    }
}

/// "🏆 New PR · Squat: 205 × 5" for a few seconds after you check a record set.
private struct PRBanner: View {
    @Environment(TrackerModel.self) private var tracker

    var body: some View {
        if let pr = tracker.newPR {
            Text("🏆 New PR · " + pr.line)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .background(Theme.moss, in: Capsule())
                .shadow(color: .black.opacity(0.15), radius: 6, y: 2)
                .padding(.top, 6)
                .transition(.move(edge: .top).combined(with: .opacity))
                .accessibilityAddTraits(.isStaticText)
        }
    }
}

/// A set's input box, as on the web: 32 high, filled, no border; green once the set is done.
private struct CellStyle: ViewModifier {
    let done: Bool
    func body(content: Content) -> some View {
        content
            .font(.system(size: 16, weight: .medium).monospacedDigit())
            .foregroundStyle(done ? Theme.moss : .primary)
            .frame(maxWidth: .infinity)
            .frame(height: 32)
            .background(done ? Theme.moss.opacity(0.16) : Theme.field, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.bark.opacity(done ? 0 : 0.18)))
    }
}

/// A weight, reps or seconds: a number, or blank. Keeps what you type ("22.") until it's a number.
private struct AmountField: View {
    let value: Amount
    var done = false
    let onChange: (Amount) -> Void
    @State private var text = ""

    var body: some View {
        TextField("", text: $text)
            .keyboardType(.decimalPad)
            .multilineTextAlignment(.center)
            .modifier(CellStyle(done: done))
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
/// Tap to pause: the bar turns grey with a pause sign and the time stops; tap again to carry on.
private struct RestBar: View {
    let until: Date?
    let paused: TimeInterval?
    let tap: () -> Void

    var body: some View {
        Button(action: tap) {
            TimelineView(.periodic(from: .now, by: 1)) { ctx in
                let left = paused.map { Int($0.rounded(.up)) } ?? Int((until ?? ctx.date).timeIntervalSince(ctx.date).rounded(.up))
                let isPaused = paused != nil
                let tint = isPaused ? Theme.bark : (left > 0 ? Theme.moss : Theme.clay)
                HStack(spacing: 10) {
                    if isPaused {
                        Image(systemName: "pause.fill")
                            .font(.system(size: 20, weight: .bold))
                            .transition(.scale.combined(with: .opacity))
                    }
                    Text(isPaused ? "Paused \(Self.clock(left))" : left > 0 ? "Rest \(Self.clock(left))" : "Rest done: next set")
                        .font(.system(size: 26, weight: .bold).monospacedDigit())
                        .contentTransition(.numericText())
                }
                .foregroundStyle(tint)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 10)
                .background(tint.opacity(isPaused ? 0.22 : 0.14))
                .background(Theme.stone)
                .overlay(alignment: .bottom) { Rectangle().fill(Theme.bark.opacity(0.2)).frame(height: 1) }
                .contentShape(Rectangle())
            }
        }
        .buttonStyle(.plain)
        .accessibilityHint(paused != nil ? "Resumes the rest" : "Pauses the rest")
    }

    static func clock(_ secs: Int) -> String { "\(secs / 60):" + String(format: "%02d", secs % 60) }
}

extension PresentationDetent {
    /// The chat's tallest size: 90%, not full. At full height iOS stops drawing the workout behind the sheet,
    /// so the see-through chat would show nothing; at 90% the workout stays live under it.
    static let tall = PresentationDetent.fraction(0.9)
}
