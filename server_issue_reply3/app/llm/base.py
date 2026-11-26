"""The LLM provider contract.

The LLM sits strictly below the diagnosis: it receives findings that are already
settled and returns prose. It cannot add, remove, or alter a finding -- not
because the prompt asks it not to, but because the guard in
``app/drafting/guard.py`` re-checks the output and discards it if a value moved.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """Everything the model is allowed to see.

    Deliberately small: findings, one endpoint spec, a format profile, and the
    text to rewrite. Never the endpoint registry, never the documentation
    bundle, never a past reply's content, never a real secret.
    """

    instruction: str
    diagnosis: dict[str, Any]
    draft: str
    endpoint: dict[str, Any] = field(default_factory=dict)
    format_profile: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    text: str
    provider: str
    failed_reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.failed_reason is None and bool(self.text.strip())


class LLMProvider(ABC):
    name: str = "llm"

    @abstractmethod
    def complete(self, request: LLMRequest) -> LLMResponse:
        """Rewrite a draft. Never raises -- a failure is a returned result."""


class NullLLMProvider(LLMProvider):
    """No LLM. Returns the deterministic draft unchanged.

    This is what the entire test suite uses, and what runs when no provider is
    configured. That the pipeline is complete and correct with this in place is
    the property that keeps the LLM optional.
    """

    name = "null"

    def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text=request.draft, provider=self.name)
