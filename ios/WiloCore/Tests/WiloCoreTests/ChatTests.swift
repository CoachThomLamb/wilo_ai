import Foundation
import XCTest
@testable import WiloCore

final class ChatTests: XCTestCase {
    func ex(_ name: String, _ done: [Bool], removed: Bool = false) -> Exercise {
        var x = makeExercise(ExerciseDef(exId: name, name: name, sets: .count(done.count)))
        for (i, d) in done.enumerated() { x.sets[i].done = d }
        x.removed = removed
        return x
    }

    func testScreenSaysWhereYouAre() throws {
        let s = ChatScreen(docId: "11-dec-legs", name: "Legs", finished: false,
                           exercises: [ex("Squat", [true, true]), ex("Curls", [true], removed: true), ex("Lunge", [true, false, false])])
        XCTAssertEqual(s.exercises, 2, "a removed exercise doesn't count")
        XCTAssertEqual(s.sets, 5)
        XCTAssertEqual(s.done, 3)
        XCTAssertEqual(s.at, .init(index: 2, name: "Lunge", set: 2, sets: 3))
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(s)) as! [String: Any]
        XCTAssertEqual((json["at"] as? [String: Any])?["name"] as? String, "Lunge")

        let all = ChatScreen(docId: "d", name: "", finished: true, exercises: [ex("Squat", [true])])
        XCTAssertNil(all.at)
        let out = String(decoding: try JSONEncoder().encode(all), as: UTF8.self)
        XCTAssertTrue(out.contains("\"at\":null"), "every set done: at is null, as the web sends it")
    }

    func testDecodesTheReply() throws {
        let r = try JSONDecoder().decode(ChatReply.self, from: Data("""
        {"chatId": "c1", "reply": "Which one?", "tools": ["recent_workouts"], "choices": ["Bench", 5, ""]}
        """.utf8))
        XCTAssertEqual(r.chatId, "c1")
        XCTAssertEqual(r.tools, ["recent_workouts"])
        XCTAssertEqual(r.choices, ["Bench", "5"], "numbers as text, blanks dropped")
        let plain = try JSONDecoder().decode(ChatReply.self, from: Data(#"{"chatId": "c1", "reply": "Hi", "tools": []}"#.utf8))
        XCTAssertNil(plain.choices)
    }

    func testOneChatADayAndAnHourIdle() {
        var log = ChatLog(day: "2026-12-11")
        XCTAssertTrue(log.isCurrent(today: "2026-12-11"))
        XCTAssertFalse(log.isCurrent(today: "2026-12-12"), "a new day starts a new chat")
        let now = Date()
        log.lastAt = now.addingTimeInterval(-3599)
        XCTAssertTrue(log.isCurrent(today: "2026-12-11", now: now))
        log.lastAt = now.addingTimeInterval(-3601)
        XCTAssertFalse(log.isCurrent(today: "2026-12-11", now: now), "an hour idle starts a new chat")
    }

    func testChoicesOpenOnlyOnTheLastMessage() {
        var log = ChatLog(day: "d")
        log.messages = [ChatMessage(role: .me, text: "plan"), ChatMessage(role: .coach, text: "Which?", choices: ["A", "B"])]
        XCTAssertEqual(log.choiceState(0), .none)
        XCTAssertEqual(log.choiceState(1), .open)
        log.messages.append(ChatMessage(role: .me, text: "typed instead"))
        XCTAssertEqual(log.choiceState(1), .passed)
        log.messages[1].picked = "A"
        XCTAssertEqual(log.choiceState(1), .answered)
    }

    func testAsksTheRatingAfterTwoReplies() {
        var log = ChatLog(day: "d")
        log.chatId = "c1"
        log.messages = [ChatMessage(role: .me, text: "a"), ChatMessage(role: .coach, text: "b")]
        XCTAssertFalse(log.asksRating)
        log.messages += [ChatMessage(role: .me, text: "c"), ChatMessage(role: .coach, text: "d")]
        XCTAssertTrue(log.asksRating)
        log.rated = "good"
        XCTAssertFalse(log.asksRating)
    }
}
