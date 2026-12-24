-- The Postgres schema as migrations/ builds it, from scripts/schema_snapshot.py. Generated: do not edit;
-- change a migration, then run the script (tests/test_schema_snapshot.py fails until you do).

CREATE SCHEMA app;

CREATE SCHEMA traces;

CREATE SCHEMA training;

CREATE FUNCTION traces.expire_content(days integer DEFAULT 180) RETURNS integer
    LANGUAGE plpgsql
    AS $$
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

CREATE FUNCTION training.notify_workouts() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM pg_notify('wilo_workouts', OLD.uid);
    ELSE
        PERFORM pg_notify('wilo_workouts', (SELECT uid FROM training.workouts WHERE id = NEW.workout_id));
    END IF;
    RETURN NULL;
END $$;

CREATE TABLE app.coach_profiles (
    uid text NOT NULL,
    preferences text,
    limitations text,
    plan text,
    notes text,
    updated_at timestamp with time zone
);

CREATE TABLE app.exercise_media (
    slug text NOT NULL,
    name text NOT NULL,
    key text NOT NULL,
    type text NOT NULL,
    uploaded_by text,
    at timestamp with time zone,
    CONSTRAINT exercise_media_type_check CHECK ((type = ANY (ARRAY['video'::text, 'image'::text])))
);

