import SwiftUI
import WiloCore

/// The coach chat (M3), a sheet over the workout: half height while you train (the workout stays usable under it),
/// full to read. Wilo's buttons send a tap as your answer; hold a message to copy it (native text selection).
struct ChatSheet: View {
    @Environment(ChatModel.self) private var chat
    /// The sheet's size: the header drags it or steps it with its button; the messages only scroll.
    @Binding var size: PresentationDetent
    @State private var text = ""
    @State private var note = ""
    @FocusState private var typing: Bool
    /// Asked once, before anything goes to the AI (App Store guideline 5.1.2(i)).
    @AppStorage("aiConsent") private var agreed = false

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                      if !agreed { consent } else {
                        intro
                        ForEach(Array(chat.log.messages.enumerated()), id: \.element.id) { i, m in
                            Bubble(message: m)
                            let state = chat.log.choiceState(i)
                            if state != .none, let choices = m.choices {
                                ChoiceRow(choices: choices, picked: m.picked, open: state == .open && !chat.busy) { c in
                                    tap(); Task { await chat.pick(c, at: i) }
                                }
                            }
                        }
                        help
                        if chat.busy { Thinking() }
                        if let error = chat.error {
                            Text(error).font(.subheadline).foregroundStyle(Theme.clay).padding(.horizontal, 4)
                        }
                        rating
                        Color.clear.frame(height: 1).id("end")
                      }
                    }
                    .padding(16)
                }
                .scrollDismissesKeyboard(.interactively)
                // The newest message sits at the bottom of whatever height the sheet has, so at half height you see
                // the end of the conversation above the workout.
                .defaultScrollAnchor(.bottom)
                .onChange(of: chat.log.messages.count) { scrollDown(proxy) }
                .onChange(of: chat.busy) { scrollDown(proxy) }
                .onAppear { proxy.scrollTo("end") }
                .onChange(of: size) { scrollDown(proxy) }
            }
            .background(Color.clear)
            // The NavigationStack paints a solid background of its own: clear it, so the sheet's see-through
            // background shows the workout behind, changing as the coach changes it.
            .modifier(ClearNavigationBackground())
            .safeAreaInset(edge: .top, spacing: 0) { header }
            .safeAreaInset(edge: .bottom) { if agreed { inputBar } }
            .onDisappear { chat.closed() }
            // No top bar (#305): swipe down to close; a new chat starts each day by itself.
            .toolbar(.hidden, for: .navigationBar)
        }
    }

    @ViewBuilder private var intro: some View {
        if let w = chat.waitlist {
            Bubble(message: ChatMessage(role: .coach, text: w))
        } else if chat.greets {
            Bubble(message: ChatMessage(role: .coach, text: ChatModel.greetingText))
            ChoiceRow(choices: ChatModel.chips, picked: nil, open: !chat.busy) { c in tap(); Task { await chat.send(c) } }
        }
    }

    /// The handle: drag it to resize or close the sheet, or tap the button to go between half and tall. Kept apart
    /// from the messages so a swipe in the conversation scrolls it and never resizes the sheet.
    private var header: some View {
        VStack(spacing: 6) {
            Capsule().fill(Theme.bark.opacity(0.35)).frame(width: 40, height: 5).padding(.top, 8)
            HStack {
                Text("Wilo").font(.headline).foregroundStyle(Theme.moss)
                Spacer()
                Button {
                    tap()
                    withAnimation(.snappy) { size = size == .tall ? .medium : .tall }
                } label: {
                    Image(systemName: size == .tall ? "chevron.down" : "chevron.up")
                        .font(.body.weight(.semibold)).frame(width: 44, height: 32)
                }
                .tint(Theme.moss)
                .accessibilityLabel(size == .tall ? "Make the chat smaller" : "Make the chat bigger")
            }
            .padding(.horizontal, 16)
        }
        .padding(.bottom, 6)
        .frame(maxWidth: .infinity)
        .background(Theme.stone.opacity(0.92))
        .overlay(alignment: .bottom) { Divider() }
        .contentShape(Rectangle())
    }

    /// Before the first message: what the coach is and where your words go.
    private var consent: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Wilo's coach is an AI").font(.title3.weight(.semibold))
            Text("To reply, Wilo sends your messages and the workouts it looks at to Anthropic, the company that makes the AI model. Anthropic doesn't use them to train its models.")
            Link("Privacy policy", destination: URL(string: "https://hiwilo.com/privacy.html")!).tint(Theme.moss)
            Button {
                tap(); withAnimation { agreed = true }
                Task { await chat.agreed() }
            } label: {
                Text("OK, chat with Wilo").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent).tint(Theme.moss).controlSize(.large)
            Text("You can still track workouts without the chat.").font(.footnote).foregroundStyle(.secondary)
        }
        .padding(16)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 18))
    }

    /// Undo after the coach changed the workout, then the help buttons, when nothing else is waiting on an answer.
    @ViewBuilder private var help: some View {
        let last = chat.log.messages.indices.last
        let asking = last.map { chat.log.choiceState($0) == .open } ?? false
        if !chat.busy && chat.waitlist == nil && !chat.greets && !asking {
            let buttons = (chat.undoable ? ["Undo"] : []) + chat.helpChips
            if !buttons.isEmpty {
                ChoiceRow(choices: buttons, picked: nil, open: true) { c in tap(); Task { await chat.send(c) } }
                    .padding(.top, 2)
            }
        }
    }

    /// A light tick under the finger for every button (#305).
    private func tap() { UISelectionFeedbackGenerator().selectionChanged() }

    @ViewBuilder private var rating: some View {
        if let thanks = chat.thanks {
            Text(thanks).font(.subheadline).foregroundStyle(.secondary).frame(maxWidth: .infinity)
        } else if let ask = chat.ratingNote {
            VStack(spacing: 8) {
                Text(ask).font(.subheadline).foregroundStyle(.secondary)
                HStack {
                    TextField("Optional", text: $note).modifier(FieldStyle()).onSubmit { chat.sendRatingNote(note) }
                    Button("Send") { chat.sendRatingNote(note) }.buttonStyle(.borderedProminent).tint(Theme.moss)
                }
            }
            .padding(.top, 6)
        } else if chat.asksRating && chat.waitlist == nil {
            VStack(spacing: 8) {
                Text("How's Wilo doing?").font(.subheadline).foregroundStyle(.secondary)
                HStack(spacing: 8) {
                    ForEach([("bad", "Bad"), ("good", "Good"), ("great", "Great")], id: \.0) { r in
                        Button(r.1) { chat.rate(r.0) }
                            .buttonStyle(.bordered).buttonBorderShape(.capsule).tint(Theme.moss)
                    }
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.top, 6)
            .onAppear { chat.ratingShown() }
        }
    }

    private var inputBar: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("Message Wilo", text: $text, axis: .vertical)
                .lineLimit(1...5)
                .focused($typing)
                .modifier(FieldStyle())
            Button {
                let t = text
                text = ""
                Task { await chat.send(t) }
            } label: {
                Image(systemName: "arrow.up.circle.fill").font(.system(size: 32))
            }
            .disabled(chat.busy || text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            .tint(Theme.moss)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Theme.stone.opacity(0.9))
    }

    private func scrollDown(_ proxy: ScrollViewProxy) {
        withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("end", anchor: .bottom) }
    }
}

