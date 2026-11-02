# TODO: metrics, tables and views the new dashboard design needs

The restyled UI (teal look) only shows what the data supports today. The mockup also had a messaging queue, a provider
schedule, sequence tracking, a feedback stream and a platform control panel. This lists what each needs. Schema and view
names are proposals; every change follows CLAUDE.md: idempotent schema, a test per schema/view change, `security_invoker`
views, RLS on `rq.tenant`, column grants for `rq_reader` only where the agent should see it, no PHI in logs.

## Decisions (made)

1. **Platform admin vs clinic data:** aggregate-only platform views, no impersonation. Platform admins keep seeing master data only (invariant 6 unchanged).
   Support access is a normal clinic membership: the clinic owner (or onboarding) adds the support person as an `admin` of that clinic, so every
   action runs under their own account, role checks and audit log. Follow-ups: show a "Support" label on such members in the Team card (a nullable
   `organization_members.is_support` flag, display only, no extra privilege), and make sure the owner can remove them like anyone else.
2. **Billing:** internal ledger for now (no Stripe tables). Invoices and payments are recorded by a platform admin (admin console / `retainiq.admin`)
   and every change is audited. Keep the ledger provider-neutral (`external_ref` nullable) so a payment provider can feed it later without a rewrite.
3. **Messaging:** real integrations are planned. Put them behind one adapter boundary like `llm_gateway` (`channel_gateway/`: provider interface, retries,
   delivery-status mapping, latency recording), so provider SDKs stay out of business logic. Webhooks land in `webhook_events` first and are processed
   idempotently into `conversations` / `messages`. Until then the manual "open WhatsApp, then confirm sent" flow stays.

## Clinic dashboard

| Mockup item | Have today | Missing |
|---|---|---|
| Today's appointments with status breakdown | `visits` (scheduled/completed/cancelled/no_show), upcoming-7-day KPI | A "today" breakdown (done / in chair / upcoming / at risk); checked-in state does not exist |
| Pending patient replies | `messages` (inbound), `conversations.status` | Inbound ingestion; `needs_reply` / assignee / priority on conversations |
| Monthly retention rate | `patient_health_v1`, `lapse_risk_v1` | A defined retention metric and a monthly snapshot (see `retention_monthly_v1`) |
| Recovered revenue from recall flows | `message_outcomes_v1` (completed visit within 14 days of an outbound message), `campaign_messages_v1` | Revenue joined to that outcome; attribution rule written down once |
| Messaging queue with tags and channel badges | `conversations`, `messages`, `campaigns` | Queue view; a tag per conversation (recall, no-show risk, post-op day N); inbound ingestion |
| Provider schedule and fill rate | `visits` has a date only | Providers, appointment slots with start/end/duration, working hours (see tables) |
| Sequence tracker (recall, post-care, review request) | one-off `campaigns`, `reminders`, `reviews` | Multi-step sequences with enrolment and step state (see tables) |
| CSAT / NPS stream | `reviews` (1-5 rating, text) | NPS 0-10 score, tags, a survey-request link to a visit (see tables) |

### Tables (clinic side)

- `providers`: `id, organization_id, user_id NULL, display_name, role, active`. Composite FK to org like the other tables.
- `provider_hours`: `organization_id, provider_id, weekday, start_time, end_time` (clinic-local time; timezone is on `organizations`).
- Extend `visits` (additive, nullable, backfilled by the importer or left NULL): `provider_id`, `starts_at`, `ends_at`, `checked_in_at`.
  Keep `visit_date` as the source of truth until the typed-timestamp migration; a CHECK keeps them consistent.
- `conversation_tags`: `organization_id, conversation_id, tag` (enum: recall, no_show_risk, post_op, insurance, other; post-op day is derived, not stored).
- Extend `conversations`: `needs_reply INTEGER`, `assigned_user_id`, `priority` (normal/high). Set by deterministic rules, never by the LLM
  alone; an LLM intent label (below) may only suggest.
