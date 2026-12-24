#if DEBUG
import Foundation
import WiloCore

/// Debug only: a pretend server in the app, so the tracker can be tried with no Google sign-in. Launch with `-demo`.
/// It answers the same calls the real one does (workouts, save, live events) from memory, starting from one workout
/// for today, and `coachChange()` stands in for the coach editing the plan while you train.
final class DemoServer: URLProtocol, @unchecked Sendable {
    static let base = URL(string: "https://demo.wilo.invalid")!
    static var enabled: Bool { ProcessInfo.processInfo.arguments.contains("-demo") }

    static var session: URLSession {
        let c = URLSessionConfiguration.ephemeral
        c.protocolClasses = [DemoServer.self]
        return URLSession(configuration: c)
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var doc: [String: Any] = start()
    nonisolated(unsafe) private static var streams: [DemoServer] = []
    nonisolated(unsafe) static var saves: [[String: Any]] = []
    /// `-demoEmpty`: no workout today until you ask the pretend coach to plan one (chat-first, #222).
    nonisolated(unsafe) private static var failFirst = ProcessInfo.processInfo.arguments.contains("-demoFailFirst")
    nonisolated(unsafe) private static var empty = ProcessInfo.processInfo.arguments.contains("-demoEmpty")

    private static func start() -> [String: Any] {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        var plan: [[String: Any]] = [
            ["exId": "x1", "name": "Squat", "cue": "Brace hard, sit between your heels, drive up fast", "custom_name": "RPE", "rest_seconds": 150, "sets": [["lbs": 185, "reps": 5, "custom": "7"], ["lbs": 205, "reps": 5, "custom": "8"], ["lbs": 225, "reps": 5]]],
            ["exId": "x2", "name": "Romanian deadlift", "sets": [["lbs": 135, "reps": 8], ["lbs": 135, "reps": 8]]],
            ["exId": "x3", "name": "Plank", "timed": true, "sets": [["lbs": "", "reps": 45], ["lbs": "", "reps": 45]]],
        ]
        // `-demoLong`: four more exercises, enough to scroll.
        if ProcessInfo.processInfo.arguments.contains("-demoLong") {
            for (i, name) in ["Leg press", "Leg curl", "Leg extension", "Back extension"].enumerated() {
                plan.append(["exId": "x\(i + 4)", "name": name, "sets": [["lbs": 100, "reps": 10], ["lbs": 100, "reps": 10]]])
            }
        }
        return ["docId": "demo-legs", "id": "demo-legs", "name": "Legs", "status": "planned",
                "assignedFor": f.string(from: Date()), "changes": 1, "exercises": plan, "log": []]
    }

    /// Two finished workouts on earlier days, for ‹ day ›.
    nonisolated(unsafe) private static var past: [[String: Any]] = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        func day(_ n: Int) -> String { f.string(from: Date().addingTimeInterval(TimeInterval(-86_400 * n))) }
        let push: [[String: Any]] = [
            ["exId": "p1", "name": "Bench press", "sets": [["lbs": 155, "reps": 8, "done": true], ["lbs": 165, "reps": 6, "done": true]]],
            ["exId": "p2", "name": "Cable fly", "sets": [["lbs": 30, "reps": 12, "done": true], ["lbs": 30, "reps": 12, "done": true]]],
        ]
        let pull: [[String: Any]] = [
            ["exId": "q1", "name": "Lat pulldown", "sets": [["lbs": 120, "reps": 10, "done": true], ["lbs": 130, "reps": 8, "done": true]]],
            ["exId": "q2", "name": "Dead hang", "timed": true, "sets": [["lbs": "", "reps": 40, "done": true]]],
        ]
        let legs: [[String: Any]] = [
            ["exId": "l1", "name": "Squat", "sets": [["lbs": 185, "reps": 5, "done": true], ["lbs": 195, "reps": 5, "done": true]]],
            ["exId": "l2", "name": "Romanian deadlift", "sets": [["lbs": 135, "reps": 8, "done": true]]],
        ]
        // `-demoPast N`: only the last N of them (0 is a brand-new account; 1 is someone back after one workout).
        let args = ProcessInfo.processInfo.arguments
        let keep = args.firstIndex(of: "-demoPast").flatMap { $0 + 1 < args.count ? Int(args[$0 + 1]) : nil } ?? 3
        return Array([
            ["docId": "demo-legs-old", "name": "Legs", "status": "done", "assignedFor": day(7), "exercises": legs, "log": legs,
             "finishedAt": day(7) + "T18:00:00Z"],
            ["docId": "demo-pull", "name": "Pull", "status": "done", "assignedFor": day(3), "exercises": pull, "log": pull,
             "finishedAt": day(3) + "T18:00:00Z"],
            ["docId": "demo-push", "name": "Push", "status": "done", "assignedFor": day(1), "exercises": push, "log": push,
             "rating": "good", "finishedAt": day(1) + "T18:00:00Z"],
        ].suffix(keep)) + next
    }()

