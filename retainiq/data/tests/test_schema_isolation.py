"""Cross-tenant and invariant tests for the unified RetainIQ schema."""
import pytest

from retainiq.data import db as pg

IntegrityError = pg.IntegrityError


@pytest.fixture
def db(schema_db):
    schema_db.execute("""
        INSERT INTO organizations (id, name, slug) VALUES ('o1', 'A', 'a'), ('o2', 'B', 'b');
        INSERT INTO users (id, email, full_name) VALUES ('u1', 'u1@example.org', 'U1');
        INSERT INTO organization_members (organization_id, user_id) VALUES ('o2', 'u1');
        INSERT INTO patients (id, organization_id, phone) VALUES ('p1', 'o1', '1'), ('p2', 'o2', '2');
        INSERT INTO treatment_episodes (id, organization_id, patient_id, title) VALUES ('e2', 'o2', 'p2', 't');
        INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date)
            VALUES ('v2', 'o2', 'e2', '2026-01-01T10:00:00Z');
    """)
    return schema_db


def test_lead_cannot_convert_to_other_org_patient_on_insert(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO leads (id, organization_id, phone, status, converted_patient_id, converted_at) "
                   "VALUES ('l', 'o1', '9', 'converted', 'p2', '2026-01-01T00:00:00Z')")


def test_lead_cannot_convert_to_other_org_patient_on_update(db):
    db.execute("INSERT INTO leads (id, organization_id, phone) VALUES ('l', 'o1', '9')")
    with pytest.raises(IntegrityError):
        db.execute("UPDATE leads SET status='converted', converted_patient_id='p2', "
                   "converted_at='2026-01-01T00:00:00Z' WHERE id='l'")


def test_lead_conversion_fields_must_match_status(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO leads (id, organization_id, phone, status, converted_patient_id) "
                   "VALUES ('l', 'o1', '9', 'new', 'p1')")


def test_reminder_cannot_reference_other_org_visit(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO reminders (id, organization_id, patient_id, visit_id, reminder_type, title, due_at) "
                   "VALUES ('r', 'o1', 'p1', 'v2', 'custom', 't', '2026-01-02T00:00:00Z')")


def test_review_cannot_reference_other_org_visit(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO reviews (id, organization_id, patient_id, visit_id) VALUES ('r', 'o1', 'p1', 'v2')")


def test_reminder_assignee_must_be_member_of_same_org(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO reminders (id, organization_id, patient_id, assigned_user_id, reminder_type, title, due_at) "
                   "VALUES ('r', 'o1', 'p1', 'u1', 'custom', 't', '2026-01-02T00:00:00Z')")


def test_message_channel_must_match_conversation(db):
    db.execute("INSERT INTO conversations (id, organization_id, patient_id, channel) VALUES ('c', 'o1', 'p1', 'whatsapp')")
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction) "
                   "VALUES ('m', 'o1', 'c', 'sms', 'outbound')")


def test_message_cannot_reference_other_org_campaign(db):
    db.execute("INSERT INTO campaigns (id, organization_id, name, channel, goal) VALUES ('k2', 'o2', 'x', 'whatsapp', 'win_back')")
    db.execute("INSERT INTO conversations (id, organization_id, patient_id, channel) VALUES ('c', 'o1', 'p1', 'whatsapp')")
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO messages (id, organization_id, conversation_id, campaign_id, channel, direction) "
                   "VALUES ('m', 'o1', 'c', 'k2', 'whatsapp', 'outbound')")


def test_episode_closed_iff_closed_at(db):
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, status, closed_at) "
                   "VALUES ('e', 'o1', 'p1', 't', 'active', '2026-01-01T00:00:00Z')")


def test_concurrent_open_episodes_allowed(db):
    for i in (1, 2):
        db.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, status) "
                   f"VALUES ('x{i}', 'o1', 'p1', 't', 'active')")


def test_duplicate_patient_phone_allowed(db):
    db.execute("INSERT INTO patients (id, organization_id, phone) VALUES ('p1b', 'o1', '1')")


def test_updated_at_is_maintained(db):
    db.execute("UPDATE patients SET updated_at = '2000-01-01T00:00:00.000Z' WHERE id='p1'")
    db.execute("UPDATE patients SET name = 'x' WHERE id='p1'")
    assert db.execute("SELECT updated_at FROM patients WHERE id='p1'").fetchone()[0] > '2000-01-01'


