-- The app on Postgres (#241), the last two pieces.
--
-- traces.threads: one row per coach chat, with what the chat froze when it started (wilo/chat.py context()). Its
-- turns are traces.turns rows with the same thread_id.
CREATE TABLE IF NOT EXISTS traces.threads (
    id         text PRIMARY KEY,                    -- the chatId the tracker holds
    uid        text NOT NULL,
    created_at timestamptz NOT NULL,
    context    text                                 -- the date and profile the coach was given; expires
);
CREATE INDEX IF NOT EXISTS traces_threads_uid ON traces.threads (uid);

-- Retention (003): the frozen context holds the profile, so it expires with the messages.
CREATE OR REPLACE FUNCTION traces.expire_content(days integer DEFAULT 180) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    cutoff timestamptz := now() - make_interval(days => days);
    n integer;
BEGIN
    UPDATE traces.tool_calls t SET args = NULL, result = NULL
    FROM traces.llm_calls c
    WHERE c.id = t.llm_call_id AND c.at < cutoff AND (t.args IS NOT NULL OR t.result IS NOT NULL);
    UPDATE traces.feedback SET note = NULL WHERE at < cutoff AND note IS NOT NULL;
    UPDATE traces.threads SET context = NULL WHERE created_at < cutoff AND context IS NOT NULL;
    UPDATE traces.turns SET user_text = NULL, messages = NULL
    WHERE at < cutoff AND (user_text IS NOT NULL OR messages IS NOT NULL);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;

-- Live updates: every change to a user's workouts sends NOTIFY wilo_workouts with their uid as the payload. The
-- server LISTENs and tells that user's open trackers to reload (wilo/tracker_api.py). Every change goes through
-- training.write(), which adds an edits line, so a trigger there sees them all; deleting a workout removes its
-- edits, so that has its own trigger. Postgres sends one notice per uid per transaction, however many lines.
CREATE OR REPLACE FUNCTION training.notify_workouts() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM pg_notify('wilo_workouts', OLD.uid);
    ELSE
        PERFORM pg_notify('wilo_workouts', (SELECT uid FROM training.workouts WHERE id = NEW.workout_id));
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS notify_edit ON training.edits;
CREATE TRIGGER notify_edit AFTER INSERT ON training.edits
    FOR EACH ROW EXECUTE FUNCTION training.notify_workouts();
DROP TRIGGER IF EXISTS notify_delete ON training.workouts;
CREATE TRIGGER notify_delete AFTER DELETE ON training.workouts
    FOR EACH ROW EXECUTE FUNCTION training.notify_workouts();
