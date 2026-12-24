# 2026-12-24: Ten bugs in the iPhone app, mostly lost sets

Branch `fix/ios-lost-sets`, cut from `main` at build 14. A code review found ten bugs, each reproduced against a fake
server before it was fixed. Build 14 has all ten. Nothing here needs a server change.

## What was wrong

- Stepping to another day, or signing out, while a save was failing lost the logged sets.
- Lock screen Done / − / + matched on the exercise id alone. Ids repeat (`x1`, `x2`…), so with another day on screen they
  could change the wrong workout.
- Siri, woken cold, said there was no workout today; with a past day on screen it read and logged to that one.
- Looking at another day and coming back dropped the started state (card, Finish).
- A failed save wasn't retried, and the next refresh cleared "Not synced yet".
- A 19-digit weight crashed the app, then again on every launch.
- With two workouts today, the end screen switched to the second one.
- Editing during a save cancelled it and showed a false "Not synced yet".
- Unticking your only ticked set never reached the server.
- An exercise replaced partway could get its old sets back after a stale save.

## Decisions

- **Parked workout.** Stepping to another day keeps the one you were on, whole, in memory and in `workout-parked.json`.
  The card, rest timer and Siri follow it, not the screen. Coming back restores it and merges in the server's changes.
- **Saves queue and are never cancelled.** A failed one is kept and sent again after the next refresh that works.
- **Sign out sends first.** If that fails it asks, rather than dropping sets silently or refusing to sign out.
- **Weights of 1,000,000 or more are refused** as typing slips; the field keeps its last value.
- Lock screen buttons carry the workout's id as well as the exercise's.

## Tests

`ios/TrackerTests` runs the app's real `TrackerModel.swift` and `SiriIntents.swift` (symlinks) on the Mac against a fake
server: `swift test` in that folder. CI doesn't run it yet.

Each test has its own server and draft folder. When they shared them, a save still on its way from one test changed the
next one, and two tests failed now and then.

## Checked in the simulator (demo mode)

Tick a set, step to tomorrow, lock: the card stays on today's squat, and Done there ticks today's set 2, not tomorrow's
workout. Back on today: ticks, rest timer and Finish are still there. A 19-digit weight is refused. Finish shows the
right workout.

## Checked on a real phone

Thom ran a Release build of this branch on an iPhone 14 Plus against the real server: sets ticked in airplane mode, another
day and back, then online again. It works. **Not confirmed there:** the lock screen buttons with another day open, Siri by
voice, and the sign-out alert.

## Next

- `CURRENT_PROJECT_VERSION` is still 14; it must go up for an upload.
- `test/siri-spoken` also edits `SiriIntents.swift`, so expect a small conflict.
