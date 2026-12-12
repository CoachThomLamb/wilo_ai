#if DEBUG
import Foundation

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

    private static func start() -> [String: Any] {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        let plan: [[String: Any]] = [
            ["exId": "x1", "name": "Squat", "cue": "Brace hard, sit between your heels, drive up fast", "sets": [["lbs": 185, "reps": 5], ["lbs": 205, "reps": 5], ["lbs": 225, "reps": 5]]],
            ["exId": "x2", "name": "Romanian deadlift", "sets": [["lbs": 135, "reps": 8], ["lbs": 135, "reps": 8]]],
            ["exId": "x3", "name": "Plank", "timed": true, "sets": [["lbs": "", "reps": 45], ["lbs": "", "reps": 45]]],
        ]
        return ["docId": "demo-legs", "id": "demo-legs", "name": "Legs (demo)", "status": "planned",
                "assignedFor": f.string(from: Date()), "changes": 1, "exercises": plan, "log": []]
    }

    /// The coach adds an exercise and lowers the last squat set, and every open live stream hears about it.
    static func coachChange() {
        lock.lock()
        var plan = doc["exercises"] as? [[String: Any]] ?? []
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

    /// `-demoCoachAfter 20`: the coach changes the plan 20 s after launch, to try live updates hands-free.
    static func scheduleCoachChange() {
        let args = ProcessInfo.processInfo.arguments
        guard let i = args.firstIndex(of: "-demoCoachAfter"), i + 1 < args.count, let secs = Double(args[i + 1]) else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { coachChange() }
    }

    static var latest: [String: Any] { lock.lock(); defer { lock.unlock() }; return doc }

    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == base.host }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let path = request.url?.path ?? ""
        switch path {
        case "/tracker/workouts":
            let w = Self.latest
            reply(200, try! JSONSerialization.data(withJSONObject: ["workouts": [w]]))
        case "/tracker/save":
            let body = request.httpBody ?? request.httpBodyStream.map(Self.read) ?? Data()
            guard let s = try? JSONSerialization.jsonObject(with: body) as? [String: Any] else {
                return reply(400, Data(#"{"error":"bad body"}"#.utf8))
            }
            Self.lock.lock()
            for k in ["log", "logBase", "status", "updatedAt", "finishedAt", "rating"] { Self.doc[k] = s[k] }
            Self.saves.append(s)
            let open = Self.streams
            Self.lock.unlock()
            reply(200, Data(#"{"ok":true}"#.utf8))
            for o in open { o.client?.urlProtocol(o, didLoad: Data("data: changed\n\n".utf8)) }
        case "/tracker/events":
            let r = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                    headerFields: ["Content-Type": "text/event-stream"])!
            client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(": connected\n\n".utf8))
            Self.lock.lock(); Self.streams.append(self); Self.lock.unlock()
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
