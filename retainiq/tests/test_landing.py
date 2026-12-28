"""The public landing page: readable by anyone, static, and honest about what the product does."""
import re

from fastapi.testclient import TestClient

from retainiq.web.app import create_app


def page():
    # no service is passed and none may be needed: an anonymous page view must not touch the database
    return TestClient(create_app()).get("/reputation")


def test_anyone_can_read_it_without_a_database(monkeypatch):
    monkeypatch.setattr("retainiq.web.app.build_service", lambda **kw: (_ for _ in ()).throw(AssertionError("the page loaded the service")))
    r = page()
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert 'href="/reputation/check"' in r.text and 'href="/reputation/request"' in r.text and 'href="/"' in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_it_runs_no_script_and_loads_nothing_from_elsewhere():
    html = page().text
    assert "<script" not in html.lower() and not re.search(r"\son\w+=", html)
    assert not re.search(r"(src|href)=[\"'](https?:)?//", html) and "@import" not in html and "url(" not in html


def test_it_promises_nothing_we_do_not_do():
    text = page().text.lower()
    for claim in ("guarantee", "₹", "5-star", "five-star", "higher rating", "more reviews"):
        assert claim not in text, claim
    assert "not affiliated with" in text


def test_the_rating_lookup_is_gone():
    client = TestClient(create_app())
    assert client.get("/reputation/audit").status_code == 404 and "/reputation/audit" not in client.get("/reputation").text