    /// `-demoNext`: a workout planned for tomorrow too, to reschedule onto an occupied day.
    private static var next: [[String: Any]] {
        let args = ProcessInfo.processInfo.arguments
        // `-demoLeftOpen`: one started two days ago and never finished, a set ticked.
        let old = localDay(Calendar.current.date(byAdding: .day, value: -2, to: Date())!)
        let sets: [[String: Any]] = [["lbs": 95, "reps": 8, "done": true], ["lbs": 95, "reps": 8]]
        let open: [[String: Any]] = !args.contains("-demoLeftOpen") ? [] : [
            ["docId": "demo-open", "name": "Shoulders", "status": "in progress", "assignedFor": old, "startedAt": old + "T17:00:00Z",
             "updatedAt": old + "T17:30:00Z", "exercises": [["exId": "s1", "name": "Shoulder press", "sets": sets.map { ["lbs": $0["lbs"]!, "reps": 8] }]],
             "log": [["exId": "s1", "name": "Shoulder press", "sets": sets]]]]
        guard args.contains("-demoNext") else { return open }
        let day = Calendar.current.date(byAdding: .day, value: 1, to: Date())!
        return open + [["docId": "demo-next", "name": "Upper body", "status": "planned", "assignedFor": localDay(day), "log": [],
                 "exercises": [["exId": "n1", "name": "Overhead press", "sets": [["lbs": 95, "reps": 8], ["lbs": 95, "reps": 8]]]]]]
    }

    /// The plan before the last coach change, for "Undo".
    nonisolated(unsafe) private static var undoPlan: [[String: Any]]?

    nonisolated(unsafe) private static var replacing = ""
    private static let swaps = ["Hack squat", "Goblet squat", "Split squat"]

    /// The coach takes `replacing` out of the plan and puts `name` in its place.
    static func swap(for name: String) {
        lock.lock()
        var plan = doc["exercises"] as? [[String: Any]] ?? []
        undoPlan = plan
        if let i = plan.firstIndex(where: { $0["name"] as? String == replacing }) {
            plan[i] = ["exId": "x\(plan.count + 20)", "name": name, "sets": [["lbs": "", "reps": 8], ["lbs": "", "reps": 8]]]
        }
        doc["exercises"] = plan
        doc["changes"] = (doc["changes"] as? Int ?? 1) + 1
        let open = streams
        lock.unlock()
        for s in open { s.client?.urlProtocol(s, didLoad: Data("data: changed\n\n".utf8)) }
    }

    /// "Undo": the plan as it was before the coach's last change.
    static func undoChange() {
        lock.lock()
        if let p = undoPlan { doc["exercises"] = p; doc["changes"] = (doc["changes"] as? Int ?? 1) + 1; undoPlan = nil }
        let open = streams
        lock.unlock()
        for s in open { s.client?.urlProtocol(s, didLoad: Data("data: changed\n\n".utf8)) }
    }

    /// The coach adds an exercise and lowers the last squat set, and every open live stream hears about it.
    static func coachChange() {
        lock.lock()
        var plan = doc["exercises"] as? [[String: Any]] ?? []
        undoPlan = plan
        if var squat = plan.first, var sets = squat["sets"] as? [[String: Any]], !sets.isEmpty {
            sets[sets.count - 1]["lbs"] = 215
            squat["sets"] = sets
            plan[0] = squat
        }
        plan.append(["exId": "x\(plan.count + 1)", "name": "Calf raise", "sets": [["lbs": 90, "reps": 15], ["lbs": 90, "reps": 15]]])
        doc["exercises"] = plan
        doc["changes"] = (doc["changes"] as? Int ?? 1) + 1
        let open = streams
        lock.unlock()
        for s in open { s.client?.urlProtocol(s, didLoad: Data("data: changed\n\n".utf8)) }
    }

    /// Someone edits the log on the web: the first set's weight becomes 190 (`-demoWebEditAfter 20`).
    static func webEdit() {
        lock.lock()
        if var log = doc["log"] as? [[String: Any]], var first = log.first, var sets = first["sets"] as? [[String: Any]],
           !sets.isEmpty {
            sets[0]["lbs"] = 190
            first["sets"] = sets
            log[0] = first
            doc["log"] = log
            doc["updatedAt"] = stamp()
        }
        let open = streams
        lock.unlock()
        // -demoWebEditQuiet: no "changed" event, so the phone doesn't refetch and its next save is stale (409).
        if ProcessInfo.processInfo.arguments.contains("-demoWebEditQuiet") { return }
        for s in open { s.client?.urlProtocol(s, didLoad: Data("data: changed\n\n".utf8)) }
    }

