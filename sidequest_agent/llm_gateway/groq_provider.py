import os
from collections.abc import Iterator
from groq import Groq, RateLimitError, APIConnectionError, APIStatusError
from sidequest_agent.llm_gateway.provider import BaseProvider
from sidequest_agent.llm_gateway.schemas import ChatRequest, ChatResponse, Usage
from sidequest_agent.llm_gateway.exceptions import RetryableError, NonRetryableError

class GroqProvider(BaseProvider):
    name: str = "groq"
    def __init__(self, priority: int = 10):
        self.priority = priority
        self.client = Groq(api_key=os.environ.get("GROQ_API_KEY"))

    def supports_model(self, model_name: str) -> bool:
        return model_name.startswith(("qwen/", "llama/", "groq/"))

    def stream(self, request: ChatRequest) -> Iterator[tuple[str | None, Usage | None]]:
        formatted_messages = [{"role": m.role, "content": m.content} for m in request.messages]

        kwargs = {
            "model": request.model,
            "messages": formatted_messages,
            "temperature": request.temperature,
            "stream": True,
        }
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens

        try:
            stream_response = self.client.chat.completions.create(**kwargs)
            
            for chunk in stream_response:
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content, None

                x_groq = getattr(chunk, "x_groq", None)
                if x_groq is not None:
                    usage_meta = getattr(x_groq, "usage", None)
                    if usage_meta is not None:
                        prompt_tokens = getattr(usage_meta, "prompt_tokens", 0)
                        completion_tokens = getattr(usage_meta, "completion_tokens", 0)
                        total_tokens = getattr(usage_meta, "total_tokens", prompt_tokens + completion_tokens)
                        
                        cost = self._calculate_cost(request.model, prompt_tokens, completion_tokens)
                        usage = Usage(
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            estimated_cost=cost
                        )
                        yield None, usage

        except (RateLimitError, APIConnectionError) as e:
            raise RetryableError(f"Groq transient stream error: {e}") from e
        except APIStatusError as e:
            if e.status_code and 400 <= e.status_code < 500 and e.status_code != 429:
                raise NonRetryableError(f"Groq client stream error ({e.status_code}): {e}") from e
            raise RetryableError(f"Groq server stream error status ({e.status_code}): {e}") from e
        except Exception as e:
            raise NonRetryableError(f"Groq unexpected stream error: {e}") from e 

    def complete(self, request: ChatRequest) -> ChatResponse:
        formatted_messages = [{"role": m.role, "content": m.content} for m in request.messages]

        kwargs = {
            "model": request.model,
            "messages": formatted_messages,
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens

        if request.response_format is not None:
            kwargs["response_format"] = request.response_format    

        try:
            response = self.client.chat.completions.create(**kwargs)
        except (RateLimitError, APIConnectionError) as e:
            raise RetryableError(f"Groq transient error: {e}") from e
        except APIStatusError as e:
            if e.status_code and 400 <= e.status_code < 500 and e.status_code != 429:
                raise NonRetryableError(f"Groq client error ({e.status_code}): {e}") from e
            raise RetryableError(f"Groq server error status ({e.status_code}): {e}") from e
        except Exception as e:
            raise NonRetryableError(f"Groq unexpected error: {e}") from e

        usage_data = response.usage
        prompt_tokens = usage_data.prompt_tokens if usage_data else 0
        completion_tokens = usage_data.completion_tokens if usage_data else 0
        total_tokens = usage_data.total_tokens if usage_data else (prompt_tokens + completion_tokens)

        cost = self._calculate_cost(request.model, prompt_tokens, completion_tokens)

        usage = Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated_cost=cost
        )

        content = response.choices[0].message.content or ""
        raw_dict = response.model_dump() if hasattr(response, "model_dump") else None

        return ChatResponse(
            id=response.id,
            model=request.model,
            content=content,
            usage=usage,
            provider_name=self.name,
            raw_response=raw_dict
        )

    def _calculate_cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        rates = {
            "qwen/qwen3.8-27b": {"input": 0.20, "output": 0.20},
            "llama-3.1-8b-instant": {"input": 0.05, "output": 0.08}
        }
        model_rates = rates.get(model, {"input": 0.10, "output": 0.10})
        prompt_cost = (prompt_tokens / 1_000_000) * model_rates["input"]
        completion_cost = (completion_tokens / 1_000_000) * model_rates["output"]
        return prompt_cost + completion_cost