import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent import admin
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService, parse_admin_codes

TODAY = date(2026, 10, 26)
CLINIC = {"X-Access-Code": "clinic-code-smile"}
OTHER_CLINIC = {"X-Access-Code": "clinic-code-skin"}
ADMIN = {"X-Access-Code": "platform-admin-code-1"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called here")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, today=lambda: TODAY,
                      access_codes={"clinic-code-smile": "smilecraft", "clinic-code-skin": "clearskin"},
                      admin_codes={"platform-admin-code-1": "alice"})
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


# ---------------------------------------------------------------- the role boundary
def test_whoami_distinguishes_the_roles(env):
    c, _, _ = env
    me = c.get("/api/me", headers=ADMIN).json()
    assert me["role"] == "platform_admin" and me["permissions"] == ["platform.admin"] and me["clinic"] is None and me["via"] == "demo_code"
    me = c.get("/api/me", headers=CLINIC).json()
    assert me["role"] == "demo" and me["clinic"] == {"slug": "smilecraft", "name": "Smilecraft Dental"} and "users.manage" not in me["permissions"]
    assert c.get("/api/me", headers={"X-Access-Code": "nope"}).status_code == 401 and c.get("/api/me").status_code == 401


ADMIN_ENDPOINTS = [("get", "/api/admin/overview", None), ("get", "/api/admin/audit", None),
                   ("post", "/api/admin/categories", {"key": "ortho", "label": "Orthodontics"}),
                   ("post", "/api/admin/master-treatments", {"category": "dental", "name": "Night guard"}),
                   ("post", "/api/admin/master-treatments/retire", {"category": "dental", "name": "Crown"}),
                   ("post", "/api/admin/clinics/smilecraft/category", {"category": "general"})]


@pytest.mark.parametrize("method,url,body", ADMIN_ENDPOINTS)
def test_clinic_codes_are_refused_on_every_admin_endpoint(env, method, url, body):
    c, db, _ = env
    before = (q(db, "select count(*) from master_treatments")[0][0], q(db, "select category from clinic_settings order by 1"))
    r = getattr(c, method)(url, headers=CLINIC, **({"json": body} if body else {}))
    assert r.status_code == 403
    assert getattr(c, method)(url, headers={"X-Access-Code": "bad"}, **({"json": body} if body else {})).status_code == 401
    assert (q(db, "select count(*) from master_treatments")[0][0], q(db, "select category from clinic_settings order by 1")) == before


CLINIC_ENDPOINTS = [("get", "/api/dashboard", None), ("get", "/api/treatments", None), ("get", "/api/patients?q=ab", None),
                    ("post", "/api/chat", {"question": "how many patients?"}), ("post", "/api/draft", {"question": "book arjun"}),
                    ("post", "/api/commit", {"proposal_id": str(uuid.uuid4()), "kind": "lead", "fields": {}})]


@pytest.mark.parametrize("method,url,body", CLINIC_ENDPOINTS)
def test_an_admin_code_cannot_reach_any_clinic_data(env, method, url, body):
    c, _, _ = env
    r = getattr(c, method)(url, headers=ADMIN, **({"json": body} if body else {}))
    assert r.status_code == 403                         # authenticated, but a platform admin has no clinic access


def test_admin_responses_contain_no_patient_data(env):
    c, db, _ = env
    text = json.dumps([c.get("/api/admin/overview", headers=ADMIN).json(), c.get("/api/admin/audit", headers=ADMIN).json()])
    names = [r[0] for r in q(db, "select name from patients limit 50")]
    assert not any(n in text for n in names)
    ov = c.get("/api/admin/overview", headers=ADMIN).json()
    assert set(ov) == {"categories", "clinics"} and set(ov["clinics"][0]) == {"slug", "name", "category", "active_treatments"}


def test_codes_cannot_be_shared_between_roles_or_be_weak(dsn, org_ids, tmp_path):
    with pytest.raises(ValueError, match="both"):
        ChatService(llm=ForbiddenLLM(), dsn=dsn, tenants=org_ids, access_codes={"same-code-123456": "smilecraft"},
                    admin_codes={"same-code-123456": "alice"})
    with pytest.raises(ValueError, match="at least 12"):
        parse_admin_codes("short:bob")
    assert parse_admin_codes("long-enough-code-1:alice, another-long-code-2") == {"long-enough-code-1": "alice", "another-long-code-2": "admin"}
    assert parse_admin_codes("") == {}


# ---------------------------------------------------------------- operations
def clinic_names(c, headers):
    return [t["name"] for t in c.get("/api/treatments", headers=headers).json()["treatments"]]


def test_overview_lists_master_data_and_clinics(env):
    c, _, _ = env
    ov = c.get("/api/admin/overview", headers=ADMIN).json()
    cats = {k["key"]: k for k in ov["categories"]}
    assert set(cats) == {"dental", "dermatology", "physiotherapy", "general"} and cats["dental"]["clinics"] == 1
    assert "Root canal" in [t["name"] for t in cats["dental"]["treatments"] if t["active"]]
    clinics = {k["slug"]: k for k in ov["clinics"]}
    assert clinics["clearskin"]["category"] == "dermatology" and clinics["smilecraft"]["active_treatments"] == 10


