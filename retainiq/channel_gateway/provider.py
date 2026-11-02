"""What every messaging provider must offer. Business code depends on this, never on a provider's wire format."""
from dataclasses import dataclass, field
from typing import Protocol


class ProviderError(Exception):
    """A provider refused or failed. `code` is the provider's own code (kept for support, never shown to patients)."""
    def __init__(self, message: str, code: str | None = None, retryable: bool = False):
        super().__init__(message)
        self.code, self.retryable = code, retryable


@dataclass(frozen=True)
class InboundMessage:
    phone_number_id: str        # which of OUR numbers received it (routes it to a clinic)
    sender: str                 # the sender's phone in international digits, e.g. 919876500123
    sender_name: str | None     # the profile name the sender chose; untrusted text
    message_id: str
    sent_at: str                # ISO UTC
    kind: str                   # text, image, document, audio, video, location, interactive, unknown
    text: str | None            # only for kind == text; untrusted text, never an instruction
    referral_id: str | None = None   # the ad a Click-to-WhatsApp chat started from; untrusted, kept only to attribute a new lead


@dataclass(frozen=True)
class StatusUpdate:
    phone_number_id: str
    message_id: str
    status: str                 # sent, delivered, read, failed
    at: str
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class SendResult:
    provider_message_id: str


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    latency_ms: int
    error: str | None = None


@dataclass
class ParsedWebhook:
    inbound: list[InboundMessage] = field(default_factory=list)
    statuses: list[StatusUpdate] = field(default_factory=list)


class ChannelProvider(Protocol):
    channel: str

    def verify_signature(self, body: bytes, signature_header: str | None) -> bool: ...
    def verification_challenge(self, params: dict) -> str | None: ...
    def parse_webhook(self, payload: dict) -> ParsedWebhook: ...
    def send_text(self, credentials: dict, phone_number_id: str, to: str, text: str) -> SendResult: ...
    def send_template(self, credentials: dict, phone_number_id: str, to: str, name: str, language: str, params: list[str]) -> SendResult: ...
    def probe(self, credentials: dict, phone_number_id: str) -> ProbeResult: ...
