"""Browser-level tests of the static UI: the real page and scripts run in jsdom against a real server and a real database.

Needs Node 20+ and jsdom (`cd sidequest_agent/web/ui_tests && npm install`); skipped when either is missing. The JavaScript
syntax check below needs only Node.
"""
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from shared.retainiq_data import db as pg
from sidequest_agent.transactions.tenants import TenantRegistry
from sidequest_agent.web.service import ChatService

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "sidequest_agent" / "web" / "static"
UI = ROOT / "sidequest_agent" / "web" / "ui_tests"
NODE = shutil.which("node")
PW = "correct-horse-battery-1"
USERS = {"owner": "owner@ui.test", "admin": "admin@ui.test", "staff": "staff@ui.test", "temp": "temp@ui.test",
         "root": "root@ui.test", "smile": "smile@ui.test"}


@pytest.mark.skipif(not NODE, reason="node is not installed")
@pytest.mark.parametrize("script", sorted(p.name for p in STATIC.glob("*.js")))
def test_every_script_is_valid_javascript(script):
    r = subprocess.run([NODE, "--check", str(STATIC / script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_the_page_has_no_inline_script_and_loads_every_script_in_order():
    html = (STATIC / "index.html").read_text()
    import re
    assert not re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html)                       # no inline script: the CSP can forbid them
    assert not re.findall(r"\son(click|submit|change|input|load|error)=", html)          # and no inline event handlers
    loaded = re.findall(r'<script src="/static/([\w.]+)"', html)
    assert loaded[0] == "core.js" and loaded[-1] == "boot.js" and set(loaded) == {p.name for p in STATIC.glob("*.js")}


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
        proc.wait(5)


@pytest.mark.skipif(not NODE or not (UI / "node_modules" / "jsdom").exists(), reason="node or jsdom (npm install in web/ui_tests) is missing")
def test_the_ui_in_a_browser_like_environment(ui_server):
    env = {**os.environ, "UI_BASE": ui_server, "UI_PASSWORD": PW, **{f"UI_{k.upper()}": v for k, v in USERS.items()}}
    r = subprocess.run([NODE, "--test", "--test-reporter=spec"], cwd=UI, env=env, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stdout[-6000:] + r.stderr[-2000:]
