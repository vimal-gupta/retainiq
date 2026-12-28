"""The anonymous pages: server-rendered forms, no script. Every value from a visitor or from Google is escaped."""
from html import escape
from pathlib import Path

_LANDING = (Path(__file__).parent / "pages" / "reputation.html").read_text(encoding="utf-8")
STYLE = _LANDING[_LANDING.index("<style>"):_LANDING.index("</style>") + len("</style>")]


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{escape(title)} · RetainIQ</title>{STYLE}</head><body>'
            f'<header><a href="/reputation">RetainIQ</a><a class="btn" href="/">Clinic sign in</a></header><main>{body}</main>'
            f'<footer>RetainIQ is not affiliated with or endorsed by Google or WhatsApp.</footer></body></html>')


def _field(label: str, name: str, value: str = "", *, kind: str = "text", required: bool = True, maxlength: int = 120) -> str:
    return (f'<label>{escape(label)}<input type="{kind}" name="{name}" value="{escape(value)}" maxlength="{maxlength}"'
            f'{" required" if required else ""}></label>')


def request_form(values: dict | None = None, message: str = "") -> str:
    v = values or {}
    warn = f'<p class="warn" role="alert">{escape(message)}</p>' if message else ""
    return _page("Request an account", (
        '<h1>Request an account</h1><p class="lead">We review each request and send your sign-in details ourselves.</p>' + warn +
        '<form method="post" action="/reputation/request" class="card">' +
        _field("Clinic name", "clinic", v.get("clinic", "")) + _field("City", "city", v.get("city", ""), maxlength=80) +
        _field("Your name", "contact", v.get("contact", ""), maxlength=100) + _field("Email", "email", v.get("email", ""), kind="email", maxlength=254) +
        _field("Phone (optional)", "phone", v.get("phone", ""), kind="tel", required=False, maxlength=30) +
        '<div class="trap" aria-hidden="true"><label>Leave this empty<input type="text" name="website" tabindex="-1" autocomplete="off"></label></div>'
        '<p class="note">We keep these details only to answer your request and set up your account. If we do not set one up, we delete them.</p>'
        '<button class="btn" type="submit">Send request</button></form>'))


def request_received() -> str:
    return _page("Request received", '<h1>Request received</h1><p class="lead">We will be in touch at the email address you gave.</p>'
                                     '<p><a href="/reputation">Back</a></p>')
