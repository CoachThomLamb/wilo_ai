-- Rest between sets, per exercise, in seconds (set by the coach in the plan). Null: none given.
ALTER TABLE training.workout_exercises ADD COLUMN IF NOT EXISTS rest_seconds integer CHECK (rest_seconds >= 0);
