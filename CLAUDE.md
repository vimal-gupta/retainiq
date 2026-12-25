# RetainIQ

Multi-tenant patient-retention assistant for clinics: a governed analytics agent ("Ask RetainIQ"), notes→CSV import with an
LLM converter, message drafting, reminders/follow-ups, a web UI and a Slack bot. This is a **software development project**
(extracted from the `ai-engineering` learning repo; history preserved). Treat it as production-bound code that holds
patient data, not a learning exercise.

## How to work here

- Implement what is asked; don't turn tasks into teaching exercises. Keep explanations short and about decisions.
- Prefer small, reviewable changes. No new framework, abstraction or dependency unless it removes real complexity.
- Match surrounding code: plain SQL, psycopg 3, Pydantic, FastAPI on the backend; React + TypeScript + Tailwind on the frontend. No ORM, no LangChain-style agent frameworks (one scoped exception: OpsPilot, below).
- Fix root causes. Don't weaken a test, a policy or an RLS rule to make something pass.
- Ask before: schema changes that rewrite or drop data, anything touching the live compose database, pushing, deploying, or changing the tunnel.
- Commit only when asked. Small commits with a "why" message.

## Layout

```text
retainiq/
  agent/           Ask agent loop, prompt, LLM adapter (groq_llm.py)
  policy_gateway/  read-only SQL policy: only approved views, tenant-scoped, runs as rq_reader
  llm_gateway/     provider abstraction (routing, retries, usage tracking); Groq provider
  channel_gateway/ messaging channels behind one boundary: WhatsApp Cloud API (webhook, send, probe), encrypted credentials, inbox/reply service
  transactions/    all writes: clinics, patients, visits, treatments, reminders, catalog, platform admin
  imports/         preview → hash-bound commit → undo; LLM notes→CSV converter
  drafting/        patient message drafting + eval
  auth/            users, sessions, permissions table (single source of truth)
  web/             FastAPI app, service layer; ui/ = React + TypeScript source (Vite), static/ = its build output (gitignored, served at /static)
  data/            schema SQL, db.py (only module that knows the driver), views, generator, fixtures, migration tool
  tests/           pytest suite; data/tests for the data layer
docker-compose.yml Dockerfile .env.example
```

## Commands

```bash
uv sync
docker compose up -d db                      # Postgres 16 (tests need a role with CREATEDB; TEST_DATABASE_URL)
uv run pytest -q                             # ~3.5 min, ~640 tests; run a subset while iterating, the full suite before finishing
uv run pytest retainiq/tests/test_gateway.py -q
cd retainiq/web/ui && npm install            # once; `npm run build` writes ../static (needed to run the app), `npm run dev` = Vite on :5173 proxying /api to :8000
                                             # retainiq/tests/test_ui.py typechecks the UI and runs vitest against a real server (skipped without Node 20+)
uv run uvicorn retainiq.web.app:app --port 8000
uv run python -m retainiq.admin --help       # accounts, clinics, master data, imports
docker compose up -d web                     # full stack; --profile tunnel adds the Cloudflare named tunnel
```

Tests create and drop their own databases, so they are safe next to the live one. Never run them with `TEST_DATABASE_URL` pointing at production.

## Architecture invariants (do not break)

1. **Tenant isolation is enforced in the database.** Tenant key is `organization_id`; Postgres RLS on `rq.tenant`. Agent SQL runs as
   NOLOGIN role `rq_reader` (column grants + RLS, `security_invoker` views). Application code is not the only line of defence.
2. **The LLM never writes.** Messages to patients are sent when a person presses Send, with one narrow exception: the opt-in WhatsApp assistant (`channel_gateway/agent.py`, off per clinic by default) may send *fixed templates* (hours, location, booking link, thanks, a holding message) filled from clinic-written facts. The model only picks an intent from a closed list; it never supplies words. Clinical, complaint, opt-out, media and unclear messages hand off to a person, a staff reply mutes it, and it is capped per thread and clinic. Nothing else sends automatically. The agent has one read-only SQL tool behind the policy gateway. Writes go through `transactions/` and
   deterministic workflows (import preview → commit → undo; reminders). Drafting produces proposals that a human approves.
3. **Untrusted text stays untrusted.** Patient notes, reviews and uploaded files are data, never instructions. Consent is never
   inferred from text; it is an append-only `consent_events` record.
