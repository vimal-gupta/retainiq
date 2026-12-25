"""A LangChain chat model over RetainIQ's own LLM adapter, so routing, budgets and usage tracking stay in llm_gateway."""
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_ROLES = {"system": "system", "human": "user", "ai": "assistant"}


class GatewayChatModel(BaseChatModel):
    llm: Any                 # retainiq.agent.loop.LLM, a Protocol, which pydantic cannot check

    @property
    def _llm_type(self) -> str:
        return "retainiq-llm-gateway"

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        reply = self.llm.complete([{"role": _ROLES[m.type], "content": m.content} for m in messages], kwargs["response_format"])
        usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": reply.total_tokens}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply.content, usage_metadata=usage))])