private struct Bubble: View {
    let message: ChatMessage

    var body: some View {
        let mine = message.role == .me
        HStack {
            if mine { Spacer(minLength: 48) }
            Text(message.text)
                .textSelection(.enabled)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .foregroundStyle(mine ? Color.white : Color.primary)
                .background(mine ? Theme.moss : Theme.card, in: RoundedRectangle(cornerRadius: 18))
            if !mine { Spacer(minLength: 48) }
        }
    }
}

/// Wilo's tap-to-answer buttons (#246). Open only on its last message; once answered, the pick stays highlighted.
private struct ChoiceRow: View {
    let choices: [String]
    let picked: String?
    let open: Bool
    let tap: (String) -> Void

    var body: some View {
        Flow(spacing: 8) {
            ForEach(choices, id: \.self) { c in
                Button { tap(c) } label: {
                    Text(c).font(.body.weight(c == picked ? .semibold : .regular)).multilineTextAlignment(.leading)
                        .padding(.horizontal, 16).padding(.vertical, 10)
                        .background(Theme.field, in: Capsule())
                        .overlay(Capsule().stroke(c == picked ? Theme.moss : Theme.bark.opacity(0.4)))
                }
                .buttonStyle(.plain)
                .disabled(!open)
                .opacity(open || c == picked ? 1 : 0.45)
            }
        }
    }
}

private struct Thinking: View {
    @State private var start = Date()

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { ctx in
            HStack(spacing: 8) {
                ProgressView()
                Text(ctx.date.timeIntervalSince(start) > 12 ? "Still thinking (the server may be waking up)…" : "Thinking…")
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(Theme.card, in: RoundedRectangle(cornerRadius: 18))
        }
    }
}

/// Lays its children out left to right, wrapping onto new lines.
private struct Flow: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(proposal.width ?? .infinity, subviews)
        return CGSize(width: rows.map(\.width).max() ?? 0,
                      height: rows.reduce(0) { $0 + $1.height } + spacing * CGFloat(max(rows.count - 1, 0)))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in arrange(bounds.width, subviews) {
            var x = bounds.minX
            for i in row.items {
                let size = subviews[i].sizeThatFits(.init(width: bounds.width, height: nil))
                subviews[i].place(at: CGPoint(x: x, y: y), proposal: .init(size))
                x += size.width + spacing
            }
            y += row.height + spacing
        }
    }

    private struct Row { var items: [Int] = []; var width: CGFloat = 0; var height: CGFloat = 0 }

    private func arrange(_ width: CGFloat, _ subviews: Subviews) -> [Row] {
        var rows = [Row()]
        for i in subviews.indices {
            let size = subviews[i].sizeThatFits(.init(width: width, height: nil))
            if !rows[rows.count - 1].items.isEmpty && rows[rows.count - 1].width + spacing + size.width > width {
                rows.append(Row())
            }
            var r = rows[rows.count - 1]
            r.width += (r.items.isEmpty ? 0 : spacing) + size.width
            r.height = max(r.height, size.height)
            r.items.append(i)
            rows[rows.count - 1] = r
        }
        return rows
    }
}

/// iOS 18+: clear the NavigationStack's own background (on 17 the chat stays solid).
private struct ClearNavigationBackground: ViewModifier {
    func body(content: Content) -> some View {
        if #available(iOS 18.0, *) { content.containerBackground(.clear, for: .navigation) } else { content }
    }
}
