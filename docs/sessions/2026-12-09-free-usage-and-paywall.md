# 2026-12-09: free usage, the paywall, and small tracker fixes

## Done today
- #273 (#270): the tracker no longer shows "Couldn't load workouts: Load failed" when the live-update connection
  drops on LTE; it reconnects quietly and shows the error only if the reconnect fails. Thom tested airplane mode on
  the phone: real loss shows, recovers when back online.
- #272 (#271): drag the chat sheet up and down; the height is kept on the phone.
- `datacheck` command (`~/.local/bin/datacheck`, outside the repo) runs the Postgres data check from any terminal.

## Thom's call on free usage (for #269 / #248)
Thom's words, roughly: if people sign up and don't use it, after 7 days kick them over to the pay wall; everyone
gets the same number of tokens and they expire in a week; and stop the manual invite list, it's hurting right
now.

1. **The free week is 7 days from sign-up, used or not.** Then the pay card. #269 already does this: the free week
   starts the first time billing sees the user, not the first chat.
2. **Same allowance for everyone, gone after a week.** #269 gives trial and paid users $1.50/week each
   (`WILO_ALLOWANCE_TRIAL`, `WILO_ALLOWANCE_SOLO`), resetting Monday 00:00 Toronto. Open question: Monday reset or a
   rolling 7 days from sign-up? (A Sunday sign-up gets one day of the first week's allowance on Monday reset.)
3. **No manual invites.** Today a new account at hiwilo.com waits until Thom adds its uid to `WILO_CHAT_UIDS` on
   Render. #269 keeps that list. Wanted: anyone who signs in gets the free week right away; the allowance and the
   pay wall are the cost cap instead of the invite list. Needs a change to #269 (or a follow-up) before it merges.

Why: the invite list blocks the cold-traffic test (#162). A stranger from an ad can't wait for Thom to add them.

## Tracking usage once sign-up is open
Thom: once anyone can use it, we need to be organized about whether people are using it. Plan: a daily funnel per
sign-up week, the #162 readings: signed up → talked to Wilo → logged a first workout → came back the next week →
paid. Counts only, no reading anyone's workouts. Start as a section of `datacheck` (the 08:00 laptop run); everything
but "paid" is already in Postgres, #269 adds that. A Render job only if the laptop becomes the problem.
What counts as "using it" (a chat, or a logged workout) is undecided: count both and decide from the data.

## Where it stopped
- #269 (Wilo Solo, Stripe) is open, not reviewed. Before merging: drop the invite gate (point 3), decide point 2,
  and test on the laptop with Stripe test keys. Thom has a test secret key in `.env`; still needs the $10/mo price
  (`STRIPE_PRICE_SOLO`), the Stripe CLI (`yay -S stripe-cli`, `stripe login`) to forward webhooks, and the Customer
  Portal turned on.
- Merging #269 as is would cut every user (except uncapped) from the $5 lifetime cap to $1.50 a week with no pay
  card while Stripe keys are unset.
- Social demo of the chat drag: Thom records it on the phone (Control Center screen recording, 5-8 s), drops it in
  `~/Downloads`; Claude trims it and adds the caption with ffmpeg.

## Next
- Rework #269 for open sign-up, then test it with Stripe test mode.
- Still open from yesterday: upgrade `wilo-db` before Jan 7; `app.users` not written on sign-in; delete the one-time
  loaders; #265.
- Thursday: Supabase Builder Day.
