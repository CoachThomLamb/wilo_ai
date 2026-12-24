import SwiftUI
import WiloCore

/// The workout screen's state, ported from fe/index.html: the workout you're on, saved to the server 2 s after a change
/// (POST /tracker/save, the whole log) and to a draft on the phone on every change, with the coach's changes merged in
/// live (GET /tracker/events, mergePlan).
@MainActor @Observable
final class TrackerModel {
    /// What's on screen, and the draft on the phone (one JSON file, like the web's localStorage draft).
    struct Current: Codable, Equatable, Identifiable {
        var docId: String
        var id: String { docId }
        var name: String
        var assignedFor: String?
        var exercises: [Exercise]
        /// How many coach changes the log has merged in (the server's logBase).
        var logBase: Int
        /// The plan as last seen: a coach rename since then wins over yours (mergePlan's prevPlan).
        var plan: [ExerciseDef]
        var finished: Bool
        var finishedAt: Date?
        var startedAt: Date?
        /// Started with Start workout (or by checking a set): the lock screen card and rest timer run only then, so
        /// opening Wilo just shows the day. Optional so drafts from before it still read.
        var active: Bool?
        var isActive: Bool { active == true && !finished }
        /// The exercise you're at (exId): the last one you ticked, or the one a skip put in front. Decides the next set.
        var at: String?
        /// The last change made here, so a workout left open can be told from one still going past midnight.
        var touched: Date?
        var next: (exercise: Int, set: Int)? { nextSet(exercises, at: at) }
        /// The log as the server last had it (loaded or saved). The phone has unsent edits only when `exercises`
        /// differs from it; otherwise the server's copy wins, so what you log on the web shows here too. Kept in the
        /// draft, so a relaunch still knows. nil in drafts from before it: treated as nothing unsent.
        var sent: [Exercise]?
        /// The server's updatedAt on the copy `sent` came from: each save sends it, so the server can refuse a save
        /// based on an older copy (409 stale) instead of overwriting someone else's edits.
        var base: String?
        var unsent: Bool { sent != nil && exercises != sent }
        var anyDone: Bool { exercises.contains { $0.sets.contains(where: \.done) } }
        /// Something the server should have: unsent edits, once a set is ticked, or when the server still has one
        /// ticked that you've unticked.
        var needsSending: Bool {
            unsent && (anyDone || (sent ?? []).contains { $0.sets.contains(where: \.done) })
        }
    }

    private(set) var current: Current? { didSet { if current != oldValue { updatePRs() } } }
    /// Every workout from the server, for ‹ day › (the web's timeline).
    private(set) var workouts: [Workout] = []
    /// You stepped to another day with ‹ ›: stay on it (no jumping back to today) and leave the lock screen card,
    /// which follows today's workout, alone.
    private(set) var browsing = false
    /// While you look at another day: the workout you were on, just as you left it (started, where you are, anything
    /// unsent). The lock screen card, the rest timer and Siri stay on it, and coming back picks it up. Kept on the
    /// phone too.
    private(set) var parked: Current?
    /// The workout the lock screen card and Siri follow: yours, even while you look at another day.
    private var following: Current? { browsing ? parked : current }
    /// You're looking at another day in the middle of a workout: what you do there leaves its rest and card alone.
    private var midWorkout: Bool { browsing && parked?.isActive == true }

    /// A workout the phone has as you left it, by id: on screen, or parked.
    func held(_ docId: String) -> Current? { [current, parked].compactMap { $0 }.first { $0.docId == docId } }

    /// Puts a changed one back where it is; one the phone has let go of stays gone.
    private func put(_ c: Current) {
        if current?.docId == c.docId {
            if c != current { current = c }   // every assignment redraws the whole workout (#314)
        } else if parked?.docId == c.docId { parked = c } else { return }
        writeDraft()
    }

    private func syncCard() { LiveActivity.sync(following, restUntil: restUntil) }
    /// Loaded once: false until the first fetch answers, so the screen can say "Loading…" instead of "No workout".
    private(set) var loaded = false
    /// True once a fetch has answered: until then `workouts` is empty, so the finished count (and the greeting) can't be trusted.
    private(set) var fetched = false
    private(set) var status = ""
    /// Resting until then: checking a set starts the rest timer (#274), shown in the app and on the lock screen.
    private(set) var restUntil: Date? {
        didSet {
            restPaused = nil   // any new rest, or none, ends a pause; pauseRest sets it again after
            if restUntil == nil { RestAlert.cancel(); LiveActivity.justPR = "" }
            restEnd?.cancel()
            guard let until = restUntil else { return }
            // When the rest runs out, put the card back to the set at once: iOS's own redraw at the stale date can
            // lag a minute, leaving the clock on 0:00. Runs while the app is awake (open, or just sent away).
            restEnd = Task { [weak self] in
                try? await Task.sleep(for: .seconds(max(0, until.timeIntervalSinceNow) + 0.3))
                guard !Task.isCancelled, let self else { return }
                self.syncCard()
            }
        }
    }
    private var restEnd: Task<Void, Never>?
    /// A paused rest: the seconds that were left. Tapping the rest bar pauses it and taps again resume it; while
    /// paused there's no rest-done alert, and the lock screen card shows the next set.
    private(set) var restPaused: TimeInterval?

    func toggleRestPause() {
        if let left = restPaused {
            restUntil = Date().addingTimeInterval(left)
        } else if let until = restUntil, until > Date() {
            let pr = LiveActivity.justPR
            restUntil = nil
            LiveActivity.justPR = pr
            restPaused = until.timeIntervalSinceNow
        } else { return }
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        syncCard()
        RestAlert.schedule(until: restUntil, next: midWorkout ? parked : current)
    }
    /// The rest you chose for an exercise (restKey: seconds), shown and changed by its name. Kept on the phone.
    private var restChosen = UserDefaults.standard.dictionary(forKey: "restByExercise") as? [String: Int] ?? [:] {
        didSet { UserDefaults.standard.set(restChosen, forKey: "restByExercise") }
    }
    static let restChoices = [0, 30, 45, 60, 90, 120, 150, 180, 240, 300]
    /// The exercise being rested after, and since when, so changing its rest changes the countdown too.
    private var restingAfter: (exId: String, since: Date)?

