from abc import ABC, abstractmethod
from collections.abc import Iterator
from sidequest_agent.llm_gateway.schemas import ChatRequest, ChatResponse, Usage

class BaseProvider(ABC):
    priority: int = 100
    name: str = "base"

    @abstractmethod
    def supports_model(self, model_name: str) -> bool:
        pass

    @abstractmethod
    def complete(self, request: ChatRequest) -> ChatResponse:
        pass

    @abstractmethod
    def stream(self, request: ChatRequest) -> Iterator[tuple[str | None, Usage | None]]:
        pass