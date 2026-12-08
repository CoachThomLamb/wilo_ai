# 2026-12-08: Wilo switched to Postgres

## What happened

The app moved from Firestore to Render Postgres in one day (#241). Merged in order:

- #260: schema (training, traces, app), loader from Firestore, Postgres in CI. Replaced #245, #258 and #259 (closed).
- #261: `wilo/data.py` on Postgres behind `WILO_DATABASE_URL`. Before merging we compared `recent` on both stores and
  fixed two read bugs (custom set values dropped; exercises removed before logging showed up with empty sets).
- #263: decimal keypad for weights (a user couldn't type 7.5 on iPhone, #262).
- #264: tracker API (`wilo/tracker_api.py`, `fe/store.js`), live updates (NOTIFY → server-sent events), chat
  storage on Postgres. Tested on the laptop against a local Postgres (by hand and by a browser agent), then on the PR
  preview against Firestore, which found a real bug: Firestore rules answer `permission-denied` (not `not-found`)
  for a missing doc, so a draft workout could never be saved. Fixed in `store.js`.
- #266: Render builds had failed since #261 because `.dockerignore` (an allowlist) didn't let `migrations/` in.
  Production stayed on #263's build until this merged.
- #267: Firestore `users/{uid}/workouts` and `coach/` read-only; rules deployed by hand.

Cutover (~19:41 UTC): created `wilo-db` (Render Postgres 17, Virginia, **free plan**), loaded it from Firestore,
loaded the reviewed exercise names, set `WILO_DATABASE_URL` (internal URL) on `wilo_connector`. Confirmed in
Render's logs: the phone's reads and saves went to Postgres with no errors. Rotated the database credential after.

## Decisions and why

- **Render Postgres, not Supabase:** we were already set up on Render, and the database sits on the same private
  network as the chat server. Supabase's free plan pauses after a week idle.
- **Free plan first:** load and test at no cost. It is deleted on **2027-01-07**; calendar reminder on Dec 30 to
  upgrade to `basic_256mb` (~$6/mo, adds backups).
- **Days, events, todos stay on Firestore** (and those pages are slated for removal), so they weren't moved.
- **Users can't remove planned exercises themselves** any more; they ask Wilo, so it learns why (#265, parked
  until after the switch). User-added exercises keep the ×.
- **Exercise names:** every typed name now has a reviewed suggested name in `training.name_suggestions` (575
  reviewed). Showing the clean name in the tracker is a follow-up on #241.

## Outside the repo

- `wilo-db`'s inbound IP rules allow Thom's home IPv4, kept on purpose: the 08:00 data check
  (`~/wilo-admin/data_check.py`) now reads Postgres from the laptop. Its URL is in `~/.config/wilo/render_db_url`
  (chmod 600). If the home IP changes, the data check fails until the rule is updated.
- Thom's local Postgres (`wilo-pg` container, database `wilo`) has a full copy from this afternoon plus test data.
- Render MCP is installed in Claude Code; its query tool can't reach `wilo-db` (not on the allowlist).
- `~/wilo` is back on `main`; stale untracked files from the old #245 branch are in `~/wilo-old-untracked/`.

## Next

- Upgrade `wilo-db` before Jan 7.
- `app.users` isn't written on sign-in, so new users have no name/email in Postgres (their data works).
- Delete the one-time loaders and the test's fake Firestore (#241 comment).
- #265 (no × on planned exercises), clean exercise names in the tracker.
- `wilo_connector` is on Render's free plan and sleeps; always-on (~$7/mo) is a later call.
- Parked from the week's data checks: Wilo plans more than Thom finishes (18/49, 36/50, 23/34 sets), and Wilo
  often sends choice buttons with no text (#254 / coach.md).
- Thursday: Supabase hackathon, a from-scratch "talk to log" build, separate from this app.