def test_consent_and_audit_are_append_only(db):
    db.execute("INSERT INTO consent_events (id, organization_id, patient_id, channel, status, source) "
               "VALUES ('c', 'o1', 'p1', 'any', 'granted', 'form')")
    with pytest.raises(IntegrityError):
        db.execute("UPDATE consent_events SET status='revoked' WHERE id='c'")
    with pytest.raises(IntegrityError):
        db.execute("DELETE FROM consent_events WHERE id='c'")


# ---------------------------------------------------------------- treatment master data
@pytest.fixture
def treatments(db):
    db.execute("""
        INSERT INTO treatment_categories (key, label) VALUES ('dental', 'Dental'), ('derm', 'Dermatology');
        INSERT INTO master_treatments (category, name) VALUES ('dental', 'Root canal'), ('derm', 'Peel');
        INSERT INTO clinic_settings (organization_id, category) VALUES ('o1', 'dental'), ('o2', 'derm');
        INSERT INTO clinic_treatments (organization_id, name, master_treatment_id)
            SELECT o, n, (SELECT id FROM master_treatments WHERE name = n) FROM (VALUES ('o1', 'Root canal'), ('o2', 'Peel')) v(o, n);
    """)
    ids = dict(db.execute("SELECT organization_id, id FROM clinic_treatments").fetchall())
    db.t1, db.t2 = ids["o1"], ids["o2"]
    return db


def test_episode_can_reference_its_own_organizations_treatment(treatments):
    treatments.execute(f"INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id) VALUES ('e', 'o1', 'p1', 't', {treatments.t1})")


def test_episode_treatment_is_optional(treatments):
    treatments.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title) VALUES ('e', 'o1', 'p1', 't')")


def test_episode_cannot_reference_another_organizations_treatment_on_insert(treatments):
    with pytest.raises(IntegrityError, match="another organization"):
        treatments.execute(f"INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id) VALUES ('e', 'o1', 'p1', 't', {treatments.t2})")


def test_episode_cannot_be_repointed_to_another_organizations_treatment(treatments):
    treatments.execute(f"INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id) VALUES ('e', 'o1', 'p1', 't', {treatments.t1})")
    with pytest.raises(IntegrityError, match="another organization"):
        treatments.execute(f"UPDATE treatment_episodes SET clinic_treatment_id = {treatments.t2} WHERE id = 'e'")


def test_episode_cannot_reference_a_missing_treatment(treatments):
    with pytest.raises(IntegrityError):
        treatments.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id) VALUES ('e', 'o1', 'p1', 't', 999)")


def test_a_referenced_treatment_cannot_be_deleted(treatments):
    treatments.execute(f"INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id) VALUES ('e', 'o1', 'p1', 't', {treatments.t1})")
    with pytest.raises(IntegrityError):
        treatments.execute(f"DELETE FROM clinic_treatments WHERE id = {treatments.t1}")      # retire (active = 0) instead; references can never dangle


def test_treatment_names_are_unique_per_clinic_ignoring_case_but_not_across_clinics(treatments):
    with pytest.raises(IntegrityError):
        treatments.execute("INSERT INTO clinic_treatments (organization_id, name) VALUES ('o1', 'ROOT CANAL')")
    treatments.execute("INSERT INTO clinic_treatments (organization_id, name) VALUES ('o2', 'Root canal')")


def test_master_names_unique_per_category_and_clinic_must_have_a_known_category(treatments):
    with pytest.raises(IntegrityError):
        treatments.execute("INSERT INTO master_treatments (category, name) VALUES ('dental', 'root canal')")
    treatments.execute("INSERT INTO master_treatments (category, name) VALUES ('derm', 'Root canal')")
    treatments.execute("INSERT INTO organizations (id, name, slug) VALUES ('o3', 'C', 'c')")
    with pytest.raises(IntegrityError):
        treatments.execute("INSERT INTO clinic_settings (organization_id, category) VALUES ('o3', 'nonsense')")


def test_clinic_treatment_source_is_constrained(treatments):
    with pytest.raises(IntegrityError):
        treatments.execute("INSERT INTO clinic_treatments (organization_id, name, source) VALUES ('o1', 'X Y', 'made_up')")


