"""The read-only tools OpsPilot's model may call, served over MCP. One server is one clinic: no tool takes an argument.

Every answer comes from one dry run (counts, codes, opaque ids), so an investigation sees one consistent moment. Nothing here can change
data: actions are not exposed. Needs the `opspilot` dependency group.
"""
from collections import Counter
from functools import cached_property

from mcp.server import MCPServer

from retainiq.sequences.service import OutreachService


class _Clinic:
    def __init__(self, outreach: OutreachService, slug: str):
        self.outreach, self.slug = outreach, slug

    @cached_property
    def facts(self) -> dict:
        return self.outreach.dry_run(self.slug)


def build_server(outreach: OutreachService, slug: str) -> MCPServer:
    clinic = _Clinic(outreach, slug)
    server = MCPServer("opspilot", log_level="ERROR")

    @server.tool()
    def list_sequences() -> dict:
        """The clinic's follow-up sequences: type, trigger, whether each is on and whether it could be turned on."""
        return {"sequences": clinic.facts["sequences"]}

    @server.tool()
    def queue_health() -> dict:
        """Steps by status, what a refresh would enrol or make due, and visits it can no longer reach."""
        f = clinic.facts
        return {"steps_by_status": dict(Counter(s["status"] for s in f["steps"])), "refresh_would": f["refresh"],
                "missed_visits": sum(f["missed_visits"].values()), "active_enrolments": f["active_enrolments"]}

    @server.tool()
    def eligibility_summary() -> dict:
        """How many patients consent and channel preference rule out."""
        return clinic.facts["patients"]

    @server.tool()
    def blocker_summary() -> dict:
        """Why waiting steps cannot be sent, counted per reason."""
        return {"by_blocker": dict(Counter(b for s in clinic.facts["steps"] for b in s["blockers"]))}

    @server.tool()
    def send_failures() -> dict:
        """Failed sends by provider error code, how many may be retried, and sends whose outcome is unknown."""
        failed = [s for s in clinic.facts["steps"] if s["status"] == "failed"]
        return {"by_error_code": dict(Counter(s["error_code"] or "unknown" for s in failed if not s["interrupted"])),
                "retryable": sum(s["retryable"] is True for s in failed), "outcome_unknown": sum(s["interrupted"] for s in failed)}

    @server.tool()
    def channel_status() -> dict:
        """Whether this clinic's WhatsApp number is connected and usable."""
        return {"whatsapp_connected": clinic.facts["account_ok"]}

    return server
