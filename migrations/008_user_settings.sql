-- Per-user tracker settings (#274), e.g. {"restSeconds": 90}. Loose on purpose: wilo/data.py checks the keys.
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS settings jsonb NOT NULL DEFAULT '{}';
