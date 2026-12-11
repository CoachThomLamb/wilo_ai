-- iPhone Shortcut keys (#276): a long-lived key a Shortcut sends to log the next set (Firebase ID tokens last an
-- hour). Only the sha256 of the key is kept; one key per user (a new one replaces the old).
CREATE TABLE IF NOT EXISTS app.shortcut_tokens (
    token_hash   text PRIMARY KEY,
    uid          text NOT NULL REFERENCES app.users (uid) ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz
);
CREATE INDEX IF NOT EXISTS shortcut_tokens_uid ON app.shortcut_tokens (uid);
