"""uv run python -m sidequest_agent.demo "which high-value customers are at high churn risk?" [tenant_id]"""
import sys

from shared.retainiq_data.generate import DEFAULT_PATH, generate
from sidequest_agent.agent.groq_llm import GroqLLM
from sidequest_agent.agent.loop import Agent
from sidequest_agent.policy_gateway import PolicyGateway

if __name__ == "__main__":
    question = sys.argv[1] if len(sys.argv) > 1 else "How many high-value customers are at high churn risk?"
    tenant = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    if not DEFAULT_PATH.exists():
        generate()
    agent = Agent(GroqLLM(), PolicyGateway(DEFAULT_PATH, tenant), trace_path="agent_trace.jsonl")
    result = agent.run(question)
    print(f"[{result.stopped_reason}] steps={result.steps} tokens={result.total_tokens}")
    print(result.answer)
