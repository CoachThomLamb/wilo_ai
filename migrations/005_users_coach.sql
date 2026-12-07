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

-- Personal records the way the app counts them (wilo/data.py merge_records, fe/index.html mergeRecords, #236):
-- per user and exercise, the done sets nothing beats, i.e. no other set at least as heavy AND at least as many
-- reps. Worked out from the sets every time, so it replaces the stored users/{uid}/coach/records doc.
-- The exercise is its typed name, case and spacing ignored, plus the side when the exercise has a custom column
-- and the set says l / left / r / right (record_key). Reps of a timed exercise are its seconds; bodyweight is
-- 0 lbs; a weighted set of 100+ reps is a typo. Removed exercises don't count. Unlike training.records (002),
-- tags other than the side don't split an exercise: this is the app's rule, that one the lift-catalog view.
CREATE OR REPLACE VIEW training.personal_records AS
WITH pts AS (
    SELECT w.uid,
           lower(btrim(regexp_replace(we.typed_name, '\s+', ' ', 'g'))) AS name_key,
           CASE WHEN jsonb_array_length(we.tag_keys) > 0 THEN
               CASE lower(btrim(s.tags ->> (we.tag_keys ->> 0), E' \t\r\n'))
                   WHEN 'l' THEN 'left' WHEN 'left' THEN 'left' WHEN 'r' THEN 'right' WHEN 'right' THEN 'right'
                   ELSE '' END
           ELSE '' END AS side,
           we.typed_name, we.lift_id, w.date,
           coalesce(s.lbs, 0) AS lbs,
           coalesce(s.reps, s.seconds, 0) AS reps
    FROM training.sets s
    JOIN training.workout_exercises we ON we.id = s.workout_exercise_id
    JOIN training.workouts w ON w.id = we.workout_id
    WHERE s.done AND we.status <> 'removed'
), kept AS (
    SELECT * FROM pts WHERE reps > 0 AND NOT (lbs > 0 AND reps > 100)
), keyed AS (
    SELECT uid, name_key || '|' || side AS record_key, side, lbs, reps, date,
           -- the name as last typed, and the lift it's linked to (any linked row; links are per typed name)
           first_value(typed_name) OVER (PARTITION BY uid, name_key, side ORDER BY date DESC NULLS LAST) AS name,
           max(lift_id) OVER (PARTITION BY uid, name_key, side) AS lift_id
    FROM kept
)
SELECT p.uid, p.record_key, min(p.name) AS name, p.side, max(p.lift_id) AS lift_id, p.lbs, p.reps,
       min(p.date) AS first_date                    -- the first day this set was done
FROM keyed p
WHERE NOT EXISTS (
    SELECT 1 FROM keyed q
    WHERE q.uid = p.uid AND q.record_key = p.record_key
      AND q.lbs >= p.lbs AND q.reps >= p.reps AND (q.lbs > p.lbs OR q.reps > p.reps))
GROUP BY p.uid, p.record_key, p.side, p.lbs, p.reps;