CREATE TABLE app.subscriptions (
    original_transaction_id text NOT NULL,
    uid text NOT NULL,
    product_id text NOT NULL,
    environment text NOT NULL,
    trial boolean NOT NULL,
    period_start timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    signed_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE app.users (
    uid text NOT NULL,
    name text,
    email text,
    photo text,
    created_at timestamp with time zone,
    last_sign_in timestamp with time zone
);

CREATE TABLE public.schema_migrations (
    version text NOT NULL,
    applied_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE traces.feedback (
    thread_id text NOT NULL,
    uid text NOT NULL,
    at timestamp with time zone NOT NULL,
    rating text NOT NULL,
    note text,
    CONSTRAINT feedback_rating_check CHECK ((rating = ANY (ARRAY['bad'::text, 'fine'::text, 'good'::text, 'great'::text])))
);

CREATE TABLE traces.llm_calls (
    id bigint NOT NULL,
    turn_id bigint NOT NULL,
    uid text NOT NULL,
    seq integer NOT NULL,
    at timestamp with time zone NOT NULL,
    request_model text,
    response_model text,
    response_id text,
    finish_reason text,
    input_tokens integer,
    output_tokens integer,
    cache_read_tokens integer,
    cache_write_tokens integer,
    cost_usd numeric,
    latency_ms integer,
    prompt_hash text
);

ALTER TABLE traces.llm_calls ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME traces.llm_calls_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE traces.threads (
    id text NOT NULL,
    uid text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    context text
);

CREATE TABLE traces.tool_calls (
    id bigint NOT NULL,
    llm_call_id bigint NOT NULL,
    uid text NOT NULL,
    tool_name text NOT NULL,
    tool_call_id text,
    args jsonb,
    result jsonb,
    error text,
    latency_ms integer
);

ALTER TABLE traces.tool_calls ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME traces.tool_calls_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE traces.turns (
    id bigint NOT NULL,
    uid text NOT NULL,
    thread_id text,
    source_key text,
    at timestamp with time zone NOT NULL,
    user_text text,
    route text DEFAULT 'claude'::text NOT NULL,
    route_rule text,
    route_meta jsonb,
    category text,
    latency_ms integer,
    error text,
    messages jsonb,
    CONSTRAINT turns_route_check CHECK ((route = ANY (ARRAY['rules'::text, 'claude'::text])))
);

ALTER TABLE traces.turns ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME traces.turns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE training.edits (
    id bigint NOT NULL,
    workout_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    by text NOT NULL,
    source text NOT NULL,
    chat_thread_id text,
    chat_turn integer,
    target_kind text NOT NULL,
    target_id bigint NOT NULL,
    field text NOT NULL,
    old jsonb,
    new jsonb,
    reason text,
    CONSTRAINT edits_target_kind_check CHECK ((target_kind = ANY (ARRAY['workout'::text, 'workout_exercise'::text, 'set'::text])))
);

ALTER TABLE training.edits ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME training.edits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE training.lift_groups (
    lift_id bigint NOT NULL,
    group_name text NOT NULL
);

CREATE TABLE training.lift_names (
    uid text NOT NULL,
    typed_name text NOT NULL,
    lift_id bigint NOT NULL,
    decided_by text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE training.lifts (
    id bigint NOT NULL,
    name text NOT NULL,
    equipment text,
    timed_default boolean DEFAULT false NOT NULL
);

ALTER TABLE training.lifts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME training.lifts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE training.name_suggestions (
    typed_name text NOT NULL,
    uses integer NOT NULL,
    suggested_name text,
    movement text,
    angle text,
    equipment text,
    modifiers text[] DEFAULT '{}'::text[] NOT NULL,
    confidence text,
    suggested_by text NOT NULL,
    status text DEFAULT 'suggested'::text NOT NULL,
    note text,
    reviewed_at timestamp with time zone,
    CONSTRAINT name_suggestions_confidence_check CHECK ((confidence = ANY (ARRAY['high'::text, 'medium'::text, 'low'::text]))),
    CONSTRAINT name_suggestions_status_check CHECK ((status = ANY (ARRAY['suggested'::text, 'accepted'::text, 'fixed'::text])))
);

CREATE TABLE training.sets (
    id bigint NOT NULL,
    workout_exercise_id bigint NOT NULL,
    "position" integer NOT NULL,
    planned_lbs numeric,
    planned_reps numeric,
    planned_seconds numeric,
    planned_tags jsonb DEFAULT '{}'::jsonb NOT NULL,
    lbs numeric,
    reps numeric,
    seconds numeric,
    tags jsonb DEFAULT '{}'::jsonb NOT NULL,
    done boolean DEFAULT false NOT NULL,
    done_at timestamp with time zone,
    planned boolean DEFAULT false NOT NULL
);

CREATE TABLE training.workout_exercises (
    id bigint NOT NULL,
    workout_id bigint NOT NULL,
    ex_key text,
    "position" integer NOT NULL,
    typed_name text NOT NULL,
    lift_id bigint,
    cue text,
    note text,
    timed boolean DEFAULT false NOT NULL,
    tags jsonb DEFAULT '{}'::jsonb NOT NULL,
    tag_keys jsonb DEFAULT '[]'::jsonb NOT NULL,
    media jsonb,
    origin text DEFAULT 'plan'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    replaced_by bigint,
    rest_seconds integer,
    CONSTRAINT workout_exercises_origin_check CHECK ((origin = ANY (ARRAY['plan'::text, 'user'::text, 'coach'::text]))),
    CONSTRAINT workout_exercises_rest_seconds_check CHECK ((rest_seconds >= 0)),
    CONSTRAINT workout_exercises_status_check CHECK ((status = ANY (ARRAY['active'::text, 'removed'::text, 'replaced'::text])))
);

CREATE TABLE training.workouts (
    id bigint NOT NULL,
    uid text NOT NULL,
    doc_id text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    date date,
    status text DEFAULT 'planned'::text NOT NULL,
    source text DEFAULT 'wilo'::text NOT NULL,
    planned_by text,
    created_at timestamp with time zone,
    started_at timestamp with time zone,
    updated_at timestamp with time zone,
    finished_at timestamp with time zone,
    rating text,
    note text,
    CONSTRAINT workouts_status_check CHECK ((status = ANY (ARRAY['planned'::text, 'in progress'::text, 'done'::text])))
);

CREATE VIEW training.records AS
 WITH pts AS (
         SELECT w.uid,
            we.typed_name,
            we.lift_id,
            w.date,
            (we.tag_keys ->> 0) AS tag_key,
            (we.tags || s.tags) AS all_tags,
            lower(btrim(regexp_replace(we.typed_name, '\s+'::text, ' '::text, 'g'::text))) AS name_key,
                CASE
                    WHEN (jsonb_array_length(we.tag_keys) > 0) THEN
                    CASE lower(btrim((s.tags ->> (we.tag_keys ->> 0)), '
'::text))
                        WHEN 'l'::text THEN 'left'::text
                        WHEN 'left'::text THEN 'left'::text
                        WHEN 'r'::text THEN 'right'::text
                        WHEN 'right'::text THEN 'right'::text
                        ELSE ''::text
                    END
                    ELSE ''::text
                END AS side,
            COALESCE(s.lbs, (0)::numeric) AS lbs,
            COALESCE(s.reps, s.seconds, (0)::numeric) AS reps
           FROM ((training.sets s
             JOIN training.workout_exercises we ON ((we.id = s.workout_exercise_id)))
             JOIN training.workouts w ON ((w.id = we.workout_id)))
          WHERE (s.done AND (we.status <> 'removed'::text))
        ), kept AS (
         SELECT pts.uid,
            pts.typed_name,
            pts.lift_id,
            pts.date,
            pts.tag_key,
            pts.all_tags,
            pts.name_key,
            pts.side,
            pts.lbs,
            pts.reps
           FROM pts
          WHERE ((pts.reps > (0)::numeric) AND (NOT ((pts.lbs > (0)::numeric) AND (pts.reps > (100)::numeric))))
        ), keyed AS (
         SELECT kept.uid,
            ((kept.name_key || '|'::text) || kept.side) AS record_key,
            kept.side,
            kept.lbs,
            kept.reps,
            kept.date,
            ((kept.all_tags - ARRAY['type'::text, 'rpe'::text, 'rest'::text, 'pain'::text, 'note'::text, 'hevy'::text, 'distance'::text]) -
                CASE
                    WHEN (kept.side <> ''::text) THEN kept.tag_key
                    ELSE ''::text
                END) AS variation,
            first_value(kept.typed_name) OVER (PARTITION BY kept.uid, kept.name_key, kept.side ORDER BY kept.date DESC NULLS LAST) AS name,
            max(kept.lift_id) OVER (PARTITION BY kept.uid, kept.name_key, kept.side) AS lift_id
           FROM kept
        )
 SELECT uid,
    record_key,
    min(name) AS name,
    side,
    variation,
    max(lift_id) AS lift_id,
    lbs,
    reps,
    min(date) AS first_date
   FROM keyed p
  WHERE (NOT (EXISTS ( SELECT 1
           FROM keyed q
          WHERE ((q.uid = p.uid) AND (q.record_key = p.record_key) AND (q.variation = p.variation) AND (q.lbs >= p.lbs) AND (q.reps >= p.reps) AND ((q.lbs > p.lbs) OR (q.reps > p.reps))))))
  GROUP BY uid, record_key, side, variation, lbs, reps;

ALTER TABLE training.sets ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME training.sets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE training.workout_exercises ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME training.workout_exercises_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE training.workouts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME training.workouts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE ONLY app.coach_profiles
    ADD CONSTRAINT coach_profiles_pkey PRIMARY KEY (uid);

ALTER TABLE ONLY app.exercise_media
    ADD CONSTRAINT exercise_media_pkey PRIMARY KEY (slug);

ALTER TABLE ONLY app.subscriptions
    ADD CONSTRAINT subscriptions_pkey PRIMARY KEY (original_transaction_id);

ALTER TABLE ONLY app.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (uid);

ALTER TABLE ONLY public.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);

ALTER TABLE ONLY traces.feedback
    ADD CONSTRAINT feedback_pkey PRIMARY KEY (thread_id);

ALTER TABLE ONLY traces.llm_calls
    ADD CONSTRAINT llm_calls_pkey PRIMARY KEY (id);

ALTER TABLE ONLY traces.llm_calls
    ADD CONSTRAINT llm_calls_turn_id_seq_key UNIQUE (turn_id, seq);

ALTER TABLE ONLY traces.threads
    ADD CONSTRAINT threads_pkey PRIMARY KEY (id);

ALTER TABLE ONLY traces.tool_calls
    ADD CONSTRAINT tool_calls_pkey PRIMARY KEY (id);

ALTER TABLE ONLY traces.turns
    ADD CONSTRAINT turns_pkey PRIMARY KEY (id);

ALTER TABLE ONLY traces.turns
    ADD CONSTRAINT turns_thread_id_source_key_key UNIQUE (thread_id, source_key);

ALTER TABLE ONLY training.edits
    ADD CONSTRAINT edits_pkey PRIMARY KEY (id);

ALTER TABLE ONLY training.lift_groups
    ADD CONSTRAINT lift_groups_pkey PRIMARY KEY (lift_id, group_name);

ALTER TABLE ONLY training.lift_names
    ADD CONSTRAINT lift_names_pkey PRIMARY KEY (uid, typed_name);

ALTER TABLE ONLY training.lifts
    ADD CONSTRAINT lifts_name_key UNIQUE (name);

ALTER TABLE ONLY training.lifts
    ADD CONSTRAINT lifts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY training.name_suggestions
    ADD CONSTRAINT name_suggestions_pkey PRIMARY KEY (typed_name);

ALTER TABLE ONLY training.sets
    ADD CONSTRAINT sets_pkey PRIMARY KEY (id);

ALTER TABLE ONLY training.workout_exercises
    ADD CONSTRAINT workout_exercises_pkey PRIMARY KEY (id);

ALTER TABLE ONLY training.workouts
    ADD CONSTRAINT workouts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY training.workouts
    ADD CONSTRAINT workouts_uid_doc_id_key UNIQUE (uid, doc_id);

CREATE INDEX subscriptions_uid ON app.subscriptions USING btree (uid);

CREATE INDEX traces_feedback_uid ON traces.feedback USING btree (uid);

CREATE INDEX traces_llm_calls_uid_at ON traces.llm_calls USING btree (uid, at DESC);

CREATE INDEX traces_threads_uid ON traces.threads USING btree (uid);

CREATE INDEX traces_tool_calls_llm_call ON traces.tool_calls USING btree (llm_call_id);

CREATE INDEX traces_tool_calls_name ON traces.tool_calls USING btree (tool_name);

CREATE INDEX traces_tool_calls_uid ON traces.tool_calls USING btree (uid);

CREATE INDEX traces_turns_route_at ON traces.turns USING btree (route, at);

CREATE INDEX traces_turns_thread_at ON traces.turns USING btree (thread_id, at);

CREATE INDEX traces_turns_uid_at ON traces.turns USING btree (uid, at DESC);

CREATE INDEX training_edits_chat ON training.edits USING btree (chat_thread_id) WHERE (chat_thread_id IS NOT NULL);

CREATE INDEX training_edits_workout ON training.edits USING btree (workout_id, at);

CREATE INDEX training_sets_exercise ON training.sets USING btree (workout_exercise_id, "position");

CREATE INDEX training_workout_exercises_lift ON training.workout_exercises USING btree (lift_id);

CREATE INDEX training_workout_exercises_workout ON training.workout_exercises USING btree (workout_id, "position");

CREATE INDEX training_workouts_uid_date ON training.workouts USING btree (uid, date);

CREATE TRIGGER notify_delete AFTER DELETE ON training.workouts FOR EACH ROW EXECUTE FUNCTION training.notify_workouts();

CREATE TRIGGER notify_edit AFTER INSERT ON training.edits FOR EACH ROW EXECUTE FUNCTION training.notify_workouts();

ALTER TABLE ONLY app.coach_profiles
    ADD CONSTRAINT coach_profiles_uid_fkey FOREIGN KEY (uid) REFERENCES app.users(uid) ON DELETE CASCADE;

ALTER TABLE ONLY traces.llm_calls
    ADD CONSTRAINT llm_calls_turn_id_fkey FOREIGN KEY (turn_id) REFERENCES traces.turns(id) ON DELETE CASCADE;

ALTER TABLE ONLY traces.tool_calls
    ADD CONSTRAINT tool_calls_llm_call_id_fkey FOREIGN KEY (llm_call_id) REFERENCES traces.llm_calls(id) ON DELETE CASCADE;

ALTER TABLE ONLY training.edits
    ADD CONSTRAINT edits_workout_id_fkey FOREIGN KEY (workout_id) REFERENCES training.workouts(id) ON DELETE CASCADE;

ALTER TABLE ONLY training.lift_groups
    ADD CONSTRAINT lift_groups_lift_id_fkey FOREIGN KEY (lift_id) REFERENCES training.lifts(id) ON DELETE CASCADE;

ALTER TABLE ONLY training.lift_names
    ADD CONSTRAINT lift_names_lift_id_fkey FOREIGN KEY (lift_id) REFERENCES training.lifts(id);

ALTER TABLE ONLY training.sets
    ADD CONSTRAINT sets_workout_exercise_id_fkey FOREIGN KEY (workout_exercise_id) REFERENCES training.workout_exercises(id) ON DELETE CASCADE;

ALTER TABLE ONLY training.workout_exercises
    ADD CONSTRAINT workout_exercises_lift_id_fkey FOREIGN KEY (lift_id) REFERENCES training.lifts(id);

ALTER TABLE ONLY training.workout_exercises
    ADD CONSTRAINT workout_exercises_replaced_by_fkey FOREIGN KEY (replaced_by) REFERENCES training.workout_exercises(id);

ALTER TABLE ONLY training.workout_exercises
    ADD CONSTRAINT workout_exercises_workout_id_fkey FOREIGN KEY (workout_id) REFERENCES training.workouts(id) ON DELETE CASCADE;
