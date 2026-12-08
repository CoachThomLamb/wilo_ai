-- Chat traces (#241): what happened on each coach chat request, as rows we can query (cost per user, slow turns,
-- which tools fail, which messages a router could answer without Claude, #255). Columns follow the OpenTelemetry
-- GenAI conventions (gen_ai.request.model, gen_ai.response.finish_reasons, gen_ai.usage.*, gen_ai.tool.*), so an
-- export later is a rename, not a remodel.
--
-- Spend and daily usage are not tables: spend is sum(llm_calls.cost_usd) per uid, a day's usage is the count of
-- turns per uid and day. Ratings ("How's Wilo doing?") are per chat, not per turn, so they get their own small table.
--
-- Every table carries uid, so forgetting a user is a DELETE on traces.turns (the rest cascades) and traces.feedback.
-- Message text is personal: user_text, messages, args, result and the rating note are nulled by
-- traces.expire_content(); tokens, cost, route and the rating stay for the numbers.

CREATE SCHEMA IF NOT EXISTS traces;

-- One row per user message (one POST /chat).
CREATE TABLE IF NOT EXISTS traces.turns (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    uid         text NOT NULL,
    thread_id   text,                               -- the chat (Firestore chat_threads/{id})
    source_key  text,                               -- what it was loaded from (the turn's `at`), for idempotent loads
    at          timestamptz NOT NULL,
    user_text   text,                               -- as typed, the tracker's context line stripped; PII, expires
    route       text NOT NULL DEFAULT 'claude' CHECK (route IN ('rules', 'claude')),  -- who answered (#255)
    route_rule  text,                               -- the rule that answered, when route = 'rules'
    route_meta  jsonb,                              -- the router's reasons / scores
    category    text,                               -- what the message was about, once something labels it
    latency_ms  integer,
    error       text,                               -- e.g. refusal, API error
    messages    jsonb,                              -- the turn's API messages as stored for the next call; expires
    UNIQUE (thread_id, source_key)
);
CREATE INDEX IF NOT EXISTS traces_turns_uid_at ON traces.turns (uid, at DESC);
CREATE INDEX IF NOT EXISTS traces_turns_thread_at ON traces.turns (thread_id, at);
CREATE INDEX IF NOT EXISTS traces_turns_route_at ON traces.turns (route, at);

-- One row per Claude call in a turn (a tool loop makes several).
CREATE TABLE IF NOT EXISTS traces.llm_calls (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    turn_id            bigint NOT NULL REFERENCES traces.turns (id) ON DELETE CASCADE,
    uid                text NOT NULL,
    seq                integer NOT NULL,            -- 0, 1, ... within the turn
    at                 timestamptz NOT NULL,
    request_model      text,
    response_model     text,
    response_id        text,
    finish_reason      text,                        -- Anthropic's stop_reason
    -- Anthropic's raw numbers. input_tokens is only what came after the last cache breakpoint; OTel's
    -- gen_ai.usage.input_tokens is the total, input + cache_read + cache_write.
    input_tokens       integer,
    output_tokens      integer,
    cache_read_tokens  integer,
    cache_write_tokens integer,
    cost_usd           numeric,                     -- wilo/token_cost.py at load time
    latency_ms         integer,
    prompt_hash        text,                        -- the system prompt's hash: which coach.md version answered
    UNIQUE (turn_id, seq)
);
CREATE INDEX IF NOT EXISTS traces_llm_calls_uid_at ON traces.llm_calls (uid, at DESC);

-- One row per tool call Claude made.
CREATE TABLE IF NOT EXISTS traces.tool_calls (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    llm_call_id  bigint NOT NULL REFERENCES traces.llm_calls (id) ON DELETE CASCADE,
    uid          text NOT NULL,
    tool_name    text NOT NULL,
    tool_call_id text,                              -- Anthropic's tool_use id
    args         jsonb,                             -- expires
    result       jsonb,                             -- the tool_result content; expires
    error        text,                              -- set when the result was an error
    latency_ms   integer
);
CREATE INDEX IF NOT EXISTS traces_tool_calls_llm_call ON traces.tool_calls (llm_call_id);
CREATE INDEX IF NOT EXISTS traces_tool_calls_name ON traces.tool_calls (tool_name);
CREATE INDEX IF NOT EXISTS traces_tool_calls_uid ON traces.tool_calls (uid);

-- "How's Wilo doing?": one rating per chat (rating again or adding the note updates it, wilo/chat.py).
CREATE TABLE IF NOT EXISTS traces.feedback (
    thread_id text PRIMARY KEY,
    uid       text NOT NULL,
    at        timestamptz NOT NULL,
    rating    text NOT NULL CHECK (rating IN ('bad', 'good', 'great')),
    note      text                                  -- expires
);
CREATE INDEX IF NOT EXISTS traces_feedback_uid ON traces.feedback (uid);

-- Retention: content older than `days` goes, the numbers stay. Returns how many turns it touched.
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
    UPDATE traces.turns SET user_text = NULL, messages = NULL
    WHERE at < cutoff AND (user_text IS NOT NULL OR messages IS NOT NULL);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
