-- RetainIQ PostgreSQL schema (PostgreSQL 14+; developed on 16). Idempotent: safe to apply on every start.
--
-- Conventions (unchanged from the SQLite draft this replaced, so behaviour is identical):
--   * timestamps are UTC ISO-8601 TEXT ("2026-10-23T14:30:00.000Z"); ids are TEXT UUIDs; money is integer paise.
--     (Typed timestamptz/uuid columns are a separate, later migration: it changes every value the application reads.)
--   * flags are INTEGER 0/1 with CHECKs; case-insensitive text (emails, treatment names) is citext.
-- Tenancy rule: every tenant-owned table carries organization_id, and every reference between tenant-owned tables is a
-- COMPOSITE FK (organization_id, x_id) onto a parent UNIQUE (organization_id, id). Composite FKs cannot use
-- ON DELETE SET NULL (it would null organization_id), so they use RESTRICT. Nullable composite FKs are not enforced
-- while the nullable column is NULL (MATCH SIMPLE).
-- Read-only analytics: the role rq_reader sees only the approved views, only its own clinic's rows (row-level security) and
-- only non-sensitive columns (column grants). See the last section.

CREATE EXTENSION IF NOT EXISTS citext;

CREATE OR REPLACE FUNCTION rq_now() RETURNS text LANGUAGE sql VOLATILE AS
$$ SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') $$;

CREATE OR REPLACE FUNCTION rq_is_json(v text) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS
$$ BEGIN PERFORM v::jsonb; RETURN true; EXCEPTION WHEN others THEN RETURN false; END $$;

CREATE OR REPLACE FUNCTION rq_is_ts(v text) RETURNS boolean LANGUAGE plpgsql STABLE AS
$$ BEGIN PERFORM v::timestamptz; RETURN true; EXCEPTION WHEN others THEN RETURN false; END $$;

-- Date arithmetic on the ISO text columns, returning ISO text again.
CREATE OR REPLACE FUNCTION rq_date_add(d text, n integer) RETURNS text LANGUAGE sql IMMUTABLE AS
$$ SELECT to_char(d::date + n, 'YYYY-MM-DD') $$;
CREATE OR REPLACE FUNCTION rq_add_days(ts text, n integer) RETURNS text LANGUAGE sql STABLE AS
$$ SELECT to_char((ts::timestamptz + make_interval(days => n)) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') $$;

-- The clinic and date a read-only query is measured for. Set per transaction by the policy gateway; unset means NULL,
-- which matches no rows (fail closed).
CREATE OR REPLACE FUNCTION rq_tenant() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('rq.tenant', true), '') $$;
CREATE OR REPLACE FUNCTION rq_as_of() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('rq.as_of', true), '') $$;

-- The clinic's time zone for "which local day / hour is this visit in". Set per transaction by the gateway from CLINIC_TZ; the default
-- matches the application's default.
CREATE OR REPLACE FUNCTION rq_clinic_tz() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT COALESCE(NULLIF(current_setting('rq.tz', true), ''), 'Asia/Kolkata') $$;

CREATE TABLE IF NOT EXISTS rq_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS organizations (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    slug                TEXT NOT NULL UNIQUE,
    timezone            TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    currency_code       TEXT NOT NULL DEFAULT 'INR' CHECK (length(currency_code) = 3),
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'suspended', 'closed')),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now()
);

CREATE TABLE IF NOT EXISTS users (
    id                  TEXT PRIMARY KEY,
    email               citext NOT NULL UNIQUE,
    full_name           TEXT NOT NULL,
    auth_provider       TEXT NOT NULL DEFAULT 'password'
                        CHECK (auth_provider IN ('email_otp', 'oidc', 'password')),
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'disabled')),
    last_login_at       TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now()
);

CREATE TABLE IF NOT EXISTS organization_members (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id             TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role                TEXT NOT NULL DEFAULT 'staff'
                        CHECK (role IN ('owner', 'admin', 'clinician', 'staff')),
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'invited', 'disabled')),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    PRIMARY KEY (organization_id, user_id)
);

