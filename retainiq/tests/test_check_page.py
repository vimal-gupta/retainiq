"""The free recall check is read entirely in the visitor's browser: the server only serves the page, and forbids it to send."""
from fastapi.testclient import TestClient

from retainiq.web.app import create_app


def test_the_page_is_public_and_the_browser_is_told_to_send_nothing(tmp_path, monkeypatch):
    (tmp_path / "check.html").write_text("<!doctype html><title>check</title>")
    monkeypatch.setattr("retainiq.web.app.STATIC", tmp_path)
    monkeypatch.setattr("retainiq.web.app.build_service", lambda **kw: (_ for _ in ()).throw(AssertionError("the page loaded the service")))
    r = TestClient(create_app()).get("/reputation/check")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    csp = dict(part.strip().split(" ", 1) for part in r.headers["content-security-policy"].split(";") if part.strip())
    assert csp["connect-src"] == "'none'" and csp["form-action"] == "'none'" and csp["script-src"] == "'self'" and csp["default-src"] == "'self'"


def test_other_pages_keep_the_normal_policy():
    assert "connect-src 'none'" not in TestClient(create_app()).get("/reputation").headers["content-security-policy"]
