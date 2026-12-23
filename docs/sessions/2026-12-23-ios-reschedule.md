# 2026-12-23: Reschedule a workout from the iPhone app

Branch `claude/reschedule-workouts-55be81`, cut from `feat/busy-gym-order` (build 13, not merged). Meant for build 14.

## What it does

- **Reschedule** by a planned workout's name opens a date picker (today onwards); Move saves it with the new
  `POST /tracker/move` (`wilo/data.py move`). It works on today's workout, a later one, and a missed one via ‹.
- The workout stays on screen on its new day. Today's screen, the lock screen card and Siri let it go.

## Decisions

- **Planned only.** Once a set is ticked it can't move: logged sets belong to the day they were done. Start tapped with
  nothing ticked can still move, and the move takes the Start back.
- **Occupied day:** both workouts stay. The sheet says what's already there; nothing is refused, merged or overwritten.
- **Its own endpoint,** not `assignedFor` on `/tracker/save`: older apps and the web send whole saves there.
- `updated_at` doesn't change, as when the coach moves a workout, so an open draft of it doesn't turn stale.
- A workout the coach or the web moves to a later day now leaves today's screen too (nothing ticked), and reopening the
  app opens today, not a later day you were looking at.

## Before release

- **Deploy the server first** (merge to `main`): until then Move says "It wasn't moved: Wilo had a problem".
- `CURRENT_PROJECT_VERSION` is still 13; it must be 14 for the upload.

## Known, not changed

- Edits made before the first tick (weights, an added exercise) live only on the phone, for the workout on screen:
  stepping to another day drops them. A move keeps them only while the workout stays on screen.
- `fe/week.html` reads workouts from Firestore, not Postgres, so it can't show a move (nor the coach's changes).

## Checked in the simulator (demo mode)

A move to a free day, to a day with a workout (`-demoNext`), with the chat open, after Start (the lock screen card goes),
and a failed save (`-demoMoveFails`). Finished workouts and ones with a ticked set offer no Reschedule. Not checked:
Siri by voice, the real server, a real phone.