-- Data imports. A batch records what was imported and from which files (name + sha256, never the content); import_refs
-- maps the clinic's own ids to ours (so re-running a file is idempotent and later files can reference earlier ones) and
-- remembers exactly which rows the batch created, so it can be undone while nothing depends on them.
CREATE TABLE IF NOT EXISTS import_batches (
    seq                 BIGINT GENERATED ALWAYS AS IDENTITY,      -- insertion order (created_at can tie within a millisecond)
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id             TEXT REFERENCES users(id) ON DELETE SET NULL,
    status              TEXT NOT NULL DEFAULT 'committed' CHECK (status IN ('committed', 'undone')),
    summary_json        TEXT NOT NULL CHECK (rq_is_json(summary_json)),
    files_json          TEXT NOT NULL CHECK (rq_is_json(files_json)),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    undone_at           TEXT,
    undone_by_user_id   TEXT REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS import_refs (
    batch_id            TEXT NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    kind                TEXT NOT NULL CHECK (kind IN ('patient', 'episode', 'visit', 'consent_event', 'treatment')),
    external_id         TEXT,                    -- the clinic's own id from the file (NULL for consent events / treatments)
    entity_id           TEXT NOT NULL,
    created             INTEGER NOT NULL DEFAULT 1 CHECK (created IN (0, 1)),   -- 0 = matched an existing row: undo never deletes it
    PRIMARY KEY (batch_id, kind, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_import_refs_entity ON import_refs (entity_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_import_refs_external ON import_refs (organization_id, kind, external_id) WHERE external_id IS NOT NULL;

-- Exists only inside the undo transaction; see trg_consent_events_no_delete.
CREATE TABLE IF NOT EXISTS import_undo_scope (batch_id TEXT PRIMARY KEY);

-- Sign-in. Secrets live apart from users, which many tables reference.
CREATE TABLE IF NOT EXISTS user_credentials (
    user_id             TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    password_hash       TEXT NOT NULL,           -- scrypt$n$r$p$salt$hash; never the password
    must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
    failed_attempts     INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    locked_until        TEXT,
    password_changed_at TEXT NOT NULL DEFAULT rq_now()
);

-- Server-side sessions. id = sha256(token); the token itself exists only in the user's cookie.
-- organization_id is the clinic the person is currently working in (NULL for platform admins).
CREATE TABLE IF NOT EXISTS user_sessions (
    id                  TEXT PRIMARY KEY,
    user_id             TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    organization_id     TEXT REFERENCES organizations(id) ON DELETE CASCADE,
    csrf_token          TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    last_seen_at        TEXT NOT NULL DEFAULT rq_now(),
    expires_at          TEXT NOT NULL,
    revoked_at          TEXT,
    ip                  TEXT,
    user_agent          TEXT
);

-- Platform administrators manage master data and have NO clinic access: a user is either a platform admin or a clinic
-- member, never both (enforced by the two triggers below).
CREATE TABLE IF NOT EXISTS platform_admins (
    user_id             TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email               citext NOT NULL,
    ip                  TEXT,
    succeeded           INTEGER NOT NULL CHECK (succeeded IN (0, 1)),
    at                  TEXT NOT NULL DEFAULT rq_now()
);


-- Patient phone is stored as entered (not normalised) and is deliberately NOT
-- unique: real intake data has formatting variants, shared family phones and
-- placeholder numbers. Identity resolution (Track D) deals with that; it is not
-- the database's job to guess.
CREATE TABLE IF NOT EXISTS patients (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    phone               TEXT NOT NULL,
    name                TEXT,
    email               TEXT,
    date_of_birth       TEXT,
    preferred_channel   TEXT NOT NULL DEFAULT 'whatsapp'
                        CHECK (preferred_channel IN ('whatsapp', 'email', 'sms', 'phone', 'none')),
    -- Current state only; the history lives in consent_events.
    communication_consent_status TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (communication_consent_status IN ('unknown', 'granted', 'revoked')),
    communication_consent_at TEXT,
    communication_consent_source TEXT,
    notes               TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id)
);

CREATE TABLE IF NOT EXISTS leads (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    phone               TEXT NOT NULL,
    name                TEXT,
    email               TEXT,
    source              TEXT NOT NULL DEFAULT 'unknown',
    status              TEXT NOT NULL DEFAULT 'new'
                        CHECK (status IN ('new', 'contacted', 'follow_up', 'converted', 'lost')),
    notes               TEXT,
    converted_patient_id TEXT,
    converted_at        TEXT,
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, phone),
    -- Composite FK: a lead can only convert into a patient of the same organization.
    FOREIGN KEY (organization_id, converted_patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    -- Converted <=> both conversion fields set.
    CHECK (
        (status = 'converted' AND converted_patient_id IS NOT NULL AND converted_at IS NOT NULL)
        OR
        (status <> 'converted' AND converted_patient_id IS NULL AND converted_at IS NULL)
    )
);

-- Treatment master data. A clinic belongs to one CATEGORY; the category's master treatments seed the
-- clinic's own list (clinic_treatments). Episodes reference the clinic's entry by id, so renaming a treatment is one
-- UPDATE and reports can group by master_treatment_id across clinics (custom entries have no master).
CREATE TABLE IF NOT EXISTS treatment_categories (
    key                 TEXT PRIMARY KEY,
    label               TEXT NOT NULL,
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

CREATE TABLE IF NOT EXISTS master_treatments (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category            TEXT NOT NULL REFERENCES treatment_categories(key) ON DELETE RESTRICT,
    name                citext NOT NULL,
    sort_order          INTEGER NOT NULL DEFAULT 0,
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (category, name)
);

CREATE TABLE IF NOT EXISTS clinic_settings (
    organization_id     TEXT PRIMARY KEY REFERENCES organizations(id) ON DELETE RESTRICT,
    category            TEXT NOT NULL REFERENCES treatment_categories(key) ON DELETE RESTRICT,
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

-- A clinic's own treatment list. Rows are never deleted (retire = active 0), so episode references cannot dangle.
CREATE TABLE IF NOT EXISTS clinic_treatments (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    name                citext NOT NULL,
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    source              TEXT NOT NULL DEFAULT 'default' CHECK (source IN ('default', 'existing', 'custom')),
    master_treatment_id INTEGER REFERENCES master_treatments(id) ON DELETE RESTRICT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, name)
);

-- More than one open episode per patient is allowed (concurrent treatments);
-- "one open episode" is a service-level rule, not a constraint.
CREATE TABLE IF NOT EXISTS treatment_episodes (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    patient_id          TEXT NOT NULL,
    title               TEXT NOT NULL,
    treatment_type      TEXT,   -- name snapshot at the time; clinic_treatment_id is the source of truth
    clinic_treatment_id INTEGER REFERENCES clinic_treatments(id) ON DELETE RESTRICT,
    status              TEXT NOT NULL DEFAULT 'enquiry'
                        CHECK (status IN ('enquiry', 'contacted', 'booked', 'active', 'completed', 'lost')),
    source              TEXT NOT NULL DEFAULT 'unknown',
    started_at          TEXT NOT NULL DEFAULT rq_now(),
    closed_at           TEXT,
    next_follow_up_at   TEXT,
    notes               TEXT,
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    UNIQUE (organization_id, id),
    -- Closed <=> closed_at set.
    CHECK ((status IN ('completed', 'lost')) = (closed_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS visits (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    treatment_episode_id TEXT NOT NULL,
    visit_date          TEXT NOT NULL CHECK (rq_is_ts(visit_date)),
    status              TEXT NOT NULL DEFAULT 'scheduled'
                        CHECK (status IN ('scheduled', 'completed', 'cancelled', 'no_show')),
    revenue_amount_paise INTEGER CHECK (revenue_amount_paise IS NULL OR revenue_amount_paise >= 0),
    currency_code       TEXT NOT NULL DEFAULT 'INR' CHECK (length(currency_code) = 3),
    notes               TEXT,
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, treatment_episode_id)
        REFERENCES treatment_episodes(organization_id, id) ON DELETE RESTRICT,
    UNIQUE (organization_id, id)
);

-- Who sees patients, and when they work. A clinic with no providers keeps working exactly as before (visits.provider_id stays NULL).
CREATE TABLE IF NOT EXISTS providers (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    display_name        TEXT NOT NULL CHECK (length(display_name) BETWEEN 2 AND 100),
    role                TEXT NOT NULL DEFAULT 'dentist' CHECK (length(role) BETWEEN 1 AND 40),
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, display_name)
);

-- Working blocks in clinic-local time. weekday: 0 = Monday ... 6 = Sunday. A lunch break is simply two blocks.
CREATE TABLE IF NOT EXISTS provider_hours (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    provider_id         TEXT NOT NULL,
    weekday             INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time          TEXT NOT NULL CHECK (start_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    end_time            TEXT NOT NULL CHECK (end_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    PRIMARY KEY (organization_id, provider_id, weekday, start_time),
    FOREIGN KEY (organization_id, provider_id) REFERENCES providers(organization_id, id) ON DELETE CASCADE,
    CHECK (start_time < end_time)
);

-- Additive: existing visits keep NULLs. duration_minutes NULL means the default slot length (30).
ALTER TABLE visits ADD COLUMN IF NOT EXISTS provider_id TEXT;
ALTER TABLE visits ADD COLUMN IF NOT EXISTS duration_minutes INTEGER CHECK (duration_minutes IS NULL OR duration_minutes BETWEEN 5 AND 480);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'visits_provider_fk') THEN
        ALTER TABLE visits ADD CONSTRAINT visits_provider_fk FOREIGN KEY (organization_id, provider_id)
            REFERENCES providers(organization_id, id) ON DELETE RESTRICT;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS visits_provider_idx ON visits (organization_id, provider_id, visit_date);

-- (organization_id, id, channel) lets messages prove they use their
-- conversation's channel.
CREATE TABLE IF NOT EXISTS conversations (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    patient_id          TEXT NOT NULL,
    treatment_episode_id TEXT,
    channel              TEXT NOT NULL
                         CHECK (channel IN ('whatsapp', 'sms', 'email', 'web')),
    external_conversation_id TEXT,
    status              TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'closed')),
    last_message_at     TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, treatment_episode_id)
        REFERENCES treatment_episodes(organization_id, id) ON DELETE RESTRICT,
    UNIQUE (organization_id, id, channel),
    UNIQUE (organization_id, channel, external_conversation_id)
);

-- Inbound enquiries from numbers we do not know become leads, and their conversation hangs off the lead until it converts. Additive and
-- idempotent: existing conversations keep their patient; the rule is "a patient or a lead".
ALTER TABLE conversations ALTER COLUMN patient_id DROP NOT NULL;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS lead_id TEXT;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS staff_read_at TEXT;       -- when a person last opened the thread; unread = something newer arrived
-- Who is answering. Existing threads stay with people; the assistant only takes a thread when the clinic has turned it on (clinic_agent_settings)
-- and a new conversation starts, or a person hands the thread back. handoff_* is set only when the assistant gave a thread up and a person
-- has not yet answered: it keeps the thread in the 'needs a person' queue even though the last message is ours.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS handler TEXT NOT NULL DEFAULT 'human' CHECK (handler IN ('agent', 'human'));
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS handoff_reason TEXT
    CHECK (handoff_reason IN ('opt_out', 'wants_human', 'clinical', 'complaint', 'unsupported', 'turn_limit', 'unavailable', 'error'));
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS handoff_at TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS leads_org_id_uq ON leads (organization_id, id);
-- Where a lead came from beyond the channel: for a Click-to-WhatsApp ad, Meta's ad id. Untrusted text, length-capped; first touch only.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS source_ref TEXT CHECK (length(source_ref) <= 64);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'conversations_lead_fk') THEN
        ALTER TABLE conversations ADD CONSTRAINT conversations_lead_fk FOREIGN KEY (organization_id, lead_id)
            REFERENCES leads(organization_id, id) ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'conversations_party_chk') THEN
        ALTER TABLE conversations ADD CONSTRAINT conversations_party_chk CHECK (patient_id IS NOT NULL OR lead_id IS NOT NULL);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS campaigns (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    name                TEXT NOT NULL,
    channel             TEXT NOT NULL CHECK (channel IN ('whatsapp', 'sms', 'email')),
    goal                TEXT NOT NULL
                        CHECK (goal IN ('win_back', 'follow_up', 'review_request', 'reactivation', 'announcement')),
    status              TEXT NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'scheduled', 'sent', 'cancelled')),
    template_body       TEXT,
    scheduled_at        TEXT,
    sent_at             TEXT,
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id),
    CHECK ((status = 'sent') = (sent_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS messages (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    conversation_id     TEXT NOT NULL,
    campaign_id         TEXT,
    channel             TEXT NOT NULL
                        CHECK (channel IN ('whatsapp', 'sms', 'email', 'web')),
    direction           TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    message_type        TEXT NOT NULL DEFAULT 'text'
                        CHECK (message_type IN ('text', 'template', 'image', 'document', 'audio', 'video', 'location', 'interactive', 'unknown')),
    body_text           TEXT,
    media_url            TEXT,
    provider_message_id TEXT,
    delivery_status     TEXT NOT NULL DEFAULT 'received'
                        CHECK (delivery_status IN ('received', 'queued', 'sent', 'delivered', 'read', 'failed')),
    error_code          TEXT,
    error_message       TEXT,
    sent_at             TEXT,
    delivered_at        TEXT,
    read_at             TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    -- Composite FK incl. channel: a message cannot disagree with its conversation.
    FOREIGN KEY (organization_id, conversation_id, channel)
        REFERENCES conversations(organization_id, id, channel) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, campaign_id)
        REFERENCES campaigns(organization_id, id) ON DELETE RESTRICT,
    UNIQUE (organization_id, channel, provider_message_id),
    CHECK (campaign_id IS NULL OR direction = 'outbound')
);

ALTER TABLE messages ADD COLUMN IF NOT EXISTS sent_by TEXT CHECK (sent_by IN ('staff', 'agent'));      -- outbound only; NULL on older rows and on sequence sends

CREATE TABLE IF NOT EXISTS reminders (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    patient_id          TEXT,
    treatment_episode_id TEXT,
    visit_id            TEXT,
    assigned_user_id    TEXT,
    reminder_type       TEXT NOT NULL
                        CHECK (reminder_type IN ('follow_up', 'appointment', 'birthday', 'anniversary', 'review', 'custom')),
    title               TEXT NOT NULL,
    body                TEXT,
    due_at              TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'completed', 'dismissed', 'cancelled')),
    completed_at        TEXT,
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, treatment_episode_id)
        REFERENCES treatment_episodes(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, visit_id)
        REFERENCES visits(organization_id, id) ON DELETE RESTRICT,
    -- The assignee must be a member of the same organization.
    FOREIGN KEY (organization_id, assigned_user_id)
        REFERENCES organization_members(organization_id, user_id) ON DELETE RESTRICT,
    CHECK (patient_id IS NOT NULL OR treatment_episode_id IS NOT NULL OR visit_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS notifications (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id             TEXT REFERENCES users(id) ON DELETE SET NULL,
    type                TEXT NOT NULL,
    title               TEXT NOT NULL,
    body                TEXT NOT NULL,
    reference_type      TEXT,
    reference_id        TEXT,
    is_read             INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
    read_at             TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

CREATE TABLE IF NOT EXISTS reviews (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    patient_id          TEXT NOT NULL,
    treatment_episode_id TEXT,
    visit_id            TEXT,
    rating              INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    feedback_text       TEXT,
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'requested', 'received', 'published', 'skipped')),
    destination         TEXT NOT NULL DEFAULT 'google'
                        CHECK (destination IN ('google', 'internal', 'other')),
    request_sent_at     TEXT,
    received_at         TEXT,
    review_url          TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, treatment_episode_id)
        REFERENCES treatment_episodes(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, visit_id)
        REFERENCES visits(organization_id, id) ON DELETE RESTRICT
);

