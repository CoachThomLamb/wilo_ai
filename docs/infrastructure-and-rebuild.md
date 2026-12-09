# WILO infrastructure: how it works and how to rebuild it

**For:** Thom, the team, and future Claude sessions. It also serves as the outline for a talk.
**State as of:** 2026-10-21, checked against the code on `main`, GitHub and the session notes. The live systems (Firebase, GCP, Render, claude.ai) were last checked directly on 2026-10-09; the rules release on 2026-10-12.
**Keep it current:** when a piece moves, update this file in the same PR.

Contents: [1. One minute](#1-the-one-minute-version) · [2. The pieces](#2-the-pieces) · [3. A workout's journey](#3-a-workouts-journey) · [4. Security](#4-security-model) · [5. Deep dive](#5-deep-dive-per-component) · [6. Rebuild](#6-rebuild-from-scratch-checklist) · [7. Gaps](#7-gaps-what-we-cant-recover-today) · [8. If we did it again](#8-if-we-built-it-again)

---

## 1. The one-minute version

WILO is a workout coach in three parts:
1. **You talk to Claude** (phone app, web, or Claude Code on the laptop). Claude plans your next workout.
2. **Claude saves the plan through a small server we wrote** (the *connector*) into a **Firestore database**.
3. **At the gym, the tracker web page** loads the plan, you log sets, and Finish saves what you actually did. Next time you talk to Claude, it reads that and adjusts.

Everything is tied to your **Google sign-in**, so each person only sees their own workouts.

```mermaid
flowchart LR
    U(("You"))
    subgraph Claude["Claude (Anthropic)"]
        APP["Claude app<br/>phone / web"]
        CC["Claude Code<br/>laptop"]
    end
    subgraph Render["Render (free tier)"]
        CONN["Connector<br/>wilo/mcp_server.py<br/>+ sign-in"]
    end
    subgraph Google["Google Firebase project wilo2-1ee44"]
        AUTH["Firebase Auth<br/>Google sign-in"]
        FS[("Firestore<br/>database: wilo")]
        HOST["Firebase Hosting<br/>tracker web page"]
    end
    GH["GitHub<br/>wilo_ai repo"]

    U -- "plan my workout" --> APP
    U -- "at the gym" --> HOST
    APP -- "tools over HTTPS" --> CONN
    CC -- "same tools over HTTPS (#87)" --> CONN
    CONN -- "read / write" --> FS
    CONN -. "verify who you are" .-> AUTH
    HOST -- "load plan / save log" --> FS
    HOST -. "sign in" .-> AUTH
    GH -- "deploys on merge" --> HOST
    GH -- "deploys on merge" --> CONN
```

**Talk version (5 lines):** chat → plan → database → tracker → log → chat. The AI never touches the database directly: it calls 15 small tools (workouts, the coaching method and profile, todos), and our code decides whose data they touch. Writes are dry runs until you say yes. It costs $0/month today. All code is in one GitHub repo, and merging to `main` deploys it.

---

## 2. The pieces

| Piece | What it is | Where it lives | Config is in | Deploys how | Cost |
|---|---|---|---|---|---|
| **Repo** `CoachThomLamb/wilo_ai` | All code, docs, rules | GitHub (**public**) | `main` | — | $0 |
| **Pages** `fe/` (`landing.html`, `index.html`, `day.html`, `week.html`, `chat.js`, `auth.js`) | Plain HTML pages: the landing page (signed-out visitors), the tracker (opens the next unfinished workout, ‹ › through done and planned ones, log sets, Finish), the Day page, the Week page (appointments) and the coach chat. Sign-in required except the landing page | Firebase Hosting `https://hiwilo.com` and `https://wilo2-1ee44.web.app` | `firebase.json` | GitHub Action on merge to `main`; PRs deploy to one fixed preview channel `dev` (#115) | $0 (Spark) |
| **Firestore** database `wilo` | All workout data, todos, coach profiles + sign-in tokens | GCP `northamerica-northeast2` (Toronto) | `firestore.rules`, `config/wilo.json` | Rules: **manually** with `firebase deploy --only firestore:rules` (last 2026-10-12) | $0 (free quota) |
| **Firebase Auth** | Google sign-in, one uid per person | Firebase project `wilo2-1ee44` | Console only (provider: Google; authorized domains) | Console | $0 |
| **Stripe** (#248) | Wilo Solo subscription: Checkout, Customer Portal, webhook to the connector | Stripe account (Thom's; test mode first) | Stripe dashboard; keys as env on Render (§5.3d) | Dashboard | 2.9% + 30¢ per charge |
| **Data engine** `wilo/data.py` | All Firestore logic + CLI | Repo (runs wherever it's imported) | `config/wilo.json`, `schema/workout.schema.json` | With the connector | — |
| **Connector** `wilo/mcp_server.py` + `wilo/auth.py` + `wilo/login.html` + `wilo/chat.py` | MCP server: 16 tools + OAuth sign-in, plus `/chat`: the tracker's coach chat (Claude API over the same tools, plus the chat-only `offer_choices` tool that shows tap-to-answer buttons, #246) | Render web service `wilo-connector` → `https://wilo-connector.onrender.com/mcp` | `Dockerfile`; env + secret file **in the Render dashboard** | Render auto-deploys every commit to `main` | $0 (sleeps after 15 min) |
| **Local MCP server** | Same tools over stdio, for Claude Code. **Being removed (#87):** sessions reach the data through the connector, like a user. The stdio mode stays in the code for tests | Laptop: `.venv`, editable install | `~/.claude.json` (`claude mcp add wilo …`) | Runs the checked-out branch | $0 |
| **claude.ai connector** | "wilo" custom connector (DCR + sign-in) | Each user's claude.ai account | claude.ai → Settings → Connectors | Manual, once per user | Claude plan |
| **Coach** `wilo/coach.md` + per-user profile | The coaching method (any user), served by the `coaching_method` tool; what's personal is data at `users/{uid}/coach/profile` (`get_profile` / `update_profile`) | Repo + Firestore | `wilo/coach.md` | With the connector | — |
| **Service accounts** (GCP) | Machine identities with keys | GCP IAM | See [§4](#4-security-model) | `gcloud` / console | $0 |
| **Backblaze B2** | Exercise videos and photos (#152) | bucket `wilo-media-thom` (private, `us-east-005`) | `B2_*` env on Render and in `.env` | Backblaze web console | $0 (10 GB free) |
| **Laptop** | Keys, venv, local backups | `~/wilo`, `~/wilo-claude/`, `~/wilo/data/` | — | — | — |

**Accounts that own things:** GitHub `CoachThomLamb`; Google `thomlamb74@gmail.com` (the only **owner** of the GCP/Firebase project); Render (signed in with GitHub); claude.ai. **Billing:** none. The project has no active billing account (Spark plan), so Cloud Run, scheduled backups and anything else that needs Blaze are unavailable. Checked 2026-11-06: a billing account is linked but `billingEnabled` is false, and Google rejects Thom's card, so Firebase Storage is out; files go to Backblaze B2 instead. Backblaze account: Thom's (password in his password manager).

---

## 3. A workout's journey

```mermaid
sequenceDiagram
    actor T as Thom
    participant C as Claude (app)
    participant S as Connector (Render)
    participant F as Firestore (users/uid/...)
    participant W as Tracker (web)

    T->>C: "Plan today's pull day"
    C->>S: coaching_method, get_profile, recent_workouts, exercise_history
    S->>F: read done workouts
    F-->>S: history
    S-->>C: JSON
    C->>S: assign_workout(plan)  [dry run]
    S-->>C: what would be written
    C-->>T: shows the plan
    T->>C: "post"
    C->>S: assign_workout(plan, write=True)
    S->>F: write users/uid/workouts/doc (status planned)
    Note over T,W: at the gym
    T->>W: open
    W->>F: listens to users/uid/workouts, shows the next one not done
    T->>W: log sets (saved as you go), Finish
    W->>F: write the log + status to the same doc
    Note over C,F: mid-workout, change_workout adds a diff to the plan and the tracker merges it in live
    Note over C,F: next chat: Claude reads done workouts, reviews, plans again
```

**Data layout (Firestore database `wilo`):**

| Path | What | Written by |
|---|---|---|
| `users/{uid}/workouts/{docId}` | One doc per workout from plan to done (#126): `plan` (as first written), `diffs` (the coach's changes), `exercises` (plan with diffs applied), `log` (what was done), `status` planned / in progress / done | Plan: connector. Log, status: tracker (the rules allow it nothing else) |
| `users/{uid}/assigned`, `users/{uid}/completed` | **Before #126.** Copied into `workouts` by `migrate_to_workouts.py` (deleted after it ran, #195; in git history); left in place as the backup until a cleanup (#53) | Nothing |
| `users/{uid}/todos/{docId}` | Todos (no page shows them since the Today page was removed, #188; see #190) | Connector |
| `users/{uid}/coach/profile` | Coaching profile: `preferences`, `limitations`, `plan`, `notes` (free text) | Connector (`update_profile`) |
| `users/{uid}/coach/records` | Personal records: per exercise (+ left/right), only the sets nothing beats (#236) | Tracker on Finish; backfill `python -m wilo.data records [--all] [--write]` |
| `chat_threads/{chatId}` (+ `turns`, `usage`), `chat_usage` | Coach chat: history, the API's token counts per request (#143; `scripts/token-cost/usage_report.py`), daily caps | Connector (`/chat`) |
| `oauth_clients`, `oauth_pending`, `oauth_codes`, `oauth_access`, `oauth_refresh` | Connector sign-in state, sha256-hashed | Connector |
| `assigned`, `completed`, `programs`, `sessions` (top level) | **Legacy, unused.** Locked since 2026-10-12: the rules deny all browser access (#15, #69). Still to delete (#53) | Nothing |

---

## 4. Security model

**Who can touch what:**

```mermaid
flowchart TB
    subgraph Internet
        B["Any browser<br/>(Firebase config is public)"]
        CL["Claude servers"]
    end
    subgraph Rules["Firestore security rules (apply to browsers)"]
        R1["users/{uid}/**<br/>only that signed-in user"]
        R2["everything else: legacy top-level<br/>collections, oauth_*<br/>DENIED (since 2026-10-12)"]
    end
    subgraph Admin["Service accounts (bypass the rules)"]
        K1["firebase-adminsdk<br/>Auth admin + token creator<br/>key: laptop only"]
        K2["wilo-connector<br/>datastore.user only<br/>key: Render secret file"]
        K3["github-action-…<br/>Hosting + Auth admin + more<br/>key: GitHub secret"]
    end
    B --> R1
    B --> R2
    CL -- "OAuth token" --> CONN["Connector: uid = token subject"]
    CONN --> K2
```

- **Browsers** go through the Firestore rules. `users/{uid}/**` is locked to that user; everything else is denied (#15, rules deployed 2026-10-12). On `workouts` the rules also limit the tracker to the log, status and timestamps, and to creating workouts with no plan (#126); it can't delete them. Elsewhere they check only the owner, so the schema is enforced by the connector (on its writes), not by the rules.
- **The connector** decides whose data a call touches from the OAuth token (`current_uid()`). The uid is never a tool argument. It refuses to listen publicly without sign-in (`--public-url` requires `--auth` and https).
- **Service accounts bypass the rules**, so their keys are the crown jewels:

| Service account | Roles | Key lives | Used by |
|---|---|---|---|
| `firebase-adminsdk-fbsvc@…` | `firebaseauth.admin`, `iam.serviceAccountTokenCreator`, `firebase.sdkAdminServiceAgent` | `~/wilo-claude/service-account.json` (**plus an unused copy** at `~/.config/wilo/service-account.json`) | Local CLI + local MCP server |
| `wilo-connector@…` (2026-10-09) | `datastore.user` only | Render secret file `wilo-connector-key.json`; local copy `~/wilo-claude/wilo-connector-key.json` | The hosted connector |
| `github-action-1362674060@…` | `firebasehosting.admin`, `firebaseauth.admin`, `cloudfunctions.developer`, `run.viewer`, `serviceusage.*` | GitHub secret `FIREBASE_SERVICE_ACCOUNT_WILO2_1EE44` | Hosting deploys (created by `firebase init hosting:github`) |

- **Not secrets (public by design):** the Firebase web config (`apiKey` etc. in `fe/index.html`, `wilo/login.html`), Thom's uid in `config/wilo.json`. They identify the project but don't grant access. The rules and the server do that.
- **Firebase Auth authorized domains:** `localhost`, `wilo2-1ee44.firebaseapp.com`, `wilo2-1ee44.web.app`, `wilo-connector.onrender.com`, plus the PR preview hosts (added automatically; older `--prNN-…` ones are clutter, since #115 every PR uses the `--dev-…` host).

---

## 5. Deep dive per component

The code-level guide for the connector is [`mcp-server-and-connector-guide.md`](mcp-server-and-connector-guide.md) (rules, OAuth flow, tests, gotchas). The sign-in design is [`connector-sign-in.md`](connector-sign-in.md), the layering is [`principles.md`](principles.md). This section covers what those don't: the infrastructure around the code.

### 5.1 GitHub
- Repo `CoachThomLamb/wilo_ai`, **public**, default branch `main`. Work happens on branches with PRs, and merging to `main` deploys (Hosting via Actions, connector via Render).
- **Actions:** `firebase-hosting-pull-request.yml` (every PR deploys to the fixed preview channel `dev`, #115; the last PR pushed wins; expires 30 days after the last deploy, then comes back with a new host), `firebase-hosting-merge.yml` (live deploy on push to `main`). **No tests run in CI** (#46).
- **Secret:** `FIREBASE_SERVICE_ACCOUNT_WILO2_1EE44` (the github-action key, created 2026-09-25).
- Gitignored on purpose: `data/` (local Firestore dumps), installed skills in `.claude/skills/` (our own `wilo-*` skills are tracked), `.agents/`, `.env`.

### 5.2 Firebase project `wilo2-1ee44`
- Project number `103580826325`. One web app "Wilo" (`1:103580826325:web:0e5cc800c5cbb29691c05c`). Plan: **Spark** (no billing).
- **Hosting:** site `wilo2-1ee44` serves `fe/`. `firebase.json` sets `Cache-Control: no-cache` on HTML/JS so phones get new versions.
- **Firestore:** named database **`wilo`** (not `(default)`, so every client must name it), Native mode, `northamerica-northeast2`. **Point-in-time recovery: off. Delete protection: off. Backup schedules: none.**
- **Rules:** `firestore.rules`, deployed **by hand** (CI deploys Hosting only, #50). Last release 2026-10-12 (#69, the lock); checked then that the `wilo` database's release updated.
- **Auth:** Google provider only.
- Thom's Google account also has ~26 other Firebase projects (e.g. an older `wiloworkout-85481`). Only `wilo2-1ee44` is live.

### 5.3 Connector on Render
- Service `wilo-connector`: repo `wilo_ai`, branch `main`, Docker (`Dockerfile` at the root), Free instance, region Virginia, auto-deploy on every commit to `main`.
- Env: `PUBLIC_URL=https://wilo-connector.onrender.com`, `GOOGLE_APPLICATION_CREDENTIALS=/etc/secrets/wilo-connector-key.json`. Render sets `$PORT`.
- Env for the coach chat (`/chat`, `wilo/chat.py`): `ANTHROPIC_API_KEY` (secret: our Claude API key; without it `/chat` answers 502 and the rest of the server is unaffected). Optional: `WILO_CHAT_MODEL` (default `claude-sonnet-5-5`, what production runs), `WILO_CHAT_EFFORT` (default `medium`), `WILO_CHAT_UIDS` (who may chat; default the uid in `config/wilo.json`; `*` = anyone who signs in, no invites), `WILO_CHAT_DAILY_LIMIT` (default 100 messages per user per day), `WILO_CHAT_UNCAPPED` (uids with no allowance and no plan check; default the uid in `config/wilo.json`). `WILO_TZ` (default `America/Toronto`). The flat `WILO_CHAT_SPEND_LIMIT` is gone (#248): delete it on Render; the weekly allowance and plans are §5.3d. Every model call logs one `chat:` line to the Render log: model, stop reason, and tokens as `in` (uncached), `read` (cache hits, 0.1× input price on Sonnet 5.5), `write` (cache writes: 2×; both the fixed prefix and the chat are cached for 1 hour since #144) and `out`. Total input = in + read + write.
- Secret file: `wilo-connector-key.json` (the `wilo-connector` key).
- **All of this lives only in the Render dashboard.** There's no `render.yaml`.
- Sleeps after 15 min idle. The first request takes ~1 min.
- Why Render: Google billing rejected the prepaid card, so Cloud Run wasn't possible. Details and the Cloud Run alternative are in the connector guide.

### 5.3b Exercise media in Backblaze B2 (#152)

- Bucket `wilo-media-thom`, **private**, endpoint `https://s3.us-east-005.backblazeb2.com`. Application key `wilo-render` (this bucket only, read+write).
- Env (Render and `.env`): `B2_KEY_ID`, `B2_APP_KEY`, `B2_BUCKET`, `B2_ENDPOINT`; `WILO_COACH_UIDS` (default: config uid) may upload demos and see everyone's files.
- The phone uploads straight to B2 with a 10-minute signed PUT from `/media/upload`; `/media/done` checks the size (deletes oversized files); `/media/urls` signs 1-hour links to watch. See `wilo/media.py`.
- CORS is a **B2 native** rule (`wiloApp`): GET/HEAD/PUT from `wilo2-1ee44.web.app`, `.firebaseapp.com`, `wilo2-1ee44--*.web.app` and `localhost:8001`. The S3 API can't change it while native rules exist; use `b2_update_bucket`.
- Rebuild: create the bucket and key in the Backblaze console, set the CORS rule, set the env. Files are not backed up.

### 5.3c Local Postgres (#241)

The database that will replace Firestore. **The app doesn't use it yet.** The code is ready: with
`WILO_DATABASE_URL` set on the server, workouts, the coaching profile, the chat's own records (threads, turns, spend,
daily cap, ratings) and exercise demos live in Postgres, and the tracker reads and writes its workouts through the
server's `/tracker` API (`wilo/tracker_api.py`, `fe/store.js`) instead of Firestore. It asks `GET /tracker/config`
which store is on, so main deploys safely before the switch. Live updates: a trigger sends `NOTIFY wilo_workouts`
(payload: the uid) on every workout change; the server LISTENs and streams `data: changed` to that user's trackers
(`GET /tracker/events`), which refetch. Firestore keeps sign-in (`users/{uid}`, OAuth docs) and days, events, todos.
For now it lives on the laptop in a docker
container `wilo-pg` (Postgres 17, only on 127.0.0.1:5432, data in the volume `wilo-pgdata`; the password is only in
the container's settings). Production is planned on Render Postgres (#241).

- Schema (`migrations/`, applied by `wilo/pg.py`): `training` (workouts, exercises, sets, edits, lifts, name
  suggestions, the `records` view), `traces` (chat turns, Claude calls, tool calls, ratings; spend and daily usage
  are queries on them; `traces.expire_content(days)` blanks old message text) and `app` (users, coach profiles,
  exercise media). No JSON copy of Firestore. Not moved: days, events, todos, OAuth docs, the old backups.
- Load: `scripts/pg_local.sh start`, then `scripts/pg_local.sh load` (dry run: counts the docs, ~1 read per 1,000),
  then `scripts/pg_local.sh load --write` (one Firestore read per doc; Thom OKs it first). Needs
  `.venv/bin/pip install -e .` once (psycopg). Safe to run again: each loader brings the tables up to date.
- A database made by the old stacked PRs (#245, #258, #259) has other migration names: drop and recreate it
  (`docker rm -f wilo-pg && docker volume rm wilo-pgdata`, then `start`).
- Backups once it's on Render: `scripts/pg_backup.sh` (`pg_dump` to `~/Documents/wilo-backups/`).
- Try the tracker on Postgres before the switch (laptop, local data only): run the server against the local
  container, `WILO_DATABASE_URL=$(scripts/pg_local.sh url) .venv/bin/python -m wilo.mcp_server --http --port 8000`,
  serve `fe/` (`python -m http.server 5000 -d fe`) and open `http://localhost:5000`: on localhost the pages talk
  to `localhost:8000`. A phone can't reach the laptop's localhost, so test on the laptop browser (phone-sized window).
- Known gaps on Postgres: the tracker's swap to an easier version (`fallback`) isn't kept (the loader drops it too);
  the Finish card's PRs ignore variations (same rule as today's tracker); spend is the sum of every loaded call, so
  a user may start closer to the cap than `chat_spend` said (moot since #248: the allowance counts this week only).

**Cutover checklist** (Thom runs it; nothing here is automated):
1. Create Render Postgres (paid tier, same region as `wilo-connector`, Virginia). Copy its *internal* URL.
2. Load: from the laptop, `DATABASE_URL=<external URL> .venv/bin/python -m wilo.pg_load` (dry run, counts), then
   with `--write`. It applies the migrations, and prints counts only.
3. Verify: the loader's count check passed (it rolls back otherwise); spot-check a few workouts with
   `WILO_DATABASE_URL=<external URL> .venv/bin/python -m wilo.data recent` against what the tracker shows.
4. Stop writes for a few minutes (tell users; don't train), run step 2 again for the last changes (idempotent).
5. Set `WILO_DATABASE_URL` (the internal URL) on `wilo-connector` in Render; it redeploys. Open the tracker: it
   now says Postgres (`GET /tracker/config`), log a set, ask Wilo to change the workout, see it update live.
6. Firestore read-only for the moved data: in `firestore.rules`, deny writes to `users/{uid}/workouts` and
   `users/{uid}/coach/**` (keep days, events, todos, `users/{uid}`), deploy rules. A phone that missed the switch
   then can't write to the old store; its draft keeps the sets.
7. Rollback: unset `WILO_DATABASE_URL` and revert the rules (anything logged on Postgres meanwhile is only there).
8. After: delete the one-time loaders (#241 comment), turn on Render's daily backups, move the data check and admin
   viewer to Postgres.

### 5.3d Payments: Stripe and the weekly coaching allowance (#248)

**The flow.** A new user gets a free week of full coaching, no card. The tracker asks `GET /billing/status` after
sign-in; the first time billing sees an invited user, their free week starts (an `app.plans` row,
`migrations/007_plans.sql`). The chat sheet shows a thin "coaching left this week" bar (never dollars). The ask for a
card comes at the moment of value: when the free week ends, or sooner if the week's coaching runs out. Then the chat
shows a pay card ("You logged N workouts with Wilo this week. Keep going for $10/mo.") whose button opens Stripe
Checkout (`POST /billing/checkout`, subscription mode, `client_reference_id` = the uid). Stripe sends the user back
to `/?billing=success`; Stripe's webhook (`POST /billing/webhook`) sets the plan to `solo`. Paying users get "Manage
billing" in the tracker's ⋯ menu (`POST /billing/portal`, Stripe's Customer Portal: card, invoices, cancel). Tracking
never stops; only the coach chat pauses. Code: `wilo/billing.py`, `fe/chat.js`.

**The allowance.** What the user's chat cost us since Monday 00:00 (`WILO_TZ`), summed from
`traces.llm_calls.cost_usd` (#143), against their plan's dollars a week. After paying, the week counts from the
payment, so paying opens the chat at once. A paying user who uses it up sees "Wilo is back Monday". A failed card
(`past_due`) keeps coaching on while Stripe retries, with an "Update your card" link.

**Open sign-up.** With `WILO_CHAT_UIDS=*` anyone who signs in gets the free week at once: no invite list, the
free week and the weekly allowance are the cost cap. Set it together with the Stripe keys: with billing off, `*`
would give every new account $1.50 of coaching a week, forever free.

**Off unless set.** Billing is on only with `STRIPE_SECRET_KEY` and `STRIPE_PRICE_SOLO` set and the app on Postgres.
Off: no free week starts or ends, nobody is asked to pay, every invited user gets the trial allowance each week, and
`/billing/checkout`, `/billing/portal` answer 404 and `/billing/webhook` 503. The invite list (`WILO_CHAT_UIDS`) and
`WILO_CHAT_UNCAPPED` work the same, on or off; uncapped users never see a bar or a pay card.

**Env on `wilo-connector` (Render):**
- `STRIPE_SECRET_KEY` (secret): `sk_test_...` in test mode, `sk_live_...` later. Better: a restricted key with write
  access to Checkout Sessions, Customer Portal sessions and read access to Subscriptions.
- `STRIPE_PRICE_SOLO`: the `price_...` id of the Wilo Solo $10/mo recurring price.
- `STRIPE_WEBHOOK_SECRET` (secret): the `whsec_...` signing secret of the webhook endpoint below.
- Optional: `WILO_TRIAL_DAYS` (default 7), `WILO_TRIAL_REQUIRES_CARD` (default off; `1` asks for a card before the
  free week, which then is Stripe's subscription trial: for a split test later), `WILO_ALLOWANCE_TRIAL` and
  `WILO_ALLOWANCE_SOLO` (dollars of coaching a week; default 1.50 each, about 12 workouts' worth at ~$0.12 a
  workout, #248; a daily user like Thom costs about $1 a week), `WILO_APP_URL` (where Stripe sends people back when
  the request didn't come from a tracker page; default `https://hiwilo.com`).

**Stripe dashboard (test mode first):**
1. Product "Wilo Solo", recurring price $10/month: its id is `STRIPE_PRICE_SOLO`.
2. Webhook endpoint `https://wilo-connector.onrender.com/billing/webhook` with the events
   `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`,
   `customer.subscription.deleted`, `invoice.payment_failed`. Its signing secret is `STRIPE_WEBHOOK_SECRET`.
   Each event is handled once (`app.stripe_events`), and an older event arriving late changes nothing.
3. Customer Portal: turn it on (Settings → Billing → Customer portal): cancel, update card, invoices.
4. Test: sign in with a second Google account that is on `WILO_CHAT_UIDS` but not `WILO_CHAT_UNCAPPED`, end its free
   week by hand (`UPDATE app.plans SET trial_ends_at = now() WHERE uid = ...`), pay with card `4242 4242 4242 4242`.
   Render's log prints one `billing:` line per webhook event. Render's free instance sleeps: Stripe retries a
   webhook that timed out, so a cold start delays the plan, it doesn't lose it.

Not built yet: coach plans (#244), Stripe Tax (Thom decides), and taking real money (switch to live keys only after
`wilo-db` is off the free plan, which is deleted on 2027-01-07). Don't re-run the one-time Firestore loader
(`wilo/app_load.py`) after billing is live: it deletes `app.users` rows missing from Firestore, and their plans
with them.

### 5.4 Python package `wilo/`
- `pyproject.toml`: Python ≥ 3.12; dependencies `firebase-admin`, `jsonschema`, `mcp` are **unpinned**. **The code needs MCP SDK v2** (`MCPServer`). Working versions on 2026-10-09: Python 3.14.7, `mcp` 2.3.0, `firebase-admin` 7.7.0, `google-cloud-firestore` 2.31.0, `jsonschema` 4.26.0, `starlette` 1.7.0, `uvicorn` 0.54.0, `pydantic` 2.13.5.
- Docker base image `python:3.14-slim` (a tag, not a digest).
- 100 tests, all with fakes, no Firestore or API key needed: `.venv/bin/python -m unittest discover tests`. `anthropic` is a dependency since the coach chat (2.2.0 on 2026-10-23).

### 5.5 Claude side
- **claude.ai:** custom connector "wilo" → `https://wilo-connector.onrender.com/mcp`, Sign in now + Register automatically (DCR). Read tools always allowed; `assign_workout` / `change_workout` need approval. Works on web and phone.
- **Claude Code (laptop):** reaches the data through the same claude.ai connector (#87: one path to the data, like a user). The old local entry `claude mcp add wilo -s local -- /home/thom/wilo/.venv/bin/python -m wilo.mcp_server` (stdio, admin key, Thom's uid from `config/wilo.json`) is being removed.
- **Instructions Claude reads (coaching):** `wilo/coach.md` through the `coaching_method` tool, the user's profile through `get_profile`, and the tool descriptions in `wilo/mcp_server.py`. claude.ai doesn't show the server's `INSTRUCTIONS` string to the model, which is why the method sits behind a tool (#48).
- **Instructions for coding sessions:** `CLAUDE.md`, which loads `.claude/instructions.md` and `.claude/memory.md` (#88 proposes `docs/principles.md` in place of `memory.md`).
- **Old coach skill `wilo-workout-coach`** (claude.ai only): superseded by `wilo/coach.md` (#48). It describes the old `sessions`/`programs` collections and a script that's gone; remove it from claude.ai so it can't contradict the method.

### 5.6 The laptop
- `~/wilo` (repo + `.venv`), `~/wilo-claude/service-account.json` (admin key), `~/wilo-claude/wilo-connector-key.json` (connector key), `~/.config/wilo/service-account.json` (unused duplicate admin key).
- **The only Firestore backups:** `~/wilo/data/backup-2026-10-05/`, `backup-2026-10-07/` and `backup-2026-10-10/` (one JSON file per collection, made by hand; the last one before the rules lock).
- Tools: `gh`, `docker`, `firebase` (15.29.0), `gcloud` (585, `google-cloud-cli-lite` from the AUR; on PATH in new login shells, else `/opt/google-cloud-cli/bin/gcloud`).

---

## 6. Rebuild from scratch (checklist)

Ordered so that each step only depends on earlier ones. Secrets are **generated**, never copied from this doc. Not yet tested end to end; that's a separate task.

**0. Accounts and tools**
- [ ] Accounts: GitHub (`CoachThomLamb`), Google (owner of the Firebase project), Render (sign in with GitHub), claude.ai.
- [ ] Tools: `git`, Python ≥ 3.12, `docker`, `gh`, Firebase CLI (`npm i -g firebase-tools`), `gcloud` (Omarchy: `omarchy pkg aur add google-cloud-cli`).

**1. Code**
- [ ] `git clone https://github.com/CoachThomLamb/wilo_ai.git ~/wilo && cd ~/wilo`
- [ ] `python -m venv .venv && .venv/bin/pip install -e .`. If `mcp` resolves to anything but 2.x, pin `mcp>=2,<3` (see §5.4).
- [ ] `.venv/bin/python -m unittest discover tests` → 100 OK.

**2. Firebase project** (skip if `wilo2-1ee44` still exists)
- [ ] Create the project. Add a **web app** and copy its config into `fe/firebase.js` (shared by the pages) and the `initializeApp({...})` block in `wilo/login.html`.
- [ ] Firestore: create the **named database `wilo`** in `northamerica-northeast2`, Native mode. Turn on **delete protection**.
- [ ] Auth: enable the **Google** provider.
- [ ] **OAuth redirect URIs** (Google Cloud console → APIs & Services → Credentials → the web client Firebase uses, "Web client (auto created by Google Service)"): add `https://<project>.web.app/__/auth/handler`. The tracker signs in through its own domain (`authDomain` = the page's host, needed for in-app browsers), so **every domain the tracker runs on needs its handler URI here**, including `https://hiwilo.com/__/auth/handler` and the PR preview host `wilo2-1ee44--dev-<hash>.web.app` (#115: one fixed host for all PRs, registered once). A missing one gives `Error 400: redirect_uri_mismatch`.
- [ ] Update `.firebaserc` and `config/wilo.json` (`project`).
- [ ] `firebase deploy --only firestore:rules` and `firebase deploy --only hosting`.
- [ ] `firebase init hosting:github`. It recreates the github-action service account and the `FIREBASE_SERVICE_ACCOUNT_…` secret. Fix the secret name in both workflow files if the project ID changed.

**3. Service accounts and keys**
- [ ] Admin key for the laptop: Firebase console → Project settings → Service accounts → Generate new private key → `~/wilo-claude/service-account.json` (`chmod 600`).
- [ ] Connector account:
  ```bash
  gcloud config set project <project>
  gcloud iam service-accounts create wilo-connector --display-name="WILO connector (Render)"
  gcloud projects add-iam-policy-binding <project> \
    --member="serviceAccount:wilo-connector@<project>.iam.gserviceaccount.com" --role="roles/datastore.user" --condition=None
  gcloud iam service-accounts keys create ~/wilo-claude/wilo-connector-key.json \
    --iam-account=wilo-connector@<project>.iam.gserviceaccount.com
  ```
  A new grant can take a minute (`403` until then).

**4. Data**
- [ ] Sign in to the tracker once with Google, so your **new uid** exists. **A new Firebase project means new uids**, so data must go under the new `users/{uid}`.
- [ ] Put the new uid in `config/wilo.json`.
- [ ] Restore from the newest `data/backup-*/users__<old uid>__*.json` into `users/<new uid>/…`. **There's no restore script yet** (gap). Write a one-off with `wilo.data.connect()`: dry run first, then write.

**5. Local Claude Code**
- [ ] Nothing extra: after step 7, Claude Code uses the same claude.ai connector (#87). In a new session, ask "what did I do last workout?".

**6. Connector on Render**
- [ ] New → Web Service → repo `wilo_ai`, branch `main`, runtime Docker, instance Free, name **`wilo-connector`**. The URL follows the name, so check it.
- [ ] Env: `PUBLIC_URL=https://<name>.onrender.com`, `GOOGLE_APPLICATION_CREDENTIALS=/etc/secrets/wilo-connector-key.json`. Secret file `wilo-connector-key.json` = contents of the **connector** key (**never the admin key**). For the coach chat, `ANTHROPIC_API_KEY` too (§5.3). Health check path: empty.
- [ ] Firebase Auth → Authorized domains → add `<name>.onrender.com`.
- [ ] Check:
  ```bash
  curl -i -X POST https://<name>.onrender.com/mcp -d '{}'                    # 401, resource_metadata on the same host
  curl https://<name>.onrender.com/.well-known/oauth-authorization-server    # every endpoint on the same host
  ```

**7. Claude**
- [ ] claude.ai → Settings → Connectors → Add custom connector → `https://<name>.onrender.com/mcp` → Sign in now + Register automatically → Connect → Google sign-in → 15 tools.
- [ ] Coach: nothing to upload. The method is `wilo/coach.md` (served by the connector); each user's profile starts empty and fills in through `update_profile`.

**8. End-to-end check**
- [ ] On the phone: ask Claude for your last workout, plan one, approve the write → tracker → › to its day → Finish → Claude sees it.

---

## 7. Gaps: what we can't recover today

**Open**

| # | Gap | Risk | Issue |
|---|---|---|---|
| 1 | **No Firestore backups**: PITR off, delete protection off, no schedule (needs billing). The only copies are three hand-made dumps on the laptop (last 2026-10-10). No restore script | One bad write or deletion loses training history for good, now for more than one user | #49 |
| 2 | **Infrastructure isn't in code**: Render settings exist only in its dashboard, deps are unpinned (MCP v2 is required), the base image is a moving tag, rules are deployed by hand | A rebuild may produce something different, or break on a new SDK | #50 |
| 3 | **Keys and access**: a duplicate admin key on the laptop; the github-action account has broad roles; no rotation; one human owner everywhere; the Firebase browser key isn't restricted by referrer | A lost laptop or account locks out the project; a leaked key does a lot of damage | #51 |
| 4 | **Data upkeep**: legacy top-level collections still hold data (locked, unused); stale plans pile up in `workouts` (one doc per workout since #126, so there are no more stray completed copies), and the old `assigned` / `completed` collections stay as the pre-#126 backup; **no delete through the connector**, so cleanup needs the Firebase console | Wrong "next workout", messy history, cleanup outside the one path to the data | #53 |
| 5 | **Stale docs**: README (dev mode, `tracker.html`), `data/README.md`, older design docs in `docs/` | Confusing for a new person or LLM | #53 |
| 6 | **No tests in CI** | Broken code can merge and auto-deploy to Render | #46 |
| 7 | **No billing account**: Cloud Run, backups and Blaze features are unavailable; the old budget sits on a closed credit account | Limits options; no alert if billing comes back | Part of #49 / #51 |

**Closed since 2026-10-09**

| Gap | How | Issue |
|---|---|---|
| The coach skill wasn't in the repo and was stale | `wilo/coach.md` + `coaching_method` tool + per-user profile | #48 |
| Legacy top-level collections were world-readable and writable | Tracker per-user only; rules lock everything outside `users/{uid}` (2026-10-12) | #15, #69 |
| The tracker saved silently ("Downloaded" even when Firestore failed) | "Saved ✓" only after Firestore confirms, else "Save failed — retry" | #29 |
| Public repo with personal data | Decided: the repo stays public; Thom is fine with his own data in it. Other users' data needs their OK | #52 |

---

## 8. If we built it again

**Keep (these were right):**
- **One engine, thin adapters.** `wilo/data.py` holds all the logic, and the CLI and the MCP server are thin wrappers. It's also the seam for a future database switch.
- **The uid never comes from the AI.** It comes from the token or the config. Plus **dry-run writes** with explicit approval.
- **Free-text exercise names + a loose schema**, formalized only where real data needed it.
- **A plain HTML tracker** with no build step.
- **Session notes and docs in the repo**, so cloud and local sessions share one memory.

**Change:**
1. **Per-user paths and required sign-in from day one.** The top-level collections caused the migration (#27), the open rules (#15), the dual writes in the tracker, and the "new user sees Thom's workout" bug.
2. **Choose hosting with billing sorted up front.** We designed for Cloud Run (no keys, ~$0) and then hit the card problem at deploy time. Now the database is on Google and the server on Render, with a key file bridging them. One platform, or knowing the payment constraint early, would have been simpler.
3. **Put the coach in the repo from the start.** Instructions are code (`principles.md` says so). The skill living only on claude.ai is why it went stale unnoticed.
4. **Infrastructure as code from the first deploy:** `render.yaml`, pinned dependencies, rules deployed by CI, tests in CI. All cheap on day one and annoying to retrofit.
5. **Backups before real data:** delete protection plus a scheduled export on day one.
6. **A private repo (or a separate private notes repo)** for anything personal: health notes, training conversations.
7. **Design the data shape (#19) before building the tracker.** The tracker's internal shape leaked into the data (`instanceId`, `exId`, `swapped`), and the old coach skill still encodes an even older one.
8. **Fewer moving parts at the start:** we built the program builder, the swap feature and the legacy `sessions`/`programs` shape before the loop was proven. Most of that is now cleanup (#30).
