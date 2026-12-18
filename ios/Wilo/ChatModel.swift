import Foundation
import WiloCore

/// The coach chat's state, ported from fe/chat.js: one chat a day (a new one after an hour idle), kept on the phone
/// for display; the server keeps the real history. Tap-to-answer choices, "How's Wilo doing?", the waitlist, and
/// Wilo speaking first on an empty day (#222).
@MainActor @Observable
final class ChatModel {
    private(set) var log: ChatLog
    private(set) var busy = false
    /// An error under the last message (couldn't reach the coach), or the server's own words for a refusal.
    private(set) var error: String?
    /// Set when this account isn't on the invite list yet: Wilo's waitlist words, shown instead of the chat.
    private(set) var waitlist: String?
    /// Wilo opens an empty day with a greeting and two chips; the server never sees it until you answer.
    var greeting = false
    /// The greeting shows on an empty chat, once the workouts are in: before that a returning account would look new.
    var greets: Bool { greeting && log.messages.isEmpty && tracker.fetched }
    /// After "Bad" or "Great": asking what to do better, or what made it great.
    private(set) var ratingNote: String?
    private(set) var thanks: String?

    /// The empty day's greeting, by how far along this account is (#305): a new one (nothing finished yet) is asked
    /// how Wilo can help; someone coming back gets "Welcome back", and "Plan my week" once they've finished two.
    var greetingText: String {
        tracker.finishedCount == 0 ? "I'm Wilo. Want me to track what you're doing, or tell you what to do?" : "Hi! Welcome back"
    }
    var chips: [String] {
        switch tracker.finishedCount {
        case 0: ["Track what I'm doing", "Tell me what to do"]
        case 1: ["Same workout as last time", "Track what I'm doing"]
        default: ["Same workout as last time", "Track what I'm doing", "Plan my week"]
        }
    }

    /// Help while a workout is on screen (#305): the changes people ask for most, and near the end, with sets left
    /// unticked, clearing them. None on a finished workout or another day.
    var helpChips: [String] {
        guard let c = tracker.current, !c.finished, !tracker.browsing else { return [] }
        return ["Swap an exercise", "Add an exercise"] + (nearTheEnd(c.exercises) ? ["Remove what I skipped"] : [])
    }

    /// The coach's last reply changed a workout: Undo asks it to put it back (coach.md: "undo" puts it back).
    private(set) var undoable = false
    static let workoutTools: Set<String> = ["assign_workout", "change_workout", "delete_workout", "reopen_workout"]

    private let session: Session
    private let tracker: TrackerModel

    init(session: Session, tracker: TrackerModel) {
        self.session = session
        self.tracker = tracker
        log = Self.read() ?? ChatLog(day: TrackerModel.today())
        refreshDay()
    }

    /// A new day, or an hour since the last message: a new chat, like the server.
    func refreshDay() {
        if !log.isCurrent(today: TrackerModel.today()) { start() }
    }

    /// "New": a fresh chat now.
    func start() {
        log = ChatLog(day: TrackerModel.today())
        undoable = false
        error = nil
        ratingNote = nil
        thanks = nil
        write()
    }

    func send(_ raw: String) async {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !busy else { return }
        refreshDay()
        if greets { log.messages.append(ChatMessage(role: .coach, text: greetingText)) }
        greeting = false
        undoable = false
        log.messages.append(ChatMessage(role: .me, text: text))
        log.lastAt = Date()
        error = nil
        busy = true
        write()
        defer { busy = false; write() }
        let screen = tracker.current.map {
            ChatScreen(docId: $0.docId, name: $0.name, finished: $0.finished, exercises: $0.exercises)
        }
        do {
            let reply = try await session.api.chat(text, chatId: log.chatId, screen: screen)
            log.chatId = reply.chatId
            log.messages.append(ChatMessage(role: .coach, text: reply.reply.isEmpty ? "(no reply)" : reply.reply,
                                            choices: reply.choices))
            log.trim()
            // The coach may have planned or changed a workout: the live updates bring it too, this is sooner.
            if !reply.tools.isEmpty { await tracker.refresh() }
            undoable = !Self.workoutTools.isDisjoint(with: reply.tools)
        } catch let f as WiloAPI.Failure where WiloAPI.plainChatRefusal(f) {
            error = f.message
        } catch let f as WiloAPI.Failure where f.notFound {
            log.chatId = nil   // the chat is gone: the next message starts a new one
            error = "That chat ended. Send it again to start a new one."
        } catch let f as WiloAPI.Failure where f.signIn {
            error = "Sign in again to talk to Wilo."
        } catch {
            self.error = "Couldn't reach the coach (\(error.localizedDescription))."
        }
    }

    /// A tap on one of the coach's buttons: sends it as your message.
    func pick(_ choice: String, at i: Int) async {
        guard log.choiceState(i) == .open, !busy else { return }
        log.messages[i].picked = choice
        await send(choice)
    }

    func rate(_ rating: String) {
        guard let chatId = log.chatId else { return }
        log.rated = rating
        write()
        ratingNote = rating == "good" ? nil : (rating == "great" ? "Nice! What made it great?" : "Thanks. What should Wilo do better?")
        thanks = rating == "good" ? "Thanks!" : nil
        let api = session.api
        Task { try? await api.chatFeedback(chatId: chatId, rating: rating) }
    }

    func sendRatingNote(_ note: String) {
        guard let chatId = log.chatId, let rating = log.rated else { return }
        let text = note.trimmingCharacters(in: .whitespacesAndNewlines)
        ratingNote = nil
        thanks = "Thanks, that helps."
        guard !text.isEmpty else { return }
        let api = session.api
        Task { try? await api.chatFeedback(chatId: chatId, rating: rating, note: text) }
    }

    /// Right after sign-in: is the chat open to this account? Quiet when the server is asleep or offline (the first
    /// message's 403 says the same).
    func checkAccess() async {
        waitlist = (try? await session.api.chatWaitlist()) ?? nil
    }

    func signedOut() {
        waitlist = nil
        start()
    }

    // MARK: Kept on the phone

    private static var url: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("chat.json")
    }

    private static func read() -> ChatLog? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        let d = JSONDecoder()
        return try? d.decode(ChatLog.self, from: data)
    }

    private func write() {
        if let data = try? JSONEncoder().encode(log) { try? data.write(to: Self.url, options: .atomic) }
    }
}