-- Feedback detail (additive; existing rows keep NULLs). nps_score is the 0-10 "would you recommend" answer; rating stays the 1-5 star
-- rating. source = where the answer was collected.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS nps_score INTEGER CHECK (nps_score IS NULL OR nps_score BETWEEN 0 AND 10);
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS source TEXT CHECK (source IS NULL OR source IN ('sms', 'whatsapp', 'email', 'in_clinic'));
CREATE UNIQUE INDEX IF NOT EXISTS reviews_org_id_uq ON reviews (organization_id, id);

-- Short controlled labels for what a patient mentioned (the vocabulary lives in the application: retainiq/transactions/feedback.py).
CREATE TABLE IF NOT EXISTS review_tags (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    review_id           TEXT NOT NULL,
    tag                 TEXT NOT NULL CHECK (length(tag) BETWEEN 1 AND 40),
    PRIMARY KEY (organization_id, review_id, tag),
    FOREIGN KEY (organization_id, review_id) REFERENCES reviews(organization_id, id) ON DELETE CASCADE
);

-- Append-only consent history; patients.communication_consent_* mirrors the latest row.
CREATE TABLE IF NOT EXISTS consent_events (
    seq                 BIGINT GENERATED ALWAYS AS IDENTITY,      -- insertion order (recorded_at can tie within a millisecond)
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    patient_id          TEXT NOT NULL,
    channel             TEXT NOT NULL CHECK (channel IN ('whatsapp', 'sms', 'email', 'any')),
    status              TEXT NOT NULL CHECK (status IN ('granted', 'revoked')),
    source              TEXT NOT NULL,
    recorded_at         TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT
);