# ---- feedback detail: NPS, source, tags ------------------------------------------------------------------------------
def test_review_tags_cannot_point_at_another_clinics_review(db):
    db.execute("INSERT INTO reviews (id, organization_id, patient_id, visit_id) VALUES ('r2', 'o2', 'p2', 'v2')")
    db.execute("INSERT INTO review_tags (organization_id, review_id, tag) VALUES ('o2', 'r2', 'staff')")      # own clinic: fine
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO review_tags (organization_id, review_id, tag) VALUES ('o1', 'r2', 'staff')")


def test_nps_and_source_are_range_checked(db):
    for i, (col, bad) in enumerate((("nps_score", "11"), ("nps_score", "-1"), ("source", "'carrier_pigeon'"))):
        with pytest.raises(IntegrityError):
            db.execute(f"INSERT INTO reviews (id, organization_id, patient_id, {col}) VALUES ('rx{i}', 'o2', 'p2', {bad})")


def test_reader_sees_only_its_tenants_tags_and_no_review_text(db):
    db.execute("INSERT INTO reviews (id, organization_id, patient_id, feedback_text) VALUES ('r1', 'o1', 'p1', 'secret')")
    db.execute("INSERT INTO reviews (id, organization_id, patient_id) VALUES ('r2', 'o2', 'p2')")
    db.execute("INSERT INTO review_tags (organization_id, review_id, tag) VALUES ('o1', 'r1', 'staff'), ('o2', 'r2', 'pricing')")
    db.execute("BEGIN")
    db.execute("SET LOCAL ROLE rq_reader")
    db.execute("SELECT set_config('rq.tenant', 'o1', true)")
    assert db.execute("SELECT tag FROM review_tags").fetchall() == [("staff",)]
    db.execute("ROLLBACK")
    db.execute("BEGIN")
    db.execute("SET LOCAL ROLE rq_reader")
    with pytest.raises(pg.Error, match="permission denied"):
        db.execute("SELECT feedback_text FROM reviews")
    db.execute("ROLLBACK")


def test_an_existing_database_gains_the_feedback_columns_without_losing_rows(db):
    """Live databases already have `reviews`; applying the new schema must add columns and keep every row."""
    from retainiq.data.master_data import apply_schema
    db.execute("INSERT INTO reviews (id, organization_id, patient_id, rating, status, received_at) "
               "VALUES ('old', 'o1', 'p1', 4, 'received', '2026-01-02T00:00:00Z')")
    db.execute("DROP VIEW feedback_v1; DROP TABLE review_tags; DROP VIEW reviews_v1; "
               "DROP INDEX reviews_org_id_uq; ALTER TABLE reviews DROP COLUMN nps_score, DROP COLUMN source")
    db.execute("UPDATE rq_meta SET value = 'stale' WHERE key = 'schema_fingerprint'")
    apply_schema(db)
    assert db.execute("SELECT rating, nps_score, source FROM reviews WHERE id = 'old'").fetchone() == (4, None, None)
    db.execute("INSERT INTO review_tags (organization_id, review_id, tag) VALUES ('o1', 'old', 'staff')")


# ---- providers and the schedule views --------------------------------------------------------------------------------
@pytest.fixture
def sched(db):
    """Monday 2026-10-26, clinic time IST (UTC+5:30). Dr A works 09:00-12:00 and 13:00-14:00."""
    db.execute("""
        INSERT INTO patients (id, organization_id, phone) VALUES ('p1b', 'o1', '11');
        INSERT INTO treatment_episodes (id, organization_id, patient_id, title) VALUES ('e1', 'o1', 'p1b', 't');
        INSERT INTO providers (id, organization_id, display_name) VALUES ('dra', 'o1', 'Dr A'), ('drb', 'o2', 'Dr B'), ('off', 'o1', 'Dr Off');
        UPDATE providers SET active = 0 WHERE id = 'off';
        INSERT INTO provider_hours VALUES ('o1', 'dra', 0, '09:00', '12:00'), ('o1', 'dra', 0, '13:00', '14:00'),
                                          ('o1', 'off', 0, '09:00', '12:00'), ('o2', 'drb', 0, '09:00', '12:00');
    """)
    rows = [  # id, UTC start, status, provider, minutes
        ("a1", "2026-10-26T04:30:00Z", "completed", "dra", 30),     # 10:00 IST
        ("a2", "2026-10-26T05:00:00Z", "scheduled", "dra", 60),     # 10:30-11:30 IST, spans two hours
        ("a3", "2026-10-26T03:30:00Z", "cancelled", "dra", 30),     # 09:00 IST
        ("a4", "2026-10-25T20:00:00Z", "no_show", None, None),      # 01:30 IST on the 26th: same local day, no provider
        ("a5", "2026-10-26T20:30:00Z", "scheduled", "dra", 30),     # 02:00 IST on the 27th: the next local day
    ]
    for vid, ts, st, prov, mins in rows:
        db.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, provider_id, duration_minutes) "
                   "VALUES (?, 'o1', 'e1', ?, ?, ?, ?)", (vid, ts, st, prov, mins))
    db.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title) VALUES ('e2b', 'o2', 'p2', 't')")
    db.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, provider_id, duration_minutes) "
               "VALUES ('b1', 'o2', 'e2b', '2026-10-26T04:30:00Z', 'completed', 'drb', 30)")
    db.execute("SELECT set_config('rq.tenant', 'o1', false), set_config('rq.as_of', '2026-10-26', false)")
    return db