    func rest(for x: Exercise, in docId: String? = nil) -> Int {
        let id = docId ?? current?.docId
        let plan = workouts.first { $0.docId == id }?.exercises.first { $0.exId == x.exId }
        return WiloCore.restSeconds(x.name, chosen: restChosen, coach: plan?.rest_seconds, standard: restSeconds)
    }

    func setRest(_ x: Exercise, _ seconds: Int) {
        restChosen[restKey(x.name)] = seconds
        guard !browsing, restUntil != nil, let r = restingAfter, r.exId == x.exId else { return }
        let pr = LiveActivity.justPR
        restUntil = WiloCore.restEnd(from: r.since, seconds: seconds)
        LiveActivity.justPR = pr
        syncCard()
        RestAlert.schedule(until: restUntil, next: current)
    }

    /// The rest for exercises with none of their own, in seconds; 0 is off. Kept on the phone. The web's steps: off,
    /// 1:00, 1:30, 2:00, 3:00.
    var restSeconds: Int = UserDefaults.standard.object(forKey: "restSeconds") as? Int ?? 90 {
        didSet { UserDefaults.standard.set(restSeconds, forKey: "restSeconds") }
    }
    static let restSteps = [0, 60, 90, 120, 180]
    private(set) var statusIsError = false
    /// Cards that just changed from somewhere else (the coach, the web): a short highlight, so you see what the chat
    /// did without it saying so (#305). exIds; cleared after a moment.
    private(set) var flashed: Set<String> = []
    private var flashClear: Task<Void, Never>?

    private func flash(_ ids: Set<String>) {
        guard !ids.isEmpty, !browsing else { return }
        withAnimation(.easeOut(duration: 0.2)) { flashed = ids }
        flashClear?.cancel()
        flashClear = Task { [weak self] in
            try? await Task.sleep(for: .seconds(1.6))
            guard !Task.isCancelled else { return }
            withAnimation(.easeInOut(duration: 0.8)) { self?.flashed = [] }
        }
    }

    /// Has this account ever tracked anything (a finished workout, or a set ticked Done)? If not, it's new: the
    /// empty day opens with the first-open greeting (#305). Ticking without ever tapping Finish still counts.
    var hasTracked: Bool {
        workouts.contains { w in
            w.status == "done" || w.log.contains { e in
                if case .list(let sets) = e.sets { return sets.contains { $0.done == true } }
                return false
            }
        }
    }

    // MARK: Personal records (#236), flagged the moment a set is checked

    /// The records from every other workout (GET /tracker/records?exclude=this one); nil until they load, or if they
    /// couldn't: then nothing is flagged, as the web shows no PRs when the records can't be read.
    private(set) var records: Records? { didSet { updatePRs() } }
    private var recordsFor: String?
    /// This workout's PRs so far: the sets on screen that beat the records (the web's Finish card list). Worked out
    /// once per change, not by every set row on every redraw (#314).
    private(set) var prs: [PR] = []

    private func updatePRs() {
        let now = records.flatMap { r in current.map { mergeRecords(r, $0.exercises).prs } } ?? []
        if now != prs { prs = now }
    }
    /// The PR you just set, for the banner; cleared after a few seconds.
    private(set) var newPR: PR?
    private var newPRClear: Task<Void, Never>?

    private func loadRecords() {
        guard let id = current?.docId, id != recordsFor else { return }
        recordsFor = id
        records = nil
        Task {
            let r = try? await session.api.records(exclude: id)
            if current?.docId == id { records = r }
        }
    }

