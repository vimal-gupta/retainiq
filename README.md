# RetainIQ

Multi-tenant patient-retention assistant for clinics: governed analytics agent (SQL policy gateway over Postgres RLS),
notes-to-CSV import, message drafting, reminders, web UI and Slack bot.

Extracted from the `ai-engineering` learning repo, with history preserved for the RetainIQ paths.

## Run
    cp .env.example .env            # set GROQ_API_KEY etc.
    docker compose up -d web        # Postgres + app on :8000
    uv sync && docker compose up -d db && uv run pytest   # tests need Postgres with CREATEDB

See comments at the top of `docker-compose.yml` for first-run account creation and the Cloudflare tunnel.

## Layout
- `sidequest_agent/` application (agent, policy_gateway, transactions, imports, drafting, auth, web, llm_gateway)
- `shared/retainiq_data/` schema, DB layer, views, fixtures, migration tool
