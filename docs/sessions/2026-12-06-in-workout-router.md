# 2026-12-06: making in-workout changes cheap (chips, Python, classifier)

Most of this session was about one question: **how do we make in-workout changes cost almost nothing?**
The plan is #255. This note holds the reasoning and numbers behind it, plus where it stopped.

## The problem, measured

Source: `public.chat_thread_usage` joined to `public.chat_turns` in the local Postgres copy (#241). Joined on
`chat_id` + `data->>'at'`; `at` is a reserved word in SQL, so alias it. 334 messages with usage, Oct–Dec 2026.
The analysis script holds other users' messages, so it stayed in the session scratchpad and is **not in the repo**.

- An average chat message costs **~2.2¢**: ~2 Claude calls, each reading ~20k cached tokens.
- **156 of the messages were in-workout changes:**

| In-workout change | Messages | Avg cost |
|---|---|---|
| Edit (add / drop / swap / reorder / weight / sets) | 90 | ~2.4¢ |
| Confirm ("ya", "save it") | 37 | ~1.9¢ |
| Move a workout to another day | 12 | ~2.8¢ |
| Log what I did | 17 | ~1.9¢ |

- **Surprise:** a typed "ya" averages ~700 output tokens. It triggers the write and then a summary. It's the cheapest
  thing to route, and today it's nearly as expensive as an edit.
- The last two weeks of data checks say the same thing: in-workout edits are most of what users type. One user
  sends 10–18 edits per workout (swap, reorder, weight, delete blank sets). Day moves ("move Thursday to Friday")
  come up every week.

## Why caching doesn't solve it

Prompt caching is already on (1-hour TTL). It caches the model's reading of the *prompt prefix*, not answers.
Cache reads cost ~10% of normal input, but every message still pays for a full read of the ~20k-token prefix,
plus output, plus a second call after the tool runs. Caching can't make a message free. **Not calling the model
can.**

## The plan: a router in front of Claude

```
message → router → confident → chip ("Move Legs to Friday?") → tap runs the tool (#254) → $0
                 → unsure    → Claude, exactly as today
```

### 1. Chips (#254, built)
- Branch `feat/254-confirm-chips`, pushed, **no PR yet**. The coach attaches an action to its reply; the user taps
  a chip and the tool runs with no model call.
- Still needed: Thom writes the `coach.md` line saying when the coach attaches actions (coach.md is his).

### 2. Typed confirms count as chip taps (first router step)
- If Wilo's last turn offered a chip with an action and the user types "ya / yes / ok / save it / do it", run
  that action. This uses no model call.
- Smallest change, and it takes out the "ya" row above (~37 messages, ~700 output tokens each).
- It's a match list plus "was there a pending action?". No NLP needed.

### 3. Python rules for the regular patterns
- **Day moves:** "move Friday to Saturday", "legs to tomorrow", "move tomorrow's workout to today". Parse
  day names, today/tomorrow and workout titles.
- **Single-step edits:** "change curl weight to 25", "drop seated rows", "move face pulls after seated
  rows", "add a set to leg press", "3x10 at 115".
- A rule never writes directly. It builds the same action a chip carries and shows it as a chip. The tap writes.
- **Depends on lift-name matching.** People type and dictate names badly ("sword razors", "dead hag's"). Rules
  need typed name → lift, which comes from the lift-names work (`training.name_suggestions`, migration 003,
  `scripts/name_suggestions.py`, Thom reviewing `ml/data/name_review.csv`).

### 4. Classifier for the messy ones (later)
- Haiku (~0.02¢ a call) or the small model from `ml/` turns a message into `{intent, args}`. Python checks the
  args (exercise exists in today's workout, numbers make sense) and shows a chip.
- Multi-step or rambling edits ("move calf raises next, lose the lunges, make sure there's curls and tricep work
  at the end") still go to Claude.

### Safety rules (all steps)
- Nothing routed writes silently. The chip shows what will happen; the tap writes.
- A miss falls through to Claude, so the worst case is today's cost plus a fraction of a cent.
- Coaching stays in `coach.md`. The router does mechanics (move, set, drop), never coaching judgement.

### Expected cost per in-workout change

| | Avg cost | Cut |
|---|---|---|
| Today | ~2.2¢ | — |
| Steps 2–3 (confirms + rules) | ~0.9¢ | ~60% |
| + step 4 (classifier) | ~0.25¢ | ~90% |

The ~60% is the solid number. The ~90% assumes the classifier gets most messy edits right.

### How we'll know it works
- Log every router decision (route / fall through, which rule) next to the usage row.
- Weekly: share of in-workout messages routed, chips tapped vs dismissed, and the cost per in-workout message.
- Build the rules and classifier against real messages, using Thom's own as the test set in the repo. Other users'
  messages stay in `wilo-admin` / scratchpad only.

## Side findings
- **Pricing bug:** `wilo/token_cost.py` prices Sonnet 5.5 cache reads at $0.20/M; current docs say $0.10. The
  spend cap overcounts ~12% ($8.31 vs $7.32 measured). One-line fix, not done yet.
- **Self-hosting (RunPod, Kimi) was looked at and parked.** A GPU only beats the API at high, steady utilization,
  and serverless cold starts take minutes. The router cuts calls whichever model is behind it, so do it first.
  `ml/kimi_coach.py` already runs Kimi on RunPod with Wilo's tools for experiments. Kimi does have cache pricing.
- `~/.runpod/config.toml` is world-readable (644). Thom to decide on `chmod 600`.

## Data check, last two weeks (Nov 22 – Dec 6)
- All 5 active users trained in both weeks. One signup never started, and one user stopped after Nov 19.
- **Biggest UX bug:** the tracker opens on the earliest workout that isn't done. A stale past workout then hides
  today's, and one user asked twice why the wrong workout loaded. Proposed: open on today's workout. Issue not
  written yet.
- Stale open workouts from past days are still sitting there (3 old ones plus 2 from Dec 5). Deleting or fixing
  them is a Firestore write, so it needs Thom's OK.

## Where it stopped / next
1. **#254:** open the PR (needs Thom's OK); Thom writes the `coach.md` line for when to attach actions.
2. **#255 step 2:** typed confirms as chip taps, built on #254.
3. Fix the cache-read price in `token_cost.py`.
4. Lift-name matching: Thom finishes `ml/data/name_review.csv` → load it into `training.name_suggestions` → commit
   migration 003 + `scripts/name_suggestions.py` (still untracked on this branch). Then the step 3 rules.
5. Write the "tracker opens on today" issue. Clean up the stale workouts once Thom OKs it.