    /// After checking set s of exercise e: a PR? Then the banner, a buzz, and a line on the lock screen card.
    @discardableResult
    private func flagPR(_ e: Int, _ s: Int) -> Bool {
        guard let x = current?.exercises[e], x.sets[s].done, isPR(x, x.sets[s], in: prs) else { return false }
        let k = recordKey(x, x.sets[s])
        let pr = prs.first { $0.key == k && $0.lbs == (x.sets[s].lbs.value ?? 0) && $0.reps == (x.sets[s].reps.value ?? 0) }
        withAnimation(.spring(duration: 0.35)) { newPR = pr }
        LiveActivity.justPR = pr.map { "🏆 New PR · " + $0.line } ?? ""
        UINotificationFeedbackGenerator().notificationOccurred(.success)
        newPRClear?.cancel()
        newPRClear = Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            guard !Task.isCancelled else { return }
            withAnimation { self?.newPR = nil }
        }
        return true
    }

    private let session: Session
    /// Where this one keeps its drafts.
    private let dir = TrackerModel.draftDir
    /// The quiet save waiting its 2 s, by workout.
    private var saveTasks: [String: Task<Void, Never>] = [:]
    /// Workouts whose last save failed (or that the app was closed on): sent again when Wilo answers next.
    private var retry: Set<String> = []

    init(session: Session) {
        self.session = session
        current = Self.read(draftURL)
        parked = Self.read(parkedURL)
        // Closed while looking at another day: back to your own workout, unless the other one has edits to send first.
        if let p = parked {
            if let c = current, c.docId != p.docId, c.needsSending { browsing = true } else { current = p; parked = nil }
        }
        retry = Set([current, parked].compactMap { $0 }.filter(\.needsSending).map(\.docId))
        // Yesterday's workout, done or never started, isn't today's: don't show it while the workouts load.
        if !browsing, let c = current, !c.unsent, Self.isEarlier(c), c.finished || !(c.isActive || c.anyDone) { load(nil) }
        syncCard()   // bring the lock screen card back after a restart or an update
    }

    // MARK: Other days (‹ day ›)

    /// The workout one step earlier (-1) or later (+1) on the timeline; nil at either end. On a day with nothing
    /// (no workout today), the nearest one before or after it.
    func neighbour(_ delta: Int) -> Workout? {
        let t = timeline(workouts)
        if let c = current, let i = t.firstIndex(where: { $0.docId == c.docId }) {
            return t.indices.contains(i + delta) ? t[i + delta] : nil
        }
        let key = dayShown
        return delta < 0 ? t.last { dayKey($0) < key } : t.first { dayKey($0) > key }
    }

    /// Steps to another day's workout, saving what you logged here first (as the web does).
    func go(_ delta: Int) async {
        guard let w = neighbour(delta) else { return }
        await open(w.docId)
    }

    // MARK: Reschedule

    /// The workout being moved: the live update of its new day can land before the answer, and must not take it off
    /// the screen first.
    private var moving: String?

    /// Only a planned workout with nothing ticked, here or on the server: logged sets belong to the day they were done.
    /// Start tapped by mistake is fine: moving it takes that back.
    var canReschedule: Bool {
        guard let c = current, !c.finished, !c.exercises.contains(where: { $0.sets.contains(where: \.done) }) else { return false }
        return workouts.contains { $0.docId == c.docId && $0.status == "planned" }
    }

    /// Moves a planned workout to another day; it stays on screen, now on that day. Returns what went wrong, or nil. On
    /// failure nothing here changes.
    func reschedule(_ docId: String, to day: String) async -> String? {
        moving = docId
        defer { moving = nil }
        do {
            try await session.api.move(docId: docId, to: day)
        } catch let f as WiloAPI.Failure {
            if f.signIn { return "It wasn't moved: you've been signed out. Sign in again." }
            guard f.status == 409 || f.message == "not found" else { return "It wasn't moved: Wilo had a problem. Try again in a bit." }
            Task { await refresh() }   // it changed somewhere else: show how it is now
            return f.status == 409 ? "It wasn't moved: it's already been started or finished." : "It wasn't moved: this workout was deleted."
        } catch {
            return "Couldn't reach Wilo, so the move isn't confirmed. Check your connection and try again."
        }
        if let i = workouts.firstIndex(where: { $0.docId == docId }) { workouts[i].assignedFor = day }
        guard var c = current, c.docId == docId else { return nil }
        c.assignedFor = day
        if !c.exercises.contains(where: { $0.sets.contains(where: \.done) }) {
            c.active = false
            c.startedAt = nil
            if !midWorkout { restUntil = nil }
            LiveActivity.end(docId)
            if let p = parked, !p.isActive, !p.unsent { parked = nil }   // nothing of yours to come back to
            browsing = parked != nil || todaysWorkout(workouts, today: Self.today())?.docId != docId
        }
        current = c
        writeDraft()
        setStatus("Moved to " + dayLabel(day, today: Self.today()))
        return nil
    }

    /// The workout Siri talks about: the one you're on, even while you look at another day; else today's. Reads the
    /// workouts first when the app was just woken for Siri, or hasn't in a while. False when they couldn't be read.
    func todays() async -> (known: Bool, workout: Current?) {
        if let c = following, isForNow(c) { return (true, c) }
        let recent = fetchedAt.map { Date().timeIntervalSince($0) < 300 } ?? false
        let read = recent ? true : await refresh(within: 8)
        if let c = following, isForNow(c) { return (true, c) }
        let today = todaysWorkout(workouts, today: Self.today())
        return (read || today != nil, today.map(make))
    }

    /// Siri gives up after a few seconds and the server can take a minute to wake: say so instead of hanging.
    private func refresh(within seconds: Double) async -> Bool {
        await withTaskGroup(of: Bool.self) { group in
            group.addTask { await self.refresh() }
            group.addTask { try? await Task.sleep(for: .seconds(seconds)); return false }
            let answered = await group.next() ?? false
            group.cancelAll()
            return answered
        }
    }

    /// Today's, or an earlier day's you're still at (training past midnight): not a later day's, nor one that's over.
    private func isForNow(_ c: Current) -> Bool {
        if isAhead(c) { return false }
        guard Self.isEarlier(c) else { return true }
        return !c.finished && (c.isActive || c.anyDone)
            && !leftOpen(day: c.assignedFor, today: Self.today(), lastLogged: [c.touched, c.startedAt].compactMap { $0 }.max())
    }

    private func isAhead(_ c: Current) -> Bool {
        !c.isActive && WiloCore.isAhead(day: c.assignedFor, today: Self.today(), exercises: c.exercises)
    }

    /// Back to the workout you're on, or today's (or today's empty day).
    func goToday() async {
        if let p = parked, isForNow(p) {
            await open(p.docId)
        } else if let w = todaysWorkout(workouts, today: Self.today()) {
            await open(w.docId)
        } else if current != nil {
            guard await leave(for: nil) else { return }
            parked = nil
            browsing = false
            load(nil)
        }
    }

    /// Opens a workout by id. Stepping away from yours parks it; stepping back picks it up as you left it.
    private func open(_ docId: String) async {
        guard docId != current?.docId else { return }
        let peek = docId != parked?.docId && docId != todaysWorkout(workouts, today: Self.today())?.docId
        if peek, !browsing, let c = current {
            guard let w = workouts.first(where: { $0.docId == docId }) else { return }
            parked = c
            browsing = true
            if !c.isActive { restUntil = nil }
            load(w)
            setStatus("")
            if c.needsSending { Task { await sendNow(c.docId) } }
            return
        }
        guard await leave(for: docId), docId != current?.docId else { return }
        if let p = parked, p.docId == docId {
            comeBack(to: p)
        } else {
            guard let w = workouts.first(where: { $0.docId == docId }) else { return }
            if !peek { parked = nil }
            browsing = peek
            load(w)
        }
    }

    /// Your workout again, as you left it, then what changed on the server meanwhile.
    private func comeBack(to p: Current) {
        parked = nil
        browsing = false
        current = p
        writeDraft()
        apply(workouts)
        if retry.contains(p.docId) { setStatus(Self.notSynced, error: true) }
    }

    /// Before the workout on screen is let go (and yours too, when another one takes its place): what you logged has to
    /// be on the server, since the phone won't have it any more. If it can't be saved, you stay on it, as on the web.
    private func leave(for docId: String?) async -> Bool {
        let staysParked = parked.map { $0.docId == docId || (docId != nil && docId != todaysWorkout(workouts, today: Self.today())?.docId) } ?? false
        for c in [current, staysParked ? nil : parked].compactMap({ $0 }) where !(await sendNow(c.docId)) {
            setStatus("Couldn't save \(c.docId == current?.docId ? "this workout" : c.name), so you're still here. Try again in a bit.", error: true)
            return false
        }
        if !midWorkout { restUntil = nil }
        setStatus("")
        return true
    }

    /// The day on screen, YYYY-MM-DD: the workout's day, or today when there's none.
    var dayShown: String {
        guard let c = current else { return Self.today() }
        if let a = c.assignedFor, a.count >= 10 { return String(a.prefix(10)) }
        if let f = c.finishedAt { return localDay(f) }
        return Self.today()
    }

    /// "Done", "In progress", "Planned", or nothing (a day with no workout).
    var dayState: String {
        guard let c = current else { return "" }
        if c.finished { return "Done" }
        return c.isActive || c.exercises.contains { $0.sets.contains(where: \.done) } ? "In progress" : "Planned"
    }

    // MARK: Loading and live updates

    private var fetchedAt: Date?

    /// The workouts, and today's (or the one you're on). Called on start and on every live change. Whether it could.
    @discardableResult
    func refresh() async -> Bool {
        do {
            apply(try await session.api.workouts())
            loaded = true
            fetched = true
            fetchedAt = Date()
            // Wilo answers again: send what couldn't be sent. Until it has, the status keeps saying so.
            if retry.isEmpty {
                if statusIsError { setStatus("") }
            } else {
                for id in retry { Task { await sendNow(id) } }
            }
            return true
        } catch let f as WiloAPI.Failure where f.signIn {
            setStatus("Signed out by the server — sign in again", error: true)
        } catch is CancellationError {
        } catch let e as URLError where e.code == .cancelled {
        } catch {
            loaded = true
            setStatus("Can't reach Wilo (\(error.localizedDescription)). Your sets are kept on this phone.", error: true)
        }
        return false
    }

    /// Runs while the app is open: refetches on each change from the web, the coach or anyone (store.js does the same),
    /// and reconnects quietly 3 s after the stream drops.
    func live() async {
        await refresh()
        while !Task.isCancelled {
            do {
                var first = true
                for try await _ in session.api.changes() {
                    if first { first = false; continue }   // the connect event: just refreshed
                    await refresh()
                }
            } catch {}
            try? await Task.sleep(for: .seconds(3))
            if !Task.isCancelled { await refresh() }   // anything missed while disconnected
        }
    }

    func apply(_ workouts: [Workout]) {
        self.workouts = workouts
        defer { loadRecords(); closeLeftOpen() }   // records: the workout from the draft, on the first fetch
        let today = todaysWorkout(workouts, today: Self.today())
        guard var c = current else {
            load(today)
            // A workout just landed on an empty day (the coach planned it): light up every card.
            if loaded, let x = current { flash(Set(x.exercises.filter { !$0.removed }.map(\.exId))) }
            return
        }
        guard let w = workouts.first(where: { $0.docId == c.docId }) else {
            // The other day's is gone: back to yours.
            if browsing {
                if c.needsSending { return }
                if let p = parked { return comeBack(to: p) }
                browsing = false
            }
            // Gone from the server (deleted): keep it only if something was logged and not yet sent.
            if !c.exercises.contains(where: { $0.sets.contains(where: \.done) }) || today != nil { load(today) }
            return
        }
        // This one is over but has something the server doesn't: send that first. The next refresh moves on.
        if !browsing, c.needsSending, c.finished || w.status == "done", Self.isEarlier(c) || (today != nil && today?.docId != c.docId) {
            c.finished = true
            c.finishedAt = c.finishedAt ?? Self.date(w.finishedAt) ?? Date()
            put(c)
            Task { await sendNow(c.docId) }
            return
        }
        // This one is finished and today has another: open today's.
        if !browsing, let today, today.docId != c.docId, c.finished || w.status == "done" {
            load(today)
            return
        }
        // A new day opens on today, with a workout or not: an earlier day's goes, unless you're still at it (training
        // past midnight). ‹ › still finds it.
        if !browsing, Self.isEarlier(c) {
            let over = leftOpen(day: c.assignedFor, today: Self.today(), lastLogged: lastLogged(c, w))
            if c.finished || w.status == "done" || (over && !c.anyDone) || !(c.isActive || c.anyDone) {
                restUntil = nil
                load(today)
                return
            }
            if over { closeOnScreen(c, last: lastLogged(c, w)) ; return }
        }
        // It's for a later day now (you, the coach or the web moved it) and nothing is ticked: today's screen lets it go,
        // Start tapped or not. ‹ › still finds it.
        if !browsing, moving != c.docId, w.status == "planned",
           WiloCore.isAhead(day: w.assignedFor, today: Self.today(), exercises: c.exercises) {
            restUntil = nil
            load(today)
            return
        }
        // Nothing unsent on this phone: take the server's copy, so edits on the web (or by the coach) show here.
        if !c.unsent {
            if isOlder(w.updatedAt, than: c.base) { return }   // fetched before your last save landed
            var fresh = make(w)
            fresh.active = fresh.finished ? false : c.active
            fresh.at = c.at
            fresh.startedAt = fresh.startedAt ?? c.startedAt
            if fresh != c {
                let lit = changedCards(old: c.exercises, new: fresh.exercises)
                current = fresh; writeDraft(); loadRecords(); flash(lit)
            }
            return
        }
        if w.status == "done" && !c.finished {
            c.finished = true   // finished somewhere else (the web)
            c.finishedAt = c.finishedAt ?? Self.date(w.finishedAt) ?? Date()
        }
        if let name = w.name, !name.isEmpty { c.name = name }
        c.assignedFor = w.assignedFor ?? c.assignedFor   // moved to another day somewhere else
        // The coach changed the plan since this log last saw it: merge it into what you've logged (#68, #145).
        if !c.finished && w.planVersion > c.logBase {
            let before = c.exercises
            c.exercises = mergeInYourOrder(before, plan: w.exercises, prevPlan: c.plan)
            c.logBase = w.planVersion
            c.plan = w.exercises
            current = c
            changed(c.docId)
            flash(changedCards(old: before, new: c.exercises))
            setStatus("Your coach updated this workout")
            return
        }
        c.plan = w.exercises
        if c != current { current = c; writeDraft() } else { syncCard() }
    }

    // MARK: A new day

    private static func isEarlier(_ c: Current) -> Bool {
        guard let day = c.assignedFor, day.count >= 10 else { return false }
        return day.prefix(10) < today()
    }

    /// When a set was last logged, here or anywhere else.
    private func lastLogged(_ c: Current, _ w: Workout) -> Date? {
        [c.touched, c.startedAt, Self.date(w.updatedAt)].compactMap { $0 }.max()
    }

    /// Being closed right now, so a second refresh doesn't close them again.
    private var closing: Set<String> = []

    /// The workout on screen was left open on an earlier day: done, with the sets you ticked, at the time of the last
    /// one. It stays on screen if that can't be saved; the next refresh tries again.
    private func closeOnScreen(_ c: Current, last: Date?) {
        guard closing.insert(c.docId).inserted else { return }
        saveTasks[c.docId]?.cancel()
        Task {
            defer { closing.remove(c.docId) }
            guard (try? await save(c, status: "done", { $0.finishedAt = $0.finishedAt ?? last })) != nil else { return }
            closed(c.docId, as: "done")
            guard current?.docId == c.docId, !browsing else { return }
            restUntil = nil
            load(todaysWorkout(workouts, today: Self.today()))
        }
    }

    /// Others left open on earlier days (logged on the web, or before this app closed them): done if a set was ticked,
    /// else planned again, as one you didn't get to. A copy someone changed meanwhile is refused (409) and left alone.
    private func closeLeftOpen() {
        for w in workouts where w.status == "in progress" && held(w.docId) == nil
            && leftOpen(day: w.assignedFor, today: Self.today(), lastLogged: Self.date(w.updatedAt) ?? Self.date(w.startedAt)) {
            let c = make(w), status = c.anyDone ? "done" : "planned"
            if !c.anyDone && w.exercises.isEmpty { continue }   // no plan to go back to
            guard closing.insert(w.docId).inserted else { continue }
            Task {
                defer { closing.remove(w.docId) }
                let saved: Void? = try? await {
                    _ = try await session.api.save(.init(
                        docId: w.docId, log: c.exercises, logBase: c.logBase, status: status,
                        finishedAt: status == "done" ? (Self.date(w.updatedAt) ?? Date()) : nil, baseUpdatedAt: w.updatedAt))
                }()
                if saved != nil { closed(w.docId, as: status) }
            }
        }
    }

    private func closed(_ docId: String, as status: String) {
        if let i = workouts.firstIndex(where: { $0.docId == docId }) { workouts[i].status = status }
    }

    /// On a day with no workout: the one you missed this week and the next one planned, to do today instead.
    var offers: [Workout] {
        guard current == nil else { return [] }
        return [missed(workouts, today: Self.today()), nextPlanned(workouts, today: Self.today())].compactMap { $0 }
    }

    /// Moves one to today and opens it.
    func doToday(_ w: Workout) async {
        if let error = await reschedule(w.docId, to: Self.today()) { return setStatus(error, error: true) }
        await goToday()
        setStatus("Moved to today")
    }

    private func load(_ w: Workout?) {
        current = w.map(make)
        writeDraft()
        if w != nil { loadRecords() }
    }

    /// A workout from the server as the phone keeps it: the log (or the plan, before anything is logged), with
    /// coach changes merged in.
    private func make(_ w: Workout) -> Current {
        var ex = exercises(of: w)
        var logBase = w.log.isEmpty ? w.planVersion : (w.logBase ?? 0)
        if !w.log.isEmpty && w.status != "done" && w.planVersion > logBase {
            ex = mergeInYourOrder(ex, plan: w.exercises)
            logBase = w.planVersion
        }
        return Current(docId: w.docId, name: w.name ?? "Workout", assignedFor: w.assignedFor, exercises: ex,
                       logBase: logBase, plan: w.exercises, finished: w.status == "done",
                       finishedAt: Self.date(w.finishedAt), startedAt: Self.date(w.startedAt), sent: ex, base: w.updatedAt)
    }

    // MARK: Editing

    /// Start workout: the clock, the lock screen card and the rest timer start.
    func start() {
        guard let c = current, !c.finished, c.active != true else { return }
        edit { c in
            c.active = true
            if c.startedAt == nil { c.startedAt = Date() }
        }
    }

    func toggle(_ e: Int, _ s: Int) {
        guard let c = current else { return }
        toggle(in: c, e, s)
    }

    private func toggle(in c: Current, _ e: Int, _ s: Int) {
        guard c.exercises.indices.contains(e), c.exercises[e].sets.indices.contains(s) else { return }
        let x = c.exercises[e], was = x.sets[s].done, id = x.exId
        let yours = c.docId == following?.docId, onScreen = c.docId == current?.docId
        // Fixing another day's sets in the middle of a workout leaves the workout's rest alone.
        if yours || !midWorkout {
            let rest = rest(for: x, in: c.docId)
            // Rest after a set you check, unless it was the last one; unchecking stops it.
            restingAfter = was ? nil : (id, Date())
            restUntil = was || rest == 0 ? nil : Date().addingTimeInterval(TimeInterval(rest))
            LiveActivity.justPR = ""
        }
        edit(in: c.docId) { c in
            if !was && yours && !c.finished { c.active = true }   // checking a set starts the workout too
            c.exercises[e].sets[s].done.toggle()
            if c.exercises[e].sets[s].done && c.startedAt == nil { c.startedAt = Date() }
            // What's next follows what you tick, wherever it is in the list. A mistaken tick undone doesn't count.
            c.at = c.exercises[e].sets.contains(where: \.done) ? id : nil
        }
        // A tap you can feel (#305): light for a set, firmer for an exercise's last one; a PR's buzz beats both.
        // Unticking: nothing.
        if onScreen, !flagPR(e, s), let x = current?.exercises[e], x.sets[s].done {
            UIImpactFeedbackGenerator(style: x.sets.allSatisfy(\.done) ? .medium : .light).impactOccurred()
        }
        syncCard()
        nextChanged(in: c.docId)
    }

    /// What's next may have changed: the rest alert names it, and with nothing left there's no rest.
    private func nextChanged(in docId: String? = nil) {
        guard let c = docId.flatMap(held) ?? current, c.docId == following?.docId || !midWorkout else { return }
        if c.next == nil { restUntil = nil; syncCard() }
        RestAlert.schedule(until: restUntil, next: c)
    }

    /// The set a lock screen button is for, if it's still to do. By workout and exercise: exIds repeat from one
    /// workout to the next (x1, x2, …), and another day's may be on screen.
    private func openSet(_ docId: String, _ exId: String, _ s: Int) -> (Current, Int)? {
        guard let c = held(docId), let e = c.exercises.firstIndex(where: { $0.exId == exId && !$0.removed }),
              c.exercises[e].sets.indices.contains(s), !c.exercises[e].sets[s].done else { return nil }
        return (c, e)
    }

    /// − or + on the lock screen (AdjustSetIntent): weight by 5 lbs, reps by 1 (seconds by 5), never below 0.
    func adjustFromLockScreen(docId: String, exId: String, set s: Int, field: String, steps: Int) async {
        guard let (c, e) = openSet(docId, exId, s) else { return }
        let step = field == "lbs" || c.exercises[e].timed ? 5 : 1
        func moved(_ a: Amount) -> Amount { .number(max(0, (a.value ?? 0) + Double(steps * step))) }
        edit(in: docId) { c in
            if field == "lbs" { c.exercises[e].sets[s].lbs = moved(c.exercises[e].sets[s].lbs) }
            else { c.exercises[e].sets[s].reps = moved(c.exercises[e].sets[s].reps) }
        }
        await sendNow(docId)
    }

    /// Done on the lock screen (DoneSetIntent): checks that set if it's still the one shown, and saves now, not in
    /// 2 s, since iOS gives the app only a moment in the background.
    func checkFromLockScreen(docId: String, exId: String, set s: Int) async {
        guard let (c, e) = openSet(docId, exId, s) else { return }
        toggle(in: c, e, s)
        await sendNow(docId)
    }

    func setLbs(_ e: Int, _ s: Int, _ v: Amount) { edit { $0.exercises[e].sets[s].lbs = v } }
    func setReps(_ e: Int, _ s: Int, _ v: Amount) { edit { $0.exercises[e].sets[s].reps = v } }
    /// Your note on an exercise ("seat 4", "left shoulder pinched"): saved with the log, like the web's "Add note".
    func setNote(_ e: Int, _ v: String) { edit { $0.exercises[e].note = v } }
    /// The custom field (a column of its own, such as "Side" or "Incline"): add it, rename it, or take it away with "",
    /// and what was typed in it goes too.
    func setCustomName(_ exId: String, _ name: String) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        edit { c in
            guard let e = c.exercises.firstIndex(where: { $0.exId == exId }) else { return }
            c.exercises[e].custom_name = name.isEmpty ? nil : name
            if name.isEmpty { for s in c.exercises[e].sets.indices { c.exercises[e].sets[s].custom = nil } }
        }
    }

    func setCustom(_ e: Int, _ s: Int, _ v: String) { edit { $0.exercises[e].sets[s].custom = v.isEmpty ? nil : v } }

    /// + Add Exercise: at the end; checking its first set moves it up, like any other.
    func addExercise(_ x: Exercise) { edit { $0.exercises.append(x) } }

    // MARK: The menu on each exercise

    private func isNext(_ c: Current, _ e: Int) -> Bool { c.next?.exercise == e }

    func canSkip(_ e: Int) -> Bool { current.map { $0.exercises.indices.contains(e) && skipPast($0.exercises, e) != nil } ?? false }

    /// Skip: under the next exercise with sets left. If it was up, that one is now.
    func skip(_ exId: String) {
        edit { c in
            guard let e = c.exercises.firstIndex(where: { $0.exId == exId }), let to = skipPast(c.exercises, e) else { return }
            if isNext(c, e) { c.at = c.exercises[to].exId }
            c.exercises.insert(c.exercises.remove(at: e), at: to)
        }
        nextChanged()
    }

    /// Marked, not dropped, so a coach change or a newer copy from the server can't bring it back.
    func delete(_ exId: String) {
        edit { c in
            guard let e = c.exercises.firstIndex(where: { $0.exId == exId }) else { return }
            c.exercises[e].removed = true
        }
        nextChanged()
    }

    /// Another exercise in its place. Sets you'd done of the old one stay, above it.
    func replace(_ exId: String, with x: Exercise) {
        edit { c in
            guard let e = c.exercises.firstIndex(where: { $0.exId == exId }) else { return }
            if isNext(c, e) { c.at = x.exId }
            let did = c.exercises[e].sets.filter(\.done)
            if did.isEmpty { c.exercises[e].removed = true } else { c.exercises[e].sets = did }
            c.exercises.insert(x, at: e + 1)
        }
        nextChanged()
    }

    /// Your order, from the Reorder screen. Next is the one you're in the middle of, else the first with sets left.
    func reorder(_ ids: [String]) {
        edit { c in
            let was = c.exercises.map(\.exId)
            c.exercises = ordered(c.exercises, like: ids)
            guard c.exercises.map(\.exId) != was else { return }
            let here = c.exercises.first { $0.exId == c.at && !$0.removed }
            if let here, here.sets.contains(where: \.done), here.sets.contains(where: { !$0.done }) { return }
            c.at = firstOpen(c.exercises)
        }
        nextChanged()
    }

    /// + Add Set: a copy of the last set, not done.
    func addSet(_ e: Int) {
        edit { c in
            guard var last = c.exercises[e].sets.last else { return }
            last.done = false
            c.exercises[e].sets.append(last)
        }
    }

    private func edit(in docId: String? = nil, _ change: (inout Current) -> Void) {
        guard let was = docId.map(held) ?? current else { return }
        var c = was
        change(&c)
        guard c != was else { return }
        c.touched = Date()
        put(c)
        changed(c.docId)
    }

    private static let notSynced = "Not synced yet — kept on this phone"

    /// Every change: the draft now, the server 2 s later (#68). Only once a set is checked; what couldn't be sent goes
    /// when Wilo answers again (refresh), or with the next change or Finish.
    private func changed(_ docId: String) {
        writeDraft()
        saveTasks[docId]?.cancel()
        saveTasks[docId] = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2))
            guard !Task.isCancelled, let self else { return }
            self.saveTasks[docId] = nil
            await self.sendNow(docId)
        }
    }

    /// Sends what the server doesn't have yet of a workout on this phone. False when it couldn't.
    @discardableResult
    private func sendNow(_ docId: String) async -> Bool {
        saveTasks[docId]?.cancel()
        guard let c = held(docId), c.needsSending else { retry.remove(docId); return true }
        do {
            try await save(c)
            if current?.docId == docId { setStatus("Synced to Wilo " + Self.time(Date())) }
            return true
        } catch {
            if current?.docId == docId { setStatus(Self.notSynced, error: true) }
            return false
        }
    }

    /// Before signing out, which clears the phone: everything logged is on the server. False when it couldn't be sent.
    func sendAll() async -> Bool {
        var all = true
        for c in [current, parked].compactMap({ $0 }) { all = await sendNow(c.docId) && all }
        return all
    }

    private var lastSave: Task<Void, Never>?

    /// Saves one at a time, and never cancels one on its way: an edit meanwhile waits its turn, on top of what that save
    /// left. `status`: nil for what the workout is. `change` is made to what's sent.
    @discardableResult
    private func save(_ c: Current, status: String? = nil, rating: String? = nil,
                      _ change: @escaping (inout Current) -> Void = { _ in }) async throws -> Current {
        let before = lastSave
        let this = Task {
            await before?.value
            return try await post(c, status: status, rating: rating, change)
        }
        lastSave = Task { _ = try? await this.value }
        return try await this.value
    }

    /// Saves the whole log. If the server has a newer copy (someone saved since: the web, the coach), it refuses
    /// (409 stale) and sends its copy: the phone's unsent edits go on top of it (rebase) and it's saved once more.
    /// Returns what was saved, as the server now has it.
    private func post(_ was: Current, status: String?, rating: String?, _ change: (inout Current) -> Void) async throws -> Current {
        var c = held(was.docId) ?? was
        if status == nil && !c.needsSending { return c }   // the save before this one took it along
        change(&c)
        let typed = c.exercises
        for attempt in 0..<2 {
            let state = status ?? (c.finished ? "done" : "in progress")
            do {
                let updated = try await session.api.save(.init(
                    docId: c.docId, log: c.exercises, logBase: c.logBase, status: state,
                    finishedAt: state == "done" ? (c.finishedAt ?? Date()) : nil, rating: rating,
                    baseUpdatedAt: c.base))
                c.sent = c.exercises
                if let updated { c.base = updated }
                landed(c, as: state, at: updated)
                break
            } catch let f as WiloAPI.Failure where f.stale && attempt == 0 {
                guard let w = f.staleWorkout else { throw f }
                let server = make(w)
                var next = server
                next.exercises = Self.onTop(c.exercises, sent: c.sent ?? server.exercises, server: server.exercises)
                next.at = c.at
                next.active = c.active
                next.startedAt = server.startedAt ?? c.startedAt
                // Finished on the web meanwhile: a quiet save adds to it, it doesn't reopen it.
                if status != nil || c.finished { next.finished = c.finished; next.finishedAt = c.finishedAt }
                c = next
            } catch {
                if held(c.docId)?.needsSending == true { retry.insert(c.docId) }
                throw error
            }
        }
        retry.remove(c.docId)
        if var now = held(c.docId) {
            if c.exercises != typed {   // the server had a newer copy: take it, with anything typed meanwhile on top
                now.exercises = now.exercises == typed ? c.exercises : Self.onTop(now.exercises, sent: typed, server: c.exercises)
                now.name = c.name; now.plan = c.plan; now.logBase = c.logBase; now.assignedFor = c.assignedFor
            }
            now.sent = c.sent
            now.base = c.base
            if now != held(c.docId) { put(now) }
        }
        return c
    }

    /// Your unsent edits on top of the server's copy, in your order when you moved some since the last save.
    private static func onTop(_ yours: [Exercise], sent: [Exercise], server: [Exercise]) -> [Exercise] {
        let out = rebase(local: yours, sent: sent, server: server)
        return yours.map(\.exId) == sent.map(\.exId) ? out : ordered(out, like: yours.map(\.exId))
    }

    /// A save went through: the list has it too, so another look at that day doesn't show it as it was before.
    private func landed(_ c: Current, as status: String, at updated: String?) {
        guard let i = workouts.firstIndex(where: { $0.docId == c.docId }), let data = try? JSONEncoder().encode(c.exercises),
              let log = try? JSONDecoder().decode([ExerciseDef].self, from: data) else { return }
        var w = workouts[i]
        w.log = log
        w.logBase = c.logBase
        w.status = status
        w.updatedAt = updated ?? w.updatedAt
        if status == "done", w.finishedAt == nil { w.finishedAt = ISO8601DateFormatter().string(from: c.finishedAt ?? Date()) }
        workouts[i] = w
    }

    // MARK: Finish

    struct Stats { var done: Int; var planned: Int; var volume: Double; var minutes: Int? }

    var stats: Stats { Self.stats(current) }

    private static func stats(_ c: Current?) -> Stats {
        let exs = c?.exercises.filter { !$0.removed } ?? []
        let sets = exs.flatMap(\.sets)
        let volume = exs.filter { !$0.timed }.flatMap { $0.sets.filter(\.done) }
            .reduce(0) { $0 + ($1.lbs.value ?? 0) * ($1.reps.value ?? 0) }
        let minutes = c?.startedAt.map { Int(Date().timeIntervalSince($0) / 60) }
        return Stats(done: sets.filter(\.done).count, planned: sets.count, volume: volume, minutes: minutes)
    }

    /// What the end screen shows: the workout as it was finished. The screen behind it may move on to today's next one.
    struct Finished { var workout: Current; var stats: Stats; var prs: [PR] }

    /// Done on the Finish card: status done, the time it finished, and the rating (bad, good or great), in one save.
    /// On failure (nil) the draft keeps everything and Done can be tapped again.
    func finish(rating: String?) async -> Finished? {
        RestAlert.cancel()
        guard let was = current else { return nil }
        saveTasks[was.docId]?.cancel()
        let prs = prs
        setStatus("Saving…")
        var c: Current
        do {
            c = try await save(was, status: "done", rating: rating) { $0.finishedAt = $0.finishedAt ?? Date() }
        } catch {
            setStatus("Save failed (\(error.localizedDescription)) — tap Done to retry", error: true)
            return nil
        }
        c.finished = true
        c.active = false
        restUntil = nil   // the workout's over: no rest countdown under the end screen
        if var now = held(c.docId) {
            now.finished = true
            now.active = false
            now.finishedAt = c.finishedAt
            put(now)
        }
        setStatus("Saved ✓ " + Self.time(Date()) + " · your coach will see it")
        return Finished(workout: c, stats: Self.stats(c), prs: prs)
    }

    /// Back to in progress, so Finish works again.
    func reopen() async {
        guard let was = current else { return }
        func open(_ c: inout Current) { c.finished = false; c.finishedAt = nil }
        do {
            try await save(was, status: "in progress") { open(&$0) }
            if var now = held(was.docId) { open(&now); put(now) }
            setStatus("Reopened")
        } catch {
            setStatus("Couldn't reopen (\(error.localizedDescription))", error: true)
        }
    }

    func signedOut() {
        restUntil = nil
        browsing = false
        workouts = []
        records = nil
        recordsFor = nil
        for t in saveTasks.values { t.cancel() }
        saveTasks = [:]
        retry = []
        // Nothing of this account stays on the phone for the next one: the workout, its draft, the lock card, the
        // rest alert.
        current = nil
        parked = nil
        writeDraft()
        RestAlert.cancel()
        loaded = false
        fetched = false
        fetchedAt = nil
    }

    // MARK: Draft and helpers

    private func setStatus(_ text: String, error: Bool = false) {
        status = text
        statusIsError = error
    }

    /// Where the drafts are kept; the tests use a folder of their own.
    static var draftDir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
    private var draftURL: URL { dir.appendingPathComponent("workout-draft.json") }
    private var parkedURL: URL { dir.appendingPathComponent("workout-parked.json") }

    private func writeDraft() {
        Self.write(current, to: draftURL)
        Self.write(parked, to: parkedURL)
        syncCard()   // the lock screen follows every change (M2)
    }

    private static func write(_ c: Current?, to url: URL) {
        guard let c else { try? FileManager.default.removeItem(at: url); return }
        guard let data = try? JSONEncoder().encode(c) else { return }   // keep the last good one
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
    }

    private static func read(_ url: URL) -> Current? {
        #if DEBUG
        // -demoReset: start the demo from the plan again, without what an earlier run logged.
        if DemoServer.enabled && ProcessInfo.processInfo.arguments.contains("-demoReset") { return nil }
        #endif
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Current.self, from: data)
    }

    /// Today as YYYY-MM-DD on this phone, as assignedFor has it.
    static func today() -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: Date())
    }

    static func time(_ d: Date) -> String { d.formatted(date: .omitted, time: .shortened) }

    static func date(_ iso: String?) -> Date? {
        // The server's times may carry microseconds (Python's isoformat), which ISO8601DateFormatter doesn't read.
        guard let iso else { return nil }
        let plain = iso.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression)
        return ISO8601DateFormatter().date(from: plain)
    }
}
