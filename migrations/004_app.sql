-- The app's own records (#241), schema `app`: accounts, the coach's notes on each user, and the exercise demo
-- media. Deleting a user from app.users takes their profile with it (ON DELETE CASCADE).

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

-- The coach's one demo video or photo per exercise (wilo/media.py, #152). The file is in Backblaze B2 under `key`.
CREATE TABLE IF NOT EXISTS app.exercise_media (
    slug        text PRIMARY KEY,                   -- media.slug(exercise name)
    name        text NOT NULL,                      -- the exercise name as the coach typed it
    key         text NOT NULL,                      -- B2 object key, demos/{slug}/{stamp}.{ext}
    type        text NOT NULL CHECK (type IN ('video', 'image')),
    uploaded_by text,                               -- the coach's uid
    at          timestamptz
);