4. **No LLM arithmetic or dates.** Metrics live in canonical views (`lapse_risk_v1`, `value_tier_v1`, ...); the as-of date is server-side.
5. **Concurrency:** per-clinic advisory locks (`db.lock`) plus atomic statements. `test_concurrency.py` is mutation-verified; keep it so.
6. **Permissions** live in one table, `auth/permissions.py`. Roles: staff < clinician < admin < owner; platform admin sees master data only, no clinic data.
7. **PostgreSQL only.** `?` placeholders are translated in `data/db.py`; use `rq_now()` and `left(col, 10)` idioms. Timestamps are UTC ISO text
   (typed `timestamptz` is a deliberate later migration). A `Conn` returns to its pool on `close()`. No SQLite paths.
8. **Schema** (`data/retainiq_schema.sql`) is idempotent and applied at start; a fingerprint in `rq_meta` skips it when unchanged.
   Schema or view changes need a test, and must stay compatible with existing live data.

## Exception: OpsPilot (`retainiq/opspilot/`)

OpsPilot (design: `docs/opspilot-followups.md`) may use LangChain, LangGraph, an MCP SDK and the LangSmith client, to show agent
orchestration on real follow-up problems. The exception covers that folder only and relaxes no invariant above. The Ask agent stays a plain loop.

- **Contained:** its frameworks are an optional dependency group, imported only under `retainiq/opspilot/` and its tests. Nothing else imports
  `retainiq.opspilot`; the app installs, starts and passes its other tests without the group.
- **Models:** provider SDKs stay in `llm_gateway`. LangChain reaches a model through an adapter over it, so routing, budgets and usage tracking apply.
  No `langchain-<provider>` packages.
- **The model investigates and explains only.** Its tools are read-only, take no clinic id and are fixed functions, never model-written SQL.
  Findings, proposals and execution are plain code; execution needs a person's approval and is not exposed as a tool.
- **No patient data** in prompts, graph state, checkpoints, traces or runbooks: counts, codes and opaque ids.
- **LangSmith is a third party.** Tracing is off unless switched on for a run against synthetic clinics, and the code forces it off otherwise
  (the libraries enable it from environment variables alone). Using it with real clinics needs a new decision.

## Security and privacy

- Patient data is PHI-like. Never log it, commit it, send it to a new third party, or put it in test fixtures; fixtures are synthetic.
- Secrets only via `.env` (gitignored) / environment. Never print `.env`, tokens, or `TUNNEL_TOKEN`.
- Demo access codes are off by default (`ALLOW_DEMO_CODES`); keep it that way. Strict CSP on the web UI: no inline scripts, no new external origins (the Vite build emits only files from `/static`).
- Audit log (`web_audit.jsonl`) must stay free of patient data.
- Any new endpoint needs authN, authZ via the permissions table, rate limiting where the existing ones have it, and a cross-tenant test.

## Operations

- **Live data:** compose volumes are pinned to `ai-engineering_pgdata` / `ai-engineering_data` (pre-extraction names). `docker compose down -v` deletes
  the live clinics; never run it. Back up (`pg_dump`) before any migration against the live database.
- Served at clinic.retainiq.online through a Cloudflare named tunnel. Single uvicorn worker: rate limits and the token budget are in-process state.
- Both this repo and `ai-engineering` may be able to start a stack on ports 8000/5432; run only one.
- LLM provider: Groq via `llm_gateway`. Keep provider SDK usage inside `llm_gateway`; keep prompts and model names out of business logic.
- AI cost/latency matter: watch token usage per request, keep context small, prefer deterministic code over an LLM call.

## Testing expectations

- Every behaviour change gets a test. Bugs get a regression test that fails first.
- Isolation and permission changes need cross-tenant / cross-role proofs, not just happy paths.
- LLM-dependent code is tested with scripted/fake LLMs; real-model checks belong in the eval scripts (`drafting/eval.py`), not in the unit suite.
- Run the full suite before calling work done; report failures honestly with output.

## Conventions

- Python 3.12, type hints on public functions, Pydantic for external/LLM-boundary data, strict JSON schemas for LLM structured output.
- Comments explain *why* (constraints, invariants), not what. Keep module docstrings with usage lines where they exist.
- UI: React function components + hooks, strict TypeScript, Tailwind (tokens in `src/styles.css`). All HTTP goes through `src/api/client.ts`; features under
  `src/features/<name>/` talk to each other only via `app/AppContext`. Text from the API is rendered as text (never `dangerouslySetInnerHTML`).
