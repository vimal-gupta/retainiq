"""Slack adapter (Socket Mode: outbound WebSocket, no public URL needed).

uv run python -m sidequest_agent.slack_app

Env: SLACK_BOT_TOKEN (xoxb-), SLACK_APP_TOKEN (xapp-), GROQ_API_KEY,
     SLACK_CHANNEL_CLINICS="C0123ABCD:smilecraft,C0456EFGH:brightsmile"

Trust model: the clinic is chosen by the Slack *channel id* via server-side config.
Message text never selects a tenant. Channels not in the map are refused, and DMs
are refused (a DM has no clinic binding).
"""
import logging
import os
import re
import threading
from collections import OrderedDict

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from sidequest_agent.web.app import FRIENDLY_STOP, build_service
from sidequest_agent.web.service import ChatService, ServiceError

log = logging.getLogger("slack_app")
MENTION = re.compile(r"<@[A-Z0-9]+>")


def parse_channel_clinics(raw: str) -> dict[str, str]:
    out = {}
    for pair in filter(None, (p.strip() for p in raw.split(","))):
        channel, _, slug = pair.partition(":")
        if not channel or not slug:
            raise ValueError("SLACK_CHANNEL_CLINICS entries must look like CHANNEL_ID:clinic_slug")
        out[channel] = slug
    return out


class SeenEvents:
    """Slack retries events that aren't acked fast enough; drop repeats so we don't double-spend tokens."""
    def __init__(self, cap: int = 1000):
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._cap, self._lock = cap, threading.Lock()

    def first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            if len(self._seen) > self._cap:
                self._seen.popitem(last=False)
            return True


def format_reply(out) -> str:
    text = out.answer or FRIENDLY_STOP.get(out.stopped_reason, "No answer.")
    return f"{text}\n_{out.steps} steps · {out.total_tokens} tokens · ref {out.request_id}_"


def format_sql(out) -> str | None:
    if not out.queries:
        return None
    lines = [f"```{q['sql']}```\n{q['rows']} rows" if q["ok"] else f"```{q['sql']}```\nrefused: {q['refusal']}"
             for q in out.queries]
    return "*How I got this*\n" + "\n".join(lines)


def handle_message(service: ChatService, channel_clinics: dict[str, str], channel: str, text: str,
                   say, thread_ts: str) -> None:
    slug = channel_clinics.get(channel)
    if slug is None:
        say(text="This channel isn't linked to a clinic, so I can't answer here.", thread_ts=thread_ts)
        return
    question = MENTION.sub("", text or "").strip()
    try:
        out = service.ask_for_clinic(slug, question)
    except ServiceError as e:
        say(text=e.message, thread_ts=thread_ts)
        return
    except Exception:
        log.exception("unhandled error")
        say(text="Something went wrong. Please try again.", thread_ts=thread_ts)
        return
    say(text=format_reply(out), thread_ts=thread_ts)
    if (detail := format_sql(out)):
        say(text=detail, thread_ts=thread_ts)


def create_app(service: ChatService, channel_clinics: dict[str, str], *, token: str | None = None) -> App:
    app = App(token=token or os.environ["SLACK_BOT_TOKEN"])
    seen = SeenEvents()

    @app.event("app_mention")
    def on_mention(event, say, body):
        # Bolt acks the event itself; retries (same event_id) are dropped here.
        if not seen.first_time(body.get("event_id", event.get("ts", ""))):
            return
        handle_message(service, channel_clinics, event["channel"], event.get("text", ""),
                       say, event.get("thread_ts") or event["ts"])

    @app.event("message")
    def on_message(event, say, body):
        # Only DMs reach here meaningfully; channel chatter without a mention is ignored.
        if event.get("channel_type") != "im" or event.get("bot_id") or event.get("subtype"):
            return
        if not seen.first_time(body.get("event_id", event.get("ts", ""))):
            return
        say(text="DMs aren't linked to a clinic. Please @mention me in your clinic's channel.",
            thread_ts=event.get("thread_ts") or event["ts"])

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    channel_clinics = parse_channel_clinics(os.environ.get("SLACK_CHANNEL_CLINICS", ""))
    if not channel_clinics:
        raise SystemExit("SLACK_CHANNEL_CLINICS is required, e.g. 'C0123ABCD:smilecraft'")
    # Slack identifies callers; access codes are unused here, but the service requires a non-empty map.
    service = build_service(require_codes=False)
    unknown = set(channel_clinics.values()) - set(service.tenants)
    if unknown:
        raise SystemExit(f"unknown clinics in SLACK_CHANNEL_CLINICS: {sorted(unknown)}")
    SocketModeHandler(create_app(service, channel_clinics), os.environ["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