    static func stamp() -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.string(from: Date())
    }

    /// `-demoCoachAfter 20`: the coach changes the plan 20 s after launch, to try live updates hands-free.
    static func scheduleCoachChange() {
        let args = ProcessInfo.processInfo.arguments
        guard let i = args.firstIndex(of: "-demoCoachAfter"), i + 1 < args.count, let secs = Double(args[i + 1]) else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { coachChange() }
    }

    static func scheduleWebEdit() {
        let args = ProcessInfo.processInfo.arguments
        guard let i = args.firstIndex(of: "-demoWebEditAfter"), i + 1 < args.count, let secs = Double(args[i + 1]) else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { webEdit() }
    }

    static var latest: [String: Any] { lock.lock(); defer { lock.unlock() }; return doc }

    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == base.host }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let path = request.url?.path ?? ""
        switch path {
        case "/tracker/workouts":
            // -demoFailFirst: the first fetch fails, as when the server is waking up.
            Self.lock.lock(); let fail = Self.failFirst; Self.failFirst = false; Self.lock.unlock()
            if fail { reply(503, Data("{}".utf8)); return }
            let w = Self.latest
            Self.lock.lock(); let none = Self.empty; Self.lock.unlock()
            reply(200, try! JSONSerialization.data(withJSONObject: ["workouts": Self.past + (none ? [] : [w])]))
        case "/tracker/save":
            let body = request.httpBody ?? request.httpBodyStream.map(Self.read) ?? Data()
            guard var s = try? JSONSerialization.jsonObject(with: body) as? [String: Any] else {
                return reply(400, Data(#"{"error":"bad body"}"#.utf8))
            }
            Self.lock.lock()
            // As the server: refuse a save based on an older copy (409 stale, with the server's copy).
            let i = Self.past.firstIndex(where: { $0["docId"] as? String == s["docId"] as? String })
            let row = i.map { Self.past[$0] } ?? Self.doc
            if let base = s["baseUpdatedAt"] as? String, let now = row["updatedAt"] as? String, now > base {
                Self.lock.unlock()
                return reply(409, try! JSONSerialization.data(withJSONObject: ["error": "stale", "workout": row]))
            }
            let stamp = Self.stamp()
            s["updatedAt"] = stamp
            let keys = ["log", "logBase", "status", "updatedAt", "finishedAt", "rating"]
            if let i = Self.past.firstIndex(where: { $0["docId"] as? String == s["docId"] as? String }) {
                for k in keys { Self.past[i][k] = s[k] }   // an earlier day, edited from ‹ day ›
            } else {
                for k in keys { Self.doc[k] = s[k] }
            }
            Self.saves.append(s)
            let open = Self.streams
            Self.lock.unlock()
            reply(200, try! JSONSerialization.data(withJSONObject: ["ok": true, "updatedAt": stamp]))
            for o in open { o.client?.urlProtocol(o, didLoad: Data("data: changed\n\n".utf8)) }
        case "/tracker/move":
            // As the server: only a planned workout. `-demoMoveFails`: the server is down for it.
            let body = request.httpBody ?? request.httpBodyStream.map(Self.read) ?? Data()
            let m = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any] ?? [:]
            if ProcessInfo.processInfo.arguments.contains("-demoMoveFails") { return reply(503, Data("{}".utf8)) }
            Self.lock.lock()
            let at = Self.past.firstIndex { $0["docId"] as? String == m["docId"] as? String }
            guard let day = m["day"] as? String, at != nil || Self.doc["docId"] as? String == m["docId"] as? String else {
                Self.lock.unlock()
                return reply(404, Data(#"{"error":"not found"}"#.utf8))
            }
            guard (at.map { Self.past[$0] } ?? Self.doc)["status"] as? String == "planned" else {
                Self.lock.unlock()
                return reply(409, Data(#"{"error":"not planned"}"#.utf8))
            }
            if let at { Self.past[at]["assignedFor"] = day } else { Self.doc["assignedFor"] = day }
            let open = Self.streams
            Self.lock.unlock()
            // The live update first, as the real one can be: the app must keep the workout on screen.
            for o in open { o.client?.urlProtocol(o, didLoad: Data("data: changed\n\n".utf8)) }
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.5) { [self] in reply(200, Data(#"{"ok":true}"#.utf8)) }
        case "/tracker/records":
            // Worked out from the other workouts, as the server does (records_from_history): squat best 195 × 5.
            let exclude = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "exclude" }?.value
            Self.lock.lock(); let all = Self.past + [Self.doc]; Self.lock.unlock()
            let body = try! JSONSerialization.data(withJSONObject: ["workouts": all.filter { $0["docId"] as? String != exclude }])
            var records: Records = [:]
            for w in (try? decodeWorkouts(body)) ?? [] { records = mergeRecords(records, w.log.map { makeExercise($0) }).records }
            reply(200, try! JSONEncoder().encode(["exercises": records]))
        case "/tracker/events":
            let r = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                    headerFields: ["Content-Type": "text/event-stream"])!
            client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(": connected\n\n".utf8))
            Self.lock.lock(); Self.streams.append(self); Self.lock.unlock()
        case "/plan":
            // `-demoPaywall`: this account needs a subscription and has none.
            let wall = ProcessInfo.processInfo.arguments.contains("-demoPaywall")
            reply(200, Data(#"{"needed":\#(wall),"active":false}"#.utf8))
        case "/chat/access":
            reply(200, Data(#"{"open":true}"#.utf8))
        case "/chat/feedback":
            reply(200, Data(#"{"ok":true}"#.utf8))
        case "/chat":
            let body = request.httpBody ?? request.httpBodyStream.map(Self.read) ?? Data()
            let message = ((try? JSONSerialization.jsonObject(with: body)) as? [String: Any])?["message"] as? String ?? ""
            // Each new chat gets its own id, like the server's.
            let chatId = ((try? JSONSerialization.jsonObject(with: body)) as? [String: Any])?["chatId"] as? String
                ?? "demo-chat-\(UUID().uuidString.prefix(8))"
            // A pretend coach, slow enough to see "Thinking…": asks with buttons, and "Yes, lighter" changes the plan.
            DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { [self] in
                var out: [String: Any] = ["chatId": chatId, "tools": [String]()]
                let m = message.lowercased()
                Self.lock.lock(); let none = Self.empty; Self.lock.unlock()
                // The first-open and coming-back buttons (#305), as coach.md answers them.
                if m.hasPrefix("replace ") {
                    Self.replacing = message.dropFirst(8).components(separatedBy: ". ")[0]
                    out["reply"] = "What do you want instead of \(Self.replacing)?"
                    out["choices"] = Self.swaps
                } else if Self.swaps.contains(message) {
                    Self.swap(for: message)
                    out["reply"] = "Done"
                    out["tools"] = ["change_workout"]
                } else if m == "track what i'm doing" {
                    out["reply"] = "What are you doing?"
                } else if m == "tell me what to do" {
                    out["reply"] = "Where are you training?"
                    out["choices"] = ["Full gym", "Home gym", "No equipment"]
                } else if m == "undo" {
                    Self.undoChange()
                    out["reply"] = "Put it back."
                    out["tools"] = ["change_workout"]
                } else if m == "add an exercise" || m == "swap an exercise" {
                    Self.coachChange()
                    out["reply"] = "Done"
                    out["tools"] = ["change_workout"]
                } else if m == "remove what i skipped" {
                    out["reply"] = "Done"
                } else if none || m.contains("plan") || m.contains("same workout") {
                    Self.lock.lock(); Self.empty = false; let open = Self.streams; Self.lock.unlock()
                    for o in open { o.client?.urlProtocol(o, didLoad: Data("data: changed\n\n".utf8)) }
                    out["reply"] = "Done"
                    out["tools"] = ["assign_workout"]
                } else if message.lowercased().contains("lighter") {
                    Self.coachChange()
                    out["reply"] = "Done. Your last squat set is 215 now, and I added calf raises at the end."
                    out["tools"] = ["change_workout"]
                } else if message.lowercased().contains("keep") {
                    out["reply"] = "Keeping it as planned. Brace hard on the last set."
                } else {
                    out["reply"] = "Squats felt heavy last week. Want me to take the last set down a little today?"
                    out["choices"] = ["Yes, lighter", "Keep it"]
                }
                self.reply(200, try! JSONSerialization.data(withJSONObject: out))
            }
        default:
            reply(404, Data(#"{"error":"not found"}"#.utf8))
        }
    }

    override func stopLoading() {
        Self.lock.lock(); Self.streams.removeAll { $0 === self }; Self.lock.unlock()
    }

    private func reply(_ status: Int, _ data: Data) {
        let r = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    private static func read(_ stream: InputStream) -> Data {
        var data = Data()
        stream.open()
        defer { stream.close() }
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
        }
        return data
    }
}
#endif
