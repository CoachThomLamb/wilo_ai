import Foundation
@testable import Tracker
import WiloCore

/// A server in memory: workouts, saves (refused as stale like the real one), and ways to be down or slow.
final class FakeServer: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var docs: [[String: Any]] = []
    nonisolated(unsafe) static var saves: [[String: Any]] = []
    /// Down: saves (`saveDown`) or everything (`down`) fail as with no signal.
    nonisolated(unsafe) static var saveDown = false
    nonisolated(unsafe) static var down = false
    nonisolated(unsafe) static var saveDelay = 0.0
    nonisolated(unsafe) private static var clock = 0
    /// Each test has its own server (host): what an earlier test's tracker still sends goes nowhere.
    nonisolated(unsafe) private static var host = ""
    private static let lock = NSLock()

    static func reset(_ docs: [[String: Any]]) {
        lock.withLock {
            host = UUID().uuidString.lowercased() + ".invalid"
            self.docs = docs; saves = []; saveDown = false; down = false; saveDelay = 0
        }
    }

    static var api: WiloAPI {
        let c = URLSessionConfiguration.ephemeral
        c.protocolClasses = [FakeServer.self]
        return WiloAPI(base: URL(string: "https://" + host)!, session: URLSession(configuration: c)) { "token" }
    }

    static func doc(_ id: String) -> [String: Any] { lock.withLock { docs.first { $0["docId"] as? String == id } ?? [:] } }

    /// Someone else changes a workout: its updatedAt moves on.
    static func change(_ id: String, _ edit: (inout [String: Any]) -> Void) {
        lock.withLock {
            let i = docs.firstIndex { $0["docId"] as? String == id }!
            edit(&docs[i])
            docs[i]["updatedAt"] = stamp()
        }
    }

    /// Always later than the one before.
    private static func stamp() -> String { clock += 1; return String(format: "2099-01-01T00:%02d:%02d.000Z", clock / 60, clock % 60) }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let path = request.url!.path
        if gone || Self.down || (Self.saveDown && path == "/tracker/save") {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        switch path {
        case "/tracker/workouts": reply(200, ["workouts": Self.lock.withLock { Self.docs }])
        case "/tracker/records": reply(200, ["exercises": [String: Any]()])
        case "/tracker/save":
            let s = try! JSONSerialization.jsonObject(with: body()) as! [String: Any]
            DispatchQueue.global().asyncAfter(deadline: .now() + Self.saveDelay) { [self] in
                let (status, out): (Int, [String: Any]) = Self.lock.withLock {
                    if gone { return (503, ["error": "gone"]) }
                    guard let i = Self.docs.firstIndex(where: { $0["docId"] as? String == s["docId"] as? String }) else {
                        return (404, ["error": "not found"])
                    }
                    if let base = s["baseUpdatedAt"] as? String, let now = Self.docs[i]["updatedAt"] as? String, now > base {
                        return (409, ["error": "stale", "workout": Self.docs[i]])
                    }
                    Self.saves.append(s)
                    for k in ["log", "logBase", "status", "finishedAt"] where s[k] != nil { Self.docs[i][k] = s[k] }
                    let at = Self.stamp()
                    Self.docs[i]["updatedAt"] = at
                    return (200, ["ok": true, "updatedAt": at])
                }
                reply(status, out)
            }
        default: reply(404, ["error": "not found"])
        }
    }

    private var gone: Bool { request.url!.host() != Self.host }

    private func reply(_ status: Int, _ body: [String: Any]) {
        let r = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: r, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }

    private func body() -> Data {
        guard let stream = request.httpBodyStream else { return request.httpBody ?? Data() }
        var data = Data(), buf = [UInt8](repeating: 0, count: 65_536)
        stream.open()
        defer { stream.close() }
        while case let n = stream.read(&buf, maxLength: buf.count), n > 0 { data.append(buf, count: n) }
        return data
    }
}
