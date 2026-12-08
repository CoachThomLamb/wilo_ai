-- WILO on Postgres (#241). Only modeled tables, no JSON copy of Firestore. Three schemas, by subject:
--   training  lifts, workouts, exercises, sets, the edits log, name suggestions, the records view (001, 002)
--   traces    the coach chat: turns, Claude calls, tool calls, ratings; spend and usage are queries on them (003)
--   app       users, coach profiles, exercise demo media (004)
-- Not here: days, events and todos (to be removed from Wilo), OAuth docs, the old assigned/completed backups.
-- wilo/pg_load.py fills the tables straight from Firestore (read-only); wilo/pg.py applies these files in order.
-- The app still runs on Firestore; switching it over is a later PR.
--
-- training: the rows are always the current state. A set row holds the plan (planned_*) and what was done side by
-- side, so the coach and the tracker never overwrite each other. Nothing is deleted: a skipped set stays with
-- done = false, a removed exercise stays with status 'removed'. Every change, by anyone, is one line in
-- training.edits, written in the same transaction as the change (wilo/training.py, the only writer).
-- Records, adherence and volume are queries, never stored.

CREATE SCHEMA IF NOT EXISTS training;

-- The shared lift catalog: movement + equipment (barbell RDL is not dumbbell RDL). Filled by hand, never from
-- imported names.
CREATE TABLE IF NOT EXISTS training.lifts (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          text NOT NULL UNIQUE,
    equipment     text,
    timed_default boolean NOT NULL DEFAULT false
);

-- A lift can be in many groups: "vertical pull", "shoulder rehab", ...
CREATE TABLE IF NOT EXISTS training.lift_groups (
    lift_id    bigint NOT NULL REFERENCES training.lifts (id) ON DELETE CASCADE,
    group_name text NOT NULL,
    PRIMARY KEY (lift_id, group_name)
);

-- What a user types -> a lift, once someone has decided (the alias review). Per user.
CREATE TABLE IF NOT EXISTS training.lift_names (
    uid        text NOT NULL,
    typed_name text NOT NULL,
    lift_id    bigint NOT NULL REFERENCES training.lifts (id),
    decided_by text NOT NULL,                       -- thom / auto / user
    decided_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (uid, typed_name)
);

CREATE TABLE IF NOT EXISTS training.workouts (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    uid         text NOT NULL,
    doc_id      text NOT NULL,                      -- the Firestore doc id it came from (or a new one)
    name        text NOT NULL DEFAULT '',
    date        date,                               -- the day it's for
    status      text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'in progress', 'done')),
    source      text NOT NULL DEFAULT 'wilo',       -- wilo / hevy / notebook
    planned_by  text,                               -- wilo / a coach uid / null when the user logged it with no plan
    created_at  timestamptz,
    started_at  timestamptz,
    updated_at  timestamptz,
    finished_at timestamptz,
    rating      text,
    note        text,
    UNIQUE (uid, doc_id)
);
CREATE INDEX IF NOT EXISTS training_workouts_uid_date ON training.workouts (uid, date);

CREATE TABLE IF NOT EXISTS training.workout_exercises (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workout_id  bigint NOT NULL REFERENCES training.workouts (id) ON DELETE CASCADE,
    ex_key      text,                               -- the Firestore exId (x1, u-...) it came from
    position    integer NOT NULL,
    typed_name  text NOT NULL,                      -- exactly as typed
    lift_id     bigint REFERENCES training.lifts (id),  -- null until someone decides
    cue         text,                               -- from the coach
    note        text,                               -- from the user
    timed       boolean NOT NULL DEFAULT false,     -- true: the set's time is in seconds
    tags        jsonb NOT NULL DEFAULT '{}',        -- every set inherits these; a set's own tag wins
    tag_keys    jsonb NOT NULL DEFAULT '[]',        -- which tags the tracker shows a column for
    media       jsonb,                              -- form videos / photos the user attached (#152)
    origin      text NOT NULL DEFAULT 'plan' CHECK (origin IN ('plan', 'user', 'coach')),
    status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed', 'replaced')),
    replaced_by bigint REFERENCES training.workout_exercises (id)
);
CREATE INDEX IF NOT EXISTS training_workout_exercises_workout ON training.workout_exercises (workout_id, position);
CREATE INDEX IF NOT EXISTS training_workout_exercises_lift ON training.workout_exercises (lift_id);

CREATE TABLE IF NOT EXISTS training.sets (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workout_exercise_id bigint NOT NULL REFERENCES training.workout_exercises (id) ON DELETE CASCADE,
    position            integer NOT NULL,
    planned_lbs         numeric,
    planned_reps        numeric,
    planned_seconds     numeric,
    planned_tags        jsonb NOT NULL DEFAULT '{}',
    lbs                 numeric,
    reps                numeric,
    seconds             numeric,
    tags                jsonb NOT NULL DEFAULT '{}',
    done                boolean NOT NULL DEFAULT false,
    done_at             timestamptz
);
CREATE INDEX IF NOT EXISTS training_sets_exercise ON training.sets (workout_exercise_id, position);

-- One line per change, whoever made it.
CREATE TABLE IF NOT EXISTS training.edits (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workout_id     bigint NOT NULL REFERENCES training.workouts (id) ON DELETE CASCADE,
    at             timestamptz NOT NULL DEFAULT now(),
    by             text NOT NULL,                   -- user / wilo / a coach uid
    source         text NOT NULL,                   -- tracker / chat / import
    chat_thread_id text,
    chat_turn      integer,                         -- the chat turn behind a Wilo edit (for evals)
    target_kind    text NOT NULL CHECK (target_kind IN ('workout', 'workout_exercise', 'set')),
    target_id      bigint NOT NULL,
    field          text NOT NULL,
    old            jsonb,
    new            jsonb,
    reason         text
);
CREATE INDEX IF NOT EXISTS training_edits_workout ON training.edits (workout_id, at);
CREATE INDEX IF NOT EXISTS training_edits_chat ON training.edits (chat_thread_id) WHERE chat_thread_id IS NOT NULL;

-- Personal records: the app's rule (wilo/data.py merge_records, fe/index.html mergeRecords, #236) with variations
-- split out. Per user, exercise and variation, the done sets nothing beats, i.e. no other set at least as heavy AND
-- at least as many reps. Worked out from the sets every time, so it replaces the stored users/{uid}/coach/records
-- doc, and deleting a workout fixes the records.
-- The exercise is its typed name, case and spacing ignored, plus the side when the exercise has a custom column
-- and the set says l / left / r / right (record_key). The variation is every tag (the exercise's, then the set's)
-- except the ones that say how a set went (type, RPE, rest, pain, note, Hevy leftovers, distance) and the side,
-- which is already in record_key. Reps of a timed exercise are its seconds; bodyweight is 0 lbs and counts; a
-- weighted set of over 100 reps is a typo (merge_records' cut). Warmups count (Thom's call); removed exercises don't.
CREATE OR REPLACE VIEW training.records AS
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
    WHERE reps > 0 AND NOT (lbs > 0 AND reps > 100)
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
