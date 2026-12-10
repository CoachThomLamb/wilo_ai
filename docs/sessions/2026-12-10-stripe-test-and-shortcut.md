# 2026-12-10: Stripe tested end to end, iPhone Shortcut fixed

## What happened

- **#269 (Wilo Solo: free week, weekly allowance, Stripe) tested against real Stripe, test mode**, on the laptop
  (local Postgres, `stripe listen` forwarding the webhook). Free week bar → free week ended by hand → pay card →
  Checkout (CA$10/mo, card 4242) → back in the chat as Solo → Manage billing (portal) → cancel at period end (stays
  Solo) → cancelled now → "Welcome back" pay card. One bug found and fixed on the branch: `checkout.session.completed`
  answered 500 because stripe-python 17 returns Decimal amounts that `json.dumps` can't write.
- **#277 (iPhone Shortcut logs the next set, #276):** the open tracker used to drop sets the Shortcut checked and save
  over them (live updates arrived, but only coach plan changes were merged). `mergeChecks` in `fe/index.html` now
  takes in sets newly done in the saved log, leaving alone a set unchecked on the phone and the phone's own save
  echoing back. Tested on the laptop with curl as the Shortcut. Not tried on an iPhone yet.
- Skipped the Supabase hackathon: a room of people building their own ideas doesn't help strangers sign up (#162).

## Decisions and why

- **Price: CA$10/month**, recurring, Stripe's default currency for the account.
- **Merge #269 before live keys:** without `STRIPE_SECRET_KEY` billing is off and the $1/week allowance applies to
  everyone except uncapped users, so merging is safe. `WILO_CHAT_UIDS=*` goes on only together with the live keys.

## Outside the repo

- Stripe: Thom's account, sandbox "Thomas Lamb sandbox". Product "Wilo Solo", test price in
  `~/.config/wilo/stripe_test_price`; test secret key in `~/.config/wilo/stripe_test_key` (chmod 600). Customer
  portal on (Default configuration, cancel allowed). Stripe CLI installed (`stripe-cli-bin`) and logged in to the
  sandbox.
- Thom's local Postgres (`wilo-pg`) has migrations 007 and 009 applied, a "Shortcut test" workout for today, a test
  Shortcut key and a cancelled Solo plan for Thom's uid. Local only.

## Next (Thom, in the morning)

1. Merge #269.
2. Activate live mode in Stripe (business details, bank account).
3. Then: live keys + `STRIPE_PRICE_SOLO` + webhook secret on Render, register the webhook
   (`https://wilo-connector.onrender.com/billing/webhook`, the five events in docs §5.3d), `WILO_CHAT_UIDS=*`.
4. Merge #277 and #275 after a look; try the Shortcut on the iPhone (`docs/iphone-shortcut.md`).
5. `feat/users-on-signin` (stacked on #269, writes `app.users` on sign-in): open its PR after #269 merges.
6. Still open: leg curl names (standing / seated / lying) for `training.name_suggestions`; upgrade `wilo-db` before
   Jan 7.