def test_appointments_today_counts_the_clinic_local_day(sched):
    assert sched.execute("SELECT total, scheduled, completed, cancelled, no_show FROM appointments_today_v1").fetchone() == (4, 1, 1, 1, 1)


def test_provider_schedule_minutes_and_status_per_hour(sched):
    got = sched.execute("SELECT slot_hour, available_minutes, booked_minutes, cancelled_minutes, slot_status FROM provider_schedule_v1 "
                        "WHERE provider_id = 'dra' ORDER BY slot_hour").fetchall()
    assert got == [(9, 60, 0, 30, "cancelled"), (10, 60, 60, 0, "booked"), (11, 60, 30, 0, "partial"), (13, 60, 0, 0, "open")]


def test_provider_utilization_and_inactive_or_other_clinic_providers_are_excluded(sched):
    assert sched.execute("SELECT provider_id, available_minutes, booked_minutes, cancelled_minutes, fill_rate FROM provider_utilization_v1").fetchall() \
        == [("dra", 240, 90, 30, 90 / 240)]                       # 'off' is inactive, 'drb' belongs to o2


def test_a_provider_with_no_hours_that_weekday_has_no_schedule_rows(sched):
    sched.execute("SELECT set_config('rq.as_of', '2026-10-27', false)")           # Tuesday
    assert sched.execute("SELECT COUNT(*) FROM provider_schedule_v1").fetchone()[0] == 0


def test_a_visit_cannot_name_another_clinics_provider(sched):
    with pytest.raises(IntegrityError):
        sched.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, provider_id) VALUES ('x', 'o1', 'e1', '2026-10-26T04:30:00Z', 'drb')")


def test_hours_must_be_ordered_and_well_formed(sched):
    for a, b in (("12:00", "09:00"), ("9:00", "10:00"), ("09:00", "25:00")):
        with pytest.raises(IntegrityError):
            sched.execute("INSERT INTO provider_hours VALUES ('o1', 'dra', 3, ?, ?)", (a, b))


# ---- conversations with a lead (new enquiries) -------------------------------------------------------------------------------------------
def test_a_conversation_needs_a_patient_or_a_lead_of_its_own_clinic(db):
    db.execute("INSERT INTO leads (id, organization_id, phone) VALUES ('l1', 'o1', '+911'), ('l2', 'o2', '+912')")
    db.execute("INSERT INTO conversations (id, organization_id, lead_id, channel) VALUES ('c-lead', 'o1', 'l1', 'whatsapp')")          # a lead alone is fine
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO conversations (id, organization_id, channel) VALUES ('c-nobody', 'o1', 'whatsapp')")
    with pytest.raises(IntegrityError):
        db.execute("INSERT INTO conversations (id, organization_id, lead_id, channel) VALUES ('c-x', 'o1', 'l2', 'whatsapp')")      # another clinic's lead


def test_an_existing_database_gains_lead_conversations_without_losing_any(db):
    from retainiq.data.master_data import apply_schema
    db.execute("INSERT INTO conversations (id, organization_id, patient_id, channel, status) VALUES ('old', 'o1', 'p1', 'sms', 'closed')")
    db.execute("ALTER TABLE conversations DROP CONSTRAINT conversations_party_chk; ALTER TABLE conversations DROP CONSTRAINT conversations_lead_fk; "
               "ALTER TABLE conversations DROP COLUMN lead_id, DROP COLUMN staff_read_at; ALTER TABLE conversations ALTER COLUMN patient_id SET NOT NULL")
    db.execute("UPDATE rq_meta SET value = 'stale' WHERE key = 'schema_fingerprint'")
    apply_schema(db)
    assert db.execute("SELECT patient_id, status, lead_id, staff_read_at FROM conversations WHERE id = 'old'").fetchone() == ("p1", "closed", None, None)
    db.execute("INSERT INTO leads (id, organization_id, phone) VALUES ('l1', 'o1', '+911')")
    db.execute("INSERT INTO conversations (id, organization_id, lead_id, channel) VALUES ('c2', 'o1', 'l1', 'whatsapp')")


