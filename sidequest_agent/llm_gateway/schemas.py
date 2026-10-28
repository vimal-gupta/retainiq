from dataclasses import dataclass
from typing import Any

@dataclass
class Message:
    role: str
    content: str

@dataclass
class ChatRequest:
    model: str
    messages: list[Message]
    temperature: float = 0.0
    max_tokens: int | None = None
    response_format: dict | None = None

@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: float = 0.0

@dataclass
class ChatResponse:
    id: str
    model: str
    content: str
    usage: Usage
    provider_name: str
    raw_response: dict[str, Any] | None = None