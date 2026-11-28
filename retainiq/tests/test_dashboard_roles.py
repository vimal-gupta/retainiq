"""The dashboard splits by role: everyone sees today's work, but revenue and performance figures reach only roles with
dashboard.business, because the server leaves them out rather than the UI hiding them."""
import json

import pytest

from retainiq.auth.permissions import role_permissions
from retainiq.tests.test_auth_api import World
from retainiq.web.dashboard import BUSINESS_DASHBOARD_KEYS

OPERATIONAL = ("today_appointments", "schedule", "followups", "awaiting_outcome", "upcoming", "overdue", "waiting", "sequences")
EMAILS = {"staff": "staff@smile.test", "clinician": "clin@smile.test", "admin": "admin@smile.test", "owner": "owner@smile.test"}


@pytest.fixture
def world(clone_db, org_ids):
    w = World(clone_db, org_ids)
    for role, email in EMAILS.items():
        w.user(email, role)
    return w


def dash(world, role):
    r = world.client(EMAILS[role]).get("/api/dashboard")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("role", ["staff", "clinician"])
def test_front_line_roles_get_the_operational_dashboard_without_money_or_performance(world, role):
    d = dash(world, role)
    assert d["business"] is False
    assert not [k for k in BUSINESS_DASHBOARD_KEYS if k in d]
    assert set(d["kpis"]) == {"upcoming_7d", "overdue_followups"} and "definitions" not in d
    assert all(k in d for k in OPERATIONAL)
    blob = json.dumps(d).lower()
    assert "revenue" not in blob and "nps" not in blob and "lifetime" not in blob


@pytest.mark.parametrize("role", ["admin", "owner"])
def test_admin_and_owner_get_the_business_dashboard(world, role):
    d = dash(world, role)
    assert d["business"] is True
    assert all(k in d for k in BUSINESS_DASHBOARD_KEYS) and all(k in d for k in OPERATIONAL)
    assert d["kpis"]["patients"] > 0 and "high_value_at_risk" in d["kpis"]


def test_the_split_is_one_permission_in_the_table():
    assert {r for r in ("staff", "clinician", "admin", "owner") if "dashboard.business" in role_permissions(r)} == {"admin", "owner"}
    assert all("dashboard.view" in role_permissions(r) for r in ("staff", "clinician", "admin", "owner"))
