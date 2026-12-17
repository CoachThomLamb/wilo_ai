# WILO MCP server and Claude connector: working guide

Read this before debugging or extending `wilo/` (the workout data engine, the MCP server, connector sign-in). It describes **how things work now** and what isn't obvious from the code. History lives in the PRs linked below, not here. Keep this file current when the code changes.

## What it is
WILO's workouts and coaching profiles live in Postgres (`WILO_DATABASE_URL`, Render `wilo-db`, since 2026-12-08, #241): rows in `training.*` and `app.*` (`migrations/`). Days, events, todos and sign-in stay in Firestore. This package lets Claude read and write them:
- **The connector (live since 2026-10-09, #31):** the server over HTTPS with OAuth sign-in at **`https://wilo-connector.onrender.com/mcp`** (Render, free tier), added in claude.ai as a custom connector. It's the **one path to the data** for every user and for Claude Code sessions too (#87).
- **Locally (stdio):** the same server over stdio still works and the tests use it. As a Claude Code entry (`wilo` in `/mcp`) it's being removed (#87): it runs the checked-out branch with the admin key, so it can differ from what users get.

## Files
| File | Role |
|---|---|
| `wilo/data.py` | **The engine.** Workouts and the profile on Postgres, the rest on Firestore: `recent`, `get`, `summary`, `current` (short text answers, #143), `history`, `names`, `assign`, `change`, `reopen`, `delete_workout`, `name_matches`; the tracker's docs and saves: `tracker_workouts`, `save_log`; todos: `todos`, `add_todo`, `update_todo`, `delete_todo` (#64); days: `get_day`, `recent_days`, `update_day` (#156); events: `events`, `add_event`, `update_event`, `delete_event` (#168); coaching profile: `profile`, `update_profile` (#48). Also a CLI (`python -m wilo.data …`). Knows nothing about MCP |
| `wilo/mcp_server.py` | **The adapter.** 23 tools (3 coaching: method + profile, 9 workout, 4 todo, 3 day, 4 event), each a thin call into `data.py`; `current_uid()`; `make_server()`; login routes; `main()` (stdio / `--http` / `--auth`) |
| `wilo/coach.md` | **The coaching method** for any user (principles, precedence, workflows), served by the `coaching_method` tool (#48). What's personal to a user is data: `users/{uid}/coach/profile` (sections `preferences`, `limitations`, `plan`, `notes`; free text), read and edited with `get_profile` / `update_profile` (dry run by default). coach.md is the only place with coaching instructions: the server instructions, tool descriptions and the tracker chat's ROLE only say what the tools do and point to it. claude.ai shows the model only tool descriptions, not server instructions, so the method lives behind a tool. Edit here; it deploys with the connector |
| `wilo/tracker_api.py` | **The tracker's API (#241):** `/tracker/workouts`, `/tracker/save`, `/tracker/records`, `/tracker/flashback`, `/tracker/events` (live updates: Postgres NOTIFY → server-sent events). Same Firebase ID token check and CORS as `/chat`. `fe/store.js` is its client |
| `wilo/traces.py` | A chat turn as `traces.*` rows, shared by the live chat on Postgres and the one-time loader |
| `wilo/auth.py` | **Sign-in provider** (`WiloAuthProvider` + `Store`) behind the MCP SDK's OAuth endpoints |
| `wilo/login.html` | Login page served at `/login`: Firebase Google sign-in (same as the tracker's `fe/auth.js`) |
| `migrations/` | The Postgres schema, applied in order by `wilo/pg.py`. The workout tables are `migrations/001_training.sql` |
| `schema.sql` | The whole schema as `migrations/` builds it, in one file to read (`scripts/schema_snapshot.py`; `tests/test_schema_snapshot.py` fails when it's stale) |
| `config/wilo.json` | Project `wilo2-1ee44`, database `wilo`, Thom's uid, key **path** (`~/wilo-claude/service-account.json`, laptop only; `GOOGLE_APPLICATION_CREDENTIALS` overrides) |
| `pyproject.toml` | Package and dependencies (`firebase-admin`, `mcp`, `psycopg`, `pydantic`, ...) |
| `docs/connector-sign-in.md` | Sign-in design (#38); `docs/principles.md`: the layers |

## Rules that must hold
- **Whose data is decided by code, never by Claude.** Every `data.py` function takes `uid` explicitly. Only two places choose it: the CLI's `main()` (config) and `current_uid()` in the server. **`uid` is never a tool argument.**
- **`current_uid()`:** with sign-in on (`AUTH = True`), it's the access token's `subject`; no token → `PermissionError`. **Never fall back to the config uid when `AUTH` is on.** With sign-in off (stdio, plain `--http`), it's the config uid.
- **Writes are dry runs by default.** `assign_workout`, `change_workout`, `reopen_workout`, `delete_workout` and `update_profile` write only with `write=True`. A dry run makes the change in a transaction and rolls it back. The server instructions and tool descriptions tell Claude to show the user the dry run and write only after they approve.
- **Bind to `127.0.0.1` only, unless hosted behind HTTPS with sign-in.** The only way to listen publicly (`0.0.0.0`) is `--public-url https://…`, which requires `--auth`.
- **Secrets are never stored in plain text:** codes, tokens and pending sign-in IDs are stored only as sha256 hashes.

## Data model (decisions)
Schema = what a workout means to a human, not a contract with the tracker's internals (#28 discussion):
- **Rows, not docs (#241, `migrations/001_training.sql`):** `training.workouts` → `workout_exercises` → `sets`. A set holds the plan (`planned_lbs`, `planned_reps`, `planned_seconds`, `planned_tags`) and what was done (`lbs`, `reps`, `seconds`, `tags`, `done`) side by side. The coach writes the plan's columns, the tracker what was done, so neither can overwrite the other. Nothing that holds training is deleted: a removed exercise stays with status `removed`. Every write goes through `wilo/training.py write()`, one `training.edits` line per changed field.
- **The coach's tools take the columns they write.** `assign_workout(date, name, exercises: [{name, cue?, timed?, rest_seconds?, tag_keys?, sets: [{lbs?, reps?, seconds?, tags?}]}])` adds the rows in one transaction. `change_workout(workout_id, ops, name?, date?)` applies ops to the plan's exercises by their row ids: `add` (exercise, position?), `remove` (exercise_id), `move` (exercise_id, position), `set` (exercise_id and any of the exercise's columns, `sets` = its new planned sets). The tools' MCP parameter schemas (pydantic TypedDicts in `wilo/mcp_server.py`, also served by `workout_schema`) check the shapes; Postgres' constraints check the rest (e.g. `rest_seconds >= 0`). There is no JSON Schema file and no diffs doc.
- **Reads return the rows**, trimmed: `get_workout(workout_id)` is the workout with every exercise (`status` when not active, `origin: user` for one added in the tracker) and every set's planned and logged columns; `recent_workouts` lists up to 7 the same way (a done workout's sets without the plan); `exercise_history` gives one entry per time an exercise was done, with its logged sets.
- Names are **free text**: no exercise catalog yet (`training.lifts` is for later). `timed` → the sets are seconds. `tag_keys` = one free-text column per set the tracker shows (`Side` L/R, `Risers`, ...); a set's value for it is in `tags`.
- **The tracker** keeps its own doc shape (`tracker_workouts`, built from the same rows): workouts by `doc_id`, exercises by `ex_key` (its `exId`: `x1`, `x2`, … for the plan's, `u-…` for the user's own). `changes` = how many `change_workout`s the plan has had; `logBase` = how many its log has merged in.
- **Short answers (#143):** `training_summary` (recent training, one line per workout) and `current_workout` (the workout the user is on, one line per exercise with its id) return text built in Python, not JSON: JSON repeats `lbs`/`reps`/`done` on every set, and every result is resent on each later call of a chat. Plan and log are matched by `exId` (the log's order isn't the plan's), the plan's `timed` wins (#85), and blank or 0 weights are left out.
- `history` matches names **loosely but only cosmetically** (case, spacing, punctuation, plurals, word order). Synonyms (`crane-plane` vs `Basic cranes`) are for Claude to judge using `exercise_names`.

## Run it
```bash
.venv/bin/pip install -e .                                   # once; editable install
WILO_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres \
  .venv/bin/python -m unittest discover -s tests              # a throwaway Postgres: see tests/pg_testdb.py
.venv/bin/python -m wilo.data history bench                  # CLI (real data, read-only)
.venv/bin/python -m wilo.mcp_server                           # stdio (tests; no longer a Claude Code entry, #87)
.venv/bin/python -m wilo.mcp_server --http [--port N]         # HTTP, no sign-in (localhost)
.venv/bin/python -m wilo.mcp_server --http --auth [--port N]  # HTTP with sign-in (localhost)
.venv/bin/python -m wilo.mcp_server --http --auth --public-url https://…   # hosted: public issuer, 0.0.0.0:$PORT
```
- **`--public-url`** is refused without `--auth`, for non-`https://`, and when empty, so the no-sign-in mode can never be exposed. Port defaults to `$PORT`.
- **Credentials:** a key file if present (`config/wilo.json` path or `GOOGLE_APPLICATION_CREDENTIALS`), otherwise **application default credentials** (e.g. Cloud Run's service account). On Render: `GOOGLE_APPLICATION_CREDENTIALS` points at the secret file holding the `wilo-connector` key.

## Sign-in (OAuth) in one picture
```
Claude ─▶ POST /mcp (no token) ─▶ 401 + WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"
Claude ─▶ discovery docs ─▶ POST /register (DCR) ─▶ GET /authorize (PKCE S256, resource=…/mcp)
       ─▶ 302 to /login?request=… ─▶ Firebase Google popup ─▶ POST /login/callback {request, idToken}
       ─▶ Admin SDK verify_id_token → uid ─▶ auth code ─▶ redirect to Claude ─▶ POST /token ─▶ access + refresh
Claude ─▶ POST /mcp (Bearer) ─▶ tools run with current_uid() = token.subject
```
- **The MCP SDK v2 provides** the metadata, `/register`, `/authorize`, `/token`, PKCE verification, client auth and exact redirect matching. **We provide** `WiloAuthProvider` (storage + the login step) and the two `/login` routes.
- **Storage:** Firestore `oauth_clients`, `oauth_pending` (10 min), `oauth_codes` (5 min, single use), `oauth_access` (1 h), `oauth_refresh` (30 days, **rotated** on each use). Keys are sha256 hashes. All docs carry `expires_at`. Each access/refresh doc records its partner's hash (`pair`): **revoking either one revokes both** (RFC 7009). Nothing in the Firestore rules allows `oauth_*`, so browsers can't read them.
- **Redirect checks:** the SDK requires an exact registered match at `/authorize`; `WiloAuthProvider.authorize()` checks again (defense in depth).
- **Redirects allowed at registration:** `https://claude.ai/api/mcp/auth_callback` (hosted Claude apps) and `http://localhost|127.0.0.1:<any port>` (Claude Code).
- **Audience check:** `validate_token_resource=True`, so `/mcp` refuses tokens issued for another resource. If a client sends no `resource`, the provider records this server's `/mcp` URL.
- **Login page safety:** it renders only for a known, unexpired pending ID matching `[A-Za-z0-9_-]{20,}`. Anything else → 400, nothing echoed. It shows the host the user is about to be sent back to.
- **DCR, not CIMD:** the SDK doesn't advertise CIMD (`client_id_metadata_document_supported`, `"none"` auth method), so Claude falls back to DCR. Fine at this scale.
- **Shared identity with the tracker:** same Firebase project and Google provider, so the same uid. Sessions are separate: tracker = Firebase ID token in the browser with rules on Firestore; connector = our OAuth tokens with `current_uid()` on the server (admin SDK).

## Verified end to end (2026-10-08)
Real Claude Code, real browser, real Google sign-in against `--http --auth` on `localhost:8077`. Log sequence: discovery 200 → `/register` 201 (loopback `localhost:50175`) → `/authorize` 302 (S256, `resource` sent) → `/login` 200 → `/login/callback` 200 (real Firebase token verified) → `/token` 200 → authenticated `/mcp` 200s. Firestore: the access and refresh tokens have `subject` = Thom's uid and `resource` = `http://localhost:8077/mcp`; pending and code docs were consumed.

## Verified live (2026-10-09)
Render deploy: `POST /mcp` → `401` with `resource_metadata` on `https://wilo-connector.onrender.com`, and the discovery doc lists every endpoint on that host. claude.ai added it as a custom connector, Thom signed in with Google, and the 8 tools showed up.

## Tests (`tests/`)
| File | Covers |
|---|---|
116 tests on 2026-11-05 (plus `tests/fe/*.mjs`, run with `node`: the tracker's timeline and merge):

| File | Tests | Covers |
|---|---|---|
| `test_wilo_data.py` | 47 | Schema, assign, name matching, history/names, update, two-user isolation, todos, profile. Also the **fake db** (`FakeDB`, `Ref`, `Snap`) the other tests reuse |
| `test_mcp_server.py` | 17 | The 16 tools through the MCP layer: no tool takes a uid, dry-run defaults, per-user reads and writes |
| `test_auth.py` | 19 | The provider: full flow, single use, expiry, client binding, rotation, revoke (pairs), hashing, default resource, unregistered redirect |
| `test_signin_http.py` | 21 | The OAuth flow over HTTP in-process with `TestClient` (incl. `/revoke` and unregistered redirect), plus `main()` really switching sign-in on |

Practice: after adding a guard, **break it on purpose and check a test fails**, then restore it (done for dry-run defaults, `current_uid()`, the `global` in `main()` and `validate_token_resource`).

## Gotchas we hit
- **MCP Python SDK v2 ≠ v1:** the class is `MCPServer` (`mcp.server.mcpserver`), not `fastmcp`; results use `is_error` / `structured_content`; `server.call_tool` **raises** `ToolError` on bad arguments; `get_access_token()` (`mcp.server.auth.middleware.auth_context`) gives the request's token. **Check the installed package before assuming an API.**
- **`global AUTH, server` in `main()`:** without it, `--auth` creates locals and tools silently use the config uid. Guarded by `test_main_with_auth_turns_sign_in_on`.
- **`TestClient` must be entered** (`TestClient(app).__enter__()` or `with`), otherwise the MCP session manager isn't started ("Task group is not initialized").
- **Mocking `MCPServer.run`** needs `autospec=True` to receive `self`.
- **SDK `/revoke` bug ([python-sdk #3508](https://github.com/modelcontextprotocol/python-sdk/issues/3508), open as of 2026-10-08):** `RevocationRequest.client_secret` is `str | None` with no default, so public clients (Claude Code, no secret) got `400 client_secret: Field required`. Seen for real: Claude Code's **Clear authentication** called `/revoke` twice, got 400 both times, and the tokens survived. **Workaround:** `_allow_public_client_revocation()` in `wilo/auth.py` swaps in a subclass with `client_secret = None` (the upstream one-line fix). It does nothing once the SDK is fixed; then delete it. `test_revoke_endpoint_kills_the_whole_pair` sends no secret, exactly like Claude Code.
- **The editable install runs whatever branch is checked out.** Claude Code's `wilo` breaks on a branch without `wilo/`.
- **A running Claude Code session only loads MCP servers at startup.** After `claude mcp add`, use a new session (`cd ~/wilo && claude`) to see the new server.
- **Ports:** an old test server can hold a port (`ss -ltnp | grep :8000`). Use another `--port`; the issuer follows the port.
- **Don't name a folder after a dependency:** the old `mcp/` folder shadowed the `mcp` SDK. That's why everything lives in `wilo/`.
- **Stacked PRs:** retarget the next PR to `main` right after its base merges, or it merges into the old branch (#37 had to be re-landed as #42).
- **Tracker quirks:** the tracker infers timed exercises from `target.duration_sec` and ignores the schema's `timed` (#85). With nothing in progress, it opens the **earliest workout not done** (#90), so a stale or skipped plan comes first: delete or finish old plans (#53). ‹ › step through done and planned workouts, and every day can be logged on. It listens to `workouts`, so a coach change to the workout on screen merges in by `exId` right away (logged sets, renames, deletions and your own exercises stay; #68, #145). The rules let it write only `log`, `logBase`, `status` and the timestamps.

## Container and hosting (#43)
- **Image:** `Dockerfile` + `.dockerignore` (an **allowlist**: only `pyproject.toml`, `wilo/`, `config/`, `schema/`, so keys and data can't be copied in). Runs as non-root `app`. `CMD` = `--http --auth --public-url "$PUBLIC_URL"`, so it fails fast if `PUBLIC_URL` is unset or not https.
- **Local check (verified 2026-10-08):**
  ```bash
  docker build -t wilo-connector .
  docker run --rm -p 127.0.0.1:8088:8080 -e PORT=8080 -e PUBLIC_URL=https://wilo.example \
    -e GOOGLE_APPLICATION_CREDENTIALS=/secrets/key.json -v ~/wilo-claude/service-account.json:/secrets/key.json:ro wilo-connector
  curl -i -X POST http://127.0.0.1:8088/mcp -d '{}'    # 401, resource_metadata on https://wilo.example
  ```
  The key mount is for the local check only.

### Where it runs: Render (live 2026-10-09)
- **Why Render, not Cloud Run:** Google billing (needed for Cloud Run) won't take Thom's prepaid card, and the GDP credit billing account linked to `wilo2-1ee44` is closed (`billingEnabled: false`). Render's free web service builds the `Dockerfile` from GitHub with no card.
- **Service `wilo-connector`** (Render dashboard): repo `wilo_ai`, branch `main`, runtime Docker, Free (0.1 CPU, 512 MB), region Virginia (Render has no Canada region; Firestore is `northamerica-northeast2`). **Auto-deploy on every commit to `main`**, docs-only commits included. That's harmless, since sign-in state lives in Firestore and survives restarts.
  - Env: `PUBLIC_URL=https://wilo-connector.onrender.com`, `GOOGLE_APPLICATION_CREDENTIALS=/etc/secrets/wilo-connector-key.json`. Render sets `$PORT`.
  - Secret file `wilo-connector-key.json` = the key of service account **`wilo-connector@wilo2-1ee44.iam.gserviceaccount.com`**, whose **only role is `roles/datastore.user`**. **Never** upload the `firebase-adminsdk` key (`~/wilo-claude/service-account.json`): it can manage Auth users and mint tokens. The local copy of the connector key is `~/wilo-claude/wilo-connector-key.json` (laptop only).
  - A new role grant took about 1 minute to apply (`403` before that).
- **Firebase Auth → Authorized domains** must include `wilo-connector.onrender.com`, or Google sign-in on `/login` fails. (The `wilo2-1ee44--pr…web.app` entries come from the PR preview action, so they're low risk, just clutter.)
- **Free tier sleeps after 15 min idle.** The first call after that takes ~1 min, and Claude may time out once, then a retry works. The paid instance ($7/mo) doesn't sleep.
- **Check it:**
  ```bash
  curl -i -X POST https://wilo-connector.onrender.com/mcp -d '{}'                     # 401, resource_metadata on the same host
  curl https://wilo-connector.onrender.com/.well-known/oauth-authorization-server     # every endpoint on the same host
  ```
- **Connect (done 2026-10-09):** claude.ai → Settings → Connectors → Add custom connector → `https://wilo-connector.onrender.com/mcp`. Claude detects **Sign in now** + **Register automatically (DCR)**. Keep both. → our login page → Google sign-in → the tools listed (8 on 2026-10-09, 16 today). Suggested permissions: read tools always allowed, `assign_workout` / `change_workout` / `update_profile` need approval.

### Alternative: Cloud Run (if billing gets a card that works)
```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
gcloud run deploy wilo-connector --source . --region northamerica-northeast2 --allow-unauthenticated \
  --service-account wilo-connector@wilo2-1ee44.iam.gserviceaccount.com --set-env-vars PUBLIC_URL=https://<public host>
```
No key file is needed there (application default credentials), the cost is ~$0, and the cold start is seconds. `--allow-unauthenticated` is required because our OAuth does the protecting. Moving means a new URL, so everyone has to re-add the connector.

## What's next
- **One path to the data (#87):** remove the local stdio entry from Claude Code; sessions use the connector.
- **New users:** the tool descriptions and server `INSTRUCTIONS` still say "Thom" in places; make them about "the user" before the second user connects. Run the new-user test (#77).
- **Change log (#96):** record each tool call and workout change (who, when, field diffs).
- **CI (#46), infra as code (#50).**
- Open questions: scopes (one `workouts` for now), token lifetimes, a "connected to Claude" control in the tracker to revoke access.

## Where the history is
#32, #34 data engine (closed #19) · #35 MCP server + `wilo` package · #36 per-user uid · #37 → #42 tool tests + HTTP · #38 principles + sign-in design · #39 sign-in · #44 hostable (`--public-url`, `Dockerfile`) · #69 rules lock · #72, #76 coach tool + profile (#48) · #73 todos · #91 tracker loads the next unfinished workout · issues #46 (CI for the Python tests), #31 (build plan + Claude connector research), #87, #29, #30, #15, #14.
