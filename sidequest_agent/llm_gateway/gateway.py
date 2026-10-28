from sidequest_agent.llm_gateway.provider import BaseProvider
from sidequest_agent.llm_gateway.schemas import ChatRequest, ChatResponse
from sidequest_agent.llm_gateway.tracker import UsageTracker
from sidequest_agent.llm_gateway.exceptions import RetryableError, NonRetryableError
from collections.abc import Iterator

class AIGateway:
    def __init__(self):
        self.providers: list[BaseProvider] = []
        self.usage_tracker = UsageTracker()

    def register_provider(self, provider: BaseProvider):
        self.providers.append(provider)

    def stream(self, request: ChatRequest) -> Iterator[str]:
        matching_providers = [p for p in self.providers if p.supports_model(request.model)]
        
        if not matching_providers:
            raise ValueError(f"No provider registered for model: {request.model}")

        providers = sorted(matching_providers, key=lambda p: p.priority)

        last_error = None
        for provider in providers:
            try:
                for content_chunk, usage_chunk in provider.stream(request):
                    if usage_chunk is not None:
                        dummy_response = ChatResponse(
                            id="stream",
                            model=request.model,
                            content="",
                            usage=usage_chunk,
                            provider_name=provider.name
                        )
                        self.usage_tracker.record(dummy_response)
                    
                    if content_chunk is not None:
                        yield content_chunk
                return
            except RetryableError as e:
                last_error = e
                continue
            except NonRetryableError:
                raise

        raise RuntimeError(f"All providers failed to stream for model {request.model}. Last error: {last_error}")    

    def complete(self, request: ChatRequest) -> ChatResponse:
        matching_providers = [p for p in self.providers if p.supports_model(request.model)]
        
        if not matching_providers:
            raise ValueError(f"No provider registered for model: {request.model}")

        providers = sorted(matching_providers, key=lambda p: p.priority)

        last_error = None
        for provider in providers:
            try:
                response = provider.complete(request)
                self.usage_tracker.record(response)
                return response
            except RetryableError as e:
                last_error = e
                continue
            except NonRetryableError:
                raise

        raise RuntimeError(f"All providers failed for model {request.model}. Last error: {last_error}")

    def get_usage_summary(self) -> dict:
        return self.usage_tracker.summary()