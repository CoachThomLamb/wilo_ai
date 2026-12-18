# iPhone app plan (#279)

The web tracker and Wilo's chat rebuilt as a native iPhone app. Swift and SwiftUI, iOS 17+, code in `ios/`.
Written 2026-12-11 from the code on main (after #277). PR #278 takes the Shortcut back out.

**Why build it:** log a set from the lock screen without opening anything (a Live Activity with a Done button).
The web app stays. Strangers from ads land on the web, because nobody installs an app from a cold ad.

## What the app does, by milestone

Each milestone is something Thom can use on his phone.

| Feature (web today) | App |
|---|---|
| Google sign-in, sign out | **M1** |
| Opens on today's workout (or the one in progress) | **M1** |
| Check a set; edit lbs / reps / secs; + Add Set | **M1** |
| Save as you go (2 s after a change) and a draft on the phone | **M1** |
| Coach changes merge in live (`mergePlan`, #145) | **M1** |
| Finish (done) and the rating faces | **M1** |
| Lock screen and Dynamic Island: next set and **Done** | **M2** |
| Chat: messages, tap-to-answer buttons (#246), "How's Wilo doing?", waitlist, allowance messages | **M3** |
| Chat opens first on an empty day (#222); the sheet sits half or full (native sheet sizes) | **M3** |
| Hold to copy a message | **M3**: native text selection, free |
| Mic (#230) | Free: the iOS keyboard's dictation key. No code. |
| ‹ › to other days (timeline) | M4 |
| Finish card: volume, time, PRs (#236, #237) | M4 |
| Add or remove an exercise, rename, note, coach cue, + Field (#187) | M4 |
| Form videos and photos, coach demos (#152) | M4 |
| Rest timer (#274, PR #275) | M4: a countdown in the Live Activity |
| Auto-close an in-progress workout from an earlier day | M4 (the web keeps doing it until then) |
| Swap to an easier version (`fallback`) | **No.** Never used (#30). |
| Landing page, Stripe pay card, Manage billing | **Web only** (see Payments) |
| Day and Week pages, todos | **Web only**, and being removed (#240) |
| Firestore mode in `store.js` | **No.** The app talks to Postgres through the server only. |

## Architecture

- **One SwiftUI app target and one widget extension** (the Live Activity). Plain Xcode project with folder sync
  (Xcode 16+), so new files don't touch `project.pbxproj`. No XcodeGen, no Tuist.
- **Packages:** FirebaseAuth and GoogleSignIn (both via Swift Package Manager), and nothing else. Firebase is needed
  because the server checks a Firebase ID token (`chat.verified_uid`). The app doesn't use Firestore.
- **Code in the app:**
  - `API`: one client for `/tracker/*`, `/chat*`, `/media/*`, `/billing/status`.
    - Bearer token from `Auth.auth().currentUser.getIDToken()`.
    - Live updates come from `GET /tracker/events` read with `URLSession.bytes(for:)`; each `data: changed` refetches
      `/tracker/workouts`, like `store.js`.
    - The stream only runs while the app is open. It reconnects quietly when the app comes back (as #270 does on web).
  - `Models`: `Codable` structs for the workout doc exactly as `/tracker/workouts` sends it:
    - `docId`, `name`, `status`, `assignedFor`, `exercises` (the plan), `log`, `logBase`, `changes`, `rating`, …
    - An exercise is keyed by `exId` only (#193): no `instanceId`.
  - `Tracker`: the workout screen and its state.
    - The draft is one JSON file in Application Support. It's the same as the web's localStorage draft and is
      written on every change.
    - The save queue waits 2 s after a change, then calls `POST /tracker/save` with the whole log (`buildLog`).
  - `Chat`:
    - Sends `POST /chat` with `{message, chatId, screen}` and gets back `{chatId, reply, tools, choices}`.
    - The reply doesn't stream: one JSON response, so a spinner and "Still thinking…" after 12 s.
    - The chat (`day`, `chatId`, `messages`) is kept on the phone with the same rules: a new chat each day or after an
      hour idle.
  - `LiveActivity` (widget extension):
    - `ActivityAttributes`: workout name. The changing state is the next set's name, lbs×reps or secs, and set n/N.
    - The Done button is a `LiveActivityIntent`. It runs in the app's process, so it uses the same API client and
      token: it checks the set, saves, and updates the activity.

## Reuse vs rewrite

The JS can't run in the app. What has to be ported:

- **Model mapping** (`makeExercise`, `buildLog`): trivial with `Codable`.
- **`mergePlan`** (40 lines): a coach change merged into what you've logged. Needed in M1.
- **Picking the next set** (first set not done, skipping removed exercises), and later `buildTimeline`.
- `mergeChecks` is gone with #278. Nothing to port.

**Keep web and app from drifting: shared JSON fixtures.**
- Put input/expected cases in `tests/fixtures/` (merge, timeline, next set).
- `tests/fe/*.mjs` and the Swift tests (XCTest) both run every case. A rule change that breaks either one fails a test.
- Start by moving the cases already in `merge_test.mjs` and `timeline_test.mjs` into fixtures.

**Move the PR check to the server, don't port it.** `mergeRecords` (JS) and `merge_records` (Python) are already the
same rule. A small `GET /tracker/prs?docId=` (records from history except this workout, merged with its log) gives
both clients the Finish card's PRs. The web can switch to it too.

## Server changes

None for M1–M3: the app uses the API the web tracker uses. CORS doesn't apply to a native app.

Later, each one only when its milestone needs it:
1. **`GET /tracker/prs`** (M4, above).
2. **Push updates to the Live Activity** (M4).
   - Without them, a coach change while the phone is locked shows only when the app opens again.
   - With them: the app sends the activity's push token to the server. On `NOTIFY wilo_workouts` (already there,
     migration 006), the server sends an ActivityKit push through APNs.
   - Needs an APNs key (.p8) on Render.
3. **App Store release only:**
   - **In-app purchase:** App Store Server Notifications into `app.plans`, next to Stripe's webhook (#269).
   - **Account deletion endpoint:** delete the user's rows, the Firebase user, and cancel Stripe.
   - **Billing messages without price or links** when the client says it's the app (`X-Wilo-Client: ios`). See
     Payments.

## Payments (App Store rules as of Oct 16, 2026)

What the rules say for a Canadian developer selling CA$10/mo coaching in the Canadian storefront:

- **Paid coaching unlocked in the app must be sold through Apple in-app purchase** (3.1.1). A subscription is named
  as an example.
- **People who paid on the web can use it in the app, but only if it's also sold in-app** (3.1.3(b)). A Stripe-only
  app with a sign-in, where you pay on the website, is not allowed.
- **Outside the US storefront the app can't link to or point at another way to pay** (3.1.1(a), the 3.1.3 intro).
  - That means no "subscribe at hiwilo.com" and no Stripe link.
  - Link-out entitlements exist only in some regions, and Canada isn't one I could find.
  - In the US storefront, links and buttons to the website are allowed with no entitlement. That only helps US
    users.
- "Reader app" rules (3.1.3(a)) cover magazines, books, music and video, not coaching. The person-to-person rule
  (3.1.3(d)) is for a real-time trainer, not Wilo.
- **Related rules for release:**
  - Google sign-in means also offering Sign in with Apple (or an equivalent private login, 4.8).
  - Account deletion must be in the app (5.1.1(v)).
- Apple's cut is 15% for small developers (Small Business Program), so about CA$1.50 of CA$10.

**Decided (Thom, 2026-12-11): the app takes Apple payments** (StoreKit 2 in-app purchase, #280). Thom joins the
Small Business Program before the first sale. Until the purchase screen is built:

**v1: TestFlight with internal testers, no purchase screens at all.**
- Internal TestFlight builds skip App Review.
- Thom is uncapped. Anyone else on the build sees the server's allowance and waitlist text, with no pay button or
  link.
- Add StoreKit 2 in-app purchase (Wilo Solo, CA$9.99/mo) and Sign in with Apple only when the app goes to the App
  Store. Keep Stripe on the web; the server keeps both in `app.plans`.

Sources:
- [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/): 3.1.1, 3.1.1(a), 3.1.3, 4.8.
  Last updated Oct 16, 2026, read 2026-12-11.
- [Offering account deletion in your app](https://developer.apple.com/support/offering-account-deletion-in-your-app)
- [App Store Small Business Program](https://developer.apple.com/app-store/small-business-program/)
- A developer's report of a rejection for a link-out in non-US storefronts, Canada included (secondary):
  [mjmirza/app-store-compliance #1431](https://github.com/mjmirza/app-store-compliance/discussions/1431)

## Milestones

- **M1: sign in, today's workout, check sets.**
  - Google sign-in, today's workout, check and edit sets, + Add Set, save as you go, the draft, live merge of coach
    changes, Finish and the rating.
  - **Done when:** Thom logs a real workout in the app. The web tracker and Wilo see every set. Killing the app
    mid-workout loses nothing. The merge fixtures pass in node and Swift.
- **M2: lock screen.**
  - Checking the first set starts the Live Activity (lock screen and Dynamic Island): next set and Done. Finish
    ends it; iOS ends it after 8 hours anyway.
  - **Done when:** Thom does a whole workout with the phone locked, tapping only Done, and the web tracker shows
    each set within seconds.
- **M3: chat.**
  - The chat sheet over the workout, with the screen context, buttons, rating, waitlist and allowance text, and
    chat-first on an empty day.
  - **Done when:** Thom plans tomorrow and changes today's workout mid-session from the app, and the change merges
    into the open workout.
- **M4: the rest.**
  - The timeline, the Finish card with PRs (server), exercises and fields, form videos, the rest timer in the Live
    Activity, push updates.
  - Then the App Store items: Sign in with Apple, account deletion, in-app purchase.
  - **Done when:** Thom stops opening the web tracker, and a build passes App Review.

## How the Mac session works

- Run Claude Code on the Mac in a clone of this repo. It builds and tests with
  `xcodebuild -scheme Wilo -destination 'platform=iOS Simulator,name=iPhone 16' build test`.
- It runs the app with `xcrun simctl` (boot, install, launch, `io booted screenshot`) and fixes its own build errors.
- The simulator does Google sign-in and Live Activities.
- Debug builds talk to the production server with Thom's own account, like the web's PR previews. A debug-only
  switch points them at `localhost:8000` when a local server runs on the Mac.
- **Only Thom:**
  1. **Firebase console:** add an iOS app with the bundle id and download `GoogleService-Info.plist`. It can be
     committed: it's public config, like `fe/firebase.js`.
  2. **Xcode signing:** pick his team for the app and the widget, and create the app in App Store Connect for
     TestFlight.

## Open questions (with my answer)

1. **Bundle id and name?** `com.hiwilo.wilo`, shown as "Wilo".
2. **Sell in-app (Apple's cut) or stay TestFlight-only?** Decided 2026-12-11 (Thom): the app sells Wilo Solo with
   Apple in-app purchase. Thom joins the Small Business Program (15%). TestFlight first; Stripe stays on the web.
3. **Sign in with Apple?** Required for the App Store (4.8). Add it in M4, on the web too, so the same person can use
   both.
4. **Port PRs to Swift or compute them on the server?** Server (`/tracker/prs`). One rule in one place.
5. **What does a debug build talk to?** The production server and Thom's account, with a switch for localhost.

## Open issues, reviewed against this plan

42 open issues on 2026-12-11. "Propose closing" is a proposal: nothing was closed.

| # | Title | Bucket | Why |
|---|---|---|---|
| 279 | iPhone app in Swift | Shapes the iOS app | This plan. |
| 30 | Remove the unused swap/fallback feature | Shapes the iOS app | Don't port swap. Remove it from the web after. |
| 85 | Tracker: small fixes for single workouts | Shapes the iOS app | Read `timed` directly and allow lbs on timed sets in the Swift model. The note/cue split is already done (#100). |
| 193 | Merge instanceId into exId | Shapes the iOS app | The Swift model uses `exId` only. |
| 218 | What counts as done and current | Shapes the iOS app | Build the rules in: open on today or in progress; Finish with nothing checked asks "skipped?". |
| 230 | Chat: mic button | Shapes the iOS app | The keyboard's dictation covers it. No mic code in the app (PR #231 is web). |
| 248 | Paid plans | Shapes the iOS app | Store release needs in-app purchase next to Stripe (see Payments). |
| 265 | Can't remove planned exercises; ask Wilo | Shapes the iOS app | No × on planned exercises in the app. |
| 274 | Rest timer between sets | Shapes the iOS app | The countdown goes in the Live Activity. PR #275 is web. |
| 103 | Track supersets and cluster sets | Carry over later | Schema change. Keep the Swift model open to grouping. |
| 163 | PR list | Carry over later | After the server PR endpoint. |
| 242 | Coach side: coaches manage clients | Carry over later | The app is for lifters first. PR #244 is web. |
| 254 | Confirm chips run in Python | Carry over later | Server-side. The app's chat sends taps the same way, so it gets it for free. |
| 49 | Firestore backups | Web/server, still needed | Rescope: workouts are in Postgres now (`wilo-db`, free plan ends Jan 7). Back that up. |
| 50 | Infrastructure as code | Web/server, still needed | Unchanged by the app. |
| 51 | Keys and access hygiene | Web/server, still needed | The APNs key and App Store Connect key join the list. |
| 55 | Remove the /revoke workaround | Web/server, still needed | Waiting on upstream. |
| 79 | Verify coach.md informs coaching | Web/server, still needed | Server-side. |
| 139 | Tests and CI | Web/server, still needed | Add an `xcodebuild test` job later (macOS runners are free on a public repo). |
| 162 | Split-test the pitch with paid traffic | Web/server, still needed | The goal's measurement. Web only. |
| 164 | Landing: sticky phone | Web/server, still needed | Landing page. |
| 165 | Talk to Wilo, no sign-in | Web/server, still needed | Stranger's first step. Web only. |
| 200 | Firestore: delete assigned/completed backups | Web/server, still needed | Fold into retiring Firestore data. Needs Thom's OK. |
| 226 | Engineering page | Web/server, still needed | PR #234 open. |
| 228 | Chat: Kimi for chosen users | Web/server, still needed | Server-side. PR #229 open. |
| 232 | Plans lose the custom field | Web/server, still needed | Server bug. The app shows whatever the plan has. PR #233 open. |
| 235 | 5-minute cache and keep-alive | Web/server, still needed | Server cost. |
| 240 | Remove the Today / Day page | Web/server, still needed | Web only. The app never has it. |
| 255 | Route in-workout changes to Python | Web/server, still needed | Server cost. Works for any client. |
| 89 | Write-up: my experience so far | Looks done or stale: propose closing | Meant for before Lijon started (October). |
| 93 | Demo video | Looks done or stale: propose closing | It was for "this week" of Oct 20. |
| 96 | Change log of every workout change | Looks done or stale: propose closing | `training.edits` in Postgres records who, when and what for every change (001). |
| 109 | Rename lost when the plan reloads | Looks done or stale: propose closing | `mergePlan` keeps your rename unless the coach renamed it (#145). `merge_test.mjs` covers it. |
| 166 | Plan: free tier + paid coaching | Looks done or stale: propose closing | Done by #248 / PR #269 (free week, weekly allowance). Close when #269 merges. |
| 190 | Todo tools: keep or cut? | Looks done or stale: propose closing | Answered 2026-12-07: drop Day, Week and todos. Fold into #240. |
| 225 | Firestore reads scale with history | Looks done or stale: propose closing | Workouts are read from Postgres since 2026-12-08. |
| 241 | Own the data: Postgres | Looks done or stale: propose closing | Live since 2026-12-08, with records from history on the server. Check the "local copy" item first. |
| 243 | Spike: Garmin marks sets done | Looks done or stale: propose closing | Same need as #279's lock-screen Done. |
| 170 | Wilo PM: local daily runner | Parked per instructions.md | Serves neither track. |
| 197 | ml/: keep or move? | Parked per instructions.md | `ml/` is Thom's learning track. |
| 198 | coaching-evals/: still needed? | Parked per instructions.md | Serves neither track now. Thom's call on the data. |
| 252 | Coach that learns from corrections | Parked per instructions.md | Training and A/B-testing an open model is parked (the product stays on Claude). The "code checks" part could be split out. |

**What matters most for the goal right now (stranger → logged workout → pays), app or not:**
1. **#248 via PR #269:** merge it and switch Stripe to live mode. Without it nobody can pay.
2. **#162:** run the paid split test. It's the measurement the goal is built on.
3. **#165:** one tap from the landing page into Wilo. It's the stranger's first step, and the funnel leaks there.
4. The app helps Thom (track A). It doesn't move these three, so it shouldn't hold them up.
5. Closing the nine stale issues above makes the board easier to read.