- `sequences`: `id, organization_id, name, kind (recall|post_care|review_request), active, created_by_user_id`.
- `sequence_steps`: `sequence_id, position, delay_days, channel, template_body`. Templates never hold patient data.
- `sequence_enrolments`: `id, organization_id, sequence_id, patient_id, treatment_episode_id NULL, status (active|completed|stopped), current_step, enrolled_at, stopped_reason`.
  Enrolment checks consent in the database (trigger or CHECK via the latest `consent_events` row); consent is never inferred.
- `sequence_step_runs`: `enrolment_id, step_position, due_at, message_id NULL, status (due|sent|skipped|failed)`. Append-only audit of what ran.
- Extend `reviews`: `nps_score INTEGER CHECK (0..10)`, `source (sms|whatsapp|email|in_clinic)`; `review_tags(organization_id, review_id, tag)`.

### Views (clinic side, all `*_v1`, agent-readable unless noted)

- **DONE** `retention_monthly_v1`: per month, patients with a completed visit in the month who also had one in the previous 12 months, over patients with a
  completed visit in the previous 12 months. Write the definition in `data/README.md` first. As-of date comes from `rq.as_of`, never `now()`.
- **DONE** `recovered_revenue_v1`: completed-visit revenue credited to the last (not first) delivered-or-sent recall message in the 14 days before the
  visit, so a visit counts once; recall = campaign goals win_back, follow_up, reactivation. Per-campaign and per-sequence slices are a query on the view.
- `appointments_today_v1`: counts by status for the clinic's local today; `provider_schedule_v1`: slots per provider per hour with booked/open/cancelled,
  plus `fill_rate` per provider and overall.
- `reply_queue_v1`: open conversations with last inbound message, channel, tags, age and `needs_reply`. Excludes `body_text` for `rq_reader`
  (message text is not agent-readable today; keep it that way); the web UI reads the text through `transactions/`/service code instead.
- `sequence_stats_v1`: per sequence, active enrolments, completed share, current-step counts.
- **DONE** `feedback_v1`: rating, NPS, tags, date. NPS = %promoters (9-10) minus %detractors (0-6), computed in the view, not in the UI or by the LLM.

## Platform (superadmin) panel

Everything here is platform-level, outside `rq.tenant`, aggregate-only. Put it behind a separate role/grants (not `rq_reader`), aggregate-only,
readable only by `platform_admin`, with a cross-tenant test proving no patient-level column is reachable.

| Mockup item | Have today | Missing |
|---|---|---|
| Tenants and tiers, active clinics | `organizations` (status), `organization_members` | `plans`, `subscriptions` (tier, status: trial/active/past_due/cancelled) |
| MRR / ARR, expansion, churn, net new | nothing | `subscription_events` ledger (started, upgraded, downgraded, cancelled) with amounts, written by platform admins; MRR derived in a view |
| Messages dispatched per month | `messages` per tenant | Platform aggregate view that exposes counts only |
| Delivery rate by gateway | `messages.delivery_status`, `channel` | Aggregate view over delivery status by channel and day |
| Gateway latency (WhatsApp, SMS, email) | nothing | `gateway_probes` (sampled latency and outcome per provider) and p50/p95 view |
| Token usage and classifier accuracy | in-process `UsageTracker` (resets on restart) | `llm_usage` table (org, feature, model, tokens, cost) written by `llm_gateway`; classification labels plus a human-corrected label for accuracy |
| Tenant health score | nothing | `tenant_health_v1` from login activity, messages sent, visits recorded, failed payments; formula documented and tested |
| Failed payments and retries | nothing | `payments` ledger rows (invoice, status paid/failed/pending, failure note, next follow-up date) recorded internally; no card data stored; "retry" becomes a platform-admin follow-up, not an automatic charge |
| Overage warnings | nothing | `plan_limits` and `usage_counters_monthly` (messages sent per org), `usage_vs_limit_v1` |

