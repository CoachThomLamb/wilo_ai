# 2026-12-13: router with Jev, taps, lookups (#255, #254), ready for review

## What happened

- Goal (Thom's): lower Wilo's cost per message by handling simple messages without Claude, and depend less on
  one vendor. Jev (TypeSafe) replaces Haiku as the classifier; Python reads numbers and names.
- Built on `feat/255-router` and merged in four parallel branches (`feat/255-parsing`, `-lookups`, `-chips`,
  `-choices`). All tests pass (272 Python + 7 front-end files). No PR yet.
- What's in it:
  - `wilo/router.py`: rules, then Jev; kinds remove/replace/weight/scheme/add/add_sets/drop_sets/move/reschedule/
    log; several changes per message (splitter); checks that the exercise and day are named in the text.
    `route_top` (top-3 chips) and `route_refereed` (Haiku picks) are experiments, not used by /chat.
  - `wilo/router_read.py`: lookups (last time on X, last workout, a day's workout, workout count) answered from the
    data with templates; Claude when there's nothing to show.
  - `wilo/chips.py` + `POST /chat/apply` (#254): a tap runs the tool with no Claude call. Claude's dry run before an
    offer becomes a "Yes, save it" button.
  - `wilo/choices.py`: an `offer_choices` option can carry its action (`run`); the tap makes it directly.
  - `/chat`: router behind `WILO_ROUTER=off|rules|jev` (default off). Lookups are stored in the chat so Claude's
    next turn sees them.
  - `wilo/coach.md`: one line (Thom asked): dry run before offering a change, so the tracker can make it a button.
  - `wilo/token_cost.py`: Sonnet 5.5 cache reads fixed to $0.10/M (was $0.20); Haiku 5.5 added.
- Eval: `ml/router/eval.py --classifier jev [--cache] [--top N] [--referee haiku]` on the real logged messages
  (`ml/router/cases.jsonl`, built by `build_cases.py` from local Postgres traces; gitignored, never in git).

## Numbers (541 logged turns; Claude bill $9.16 at the old price, about $8.10 corrected)

- Router (changes + lookups), measured: 56 right or partial, 2 wrong, 22 false alarms: 14.5% of the bill.
- Taps on Claude's prepared offers: 2% from code alone, up to 6.7% with the coach.md line.
- Choices carrying their action: 2–3.4%.
- Total: about 20–25% off the Claude bill. Jev costs ~0.004¢ a message, Haiku referee ~0.007¢.
- Haiku as referee over Jev's top 3 cut wrong answers and false alarms but caught a few fewer; not wired in.

## Decisions and why

- Test only on real messages, never made-up ones (made-up ones scored 22/28 and hid how messy real ones are).
- Be bold with Jev, then check against what Claude did; Python checks hard facts (name in text, day in text).
- My first sizing (lookups 18%, confirms 9%, choices 11%) was wrong: it counted tools Claude called, not what the
  messages asked. The agents read the messages; their numbers stand.

## Open, for the review

1. Second coach.md line (choices), Thom's call: "When an option stands for a change you've already worked out, put
   that `change_workout` / `assign_workout` call on the option as `run`, so the tap makes it without another turn."
2. `chips.NOTE` adds one factual sentence to the write tools' descriptions (what the tracker does with a dry run).
   Close to the "coaching only in coach.md" rule: keep or drop.
3. Merging changes production even with `WILO_ROUTER` off: offer buttons, choice taps and the coach.md line go live.
4. To turn the router on: `WILO_ROUTER=jev` + `TYPESAFE_API_KEY` on Render, and add TypeSafe to the privacy policy.
5. `route_top` lacks the parsing guards (reports, "don't guess the whole message"); unused.
6. Next gain: about 35 missed changes need the earlier chat ("Yes, 3×6@85", "60 for that").
7. Separate lever: chat cache TTL (1 h vs 5 min); check reply gaps in the logs first.

## Outside the repo

- Keys: TypeSafe in `~/.config/wilo/typesafe_key` (chmod 600); Anthropic key read from `~/.zshrc`. Thom to destroy
  the TypeSafe test key and delete the GitHub secret `TYPESAFE_API_KEY` when done; the made-up-message workflow
  (`.github/workflows/router-jev-test.yml`, `ml/router/synthetic.py`) is stale and can go.
- Worktrees to remove after review: `~/wilo-255-chips`, `~/wilo-255-lookups`, `~/wilo-255-parsing`,
  `~/wilo-255-choices`, then `~/wilo-router` once merged.
- Real-message results live only in `ml/router/results/` (gitignored), including Jev's answer cache.
