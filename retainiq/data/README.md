# RetainIQ data model

Synthetic multi-tenant patient-retention data for clinics (tenant key: `organization_id`). Synthetic only; schema provenance: _owner to confirm (from scratch vs adapted)_.

**Migration status:** schema, generator and views are all on the clinic model. `retainiq/` (gateway, agent, tests) was adapted to it: tenant id is now a canonical UUID string.

## Gap list (spec for the unified model)

| Need | Design |
|---|---|
| Activity events | Canonical view over completed visits + inbound messages |
| Campaigns | `campaigns` table; nullable `campaign_id` on outbound `messages` |
| Segments (Track B) | Strict-schema segment specs; snapshot membership table |
| Outcomes | `message_outcomes_v1` view: completed visit within 14d of outbound message = re-engaged |
| Consent | Append-only `consent_events`; patient row holds current state only |
| Metrics | `lapse_risk_v1` (days since last completed visit), `value_tier_v1` (revenue), `retention_monthly_v1` (rolling 12-month retention: of patients seen in the 12 months that ended a year before a month-end, the share seen again in the 12 months before it), `recovered_revenue_v1` (completed-visit revenue credited to the last recall message sent in the 14 days before the visit; recall = goals win_back, follow_up, reactivation); defined once in semantic layer |
| Schema fixes | See below; child-side FK indexes |
| Track D traps | Phone normalisation, sentinel keys, duplicate identities (likely relax `UNIQUE (organization_id, phone)`) |
| Scope cuts | Drop pharmacy tables |
| Tenancy | >= 3 orgs, different sizes, different clinic types |
| Runbooks (Track C) | Files, not tables |

## Database (PostgreSQL)