-- Segment specs are strict-schema JSON (validated by the application / Track B);
-- membership is a snapshot, not a live query.
CREATE TABLE IF NOT EXISTS segments (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    name                TEXT NOT NULL,
    spec_json           TEXT NOT NULL CHECK (rq_is_json(spec_json)),
    created_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id)
);

CREATE TABLE IF NOT EXISTS segment_members (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    segment_id          TEXT NOT NULL,
    patient_id          TEXT NOT NULL,
    snapshot_at         TEXT NOT NULL,
    PRIMARY KEY (organization_id, segment_id, patient_id),
    FOREIGN KEY (organization_id, segment_id)
        REFERENCES segments(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, patient_id)
        REFERENCES patients(organization_id, id) ON DELETE RESTRICT
);

-- SENSITIVE: holds credentials. Must never be reachable from the analytics agent.
CREATE TABLE IF NOT EXISTS channel_accounts (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    channel             TEXT NOT NULL CHECK (channel IN ('whatsapp', 'sms', 'email')),
    display_name        TEXT,
    phone_number        TEXT,
    provider_account_id TEXT NOT NULL,
    business_account_id TEXT,
    phone_number_id     TEXT,
    encrypted_credentials TEXT,
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'active', 'error', 'disabled')),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, channel, provider_account_id)
);

-- The WhatsApp assistant, per clinic. Off by default. The text fields are what the assistant may tell a patient: written by clinic admins, never by
-- the model or by patients. A missing fact means the assistant hands that question to a person instead of answering.
CREATE TABLE IF NOT EXISTS clinic_agent_settings (
    organization_id     TEXT PRIMARY KEY REFERENCES organizations(id) ON DELETE RESTRICT,
    enabled             BOOLEAN NOT NULL DEFAULT FALSE,
    hours_text          TEXT CHECK (length(hours_text) <= 200),
    address_text        TEXT CHECK (length(address_text) <= 300),
    maps_url            TEXT CHECK (length(maps_url) <= 300 AND maps_url ~ '^https://'),
    booking_url         TEXT CHECK (length(booking_url) <= 300 AND booking_url ~ '^https://'),
    updated_at          TEXT NOT NULL DEFAULT rq_now()
);

-- What the assistant may say about a treatment: one clinic-written answer per treatment and topic. The topics are a closed list; the model picks a
-- (treatment, topic) pair and code returns this text unchanged, so no medical statement ever comes from the model.
CREATE TABLE IF NOT EXISTS treatment_faq (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    clinic_treatment_id INTEGER NOT NULL REFERENCES clinic_treatments(id) ON DELETE CASCADE,
    topic               TEXT NOT NULL CHECK (topic IN ('about', 'price', 'duration', 'sessions', 'comfort', 'downtime', 'preparation', 'aftercare')),
    answer_text         TEXT NOT NULL CHECK (length(answer_text) BETWEEN 1 AND 400),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    PRIMARY KEY (clinic_treatment_id, topic)
);
CREATE OR REPLACE FUNCTION rq_faq_same_org() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM clinic_treatments WHERE id = NEW.clinic_treatment_id AND organization_id = NEW.organization_id) THEN
        RAISE EXCEPTION 'treatment belongs to another organization' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER trg_treatment_faq_same_org BEFORE INSERT OR UPDATE ON treatment_faq FOR EACH ROW EXECUTE FUNCTION rq_faq_same_org();