def test_adding_a_master_treatment_reaches_the_right_clinics_immediately(env):
    c, db, _ = env
    r = c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "dental", "name": "  Night   guard "})
    assert r.status_code == 200 and r.json() == {"clinics_updated": 1}
    assert "Night guard" in clinic_names(c, CLINIC) and "Night guard" not in clinic_names(c, OTHER_CLINIC)
    assert c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "dental", "name": "night GUARD"}).status_code == 200  # idempotent
    assert q(db, "select count(*) from master_treatments where name='Night guard'")[0][0] == 1


def test_retiring_a_master_treatment_leaves_clinic_lists_alone(env):
    c, db, _ = env
    assert c.post("/api/admin/master-treatments/retire", headers=ADMIN, json={"category": "dental", "name": "crown"}).status_code == 200
    assert "Crown" in clinic_names(c, CLINIC)
    assert c.post("/api/admin/master-treatments/retire", headers=ADMIN, json={"category": "dental", "name": "Crown"}).status_code == 422


def test_creating_a_category_then_assigning_a_clinic_to_it(env):
    c, db, _ = env
    assert c.post("/api/admin/categories", headers=ADMIN, json={"key": "orthodontics", "label": "Orthodontics"}).status_code == 200
    assert c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "orthodontics", "name": "Aligners"}).json() == {"clinics_updated": 0}
    assert c.post("/api/admin/categories", headers=ADMIN, json={"key": "orthodontics", "label": "x y"}).status_code == 409
    r = c.post("/api/admin/clinics/smilecraft/category", headers=ADMIN, json={"category": "orthodontics"})
    assert r.status_code == 200 and r.json() == {"from": "dental", "to": "orthodontics"}
    me = c.get("/api/treatments", headers=CLINIC).json()
    assert me["category"] == "orthodontics" and me["label"] == "Orthodontics" and "Aligners" in [t["name"] for t in me["treatments"]]
    assert "Root canal" in [t["name"] for t in me["treatments"]]            # old entries stay


@pytest.mark.parametrize("body,status", [({"key": "Bad Key", "label": "Ok label"}, 422), ({"key": "x", "label": "Ok label"}, 422),
                                           ({"key": "okkey", "label": "x"}, 422), ({"key": "okkey", "label": "y" * 41}, 422)])
def test_category_validation(env, body, status):
    c, db, _ = env
    n = q(db, "select count(*) from treatment_categories")[0][0]
    assert c.post("/api/admin/categories", headers=ADMIN, json=body).status_code == status
    assert q(db, "select count(*) from treatment_categories")[0][0] == n


def test_other_validation_and_unknown_targets(env):
    c, db, _ = env
    post = lambda url, body: c.post(url, headers=ADMIN, json=body)
    assert post("/api/admin/master-treatments", {"category": "nonsense", "name": "Crown"}).status_code == 422
    assert post("/api/admin/master-treatments", {"category": "dental", "name": "x"}).status_code == 422
    assert post("/api/admin/clinics/smilecraft/category", {"category": "nonsense"}).status_code == 422
    assert post("/api/admin/clinics/ghost/category", {"category": "dental"}).status_code == 404


# ---------------------------------------------------------------- audit
def test_every_change_is_audited_with_who_did_it(env):
    c, db, _ = env
    c.post("/api/admin/categories", headers=ADMIN, json={"key": "orthodontics", "label": "Orthodontics"})
    c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "dental", "name": "Night guard"})
    c.post("/api/admin/master-treatments/retire", headers=ADMIN, json={"category": "dental", "name": "Night guard"})
    c.post("/api/admin/clinics/clearskin/category", headers=ADMIN, json={"category": "general"})
    log = c.get("/api/admin/audit", headers=ADMIN).json()
    assert [(e["action"], e["target"]) for e in log[:4]] == [
        ("clinic.category_changed", "clearskin"), ("master_treatment.retired", "dental/Night guard"),
        ("master_treatment.added", "dental/Night guard"), ("category.added", "orthodontics")]       # newest first
    assert all(e["actor"] == "admin:alice" for e in log[:4])
    assert log[0]["detail"] == {"from": "dermatology", "to": "general"} and log[2]["detail"] == {"clinics_updated": 1}


def test_a_failed_change_leaves_no_trace(env):
    c, db, _ = env
    n = q(db, "select count(*) from agent_platform_audit")[0][0]
    c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "nonsense", "name": "Crown"})
    c.post("/api/admin/categories", headers=ADMIN, json={"key": "dental", "label": "Dup dental"})
    c.post("/api/admin/master-treatments/retire", headers=ADMIN, json={"category": "dental", "name": "Not there"})
    assert q(db, "select count(*) from agent_platform_audit")[0][0] == n


def test_cli_changes_appear_in_the_same_audit_trail(env):
    c, db, _ = env
    assert admin.run(["--db", str(db), "add-master", "dental", "Retainer"], out=lambda *_: None) == 0
    top = c.get("/api/admin/audit", headers=ADMIN).json()[0]
    assert (top["actor"], top["action"], top["target"]) == ("cli", "master_treatment.added", "dental/Retainer")


def test_audit_limit_is_bounded(env):
    c, _, _ = env
    for i in range(3):
        c.post("/api/admin/master-treatments", headers=ADMIN, json={"category": "general", "name": f"Extra {i}"})
    assert len(c.get("/api/admin/audit?limit=2", headers=ADMIN).json()) == 2
    assert len(c.get("/api/admin/audit?limit=100000", headers=ADMIN).json()) <= 200
    assert len(c.get("/api/admin/audit?limit=0", headers=ADMIN).json()) == 1


def test_admin_rate_limit(env):
    c, _, _ = env
    codes = [c.get("/api/admin/overview", headers=ADMIN).status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