PostgreSQL 14+ (developed on 16) through psycopg 3 and plain SQL. `retainiq_schema.sql` is idempotent and applied on start
(`master_data.apply_schema`; a fingerprint of the schema and views is stored in `rq_meta`, so it only runs when something changed).
`db.py` is the only module that knows the driver: pooled autocommit connections, `?` placeholders, `read()` snapshots, and
`lock()` (advisory locks: writers are serialised per clinic, which replaced SQLite's single writer). Connection string:
`DATABASE_URL` (default: the local docker-compose database).

- **Local:** `docker compose up -d db`. Tests clone a generated template database per test (`TEST_DATABASE_URL`, needs CREATEDB).
- **Types:** timestamps are still UTC ISO *text*, ids text UUIDs, money integer paise, flags 0/1 (a faithful port). Typed
  `timestamptz` / `uuid` columns would be a separate migration, because every value the application reads would change type.
- **Case-insensitive text** (emails, treatment names) is `citext`. Integrity rules that were SQLite triggers are PL/pgSQL triggers
  that raise SQLSTATE 23000, so they surface as `IntegrityError` like a constraint (append-only consent/audit rows, cross-clinic
  references, platform-admin vs member).
- **Read-only analytics is enforced by Postgres**, not only by the SQL policy: the agent's queries run as the NOLOGIN role
  `rq_reader` in a READ ONLY transaction. That role has column-level grants on only what the approved views read (no phone, email,
  notes, message text, credentials), row-level security limits each of those tables to `rq.tenant`, and the views are
  `security_invoker`. `rq.tenant` / `rq.as_of` are transaction-local settings the gateway sets; unset means no rows. For a
  connection that cannot even `RESET ROLE`, give `READER_DATABASE_URL` a login role that is only a member of `rq_reader`.
- **Moving an existing SQLite database:** `uv run python -m retainiq.data.migrate_sqlite old.db --dsn <empty database>`
  (`--dry-run` first). One transaction, row counts verified, source never modified.

## Schema status

Fixed (covered by `tests/test_schema_isolation.py`): composite FKs for lead conversion, visit links, reminder assignee, message channel and campaign; episode closed <=> `closed_at`; `updated_at` triggers; child-side FK indexes; concurrent open episodes allowed; patient phone no longer unique; pharmacy tables dropped.
Added: `campaigns`, `messages.campaign_id`, append-only `consent_events`, `segments`, `segment_members`, append-only `audit_logs`.

Still open:
- Gateway exposure: `channel_accounts`, `webhook_events`, `audit_logs` and free-text columns (`notes`, `body_text`, `feedback_text`) must never be reachable; expose allowlisted views only (Session 40).
- `webhook_events` de-duplication is global (tenant unknown on arrival).

## Generator

`uv run python -m retainiq.data.generate [dsn]` (deterministic, seed 42; `tests/test_generate.py`). It lists its deliberate traps in its docstring. It fills an EMPTY database (the schema is created first); `SEED_DEMO_DATA=1` does this automatically on the app's first start.

## Views (semantic layer)

`views.py` is the single definition of the agent-visible schema: `patients_v1`, `episodes_v1`, `visits_v1`, `patient_health_v1` (`lapse_risk_v1`, `value_tier_v1`), `lead_funnel_v1` (enquiry → converted → completed visits, by source / ad id), `campaigns_v1`, `campaign_messages_v1`, `message_outcomes_v1` (delivered/read/replied_14d/reengaged_14d/consented_at_send), `reviews_v1`. Thresholds are constants at the top. No phone, email, DOB, notes, message text or review text is exposed. Metrics are recomputed independently in `tests/test_views.py`.

## Next steps

- Session 40: data classification (PII / secret / free text / safe) and allowlisted semantic-layer views.

## Treatment master data

Clinics choose treatments from a list that comes from master data, and episodes reference the treatment by id.

| Table (in the base schema) | Purpose |
|---|---|
| `treatment_categories` | the categories a clinic can have (`dental`, `dermatology`, `physiotherapy`, `general`) |
| `master_treatments` | the treatments each category offers |
| `clinic_settings` | each clinic's category |
| `clinic_treatments` | each clinic's own list; `master_treatment_id` links an entry to master data, `NULL` = custom or "in use" |
| `treatment_episodes.clinic_treatment_id` | the episode's treatment. `treatment_type` / `title` are only a name snapshot from when it started |

- **Rename = one UPDATE.** Episodes reference ids, so renaming a treatment changes the catalog row and every screen follows
  (the agent's `episodes_v1.treatment` too). Reports can group by `master_treatment_id` across clinics.
- **Integrity.** A trigger refuses an episode that points at another clinic's treatment. Catalog rows are never deleted
  (retire = `active 0`), so references cannot dangle.
- **Source of truth:** `treatment_master.json` (reviewed in version control), loaded idempotently when the app starts and by
  `uv run python -m retainiq.admin load-master`. The admin command also has `list`, `add-master`, `retire-master`,
  `rename-master` and `set-category` (a rename must be mirrored in the seed file or a reload re-adds the old name).
- A new master treatment is offered to every clinic of that category (active); a clinic can retire it, and a reload never
  undoes a retirement.
- **Databases from earlier versions** are migrated automatically on first start (or first admin command): the old `agent_*`
  tables are copied into these tables with their ids, episodes are linked to their treatment by name, and `updated_at` is left
  alone.

## Accounts, roles and sessions

Sign-in is email + password (`user_credentials`, scrypt-hashed; `users.auth_provider = 'password'`). Existing databases are
migrated automatically: the `users` table is rebuilt once so the provider CHECK accepts `'password'` (rows and ids kept).

| Table | Purpose |
|---|---|
| `user_credentials` | password hash, forced-change flag, failed-attempt counter and lock time (kept apart from `users`) |
| `user_sessions` | server-side sessions: `id = sha256(token)` (the token lives only in the cookie), active clinic, CSRF token, expiry |
| `platform_admins` | platform administrators; a user is a platform admin **or** a clinic member, never both (two triggers) |
| `login_attempts` | every sign-in attempt, for review |
| `organization_members.role` | `staff` < `clinician` < `admin` < `owner`, re-read on every request so changes apply at once |

Permissions live in one table, `retainiq/auth/permissions.py`. Accounts are bootstrapped with
`uv run python -m retainiq.admin create-user | create-platform-admin | set-password | list-users`.

## Onboarding a clinic

A platform administrator creates a clinic and its first owner in one transaction (nothing is left behind if any step fails):

- **Admin console** (platform admin sign-in): *Clinics → Onboard a clinic*, or
- **Command line:** `uv run python -m retainiq.admin create-clinic --slug brightsmile --name "Bright Smile" --category dental --owner-email owner@brightsmile.example --owner-name "Owner Name"`

It creates the `organizations` row, the clinic's category (`clinic_settings`) and its treatment list (the category's master
treatments), and the owner account with a one-time temporary password (printed / shown once, never logged). The clinic is usable
immediately, without restarting the server. The owner signs in, chooses a password, and adds their own team from Settings → Team.

Not done by onboarding: Slack channel binding (`SLACK_CHANNEL_CLINICS` is read at startup), bulk loading of existing data (see Data import
below), and per-clinic time zones (stored, but the app currently uses one process-wide `CLINIC_TZ`).

## Data import

Brings a clinic's existing patients, treatments and visit history in from CSV. Settings → Import data (admin, owner), or
`python -m retainiq.admin import-data --clinic <slug> --patients p.csv --treatments t.csv --visits v.csv [--dry-run]`.
Any of the three files may be supplied. Templates: the "Template" buttons, or `GET /api/import/templates/{patients|treatments|visits}`.

| File | Required columns | Optional columns |
|---|---|---|
| patients | external_id, name, phone | email, date_of_birth, preferred_channel, consent, consent_date, consent_source, notes, created_date |
| treatments | external_id, patient_external_id, treatment, status, start_date | end_date, source, notes |
| visits | external_id, treatment_external_id, date, status | time, amount, notes |

`external_id` is the clinic's own id; it links the files to one another and makes re-imports safe. Dates are `YYYY-MM-DD` or
day-first `DD/MM/YYYY`. Phones are 10-digit Indian mobiles. Limits: 5 MB and 20,000 rows per file.

Rules:
- **Preview first.** Nothing is written until the preview has no errors and the user confirms; the confirm call carries the
  preview's hash and is rejected (409) if the files or options changed. The whole import is one transaction.
- **Consent is never assumed.** `granted` needs a `consent_date` (not in the future) and a `consent_source`; otherwise the patient is
  imported as `unknown` with a warning, and no reminder can be prepared for them.
- **Duplicates are skipped and reported.** A patient with the same name and phone as an existing one is matched, not changed; their
  history attaches to the existing record. Re-importing the same files creates nothing new.
- **Treatments must exist in the clinic's list.** Unknown names are errors, unless "add treatments that are not in this clinic's list"
  (`--create-missing-treatments`) is chosen, which adds them as custom entries.
- Scheduled visits must be today or later; completed / no-show visits must not be in the future; amounts only on completed visits.
- File contents are not stored (only name and checksum); an audit row records each import and undo.

**Undo** removes what a batch created (visits, treatments, patients, their consent events, unused custom treatments). It is refused
if anything has been added to those records since (a new visit, consent change, reminder, etc.); the history lists what blocks it.
Consent history stays append-only except for rows created by the batch being undone, inside the undo transaction.

### Converting unstructured notes (AI-assisted)

When the source is free text (registers, chat exports, typed notes), Settings → Import data → "Convert notes with AI" turns up to
60,000 characters at a time into the three CSVs (`POST /api/import/convert`, same permission as import). The LLM only reads:
- it returns nested JSON under a strict schema; trusted code assigns the ids, merges a patient who appears in several parts, writes
  the CSV with the csv module, and maps treatment names onto the clinic's list;
- **no consent field exists in the schema** and the consent columns are always blank, so every converted patient imports as `unknown`;
- the notes are wrapped as data in the prompt, and even a model that obeys text inside them can only produce rows, which still go
  through the same preview (errors, warnings, line numbers) and an explicit confirm. The generated tables are editable before preview;
- the text is sent to the LLM provider, so the user must tick an acknowledgement; the audit row records sizes, counts and tokens, never
  the text or the rows. Tokens count against the daily budget, and the same rate limit as the assistant applies.

Limits: a record cut across two parts of a long text can be split or lost (the UI warns when text was read in parts); dates are only
filled when day, month and year are stated; extraction quality depends on the model, so always read the preview.

As-of date: lapse risk, days since last visit, the 90-day windows and the dashboard charts are measured as of the clinic's current date
(`PolicyGateway(as_of=...)`, validated ISO date substituted for `{a}` in the view SQL), so imported or newly recorded history counts
immediately. The gateway's default is the synthetic dataset's generation date (`AS_OF` in `views.py`), which only demos and tests use;
set `RETAINIQ_AS_OF=2026-10-01` to pin a deployment to the demo data. Remaining gap: "today" is the process-wide `CLINIC_TZ`, not each
clinic's own time zone.
