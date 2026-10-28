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
- `retainiq/` application (agent, policy_gateway, transactions, imports, drafting, auth, web, llm_gateway)
- `retainiq/data/` schema, DB layer, views, fixtures, migration tool

## Demo without Meta (WhatsApp simulator)

`retainiq/demo/meta_sim.py` stands in for Meta's WhatsApp Cloud API so the inbox, replies and outreach can be shown with no Meta account.
It answers the Graph API calls the app makes, sends signed webhooks (inbound messages and sent, delivered, read ticks), and serves a small
"patient phone" page where you type as a patient.

```bash
# app (use a demo database, not the live one)
export WHATSAPP_APP_SECRET=demo-secret WHATSAPP_VERIFY_TOKEN=demo-verify WHATSAPP_API_BASE=http://127.0.0.1:9100
export CHANNEL_SECRET_KEY=$(uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
uv run uvicorn retainiq.web.app:app --port 8000
# simulator (second terminal)
uv run python -m retainiq.demo.meta_sim --port 9100 --app http://127.0.0.1:8000 --phone-number-id 109876543210
```

Then, as a clinic admin, open Settings -> WhatsApp and connect with phone number id `109876543210`, business account id `200000000001` and
any token of 20+ characters (for example `demo-token-0123456789-abcdef`). Open http://127.0.0.1:9100, enter a patient number such as
`919876511111`, write a message, and it appears in the Inbox; reply there and watch the ticks change on the phone page.
Rules it imitates: free text only within 24 hours of the patient's last message; templates always allowed; a token starting with `expired`
is refused; a template whose name starts with `fail` is refused.

### Running the simulator in the compose stack (the live site's demo)

`docker compose --profile tunnel --profile demo up -d web metasim tunnel` adds a `metasim` container that shares the web container's network.
The app reaches it at `127.0.0.1:9100` (`WHATSAPP_API_BASE` in `.env`) and it reaches the app at `127.0.0.1:8000`, so the same stack serves the
clinic app at your public hostname while the patient-phone page opens only on this machine at http://localhost:9100.
The demo uses a separate clinic (slug `demo`) so simulated patients never mix with real ones.

- Stop the simulator: `docker compose stop metasim`. Go back to the real Meta: remove `WHATSAPP_API_BASE` from `.env` and recreate `web`.
- Reset the demo clinic's conversations before another demo: the simulator's "Clear all" button clears the phone side; the clinic side is cleared with SQL
  limited to the `demo` organization (messages, conversations, sequence runs and enrolments, campaigns, webhook events).
