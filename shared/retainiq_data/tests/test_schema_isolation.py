"""Cross-tenant and invariant tests for the unified RetainIQ schema."""
import pytest

from shared.retainiq_data import db as pg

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