-- Webhooks arrive before the tenant is resolved (organization_id nullable), so
-- de-duplication is global per provider event, not per organization.
CREATE TABLE IF NOT EXISTS webhook_events (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT REFERENCES organizations(id) ON DELETE RESTRICT,
    channel             TEXT NOT NULL,
    provider_event_id   TEXT,
    event_type          TEXT NOT NULL,
    payload_json        TEXT NOT NULL CHECK (rq_is_json(payload_json)),
    processing_status   TEXT NOT NULL DEFAULT 'pending'
                        CHECK (processing_status IN ('pending', 'processing', 'processed', 'failed', 'ignored')),
    attempts            INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    received_at         TEXT NOT NULL DEFAULT rq_now(),
    processed_at        TEXT,
    last_error          TEXT,
    UNIQUE (channel, provider_event_id)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    seq                 BIGINT GENERATED ALWAYS AS IDENTITY,      -- insertion order (created_at can tie within a millisecond)
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    user_id             TEXT REFERENCES users(id) ON DELETE SET NULL,
    action              TEXT NOT NULL,
    entity_type         TEXT NOT NULL,
    entity_id           TEXT NOT NULL,
    metadata_json       TEXT CHECK (metadata_json IS NULL OR rq_is_json(metadata_json)),
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

-- Indexes: tenant-scoped lists, dashboard widgets, message history, and the
-- child side of every composite FK (RESTRICT checks and joins would scan otherwise).
CREATE INDEX IF NOT EXISTS ix_sessions_user ON user_sessions (user_id);
CREATE INDEX IF NOT EXISTS ix_login_attempts_email_at ON login_attempts (email, at);
CREATE INDEX IF NOT EXISTS ix_leads_org_status_created
    ON leads (organization_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_leads_converted_patient
    ON leads (organization_id, converted_patient_id) WHERE converted_patient_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_patients_org_name
    ON patients (organization_id, name);
CREATE INDEX IF NOT EXISTS ix_patients_org_phone
    ON patients (organization_id, phone);
CREATE INDEX IF NOT EXISTS ix_episodes_org_status_followup
    ON treatment_episodes (organization_id, status, next_follow_up_at);
CREATE INDEX IF NOT EXISTS ix_episodes_treatment
    ON treatment_episodes (clinic_treatment_id);
CREATE INDEX IF NOT EXISTS ix_episodes_patient_started
    ON treatment_episodes (organization_id, patient_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_visits_episode_date
    ON visits (organization_id, treatment_episode_id, visit_date);
CREATE INDEX IF NOT EXISTS ix_visits_org_date_status
    ON visits (organization_id, visit_date, status);
CREATE INDEX IF NOT EXISTS ix_conversations_patient_last_message
    ON conversations (organization_id, patient_id, last_message_at DESC);
CREATE INDEX IF NOT EXISTS ix_conversations_episode
    ON conversations (organization_id, treatment_episode_id) WHERE treatment_episode_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_campaigns_org_status
    ON campaigns (organization_id, status, sent_at);
CREATE INDEX IF NOT EXISTS ix_messages_conversation_created
    ON messages (organization_id, conversation_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_messages_campaign
    ON messages (organization_id, campaign_id) WHERE campaign_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_messages_delivery_status
    ON messages (organization_id, delivery_status, created_at);
CREATE INDEX IF NOT EXISTS ix_reminders_org_due_status
    ON reminders (organization_id, due_at, status);
CREATE INDEX IF NOT EXISTS ix_reminders_patient
    ON reminders (organization_id, patient_id) WHERE patient_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_reminders_assignee
    ON reminders (organization_id, assigned_user_id, status, due_at) WHERE assigned_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_notifications_org_user_unread
    ON notifications (organization_id, user_id, is_read, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_reviews_org_status_created
    ON reviews (organization_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_reviews_patient
    ON reviews (organization_id, patient_id);
CREATE INDEX IF NOT EXISTS ix_consent_patient_recorded
    ON consent_events (organization_id, patient_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS ix_segment_members_patient
    ON segment_members (organization_id, patient_id);
CREATE INDEX IF NOT EXISTS ix_webhook_events_status_received
    ON webhook_events (processing_status, received_at);
CREATE INDEX IF NOT EXISTS ix_audit_logs_org_entity
    ON audit_logs (organization_id, entity_type, entity_id, created_at DESC);

-- Write-path proposals: the idempotency key and state of a draft -> commit. Epoch seconds (float8: float4 would lose them).
CREATE TABLE IF NOT EXISTS agent_proposals (
    id              TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    kind            TEXT NOT NULL,
    origin          TEXT NOT NULL CHECK (origin IN ('llm', 'manual')),
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'committed')),
    draft_json      TEXT,
    result_json     TEXT,
    actor           TEXT NOT NULL,
    created_at      DOUBLE PRECISION NOT NULL,
    committed_at    DOUBLE PRECISION
);

-- Platform-level audit trail for master-data changes (the clinic audit_logs table is per clinic; these are not).
CREATE TABLE IF NOT EXISTS agent_platform_audit (
    seq         BIGINT GENERATED ALWAYS AS IDENTITY,
    id          TEXT PRIMARY KEY,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT NOT NULL,
    detail_json TEXT,
    created_at  DOUBLE PRECISION NOT NULL
);

-- ---- outreach: approved templates and sequences -------------------------------------------------------------------------------
-- A clinic's own review link (used by the review-request sequence). Additive; NULL until set.
ALTER TABLE clinic_settings ADD COLUMN IF NOT EXISTS review_url TEXT CHECK (review_url IS NULL OR (review_url ~ '^https://' AND length(review_url) <= 300));

-- WhatsApp message templates the clinic created and got approved in Meta. RetainIQ only sends them by name; it never writes or submits them.
-- `variables` is the ordered list of values filled into {{1}}, {{2}}, ... (see retainiq/sequences/params.py for the allowed names).
CREATE TABLE IF NOT EXISTS message_templates (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    name                TEXT NOT NULL CHECK (name ~ '^[a-z0-9_]{1,200}$'),
    language            TEXT NOT NULL DEFAULT 'en' CHECK (language ~ '^[a-z]{2}(_[A-Z]{2})?$'),
    label               TEXT NOT NULL CHECK (length(label) BETWEEN 2 AND 80),
    body_preview        TEXT CHECK (body_preview IS NULL OR length(body_preview) <= 1000),
    variables           TEXT NOT NULL DEFAULT '[]' CHECK (rq_is_json(variables)),
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, name, language)
);

-- trigger: lapsed = no completed visit for config.months and nothing booked; after_visit = a visit was completed (optionally of certain treatments).
CREATE TABLE IF NOT EXISTS sequences (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    name                TEXT NOT NULL CHECK (length(name) BETWEEN 2 AND 80),
    kind                TEXT NOT NULL CHECK (kind IN ('recall', 'post_care', 'review_request', 'custom')),
    trigger             TEXT NOT NULL CHECK (trigger IN ('lapsed', 'after_visit')),
    config_json         TEXT NOT NULL DEFAULT '{}' CHECK (rq_is_json(config_json)),
    active              INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id),
    UNIQUE (organization_id, name)
);
-- The clinic date enrolment last ran (or the sequence was turned on). After-visit enrolment reaches back from here, so a quiet few days loses nobody.
ALTER TABLE sequences ADD COLUMN IF NOT EXISTS last_refreshed_on TEXT CHECK (last_refreshed_on ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$');

CREATE TABLE IF NOT EXISTS sequence_steps (
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    sequence_id         TEXT NOT NULL,
    position            INTEGER NOT NULL CHECK (position >= 1),
    delay_days          INTEGER NOT NULL CHECK (delay_days BETWEEN 0 AND 365),       -- days after the patient was enrolled
    template_id         TEXT NOT NULL,
    PRIMARY KEY (organization_id, sequence_id, position),
    FOREIGN KEY (organization_id, sequence_id) REFERENCES sequences(organization_id, id) ON DELETE CASCADE,
    FOREIGN KEY (organization_id, template_id) REFERENCES message_templates(organization_id, id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS sequence_enrolments (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    sequence_id         TEXT NOT NULL,
    patient_id          TEXT NOT NULL,
    source_visit_id     TEXT,                                                        -- the completed visit that triggered it (after_visit)
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'stopped')),
    steps_done          INTEGER NOT NULL DEFAULT 0 CHECK (steps_done >= 0),
    enrolled_on         TEXT NOT NULL CHECK (enrolled_on ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'),
    stopped_reason      TEXT CHECK (stopped_reason IS NULL OR length(stopped_reason) <= 60),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, id),
    FOREIGN KEY (organization_id, sequence_id) REFERENCES sequences(organization_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (organization_id, patient_id) REFERENCES patients(organization_id, id) ON DELETE RESTRICT,
    CHECK ((status = 'stopped') = (stopped_reason IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS sequence_enrolments_one_active ON sequence_enrolments (organization_id, sequence_id, patient_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS sequence_enrolments_one_per_visit ON sequence_enrolments (organization_id, sequence_id, patient_id, source_visit_id) WHERE source_visit_id IS NOT NULL;

-- One row per step that has come due: the staff queue. Nothing is sent until a person sends it.
CREATE TABLE IF NOT EXISTS sequence_step_runs (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    enrolment_id        TEXT NOT NULL,
    step_position       INTEGER NOT NULL CHECK (step_position >= 1),
    due_on              TEXT NOT NULL CHECK (due_on ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'),
    status              TEXT NOT NULL DEFAULT 'due' CHECK (status IN ('due', 'sending', 'sent', 'skipped', 'failed')),
    message_id          TEXT,
    reason              TEXT CHECK (reason IS NULL OR length(reason) <= 200),
    decided_by_user_id  TEXT REFERENCES users(id) ON DELETE SET NULL,
    decided_at          TEXT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, enrolment_id) REFERENCES sequence_enrolments(organization_id, id) ON DELETE CASCADE,
    UNIQUE (enrolment_id, step_position)
);
CREATE INDEX IF NOT EXISTS sequence_step_runs_due ON sequence_step_runs (organization_id, status, due_on);

-- ---- platform operations: plans, billing ledger, gateway probes, AI usage -------------------------------------------------
-- Platform-level (not tenant-scoped data): what a clinic pays, how the messaging providers behave, how much AI is used. None of it
-- holds patient data. The platform admin reads it only through the aggregate platform_*_v1 views, as the NOLOGIN role rq_platform.
CREATE TABLE IF NOT EXISTS plans (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    tier                TEXT NOT NULL UNIQUE CHECK (tier IN ('basic', 'pro', 'enterprise')),
    monthly_price_paise INTEGER NOT NULL CHECK (monthly_price_paise >= 0),
    message_limit       INTEGER NOT NULL CHECK (message_limit >= 0),      -- outbound messages per calendar month
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
INSERT INTO plans (id, name, tier, monthly_price_paise, message_limit) VALUES
    ('basic', 'Basic', 'basic', 299900, 2000), ('pro', 'Pro', 'pro', 799900, 10000), ('enterprise', 'Enterprise', 'enterprise', 1999900, 50000)
ON CONFLICT (id) DO NOTHING;

-- One subscription per clinic. trial and cancelled do not count towards MRR; active and past_due do.
CREATE TABLE IF NOT EXISTS subscriptions (
    organization_id     TEXT PRIMARY KEY REFERENCES organizations(id) ON DELETE RESTRICT,
    plan_id             TEXT NOT NULL REFERENCES plans(id) ON DELETE RESTRICT,
    status              TEXT NOT NULL CHECK (status IN ('trial', 'active', 'past_due', 'cancelled')),
    started_at          TEXT NOT NULL DEFAULT rq_now(),
    trial_ends_at       TEXT,
    cancelled_at        TEXT,
    updated_at          TEXT NOT NULL DEFAULT rq_now(),
    CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL))
);

-- Append-only ledger of subscription changes; MRR movement is read from here (positive = more recurring revenue).
CREATE TABLE IF NOT EXISTS subscription_events (
    seq                 BIGINT GENERATED ALWAYS AS IDENTITY,
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    kind                TEXT NOT NULL CHECK (kind IN ('started', 'upgraded', 'downgraded', 'cancelled', 'reactivated')),
    from_plan_id        TEXT REFERENCES plans(id) ON DELETE RESTRICT,
    to_plan_id          TEXT REFERENCES plans(id) ON DELETE RESTRICT,
    mrr_delta_paise     INTEGER NOT NULL,
    occurred_at         TEXT NOT NULL DEFAULT rq_now(),
    recorded_by         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    period              TEXT NOT NULL CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    amount_paise        INTEGER NOT NULL CHECK (amount_paise >= 0),
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'paid', 'void')),
    due_on              TEXT NOT NULL CHECK (due_on ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'),
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    UNIQUE (organization_id, period),
    UNIQUE (organization_id, id)
);

-- Money received (or a failed attempt) against an invoice, recorded by a platform admin. No card or bank details are ever stored;
-- external_ref is for a bank/UPI reference or, later, a payment provider's id.
CREATE TABLE IF NOT EXISTS payments (
    seq                 BIGINT GENERATED ALWAYS AS IDENTITY,
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    invoice_id          TEXT NOT NULL,
    amount_paise        INTEGER NOT NULL CHECK (amount_paise >= 0),
    status              TEXT NOT NULL CHECK (status IN ('paid', 'failed', 'pending')),
    external_ref        TEXT CHECK (external_ref IS NULL OR length(external_ref) <= 80),
    note                TEXT CHECK (note IS NULL OR length(note) <= 200),
    next_followup_on    TEXT CHECK (next_followup_on IS NULL OR next_followup_on ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'),
    recorded_by         TEXT NOT NULL,
    recorded_at         TEXT NOT NULL DEFAULT rq_now(),
    FOREIGN KEY (organization_id, invoice_id) REFERENCES invoices(organization_id, id) ON DELETE RESTRICT
);

-- One row per health check of a messaging provider (written by the messaging gateway).
CREATE TABLE IF NOT EXISTS gateway_probes (
    id                  TEXT PRIMARY KEY,
    provider            TEXT NOT NULL CHECK (provider IN ('whatsapp', 'sms', 'email')),
    probed_at           TEXT NOT NULL DEFAULT rq_now(),
    latency_ms          INTEGER NOT NULL CHECK (latency_ms >= 0),
    ok                  INTEGER NOT NULL CHECK (ok IN (0, 1)),
    error               TEXT CHECK (error IS NULL OR length(error) <= 200)
);
CREATE INDEX IF NOT EXISTS gateway_probes_idx ON gateway_probes (provider, probed_at);

-- One row per LLM-backed request. Counts only: never the prompt, the answer or any patient text.
CREATE TABLE IF NOT EXISTS llm_usage (
    id                  TEXT PRIMARY KEY,
    organization_id     TEXT REFERENCES organizations(id) ON DELETE SET NULL,
    feature             TEXT NOT NULL CHECK (feature IN ('agent', 'draft', 'import_convert', 'intent_classifier', 'whatsapp_agent', 'opspilot')),
    total_tokens        INTEGER NOT NULL CHECK (total_tokens >= 0),
    created_at          TEXT NOT NULL DEFAULT rq_now()
);
-- Widens the list on databases created before the newest feature ('opspilot') existed (the insert was refused, and usage logging swallows errors). No rows change.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'llm_usage'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%opspilot%') THEN
        ALTER TABLE llm_usage DROP CONSTRAINT IF EXISTS llm_usage_feature_check;
        ALTER TABLE llm_usage ADD CONSTRAINT llm_usage_feature_check
            CHECK (feature IN ('agent', 'draft', 'import_convert', 'intent_classifier', 'whatsapp_agent', 'opspilot'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS llm_usage_idx ON llm_usage (created_at);

-- Predicted intent of an inbound message and, once a person reviews it, the corrected one. Accuracy = predictions a person confirmed.
CREATE TABLE IF NOT EXISTS intent_labels (
    message_id          TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    organization_id     TEXT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    predicted           TEXT NOT NULL CHECK (length(predicted) BETWEEN 1 AND 40),
    corrected           TEXT CHECK (corrected IS NULL OR length(corrected) BETWEEN 1 AND 40),
    created_at          TEXT NOT NULL DEFAULT rq_now()
);

-- The role the platform panel reads as: no table privileges at all. platform_views.py grants it SELECT on the aggregate views only.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rq_platform') THEN
        CREATE ROLE rq_platform NOLOGIN NOINHERIT;
    END IF;
END $$;
DO $$ BEGIN EXECUTE format('GRANT rq_platform TO %I', current_user); END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM rq_platform;

-- A person recorded that they sent a follow-up reminder (idempotent on the client's key).
CREATE TABLE IF NOT EXISTS agent_reminder_sends (
    id              TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    reminder_id     TEXT NOT NULL,
    patient_id      TEXT NOT NULL,
    channel         TEXT NOT NULL,
    message         TEXT,
    actor           TEXT NOT NULL,
    created_at      DOUBLE PRECISION NOT NULL
);

-- ---- triggers -------------------------------------------------------------------------------------------------------
-- updated_at maintenance: an explicit updated_at write wins; otherwise it is stamped. rq.skip_touch=1 (transaction-local)
-- turns the stamping off for maintenance changes that are not edits.
CREATE OR REPLACE FUNCTION rq_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.updated_at IS NOT DISTINCT FROM OLD.updated_at AND COALESCE(current_setting('rq.skip_touch', true), '') <> '1' THEN
        NEW.updated_at := rq_now();
    END IF;
    RETURN NEW;
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['organizations', 'users', 'patients', 'leads', 'treatment_episodes', 'visits',
                             'conversations', 'campaigns', 'reminders', 'channel_accounts', 'providers'] LOOP
        EXECUTE format('CREATE OR REPLACE TRIGGER %I BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION rq_touch()',
                       'trg_' || t || '_touch', t);
    END LOOP;
END $$;

-- Integrity violations raised by triggers carry SQLSTATE 23000 so they surface as IntegrityError, like a constraint.
-- An episode may only reference a treatment of its own clinic (the id is global, the tenant check is not a FK).
CREATE OR REPLACE FUNCTION rq_episode_treatment_same_org() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.clinic_treatment_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM clinic_treatments WHERE id = NEW.clinic_treatment_id AND organization_id = NEW.organization_id) THEN
        RAISE EXCEPTION 'treatment belongs to another organization' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER trg_episode_treatment_same_org_ins BEFORE INSERT ON treatment_episodes
    FOR EACH ROW EXECUTE FUNCTION rq_episode_treatment_same_org();
CREATE OR REPLACE TRIGGER trg_episode_treatment_same_org_upd BEFORE UPDATE OF clinic_treatment_id, organization_id ON treatment_episodes
    FOR EACH ROW EXECUTE FUNCTION rq_episode_treatment_same_org();

-- A platform administrator is not a clinic member, and vice versa.
CREATE OR REPLACE FUNCTION rq_platform_admin_not_member() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM organization_members WHERE user_id = NEW.user_id) THEN
        RAISE EXCEPTION 'a platform administrator cannot belong to a clinic' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE FUNCTION rq_member_not_platform_admin() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM platform_admins WHERE user_id = NEW.user_id) THEN
        RAISE EXCEPTION 'a platform administrator cannot belong to a clinic' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER trg_platform_admin_not_member BEFORE INSERT ON platform_admins
    FOR EACH ROW EXECUTE FUNCTION rq_platform_admin_not_member();
CREATE OR REPLACE TRIGGER trg_member_not_platform_admin BEFORE INSERT ON organization_members
    FOR EACH ROW EXECUTE FUNCTION rq_member_not_platform_admin();

-- Append-only tables.
CREATE OR REPLACE FUNCTION rq_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END $$;
-- consent_events is append-only with ONE narrow exemption: rows that an import batch itself recorded may be deleted, but
-- only while that batch is being undone (its id is in import_undo_scope, which exists only inside the undo transaction).
CREATE OR REPLACE FUNCTION rq_consent_events_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM import_refs r JOIN import_undo_scope u ON u.batch_id = r.batch_id
               WHERE r.kind = 'consent_event' AND r.entity_id = OLD.id AND r.created = 1) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'consent_events is append-only' USING ERRCODE = 'integrity_constraint_violation';
END $$;
CREATE OR REPLACE TRIGGER trg_consent_events_no_update BEFORE UPDATE ON consent_events
    FOR EACH ROW EXECUTE FUNCTION rq_append_only();
CREATE OR REPLACE TRIGGER trg_consent_events_no_delete BEFORE DELETE ON consent_events
    FOR EACH ROW EXECUTE FUNCTION rq_consent_events_delete();
CREATE OR REPLACE TRIGGER trg_consent_events_no_truncate BEFORE TRUNCATE ON consent_events
    FOR EACH STATEMENT EXECUTE FUNCTION rq_append_only();
CREATE OR REPLACE TRIGGER trg_audit_logs_no_update BEFORE UPDATE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION rq_append_only();
CREATE OR REPLACE TRIGGER trg_audit_logs_no_delete BEFORE DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION rq_append_only();
CREATE OR REPLACE TRIGGER trg_audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION rq_append_only();

-- ---- read-only analytics role ---------------------------------------------------------------------------------------
-- rq_reader cannot log in; the application connects as its normal role and does SET LOCAL ROLE rq_reader for a query.
-- It has NO table privileges except the columns the approved views read, and row-level security restricts every one of
-- those tables to the clinic in rq.tenant. The views are security_invoker, so Postgres itself enforces both limits even if
-- a query somehow got past the application's SQL policy.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rq_reader') THEN
        CREATE ROLE rq_reader NOLOGIN NOINHERIT;
    END IF;
END $$;
DO $$ BEGIN EXECUTE format('GRANT rq_reader TO %I', current_user); END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM rq_reader;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['patients', 'treatment_episodes', 'clinic_treatments', 'visits', 'campaigns', 'messages',
                             'conversations', 'reviews', 'review_tags', 'providers', 'provider_hours', 'consent_events',
                             'sequences', 'sequence_enrolments', 'sequence_step_runs'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS rq_reader_tenant ON %I', t);
        EXECUTE format('CREATE POLICY rq_reader_tenant ON %I FOR SELECT TO rq_reader USING (organization_id = rq_tenant())', t);
    END LOOP;
END $$;

GRANT SELECT (id, organization_id, name, preferred_channel, communication_consent_status, created_at) ON patients TO rq_reader;
GRANT SELECT (id, organization_id, patient_id, treatment_type, clinic_treatment_id, status, source, started_at, closed_at,
              next_follow_up_at) ON treatment_episodes TO rq_reader;
GRANT SELECT (id, organization_id, name, master_treatment_id) ON clinic_treatments TO rq_reader;
GRANT SELECT (id, category, name) ON master_treatments TO rq_reader;
GRANT SELECT (id, organization_id, treatment_episode_id, visit_date, status, revenue_amount_paise, provider_id, duration_minutes) ON visits TO rq_reader;
GRANT SELECT (id, organization_id, display_name, role, active) ON providers TO rq_reader;
GRANT SELECT (organization_id, provider_id, weekday, start_time, end_time) ON provider_hours TO rq_reader;
GRANT SELECT (id, organization_id, name, channel, goal, status, sent_at) ON campaigns TO rq_reader;
GRANT SELECT (id, organization_id, source, source_ref, status, converted_patient_id, converted_at, created_at) ON leads TO rq_reader;      -- no phone, name, email or notes
GRANT SELECT (id, organization_id, conversation_id, campaign_id, channel, direction, delivery_status, sent_at, read_at, created_at)
    ON messages TO rq_reader;
GRANT SELECT (id, organization_id, patient_id, channel, status, last_message_at) ON conversations TO rq_reader;
GRANT SELECT (id, organization_id, patient_id, treatment_episode_id, rating, nps_score, source, status, destination, received_at) ON reviews TO rq_reader;
GRANT SELECT (organization_id, review_id, tag) ON review_tags TO rq_reader;
GRANT SELECT (id, organization_id, name, kind, trigger, active) ON sequences TO rq_reader;
GRANT SELECT (id, organization_id, sequence_id, status, stopped_reason) ON sequence_enrolments TO rq_reader;
GRANT SELECT (organization_id, enrolment_id, status) ON sequence_step_runs TO rq_reader;
GRANT SELECT (organization_id, patient_id, status, recorded_at) ON consent_events TO rq_reader;

-- Requests to join from the public page: business contact details only, never patient data. Read and decided by the platform
-- admin; rq_reader has no grant on it. A rejected request is deleted.
CREATE TABLE IF NOT EXISTS signup_requests (
    id                  TEXT PRIMARY KEY,
    clinic_name         TEXT NOT NULL CHECK (length(clinic_name) BETWEEN 2 AND 120),
    city                TEXT NOT NULL,
    contact_name        TEXT NOT NULL,
    email               citext NOT NULL,
    phone               TEXT,
    place_id            TEXT,                -- unused since the rating lookup was removed; kept because live databases have it
    status              TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved')),
    organization_id     TEXT REFERENCES organizations(id) ON DELETE RESTRICT,
    created_at          TEXT NOT NULL DEFAULT rq_now(),
    decided_at          TEXT,
    decided_by          TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS signup_requests_pending_email ON signup_requests(email) WHERE status = 'pending';