### Tables (platform side)

`plans(id, name, monthly_price_paise, message_limit)`, `subscriptions(organization_id, plan_id, status, started_at, trial_ends_at, cancelled_at)`,
`subscription_events`, `invoices(id, organization_id, amount_paise, status, due_at)`, `payments(id, invoice_id, organization_id, amount_paise, status, external_ref NULL, note, recorded_by_user_id, recorded_at)`, `usage_counters_monthly(organization_id, month, messages_sent)`,
`gateway_probes(provider, probed_at, latency_ms, ok)`, `llm_usage`, `intent_labels(message_id, predicted, corrected NULL)`.
Money stays integer paise like the rest of the schema; the mockup's dollars were illustrative.

## Order that gives value soonest

1. **DONE** `retention_monthly_v1` and `recovered_revenue_v1`: views over existing data, shown on the dashboard (retention, recovered revenue, each vs the month before) and available to the agent.
2. **DONE** `feedback_v1`, `review_tags` and `reviews.nps_score/source`, shown on the dashboard as average rating, NPS and a recent-feedback stream. Still open: a way to *capture* feedback (survey request and reply); today it arrives only via seed data or imports, so real capture belongs with the messaging integrations (step 4).
3. **DONE** Providers, working hours and `visits.provider_id/duration_minutes` (a duration instead of `starts_at/ends_at`; `visit_date` stays the start): Settings card to add/retire providers and set hours, provider and length on the booking form with overlap protection (409), and the dashboard's Today card (status counts, per-provider hourly strip, fill rate) from `appointments_today_v1`, `provider_schedule_v1`, `provider_utilization_v1`. Not done: `checked_in_at` and an "in chair" state (nothing records check-in yet), per-provider hours editing beyond one block per day in the UI (the API takes any blocks), provider on walk-in visits, booking outside working hours is allowed.
4. **DONE (WhatsApp, inbound and staff replies)** `channel_gateway/` (Meta Cloud API; the provider interface in `provider.py` is where SMS and email plug in), signed webhook (`/api/webhooks/whatsapp`, ids-only event log, deduplicated), each clinic's own number connected in Settings with its token encrypted (`CHANNEL_SECRET_KEY`), unknown numbers become leads, an Inbox tab (list, thread, reply inside WhatsApp's 24-hour window, never to a patient who opted out, close/reopen), `reply_queue_v1` for the agent (counts, no text), a dashboard banner for conversations waiting, gateway probes feeding the platform panel (`Run check now`, `probe_all`). Not built: automatic sends and recall sequences (step 5), approved templates for messages outside the 24-hour window, media download/send, SMS and email providers, the intent classifier (`intent_labels` stays empty), a scheduled probe (today it runs from the platform panel), feedback capture over WhatsApp, linking a lead's conversation when it converts through the entry form (it links on the patient's next message).
5. **DONE (staff-approved sending)** Outreach: approved template registry (the clinic registers names Meta approved; values come from a fixed list: first name, clinic name, last visit date, review link), sequences (recall, post-care, review request, custom; two engine triggers: *lapsed* and *after a completed visit*), the 'To send' queue (review, Send, Skip, Retry, send up to 20 selected), `sequence_stats_v1`, a dashboard card. Rules enforced in code and tests: nothing sends without a person pressing Send; consent granted, WhatsApp preference, a real phone number, an active connection and every template value are required; at most one sequence message per patient a week; opt-outs and (for recall) a booking stop the enrolment and cancel its waiting steps; every send is campaign-attributed, so recall revenue shows in `recovered_revenue_v1`; audit rows carry the template and step, never the text. Not built: fully automatic sends and a scheduler (a decision for later: needs send caps and failure handling first), template submission to Meta, SMS/email steps, per-sequence send hours, enrolling a patient by hand, editing steps of a sequence that has patients mid-way (allowed, but steps already due keep their old schedule).
6. **DONE (reads and ledger; two writers wait for step 4)** Platform panel. Admin tab sections: Overview (clinics by plan, MRR/ARR and its movement, messages, delivery rate, gateway latency, AI usage, classifier accuracy), Tenants (search, plan and status filters, health, change plan), Billing (failed payments, message-limit warnings, invoices, create invoice, record payment), Master data (unchanged). Reads run as the NOLOGIN role `rq_platform`, which has no table privileges and can select only the `platform_*_v1` views (`data/platform_views.py`, deliberately outside the agent's catalog). Billing is the internal ledger: `plans`, `subscriptions`, `subscription_events`, `invoices`, `payments`, every change audited. AI requests are counted in `llm_usage` (counts only). Still empty until step 4 writes them: `gateway_probes` (latency, gateway status banner) and `intent_labels` (classifier accuracy); the panel says "no checks yet" / "not measured yet" instead of inventing numbers. Not built: editing plan prices or limits (three plans are seeded), automatic invoice generation each month, a "view as clinic" action (decided against).
7. **DONE (code, tests unrun: no Postgres with `citext` was available when written)** WhatsApp assistant with human handoff. `clinic_agent_settings` (off by default; hours, address, https map and booking links written by an admin), `conversations.handler` (`agent`|`human`), `handoff_reason/handoff_at`, `messages.sent_by`. A new conversation starts with the assistant only when the clinic has it on; existing threads stay with people until someone clicks "Hand back". Per inbound message: opt-out wording, "I want a person" wording and non-text messages are decided in code; otherwise one strict-JSON model call picks an intent (`hours|location|booking|thanks|wants_human|clinical|complaint|other`) and code renders a fixed template, or hands off when the fact is missing. Handoff sets `handoff_at` (the thread stays in 'needs a person' and the dashboard count), sends a fixed holding message (none for opt-outs; the emergency line only for clinical). Any staff reply or "Take over" mutes it; switching it off returns every thread. Caps: 6 assistant replies per thread per 24h, 100 per clinic per hour, shared daily token budget (`llm_usage` feature `whatsapp_agent`). Tests: `tests/test_agent_conversations.py`. Treatment questions: `treatment_faq` holds one clinic-written answer per treatment and topic (about, price, duration, sessions, comfort, downtime, preparation, aftercare), edited in Settings; the model picks a (treatment, topic) pair copied from the clinic's own list and code returns the stored text unchanged plus a fixed pointer to the team. Suitability, safety, side effects, reactions, pregnancy, medicines and anything about the patient's own skin are `clinical` and go to a person. Learning from conversations (no training, no text leaves the database): the label the model picks for each inbound message is stored in `intent_labels` (labels only); staff mark it Right or pick the correct reading in the thread, which fills the platform panel's classifier accuracy and a per-clinic figure in Settings. 'Often asked, no answer yet' mines the clinic's last 90 days of inbound messages (existing conversations included) with keyword matching against its own treatment names, counts people not messages, skips messages about the person's own symptoms, and returns names and counts only. Not built: assistant replies outside the 24-hour window (needs templates), reading media, a model-written reply (deliberately not), answering from patient records, an eval script for intent accuracy on real messages, per-clinic caps in settings. Opt-out and "wants a person" wording are narrow regexes (a bare "stop" is not enough, so "won't stop bleeding" is not an opt-out); the model labels the rest. Run `uv run --env-file .env python -m retainiq.channel_gateway.eval` after any prompt, model or regex change.

## Rules for every item

- Metrics live in canonical views; the UI and the LLM never compute them. No LLM arithmetic or dates.
- Every new table carries `organization_id` with a composite FK and an RLS policy; add it to the cross-tenant tests.
- New endpoints need authN, a row in `auth/permissions.py`, rate limiting where peers have it, and a cross-tenant test.
- Existing live data must keep working: columns are additive and nullable, and a pg_dump comes before any migration on the compose database.
