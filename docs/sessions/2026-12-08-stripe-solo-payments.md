# 2026-12-08: Wilo Solo with Stripe (#248)

## What was built

On branch `claude/wilo-stripe-payments-o4aixa` (pushed, no PR yet): the solo paid plan, end to end, off until the
Stripe keys are set on Render.

- `wilo/billing.py`: plans, the weekly coaching allowance, and the Stripe endpoints (`/billing/status`,
  `/billing/checkout`, `/billing/portal`, `/billing/webhook`).
- `migrations/007_plans.sql`: `app.plans` (plan, trial end, Stripe customer and subscription, status, period end)
  and `app.stripe_events` (each webhook event handled once). Reads and writes in `wilo/data.py`.
- `wilo/chat.py`: the flat $5 lifetime spend cap (`WILO_CHAT_SPEND_LIMIT`) is replaced by the weekly allowance.
  When the chat is paused, `/chat` answers 402 with the words and, when a card would open it, the pay card.
- `fe/chat.js`: "coaching left this week" bar, the pay card (button → Checkout), the thank-you after Checkout,
  "Update your card" when a payment failed. `fe/index.html`: "Manage billing" in the ⋯ menu for paying users.
- Tests: `tests/test_billing.py` (Postgres, webhook events signed with a test secret), `tests/fe/billing_test.mjs`,
  and the old spend-cap tests rewritten for the allowance.
- How it works and what to set: `docs/infrastructure-and-rebuild.md` §5.3d.

## Decisions and why

- **No card up front.** It would cut the top of the #162 funnel (strangers from an ad, a brand they've never heard
  of), and it would muddy the one reading we want: "will they pay?". Card-up-front trials convert partly through
  people forgetting to cancel, which isn't the signal. Costs are already capped by the allowance, so a free week
  can't run up a bill. And a new brand asking for a card before showing anything costs trust.
- **Ask at the moment of value:** when the free week ends, or sooner if the week's coaching runs out. The pay card
  points at what they've done ("You logged N workouts with Wilo this week. Keep going for $10/mo."). Copy is short
  and lives at the top of `wilo/billing.py` (`PAY_COPY`, `WEEK_USED`): Thom edits it.
- **Card up front is a setting for a split test later** (`WILO_TRIAL_REQUIRES_CARD`, off). On, the free week is
  Stripe Checkout's subscription trial (`trial_period_days`), not ours.
- **Allowance, not a message count, and per calendar week** (resets Monday 00:00 Toronto time), so "coaching left
  this week" and "back Monday" mean what they say. Defaults: $1.50 a week for the free week and for Solo
  (`WILO_ALLOWANCE_TRIAL`, `WILO_ALLOWANCE_SOLO`). That's about 12 workouts' worth at ~$0.12 a workout; Thom, a daily
  user, costs about $1 a week. Worst case a Solo user costs ~$6.50 a month against $10 (minus Stripe's ~59¢). A free
  week that spans two calendar weeks can use two allowances (~$3 max per stranger).
- **Paying restarts the week's meter.** Otherwise a trial user who ran out and paid would still be paused (same
  $1.50 for both plans). The week counts from the payment.
- **The free week starts the first time billing sees the user** (the tracker's `/billing/status` after sign-in, or
  their first message), not their `app.users.created_at`. `app.users` isn't written on sign-in yet, and existing
  invited users would otherwise hit the pay screen the day billing goes on. So everyone gets a full week from the
  day the keys go on. To keep a friend free, add them to `WILO_CHAT_UNCAPPED`.
- **Waitlisted accounts start no clock**: only users on `WILO_CHAT_UIDS` get a plan row.
- **A failed card doesn't cut coaching.** `past_due` keeps the chat on while Stripe retries, with an "Update your
  card" link. Cancelled or unpaid pauses it ("Welcome back" pay card).
- **Paying early doesn't carry the rest of the free week over** (Stripe charges at once). Simpler, and the person
  paying early is the one who ran out of coaching.
- **Billing is Postgres only.** With keys set but the app on Firestore, it stays off. On Firestore the allowance
  still applies (weekly totals in `chat_spend/{uid}_{monday}`).
- **Coach plans ($29 / $49, client limits) wait on #244.** `app.plans.plan` and `ALLOWANCE` are where
  `coach_free` / `coach` go (widen the CHECK in a new migration).

## What Thom must do

1. Create the Stripe account (test mode first).
2. Product "Wilo Solo", recurring price $10/month. Put its `price_...` id in `STRIPE_PRICE_SOLO` on Render.
3. Webhook endpoint `https://wilo-connector.onrender.com/billing/webhook` with the five events in §5.3d; its signing
   secret in `STRIPE_WEBHOOK_SECRET`. Test secret key in `STRIPE_SECRET_KEY`.
4. Turn on the Customer Portal in Stripe (cancel, update card, invoices).
5. Delete `WILO_CHAT_SPEND_LIMIT` on Render (no longer read).
6. Test with a second Google account that is invited but not uncapped (§5.3d step 4), card 4242 4242 4242 4242.
7. Decide on Stripe Tax (not turned on: Checkout has no `automatic_tax`).
8. **Before real money:** upgrade `wilo-db` off Render's free plan (deleted 2027-01-07; the Dec 30 reminder). Plan
   state and Stripe ids live there. Then switch to live keys.

## Where it stopped / next

- Not tried against real Stripe (no account yet). The webhook signature check is Stripe's own code, tested with
  payloads signed here; Checkout and Portal calls are stubbed in tests.
- Not opened as a PR (asked not to). Next: review, open the PR, set test keys on Render, run the test above.
- The PR preview runs against production's connector, so a preview's Checkout returns to the preview host (allowed:
  `success_url` follows the tracker's Origin).
- Don't re-run `wilo/app_load.py` once billing is live: it deletes `app.users` rows missing from Firestore, and their
  plans cascade with them. It's slated for deletion anyway (#241).
- Open: #248 (this), #244 (coach side), #166 (cost re-measure, free tier), #162 (paid cold traffic).
