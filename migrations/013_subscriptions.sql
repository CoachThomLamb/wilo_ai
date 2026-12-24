-- Apple subscriptions (#280): one row per subscription, from the signed transactions the iPhone app sends
-- (wilo/plans.py checks Apple's signature). A subscription belongs to the first Wilo account that used it.
CREATE TABLE IF NOT EXISTS app.subscriptions (
    original_transaction_id text PRIMARY KEY,       -- Apple's id for the subscription, the same across renewals
    uid                     text NOT NULL,          -- the Firebase uid
    product_id              text NOT NULL,
    environment             text NOT NULL,          -- Production, or Sandbox (TestFlight and App Review)
    trial                   boolean NOT NULL,       -- this period is the free week
    period_start            timestamptz NOT NULL,   -- this period: the coaching allowance counts from here
    expires_at              timestamptz NOT NULL,
    revoked_at              timestamptz,            -- refunded
    signed_at               timestamptz NOT NULL,   -- when Apple signed what this row says: older news never wins
    updated_at              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS subscriptions_uid ON app.subscriptions (uid);
