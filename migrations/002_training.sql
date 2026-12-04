-- Training data as real tables (#241), in their own schema `training` so they sit next to the JSONB copy
-- (001_init.sql) without a name clash: training.workouts is the real table, public.workouts the JSONB copy.
--
-- The rows are always the current state. A set row holds the plan (planned_*) and what was done side by side,
-- so the coach and the tracker never overwrite each other. Nothing is deleted: a skipped set stays with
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

-- Personal records, worked out from the sets every time (never stored, so deleting a workout fixes them): the
-- heaviest done set per user, lift (or the name as typed, while unlinked), variation and rep count, and the
-- latest day it was hit. The variation is every tag (the exercise's, then the set's own) except the ones that
-- say how a set went: set type, RPE, rest, pain, note, Hevy leftovers and distance. Warmups and weighted sets
-- of 100+ reps don't count.
CREATE OR REPLACE VIEW training.records AS
WITH done AS (
    SELECT w.uid, we.lift_id, we.typed_name, w.date, s.lbs, s.reps,
           (we.tags || s.tags) - ARRAY['type', 'rpe', 'rest', 'pain', 'note', 'hevy', 'distance'] AS variation
    FROM training.sets s
    JOIN training.workout_exercises we ON we.id = s.workout_exercise_id
    JOIN training.workouts w ON w.id = we.workout_id
    WHERE s.done AND we.status = 'active' AND s.lbs > 0 AND s.reps > 0 AND s.reps < 100
      AND coalesce((we.tags || s.tags) ->> 'type', '') <> 'warmup'
)
SELECT DISTINCT ON (uid, coalesce(lift_id::text, typed_name), variation, reps)
       uid, lift_id, typed_name, variation, reps, lbs, date
FROM done
ORDER BY uid, coalesce(lift_id::text, typed_name), variation, reps, lbs DESC, date DESC;
