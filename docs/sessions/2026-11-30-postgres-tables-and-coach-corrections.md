# 2026-11-30: Postgres training tables, coach planning rules, learning from corrections

## Decided: Postgres data model (#241, PR #245)
- **Sets hold the plan and what was done side by side** (`planned_*` and `lbs/reps/seconds/tags/done`). Mid-workout a set has a target and nothing done yet, so both have to sit on the row.
- **A skipped planned set stays as a row with done=false.** Removed exercises stay too, marked removed or replaced.
- **No copy of the original plan, and no `diffs` or `logBase`.** The rows are always the current state, and the tracker reads only rows, so it never loads history.
- **One `edits` log for every change**: plan edits, logging a set, ticks, added exercises, whether they came from the tracker, Wilo, a coach or the import. Each line records who, where from, the chat thread and turn that caused it, the field, old → new, and a reason. Why: you can step through how a workout evolved, which is what evals and programming review need. The old Firestore `diffs` load in as edit lines.
- **One function writes the row and its edit line in one transaction**; nothing else writes those tables.
- **Hosting:** Render Postgres, the $6/month plan (the free one expires after 30 days). It's not created yet. A DigitalOcean box was considered and rejected for now: building is cheap, but running a server isn't. A docker-compose file keeps a move possible.
- **Still open:** when the app switches its reads to Postgres.

## Built (PR #245, parked by Thom)
- A background agent added `migrations/002_training.sql` (the `training` schema: workouts, workout_exercises, sets, edits, lifts, lift_groups, lift_names, and a records view), `wilo/training.py` (the single writer), `wilo/training_load.py` (the loader from the local JSONB copy) and `scripts/pg_local.sh`.
- **Count check on the local copy: every count matches.** 641 workouts (532 Hevy, 93 Wilo, 16 notebook), 3,732 exercises, 11,438 sets. No lifts are linked yet; that waits on the name review.
- **Open:** unticked sets keep the tracker's pre-filled numbers in the "did" columns. Proposal: leave them empty. Thom hasn't decided.

## Coach planning rules (#253, merged)
- After a planning session cut curls from 9 sets to 3, flattened a 15 → 20 → 25 ramp, and quietly re-added an often-skipped exercise, coach.md got three lines:
  - plan from the last Workout of the same type (same set counts and ramps, progress the top set)
  - ask one question about skipped exercises
  - show what changed from last time when checking in
- Next: Thom tests it by asking Wilo in the tracker to plan his shoulder day.

## Learning from corrections (#252)
- Thom: the coach should never repeat a mistake once it's been pointed out. More instructions don't fix it.
- The plan, in order:
  - code checks for the facts (plan vs last time)
  - collect corrections (Thom's sessions + Wilo chats)
  - Postgres as the clean record
  - a nightly batch agent on RunPod that drafts the next workouts
  - Thom corrects the drafts before they publish
  - retrain an open model weekly on the corrections
  - A/B it against the current model
- Corrections are kept locally in `ml/data/` for now (git-ignored; user data never goes in this public repo). A `corrections` table comes after #245 (see the comment on #252).

## Next
- Thom tests #253 in the tracker.
- Decide on the empty "did" values for unticked sets, then the read switch, then create Render Postgres.
- #252: start mining corrections from past sessions.
