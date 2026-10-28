"""Browser-level tests of the React UI: the real app (built bundle) in jsdom against a real server and a real database.

Needs Node 20+ and `npm install` in retainiq/web/ui; skipped when either is missing. The integration run (vitest, UI_BASE set) drives
the same React components users see; the server is retainiq/web/ui/serve.py (the real app with a scripted stand-in for the LLM).
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from retainiq.data import db as pg
from retainiq.transactions.tenants import TenantRegistry
from retainiq.web.service import ChatService

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "retainiq" / "web" / "ui"
STATIC = ROOT / "retainiq" / "web" / "static"
NODE = shutil.which("node")
HAVE_DEPS = bool(NODE) and (UI / "node_modules" / "vitest").exists()
PW = "correct-horse-battery-1"
USERS = {"owner": "owner@ui.test", "admin": "admin@ui.test", "staff": "staff@ui.test", "temp": "temp@ui.test",
         "root": "root@ui.test", "smile": "smile@ui.test"}
needs_deps = pytest.mark.skipif(not HAVE_DEPS, reason="node or the UI dependencies (npm install in retainiq/web/ui) are missing")


@needs_deps
def test_the_ui_typechecks():
    r = subprocess.run(["npm", "run", "--silent", "typecheck"], cwd=UI, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def ui_server(clone_db):
    dsn = clone_db()
    svc = ChatService(llm=None, dsn=dsn, tenants=TenantRegistry(dsn), access_codes={}, allow_demo_codes=False, scrypt_n=1024)
    svc.platform.create_clinic("test", "uiclinic", "UI Clinic", "dental", USERS["owner"], "Olive Owner", owner_password=PW)
    for key, slug, role in (("admin", "uiclinic", "admin"), ("staff", "uiclinic", "staff"), ("temp", "uiclinic", "clinician"),
                            ("smile", "smilecraft", "owner")):
        svc.users.bootstrap_clinic_user(slug, USERS[key], key.title() + " Person", role, PW)
    svc.users.bootstrap_platform_admin(USERS["root"], "Root Admin", PW)
    pg.query(dsn, "UPDATE user_credentials SET must_change_password = 0 WHERE user_id NOT IN (SELECT id FROM users WHERE email = ?)", USERS["temp"])
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([sys.executable, str(UI / "serve.py"), dsn, str(port)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/healthz", timeout=1)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError(proc.stdout.read().decode())
                time.sleep(0.1)
        yield base
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=5)
        if out.strip():
            print("server output:\n" + out.decode()[-(200000 if os.environ.get("UI_LOG") else 3000):])


@pytest.mark.skipif(not (STATIC / "index.html").exists(), reason="the UI is not built (npm run build in retainiq/web/ui)")
def test_the_built_page_has_no_inline_script_and_is_cached_by_content_hash(ui_server):
    def get(path):
        return urllib.request.urlopen(ui_server + path)

    page = get("/")
    html = page.read().decode()
    assert page.headers["cache-control"] == "no-cache"                                  # the page names the current bundles
    assert not re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html)                        # no inline script: the CSP forbids them
    assert not re.findall(r"\son(click|submit|change|input|load|error)=", html)
    csp = page.headers["content-security-policy"]
    assert re.search(r"script-src 'self'(;|$)", csp) and "unsafe-inline" not in next(x for x in csp.split(";") if "script-src" in x)
    refs = re.findall(r'(?:src|href)="(/static/assets/[\w.-]+)"', html)
    assert any(r.endswith(".js") for r in refs) and any(r.endswith(".css") for r in refs)
    for ref in refs:
        r = get(ref)
        assert r.status == 200
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"      # hashed file names never change meaning
    with pytest.raises(urllib.error.HTTPError) as e:
        get("/static/nope.js")
    assert e.value.code == 404


@needs_deps
def test_the_ui_against_a_real_server(ui_server):
    env = {**os.environ, "UI_BASE": ui_server, "UI_PASSWORD": PW, **{f"UI_{k.upper()}": v for k, v in USERS.items()}}
    r = subprocess.run(["npx", "vitest", "run", "--reporter=verbose", *os.environ.get("UI_VITEST_ARGS", "").split()], cwd=UI, env=env, capture_output=True, text=True, timeout=400)
    print(r.stdout[-2500:])
    failed = r.stdout[r.stdout.find("Failed Tests"):] if "Failed Tests" in r.stdout else r.stdout[-8000:]     # the failures, not the long list of passes
    assert r.returncode == 0, failed[:8000] + r.stderr[-3000:]
