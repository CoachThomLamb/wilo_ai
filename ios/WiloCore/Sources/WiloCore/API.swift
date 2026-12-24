import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The server the web tracker uses (wilo/tracker_api.py), signed in with a Firebase ID token. The app gets the token
/// from FirebaseAuth; this package doesn't depend on Firebase.
public struct WiloAPI: Sendable {
    public static let production = URL(string: "https://wilo-connector.onrender.com")!
    public static let local = URL(string: "http://localhost:8000")!

    public var base: URL
    public var token: @Sendable () async throws -> String
    public var session: URLSession

    public init(base: URL = WiloAPI.production, session: URLSession = .shared, token: @escaping @Sendable () async throws -> String) {
        self.base = base
        self.session = session
        self.token = token
    }

    public struct Failure: Error, Equatable, CustomStringConvertible {
        public var status: Int
        public var message: String
        /// The response body, for a 409 stale save: {"error": "stale", "workout": <the server's copy>}.
        public var body: Data?
        public var description: String { "\(message) (HTTP \(status))" }
        /// The server says sign in again (an expired or bad token).
        public var signIn: Bool { status == 401 }
        public var notFound: Bool { status == 404 }
        /// The save was based on an older copy than the server's (someone else saved since): `staleWorkout` has theirs.
        public var stale: Bool { status == 409 && message == "stale" }
        public var staleWorkout: Workout? {
            struct Out: Decodable { var workout: Workout }
            return body.flatMap { try? JSONDecoder().decode(Out.self, from: $0).workout }
        }

        public init(status: Int, message: String, body: Data? = nil) {
            self.status = status
            self.message = message
            self.body = body
        }
    }

    func request(_ path: String, method: String = "GET", body: Data? = nil) async throws -> URLRequest {
        var r = URLRequest(url: base.appendingPathComponent(path))
        r.httpMethod = method
        r.timeoutInterval = 90   // the server sleeps after 15 idle minutes: the first call can take about a minute
        r.setValue("Bearer " + (try await token()), forHTTPHeaderField: "Authorization")
        if let body {
            r.httpBody = body
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return r
    }

    func send(_ r: URLRequest) async throws -> Data {
        let (data, response) = try await session.data(for: r)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            struct Err: Decodable { var error: String? }
            let message = (try? JSONDecoder().decode(Err.self, from: data))?.error ?? "request failed"
            throw Failure(status: status, message: message, body: data)
        }
        return data
    }

    /// Every workout of the signed-in user (GET /tracker/workouts).
    public func workouts() async throws -> [Workout] {
        try decodeWorkouts(try await send(try await request("tracker/workouts")))
    }

    /// Personal records from every logged workout but `exclude` (GET /tracker/records?exclude=id, #236).
    public func records(exclude: String) async throws -> Records {
        var r = try await request("tracker/records")
        var c = URLComponents(url: r.url!, resolvingAgainstBaseURL: false)!
        c.queryItems = [URLQueryItem(name: "exclude", value: exclude)]
        r.url = c.url
        return try decodeRecords(try await send(r))
    }

    /// What a save sends (POST /tracker/save): the whole log, as the web's saveWorkout does.
    public struct Save: Encodable, Sendable {
        public var docId: String
        public var log: [Exercise]
        public var logBase: Int?
        public var status: String
        public var updatedAt: String
        public var finishedAt: String?
        public var rating: String?
        /// Only for a workout logged with no plan: the server makes it on the first save.
        public var name: String?
        public var assignedFor: String?
        /// The server's updatedAt on the copy this log was based on, sent back unchanged: the server refuses the save
        /// (409 stale) when its row is newer, instead of overwriting someone else's edits.
        public var baseUpdatedAt: String?

        public init(docId: String, log: [Exercise], logBase: Int?, status: String, updatedAt: Date = Date(),
                    finishedAt: Date? = nil, rating: String? = nil, name: String? = nil, assignedFor: String? = nil,
                    baseUpdatedAt: String? = nil) {
            self.docId = docId
            self.log = log
            self.logBase = logBase
            self.status = status
            self.updatedAt = Self.iso(updatedAt)
            self.finishedAt = finishedAt.map(Self.iso)
            self.rating = rating
            self.name = name
            self.assignedFor = assignedFor
            self.baseUpdatedAt = baseUpdatedAt
        }

        static func iso(_ d: Date) -> String {
            let f = ISO8601DateFormatter()
            f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            return f.string(from: d)
        }
    }

    /// Returns the server's new updatedAt when it says (so the next save is based on it), else nil.
    @discardableResult
    public func save(_ s: Save) async throws -> String? {
        let data = try await send(try await request("tracker/save", method: "POST", body: try JSONEncoder().encode(s)))
        struct Out: Decodable { var updatedAt: String? }
        return (try? JSONDecoder().decode(Out.self, from: data))?.updatedAt
    }

    /// Moves a planned workout to another day, YYYY-MM-DD (POST /tracker/move). The server refuses one that's started
    /// or done (409) or isn't the user's (404).
    public func move(docId: String, to day: String) async throws {
        _ = try await send(try await request("tracker/move", method: "POST",
                                             body: try JSONEncoder().encode(["docId": docId, "day": day])))
    }

    /// Whether this account needs a subscription and has one (POST /plan): sends Apple's signed transactions, which the
    /// server checks. 409: another Wilo account already uses that subscription.
    public struct PlanStatus: Decodable, Equatable, Sendable { public var needed: Bool; public var active: Bool }

    public func plan(_ signed: [String]) async throws -> PlanStatus {
        var r = try await request("plan", method: "POST", body: try JSONEncoder().encode(["transactions": Array(signed.prefix(10))]))
        r.timeoutInterval = 20   // it holds up the first screen after a sign-in
        return try JSONDecoder().decode(PlanStatus.self, from: try await send(r))
    }

    #if canImport(Darwin)
    /// Live updates (GET /tracker/events): yields each time the user's workouts change (the web, the coach, anyone),
    /// and once on connecting. Ends when the connection drops; the caller reconnects (the web waits 3 s).
    public func changes() -> AsyncThrowingStream<Void, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    var r = try await request("tracker/events")
                    r.timeoutInterval = 24 * 3600
                    let (bytes, response) = try await session.bytes(for: r)
                    let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                    guard status == 200 else { throw Failure(status: status, message: "live updates") }
                    continuation.yield()
                    for try await line in bytes.lines where isChangeEvent(line) { continuation.yield() }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
    #endif
}

/// The body of GET /tracker/workouts. A workout this app can't read is skipped, not the whole list.
public func decodeWorkouts(_ data: Data) throws -> [Workout] {
    struct Lossy: Decodable {
        var workout: Workout?
        init(from decoder: Decoder) throws { workout = try? Workout(from: decoder) }
    }
    struct Out: Decodable { var workouts: [Lossy] }
    return try JSONDecoder().decode(Out.self, from: data).workouts.compactMap(\.workout)
}

/// Server-sent events, read a line at a time: whether this line is a "data: changed" event. Pings (": ping") and
/// anything else aren't. Doesn't rely on the blank line that ends an event, which `bytes.lines` may drop.
public func isChangeEvent(_ line: String) -> Bool {
    line.trimmingCharacters(in: .whitespaces) == "data: changed"
}
