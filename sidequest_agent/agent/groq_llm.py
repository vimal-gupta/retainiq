"""Adapter: AIGateway -> agent LLM protocol.

Reuses the existing provider abstraction so the agent never touches a provider SDK.
"""
from sidequest_agent.agent.loop import LLMReply

from sidequest_agent.llm_gateway import AIGateway, ChatRequest, GroqProvider, Message


class GroqLLM:
    def __init__(self, model: str = "qwen/qwen3.8-27b"):
        self.model = model
        self.gateway = AIGateway()
        self.gateway.register_provider(GroqProvider())

    def complete(self, messages: list[dict], response_format: dict) -> LLMReply:
        req = ChatRequest(
            model=self.model,
            messages=[Message(role=m["role"], content=m["content"]) for m in messages],
            temperature=0.0, response_format=response_format,
        )
        resp = self.gateway.complete(req)
        return LLMReply(content=resp.content, total_tokens=resp.usage.total_tokens)
