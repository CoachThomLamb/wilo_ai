-- "How's Wilo doing?" choices become bad / fine / good (was bad / good / great). The app writes only the new three
-- (wilo/chat.py RATINGS). Old rows keep their ratings as given: an old 'good' was the middle choice, a new 'good' is
-- the top one, so read ratings by date (before this migration: bad < good < great; after: bad < fine < good).
ALTER TABLE traces.feedback DROP CONSTRAINT IF EXISTS feedback_rating_check;
ALTER TABLE traces.feedback ADD CONSTRAINT feedback_rating_check CHECK (rating IN ('bad', 'fine', 'good', 'great'));
