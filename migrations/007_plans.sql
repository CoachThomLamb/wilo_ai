-- Paid plans (#248): what each user is on, and Stripe's side of it (wilo/billing.py). Postgres only.
--
-- A user gets a row the first time billing sees them with Stripe switched on (the tracker asks GET /billing/status
-- after sign-in, or their first chat message): that starts their free week (trial_ends_at). app.users isn't written
-- on sign-in yet, so the row makes a bare app.users row first, like the coach profile does. Stripe's webhook sets the
-- rest. What a user may do (chat open, weekly allowance) is worked out from these columns, never stored.
--
-- plan: 'trial' (the free week, no card) or 'solo' ($10/mo). Coach plans ('coach_free', 'coach', #244) come later:
-- widen the CHECK in a new migration.

CREATE TABLE IF NOT EXISTS app.plans (
    uid                    text PRIMARY KEY REFERENCES app.users (uid) ON DELETE CASCADE,
    plan                   text NOT NULL DEFAULT 'trial' CHECK (plan IN ('trial', 'solo')),
    trial_ends_at          timestamptz NOT NULL,         -- the end of the free week
    stripe_customer_id     text UNIQUE,
    stripe_subscription_id text UNIQUE,
    status                 text,                         -- Stripe's subscription status: active, trialing, past_due,
                                                         -- canceled, unpaid, incomplete, ...; NULL before Checkout
    current_period_end     timestamptz,                  -- paid up to
    paid_since             timestamptz,                  -- the last Checkout: the week's allowance counts from here
    stripe_event_at        timestamptz,                  -- `created` of the newest Stripe event applied, so an older
                                                         -- event arriving late can't undo a newer one
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now()
);

-- Stripe events already handled: Stripe delivers at least once, so a repeat is skipped (wilo/billing.py).
CREATE TABLE IF NOT EXISTS app.stripe_events (
    id          text PRIMARY KEY,                        -- Stripe's event id, evt_...
    type        text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
