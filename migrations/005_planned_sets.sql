-- Which sets the plan has (#241, wilo/data.py on Postgres). A planned set can have blank values (reps ''), and a set
-- the user adds past the plan has none, so the planned_* columns alone can't tell them apart.
ALTER TABLE training.sets ADD COLUMN IF NOT EXISTS planned boolean NOT NULL DEFAULT false;
UPDATE training.sets SET planned = true
WHERE NOT planned AND (planned_lbs IS NOT NULL OR planned_reps IS NOT NULL OR planned_seconds IS NOT NULL
                       OR planned_tags <> '{}');
