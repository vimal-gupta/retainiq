"""Providers, working hours and booking with a provider: permissions, overlap protection, tenant isolation, audit."""
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from retainiq.auth.permissions import commit_permissions, role_permissions
from retainiq.data import db as pg
from retainiq.tests.test_auth_api import World  # noqa: F401  (reuse the accounts-and-clients harness)

TODAY = date(2026, 10, 26)
DAY = "2026-10-28"        # a future Wednesday


@pytest.fixture
def world(clone_db, org_ids):
    return World(clone_db, org_ids)


def commit(c, kind, fields):
    return c.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields})


def patient(world, slug="smilecraft", nth=0):
    return world.q("SELECT id FROM patients WHERE organization_id=? ORDER BY id LIMIT 1 OFFSET ?", world.orgs[slug], nth)[0][0]


def add_provider(c, name="Dr Patel", hours=None):
    r = commit(c, "provider_add", {"display_name": name, "hours": hours if hours is not None else [{"weekday": 2, "start": "09:00", "end": "12:00"}]})
    assert r.status_code == 200, r.text
    return r.json()["entity_id"]


def book(c, pid, provider_id=None, time="10:00", minutes=None, day=DAY, **extra):
    f = {"patient_id": pid, "date": day, "time": time, "treatment_id": extra.pop("treatment_id", 1), "new_treatment": True, **extra}
    if provider_id:
        f["provider_id"] = provider_id
    if minutes:
        f["duration_minutes"] = minutes
    return commit(c, "appointment", f)


@pytest.fixture
def admin(world):
    world.user("admin@smile.test", "admin")
    return world.client("admin@smile.test")


def first_treatment(world, slug="smilecraft"):
    return world.q("SELECT id FROM clinic_treatments WHERE organization_id=? AND active=1 ORDER BY id LIMIT 1", world.orgs[slug])[0][0]


# ---- permissions ---------------------------------------------------------------------------------------------------
def test_only_admins_manage_providers_and_staff_can_list_them(world, admin):
    world.user("staff@smile.test", "staff")
    s = world.client("staff@smile.test")
    for kind, fields in (("provider_add", {"display_name": "Dr Nope"}), ("provider_hours", {"provider_id": str(uuid.uuid4()), "hours": []}),
                         ("provider_active", {"provider_id": str(uuid.uuid4()), "active": False})):
        assert commit(s, kind, fields).status_code == 403, kind
    add_provider(admin)
    assert [p["display_name"] for p in s.get("/api/providers").json()] == ["Dr Patel"]
    assert s.get("/api/providers?all=true").status_code == 403
    assert "providers.manage" not in role_permissions("clinician") and "providers.manage" in role_permissions("admin")
    assert commit_permissions("provider_add", {}) == {"providers.manage"}


def test_the_platform_admin_has_no_provider_access(world):
    world.platform_admin()
    r = world.client("root@platform.test")
    assert r.get("/api/providers").status_code == 403
    assert commit(r, "provider_add", {"display_name": "Dr Root"}).status_code == 403


# ---- managing providers --------------------------------------------------------------------------------------------
def test_add_set_hours_retire_and_restore(world, admin):
    pid = add_provider(admin)
    listed = admin.get("/api/providers?all=true").json()
    assert listed[0]["hours"] == [{"weekday": 2, "start": "09:00", "end": "12:00"}]
    assert commit(admin, "provider_add", {"display_name": "Dr  Patel"}).status_code == 409      # same name after tidying
    r = commit(admin, "provider_hours", {"provider_id": pid, "hours": [{"weekday": 0, "start": "08:00", "end": "13:00"}, {"weekday": 0, "start": "14:00", "end": "18:00"}]})
    assert r.status_code == 200
    assert [(h["start"], h["end"]) for h in admin.get("/api/providers").json()[0]["hours"]] == [("08:00", "13:00"), ("14:00", "18:00")]
    assert commit(admin, "provider_active", {"provider_id": pid, "active": False}).status_code == 200
    assert admin.get("/api/providers").json() == [] and len(admin.get("/api/providers?all=true").json()) == 1
    assert commit(admin, "provider_active", {"provider_id": pid, "active": False}).status_code == 409
    assert commit(admin, "provider_active", {"provider_id": pid, "active": True}).status_code == 200
    actions = {r[0] for r in world.q("SELECT action FROM audit_logs WHERE entity_type='provider'")}
    assert {"provider.added", "provider.hours_changed", "provider.active_changed"} <= actions


@pytest.mark.parametrize("hours", [
    [{"weekday": 1, "start": "12:00", "end": "09:00"}],
    [{"weekday": 7, "start": "09:00", "end": "10:00"}],
    [{"weekday": 1, "start": "09:00", "end": "11:00"}, {"weekday": 1, "start": "10:30", "end": "12:00"}],
    [{"weekday": 1, "start": "late", "end": "10:00"}],
])
def test_bad_hours_are_refused(admin, hours):
    assert commit(admin, "provider_add", {"display_name": "Dr Bad", "hours": hours}).status_code == 422


