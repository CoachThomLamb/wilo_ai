import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

// The coach chat (M3), ported from fe/chat.js: POST /chat on the connector server (wilo/chat.py), the same chat the
// web tracker has. The server keeps the real history; the phone keeps what it shows.

/// One message as the app shows it. Coach messages can carry tap-to-answer choices (#246).
public struct ChatMessage: Codable, Equatable, Sendable, Identifiable {
    public enum Role: String, Codable, Sendable { case me, coach }
    public var id = UUID()
    public var role: Role
    public var text: String
    /// The coach offered these as buttons (offer_choices).
    public var choices: [String]?
    /// The button tapped, once answered.
    public var picked: String?

    public init(role: Role, text: String, choices: [String]? = nil) {
        self.role = role
        self.text = text
        self.choices = choices?.isEmpty == true ? nil : choices
    }
}

/// The chat as the phone keeps it: one per local day, and a new one after an hour with no message (the server's
/// cache has expired by then and it starts a fresh chat itself; IDLE in wilo/chat.py).
public struct ChatLog: Codable, Equatable, Sendable {
    public static let idle: TimeInterval = 3600
    /// Messages kept for display.
    public static let keep = 60

    public var day: String
    public var chatId: String?
    public var messages: [ChatMessage] = []
    public var lastAt: Date?
    /// The "How's Wilo doing?" answer, once given.
    public var rated: String?

    public init(day: String) { self.day = day }

    public func isCurrent(today: String, now: Date = Date()) -> Bool {
        day == today && (lastAt.map { now.timeIntervalSince($0) < Self.idle } ?? true)
    }

    /// Whether a coach message's buttons can still be tapped: only on the last message, and not once answered.
    public enum ChoiceState: Equatable, Sendable { case none, open, answered, passed }

    public func choiceState(_ i: Int) -> ChoiceState {
        guard messages.indices.contains(i) else { return .none }
        let m = messages[i]
        guard m.role == .coach, let c = m.choices, !c.isEmpty else { return .none }
        if m.picked != nil { return .answered }
        return i == messages.count - 1 ? .open : .passed
    }

    /// Ask "How's Wilo doing?" after Wilo's second reply in a chat, once.
    public var asksRating: Bool {
        chatId != nil && rated == nil && messages.filter { $0.role == .coach }.count >= 2
    }

    public mutating func trim() {
        if messages.count > Self.keep { messages.removeFirst(messages.count - Self.keep) }
    }
}

/// The workout on screen and where you are in it, sent with each message so the coach knows which workout you mean
/// (fe/index.html window.__screen, wilo/chat.py screen_line). Nil with no workout loaded.
public struct ChatScreen: Codable, Equatable, Sendable {
    public struct At: Codable, Equatable, Sendable {
        public var index: Int
        public var name: String
        public var set: Int
        public var sets: Int
    }
    public var docId: String
    public var name: String
    public var finished: Bool
    public var exercises: Int
    public var sets: Int
    public var done: Int
    /// The first set not ticked, counted from 1; nil when every set is done.
    public var at: At?

    public init(docId: String, name: String, finished: Bool, exercises all: [Exercise]) {
        let exs = all.filter { !$0.removed }
        let sets = exs.flatMap(\.sets)
        self.docId = docId
        self.name = name
        self.finished = finished
        exercises = exs.count
        self.sets = sets.count
        done = sets.filter(\.done).count
        if let i = exs.firstIndex(where: { $0.sets.contains { !$0.done } }),
           let s = exs[i].sets.firstIndex(where: { !$0.done }) {
            at = At(index: i + 1, name: exs[i].name, set: s + 1, sets: exs[i].sets.count)
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(docId, forKey: .docId)
        try c.encode(name, forKey: .name)
        try c.encode(finished, forKey: .finished)
        try c.encode(exercises, forKey: .exercises)
        try c.encode(sets, forKey: .sets)
        try c.encode(done, forKey: .done)
        try c.encode(at, forKey: .at)   // null, as the web sends it, when every set is done
    }
}

/// What POST /chat answers.
public struct ChatReply: Decodable, Equatable, Sendable {
    public var chatId: String
    public var reply: String
    /// The tools the coach used: a workout tool means the workout may have changed.
    public var tools: [String]
    public var choices: [String]?

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        chatId = try c.decode(String.self, forKey: .chatId)
        reply = (try? c.decode(String.self, forKey: .reply)) ?? ""
        tools = (try? c.decode([String].self, forKey: .tools)) ?? []
        choices = (try? c.decode([LossyString].self, forKey: .choices))?.map(\.value).filter { !$0.isEmpty }
        if choices?.isEmpty == true { choices = nil }
    }

    private enum CodingKeys: String, CodingKey { case chatId, reply, tools, choices }
}

/// A choice the server sent as a string or a number: the web shows String(c).
private struct LossyString: Decodable {
    var value: String
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let s = try? c.decode(String.self) { value = s }
        else if let n = try? c.decode(Double.self) { value = Amount.number(n).description }
        else { value = "" }
    }
}

extension WiloAPI {
    /// The server's words for a refusal the user should read as they are: 402 (spend cap), 403 (the waitlist),
    /// 429 (the daily limit).
    public static func plainChatRefusal(_ f: Failure) -> Bool { [402, 403, 429].contains(f.status) }

    /// Sends a message (POST /chat). chatId nil starts a new chat. tz: so the coach's "today" is yours. A 404 means the chat is gone: start a new one.
    public func chat(_ message: String, chatId: String?, screen: ChatScreen?) async throws -> ChatReply {
        struct Body: Encodable { var message: String; var chatId: String?; var screen: ChatScreen?; var tz: String }
        var r = try await request("chat", method: "POST", body: try JSONEncoder().encode(Body(message: message, chatId: chatId, screen: screen, tz: TimeZone.current.identifier)))
        r.timeoutInterval = 180   // the coach can call several tools; the server may also be waking up
        return try JSONDecoder().decode(ChatReply.self, from: try await send(r))
    }

    /// Whether the chat is open to this account (GET /chat/access): nil when it is, else Wilo's waitlist words.
    public func chatWaitlist() async throws -> String? {
        struct Out: Decodable { var open: Bool; var message: String? }
        let out = try JSONDecoder().decode(Out.self, from: try await send(try await request("chat/access")))
        return out.open ? nil : (out.message ?? "")
    }

    /// Deletes the account and everything stored for it (POST /account/delete), the sign-in included.
    public func deleteAccount() async throws {
        _ = try await send(try await request("account/delete", method: "POST"))
    }

    /// "How's Wilo doing?" (POST /chat/feedback): bad, fine or good, and an optional note.
    public func chatFeedback(chatId: String, rating: String, note: String? = nil) async throws {
        struct Body: Encodable { var chatId: String; var rating: String; var note: String? }
        _ = try await send(try await request("chat/feedback", method: "POST",
                                             body: try JSONEncoder().encode(Body(chatId: chatId, rating: rating, note: note))))
    }
}
