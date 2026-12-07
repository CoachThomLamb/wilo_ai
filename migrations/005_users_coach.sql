-- Users and the coach profile as real tables (#241), in schema `app`: public.users / public.coach are the JSONB
-- copy of Firestore (001_init.sql), training.* and traces.* are by subject, and these are the app's own
-- accounts, so `app`. Deleting a user from app.users takes their profile with it (ON DELETE CASCADE).
--
-- Days, events and todos are not modeled: they're free-form pages nobody queries across (decision on #241).

CREATE SCHEMA IF NOT EXISTS app;

-- One row per Google sign-in (fe/auth.js writes users/{uid} on every sign-in).
CREATE TABLE IF NOT EXISTS app.users (
    uid          text PRIMARY KEY,                  -- the Firebase uid
    name         text,
    email        text,
    photo        text,                              -- Google's profile photo URL
    created_at   timestamptz,
    last_sign_in timestamptz
);

-- The coach's notes on a user (users/{uid}/coach/profile, #48). Each section is a dated bullet list the coach
-- rewrites as a whole (wilo/data.py update_profile), so it stays one text column, not a row per bullet. A section
-- the user doesn't have yet is NULL.
CREATE TABLE IF NOT EXISTS app.coach_profiles (
    uid         text PRIMARY KEY REFERENCES app.users (uid) ON DELETE CASCADE,
    preferences text,
    limitations text,
    plan        text,
    notes       text,
    updated_at  timestamptz
);

-- Personal records, the one records view (it replaces 002's training.records): the app's rule (wilo/data.py
-- merge_records, fe/index.html mergeRecords, #236) plus warmups and variations from 002. Per user, exercise and
-- variation, the done sets nothing beats, i.e. no other set at least as heavy AND at least as many reps. Worked
-- out from the sets every time, so it replaces the stored users/{uid}/coach/records doc.
-- The exercise is its typed name, case and spacing ignored, plus the side when the exercise has a custom column
-- and the set says l / left / r / right (record_key). The variation is every tag (the exercise's, then the set's)
-- except the ones that say how a set went (type, RPE, rest, pain, note, Hevy leftovers, distance) and the side,
-- which is already in record_key. Reps of a timed exercise are its seconds; bodyweight is 0 lbs and counts; a
-- weighted set of over 100 reps is a typo (merge_records' cut). Warmups and removed exercises don't count.
DROP VIEW IF EXISTS training.records;
CREATE VIEW training.records AS
WITH pts AS (
    SELECT w.uid, we.typed_name, we.lift_id, w.date, we.tag_keys ->> 0 AS tag_key,
           we.tags || s.tags AS all_tags,
           lower(btrim(regexp_replace(we.typed_name, '\s+', ' ', 'g'))) AS name_key,
           CASE WHEN jsonb_array_length(we.tag_keys) > 0 THEN
               CASE lower(btrim(s.tags ->> (we.tag_keys ->> 0), E' \t\r\n'))
                   WHEN 'l' THEN 'left' WHEN 'left' THEN 'left' WHEN 'r' THEN 'right' WHEN 'right' THEN 'right'
                   ELSE '' END
           ELSE '' END AS side,
           coalesce(s.lbs, 0) AS lbs,
           coalesce(s.reps, s.seconds, 0) AS reps
    FROM training.sets s
    JOIN training.workout_exercises we ON we.id = s.workout_exercise_id
    JOIN training.workouts w ON w.id = we.workout_id
    WHERE s.done AND we.status <> 'removed'
), kept AS (
    SELECT * FROM pts
    WHERE reps > 0 AND NOT (lbs > 0 AND reps > 100) AND coalesce(all_tags ->> 'type', '') <> 'warmup'
), keyed AS (
    SELECT uid, name_key || '|' || side AS record_key, side, lbs, reps, date,
           (all_tags - ARRAY['type', 'rpe', 'rest', 'pain', 'note', 'hevy', 'distance'])
               - CASE WHEN side <> '' THEN tag_key ELSE '' END AS variation,
           -- the name as last typed, and the lift it's linked to (any linked row; links are per typed name)
           first_value(typed_name) OVER (PARTITION BY uid, name_key, side ORDER BY date DESC NULLS LAST) AS name,
           max(lift_id) OVER (PARTITION BY uid, name_key, side) AS lift_id
    FROM kept
)
SELECT p.uid, p.record_key, min(p.name) AS name, p.side, p.variation, max(p.lift_id) AS lift_id, p.lbs, p.reps,
       min(p.date) AS first_date                    -- the first day this set was done
FROM keyed p
WHERE NOT EXISTS (
    SELECT 1 FROM keyed q
    WHERE q.uid = p.uid AND q.record_key = p.record_key AND q.variation = p.variation
      AND q.lbs >= p.lbs AND q.reps >= p.reps AND (q.lbs > p.lbs OR q.reps > p.reps))
GROUP BY p.uid, p.record_key, p.side, p.variation, p.lbs, p.reps;