def test_a_clinic_cannot_see_or_change_another_clinics_providers(world, admin):
    pid = add_provider(admin)
    other_slug = next(s for s in world.orgs if s != "smilecraft")
    world.user("other@x.test", "admin", slug=other_slug)
    o = world.client("other@x.test")
    assert o.get("/api/providers?all=true").json() == []
    assert commit(o, "provider_hours", {"provider_id": pid, "hours": []}).status_code == 404
    assert commit(o, "provider_active", {"provider_id": pid, "active": False}).status_code == 404
    assert world.q("SELECT COUNT(*) FROM provider_hours WHERE provider_id=?", pid)[0][0] == 1


# ---- booking with a provider ---------------------------------------------------------------------------------------
def test_booking_stores_provider_and_duration_with_a_default_slot(world, admin):
    prov, t = add_provider(admin), first_treatment(world)
    r = book(admin, patient(world), prov, "10:00", treatment_id=t)
    assert r.status_code == 200, r.text
    assert world.q("SELECT provider_id, duration_minutes FROM visits WHERE id=?", r.json()["entity_id"])[0] == (prov, 30)
    r = book(admin, patient(world, nth=1), prov, "11:00", minutes=45, treatment_id=t)
    assert world.q("SELECT duration_minutes FROM visits WHERE id=?", r.json()["entity_id"])[0][0] == 45


def test_overlapping_bookings_for_one_provider_are_refused_but_adjacent_ones_are_fine(world, admin):
    prov, t = add_provider(admin), first_treatment(world)
    assert book(admin, patient(world, nth=0), prov, "10:00", minutes=60, treatment_id=t).status_code == 200      # 10:00-11:00
    clash = book(admin, patient(world, nth=1), prov, "10:30", treatment_id=t)
    assert clash.status_code == 409 and "already has an appointment" in clash.json()["detail"]["message"]
    assert book(admin, patient(world, nth=1), prov, "09:45", minutes=30, treatment_id=t).status_code == 409     # ends 10:15
    assert book(admin, patient(world, nth=1), prov, "11:00", treatment_id=t).status_code == 200                 # starts when the first ends
    assert book(admin, patient(world, nth=2), prov, "09:30", treatment_id=t).status_code == 200                 # ends when the first starts


def test_a_cancelled_visit_frees_the_slot(world, admin):
    prov, t = add_provider(admin), first_treatment(world)
    r = book(admin, patient(world, nth=0), prov, "10:00", treatment_id=t)
    out = commit(admin, "visit_outcome", {"visit_id": r.json()["entity_id"], "outcome": "cancelled"})
    assert out.status_code == 200
    assert book(admin, patient(world, nth=1), prov, "10:00", treatment_id=t).status_code == 200


def test_two_providers_can_be_booked_at_the_same_time(world, admin):
    a, b, t = add_provider(admin, "Dr A"), add_provider(admin, "Dr B"), first_treatment(world)
    assert book(admin, patient(world, nth=0), a, "10:00", treatment_id=t).status_code == 200
    assert book(admin, patient(world, nth=1), b, "10:00", treatment_id=t).status_code == 200


def test_the_provider_must_be_active_and_belong_to_this_clinic(world, admin):
    prov, t = add_provider(admin), first_treatment(world)
    other_slug = next(s for s in world.orgs if s != "smilecraft")
    world.user("other@x.test", "admin", slug=other_slug)
    theirs = add_provider(world.client("other@x.test"), "Dr Elsewhere")
    r = book(admin, patient(world), theirs, "10:00", treatment_id=t)
    assert r.status_code == 422 and "provider_id" in r.json()["detail"]["errors"]
    commit(admin, "provider_active", {"provider_id": prov, "active": False})
    assert book(admin, patient(world), prov, "10:00", treatment_id=t).status_code == 422
    assert book(admin, patient(world), None, "10:00", minutes=30, treatment_id=t).status_code == 422            # a duration needs a provider


def test_booking_without_a_provider_still_works_as_before(world, admin):
    r = book(admin, patient(world), None, "10:00", treatment_id=first_treatment(world))
    assert r.status_code == 200
    assert world.q("SELECT provider_id, duration_minutes FROM visits WHERE id=?", r.json()["entity_id"])[0] == (None, None)


def test_the_booking_shows_up_in_the_schedule_views(world, admin):
    prov, t = add_provider(admin, hours=[{"weekday": 2, "start": "09:00", "end": "12:00"}]), first_treatment(world)
    assert book(admin, patient(world), prov, "10:00", minutes=90, treatment_id=t).status_code == 200            # 10:00-11:30 IST on a Wednesday
    from retainiq.policy_gateway import PolicyGateway
    gw = PolicyGateway(world.db, world.orgs["smilecraft"], as_of=DAY)
    rows = gw.execute("SELECT slot_hour, booked_minutes, slot_status FROM provider_schedule_v1 ORDER BY slot_hour").rows
    assert rows == [(9, 0, "open"), (10, 60, "booked"), (11, 30, "partial")]
    assert gw.execute("SELECT booked_minutes, available_minutes FROM provider_utilization_v1").rows == [(90, 180)]


def test_listing_providers_returns_its_connection_to_the_pool(world, admin):
    """A request that keeps its connection starves the pool: after enough of them every request waits 10 s and fails."""
    add_provider(admin)
    pool = pg._pool(str(world.db))
    before = pool.get_stats()["pool_size"] - pool.get_stats()["pool_available"]
    for _ in range(40):
        assert admin.get("/api/providers").status_code == 200
        assert admin.get("/api/providers?all=true").status_code == 200
    s = pool.get_stats()
    assert s["pool_size"] - s["pool_available"] <= before + 1, s
