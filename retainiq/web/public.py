"""The anonymous pages: server-rendered forms, no script. Every value from a visitor or from Google is escaped."""
from html import escape
from pathlib import Path
from urllib.parse import urlencode

_LANDING = (Path(__file__).parent / "pages" / "reputation.html").read_text(encoding="utf-8")
STYLE = _LANDING[_LANDING.index("<style>"):_LANDING.index("</style>") + len("</style>")]


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{escape(title)} · RetainIQ Reputation</title>{STYLE}</head><body>'
            f'<header><a href="/reputation">RetainIQ Reputation</a><a class="btn" href="/">Clinic sign in</a></header><main>{body}</main>'
            f'<footer>RetainIQ is not affiliated with or endorsed by Google or WhatsApp.</footer></body></html>')


def _field(label: str, name: str, value: str = "", *, kind: str = "text", required: bool = True, maxlength: int = 120) -> str:
    return (f'<label>{escape(label)}<input type="{kind}" name="{name}" value="{escape(value)}" maxlength="{maxlength}"'
            f'{" required" if required else ""}></label>')


GOOGLE_NOTICE = ('<p class="note">This lookup uses Google Maps features and content, under the '
                 '<a href="https://maps.google.com/help/terms_maps/" rel="noopener">Google Maps terms</a> and the '
                 '<a href="https://policies.google.com/privacy" rel="noopener">Google Privacy Policy</a>. We do not save what Google returns.</p>')


def audit_form(clinic: str = "", city: str = "", message: str = "") -> str:
    warn = f'<p class="warn" role="alert">{escape(message)}</p>' if message else ""
    return _page("Check your Google rating", (
        '<h1>Check your Google rating</h1><p class="lead">See what patients see: your clinic\'s current rating and number of reviews.</p>' + warn +
        '<form method="post" action="/reputation/audit" class="card">' + _field("Clinic name", "clinic", clinic) + _field("City", "city", city, maxlength=80) +
        '<button class="btn" type="submit">Look up</button></form>' + GOOGLE_NOTICE))


def audit_result(clinic: str, city: str, places: list[dict]) -> str:
    cards = []
    for p in places:
        rating = f'{p["rating"]}' if p["rating"] is not None else "Unavailable"
        count = f'{p["review_count"]}' if p["review_count"] is not None else "Unavailable"
        ask = "/reputation/request?" + urlencode({"clinic": clinic, "city": city, "place_id": p["place_id"]})
        source = (f'<a href="{escape(p["maps_url"])}" rel="noopener">View on <span translate="no">Google Maps</span></a>'
                  if p["maps_url"].startswith("https://") else "")
        cards.append(f'<div class="card"><h3>{escape(p["name"])}</h3><p>{escape(p["address"])}</p>'
                     f'<p class="figures">Rating <b>{escape(rating)}</b> · Reviews <b>{escape(count)}</b></p>'
                     f'<p><span translate="no">Google Maps</span> {source}</p><a class="btn" href="{escape(ask)}">This is my clinic</a></div>')
    if not cards:
        body = '<h1>No business found</h1><p>Check the spelling, or add the area to the city.</p>'
    else:
        body = ('<h1>What we found</h1><div class="cards">' + "".join(cards) + '</div>'
                '<p class="note">Figures are live from Google Maps. <a href="https://support.google.com/contributionpolicy/answer/7400114" rel="noopener">'
                'Google\'s review policy</a> applies to reviews and ratings.</p>'
                '<h2>Good habits for any clinic</h2><ul><li>Reply to reviews, without confirming that anyone is a patient.</li>'
                '<li>Keep your review link or QR code within easy reach.</li><li>Invite every patient the same way, with nothing offered in return.</li></ul>')
    return _page("Your Google rating", body + '<p><a href="/reputation/audit">Look up another</a></p>' + GOOGLE_NOTICE)


def request_form(values: dict | None = None, message: str = "") -> str:
    v = values or {}
    warn = f'<p class="warn" role="alert">{escape(message)}</p>' if message else ""
    return _page("Request an account", (
        '<h1>Request an account</h1><p class="lead">We review each request and send your sign-in details ourselves.</p>' + warn +
        '<form method="post" action="/reputation/request" class="card">' +
        _field("Clinic name", "clinic", v.get("clinic", "")) + _field("City", "city", v.get("city", ""), maxlength=80) +
        _field("Your name", "contact", v.get("contact", ""), maxlength=100) + _field("Email", "email", v.get("email", ""), kind="email", maxlength=254) +
        _field("Phone (optional)", "phone", v.get("phone", ""), kind="tel", required=False, maxlength=30) +
        f'<input type="hidden" name="place_id" value="{escape(v.get("place_id", ""))}">'
        '<div class="trap" aria-hidden="true"><label>Leave this empty<input type="text" name="website" tabindex="-1" autocomplete="off"></label></div>'
        '<p class="note">We keep these details only to answer your request and set up your account. If we do not set one up, we delete them.</p>'
        '<button class="btn" type="submit">Send request</button></form>'))


def request_received() -> str:
    return _page("Request received", '<h1>Request received</h1><p class="lead">We will be in touch at the email address you gave.</p>'
                                     '<p><a href="/reputation">Back</a></p>')
