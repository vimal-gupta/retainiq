"""uv run python -m sidequest_agent.demo "which high-value patients have high lapse risk?" [clinic_slug]

Uses $DATABASE_URL. An empty database is filled with the synthetic demo clinics first.
"""
import sys

from shared.retainiq_data import db, master_data
from shared.retainiq_data.generate import generate
from sidequest_agent.agent.groq_llm import GroqLLM
from sidequest_agent.agent.loop import Agent
from sidequest_agent.policy_gateway import PolicyGateway

if __name__ == "__main__":
    question = sys.argv[1] if len(sys.argv) > 1 else "How many high-value patients have high lapse risk and an open episode?"
    slug = sys.argv[2] if len(sys.argv) > 2 else "smilecraft"
    dsn = db.default_dsn()
    c = db.connect(dsn)
    master_data.apply_schema(c)
    if c.execute("SELECT count(*) FROM organizations").fetchone()[0] == 0:
        c.close()
        generate(dsn)
        c = db.connect(dsn)
    row = c.execute("SELECT id FROM organizations WHERE slug = ?", (slug,)).fetchone()
    c.close()
    if row is None:
        sys.exit(f"unknown clinic slug: {slug}")
    agent = Agent(GroqLLM(), PolicyGateway(dsn, row[0]), trace_path="agent_trace.jsonl")
    result = agent.run(question)
    print(f"[{result.stopped_reason}] steps={result.steps} tokens={result.total_tokens}")
    print(result.answer)