# ---- outreach tables ---------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def outreach(db):
    db.execute("""
        INSERT INTO message_templates (id, organization_id, name, label) VALUES ('t1', 'o1', 'recall', 'Recall'), ('t2', 'o2', 'recall', 'Recall');
        INSERT INTO sequences (id, organization_id, name, kind, trigger) VALUES ('s1', 'o1', 'Recall', 'recall', 'lapsed'), ('s2', 'o2', 'Recall', 'recall', 'lapsed');
    """)
    return db


def test_one_active_enrolment_per_patient_and_sequence(outreach):
    outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('e1', 'o1', 's1', 'p1', '2026-10-01')")
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('e2', 'o1', 's1', 'p1', '2026-10-02')")
    outreach.execute("UPDATE sequence_enrolments SET status = 'completed' WHERE id = 'e1'")
    outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('e2', 'o1', 's1', 'p1', '2026-10-02')")    # after it ends, again


def test_outreach_rows_cannot_point_across_clinics(outreach):
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('x', 'o1', 's1', 'p2', '2026-10-01')")      # another clinic's patient
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('x', 'o1', 's2', 'p1', '2026-10-01')")      # another clinic's sequence
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_steps (organization_id, sequence_id, position, delay_days, template_id) VALUES ('o1', 's1', 1, 0, 't2')")                  # another clinic's template


def test_an_enrolment_is_stopped_if_and_only_if_it_has_a_reason_and_steps_run_once(outreach):
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on, status) VALUES ('e', 'o1', 's1', 'p1', '2026-10-01', 'stopped')")
    outreach.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES ('e', 'o1', 's1', 'p1', '2026-10-01')")
    outreach.execute("INSERT INTO sequence_step_runs (id, organization_id, enrolment_id, step_position, due_on) VALUES ('r1', 'o1', 'e', 1, '2026-10-01')")
    with pytest.raises(IntegrityError):
        outreach.execute("INSERT INTO sequence_step_runs (id, organization_id, enrolment_id, step_position, due_on) VALUES ('r2', 'o1', 'e', 1, '2026-10-02')")


def test_the_agents_role_sees_only_its_clinics_sequences_and_no_template_text(outreach):
    outreach.execute("BEGIN")
    outreach.execute("SET LOCAL ROLE rq_reader")
    outreach.execute("SELECT set_config('rq.tenant', 'o1', true)")
    assert outreach.execute("SELECT id FROM sequences").fetchall() == [("s1",)]
    for table in ("message_templates", "sequence_steps"):
        with pytest.raises(pg.Error, match="permission denied"):
            outreach.execute(f"SELECT * FROM {table}")
        outreach.execute("ROLLBACK")
        outreach.execute("BEGIN"); outreach.execute("SET LOCAL ROLE rq_reader"); outreach.execute("SELECT set_config('rq.tenant', 'o1', true)")
    outreach.execute("ROLLBACK")


def test_an_existing_database_gains_the_review_link_column(db):
    from retainiq.data.master_data import apply_schema
    db.execute("INSERT INTO treatment_categories (key, label) VALUES ('zz', 'ZZ') ON CONFLICT DO NOTHING")
    db.execute("INSERT INTO clinic_settings (organization_id, category) VALUES ('o1', 'zz')")
    db.execute("DROP VIEW IF EXISTS sequence_stats_v1; ALTER TABLE clinic_settings DROP COLUMN review_url")
    db.execute("UPDATE rq_meta SET value = 'stale' WHERE key = 'schema_fingerprint'")
    apply_schema(db)
    assert db.execute("SELECT category, review_url FROM clinic_settings WHERE organization_id = 'o1'").fetchone() == ("zz", None)
    with pytest.raises(IntegrityError):
        db.execute("UPDATE clinic_settings SET review_url = 'http://not-secure.example' WHERE organization_id = 'o1'")
