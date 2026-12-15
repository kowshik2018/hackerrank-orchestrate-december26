"""Anthropic LLM client with tool calling, bounded retries, token accounting."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import anthropic

from code.config import llm_config


class LLMUnavailable(Exception):
    pass


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    errors: int = 0

    def add(self, usage_msg) -> None:
        self.calls += 1
        self.input_tokens += getattr(usage_msg, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage_msg, "output_tokens", 0) or 0

    def to_dict(self) -> dict:
        return {
            "model_calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
        }


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[dict]
    stop_reason: str | None
    raw: object = None


class LLMClient:
    """Thin wrapper over the Anthropic Messages API with a tool loop."""

    def __init__(self, config=llm_config):
        self.config = config
        self.usage = Usage()
        if config.provider != "anthropic":
            raise LLMUnavailable(f"unsupported provider {config.provider!r}")
        if not config.has_credentials:
            raise LLMUnavailable(
                "LLM credentials missing: set ANTHROPIC_AUTH_TOKEN (Bearer) or "
                "LLM_API_KEY/ANTHROPIC_API_KEY (x-api-key) in the environment")
        kwargs = {}
        if config.api_key:
            kwargs["api_key"] = config.api_key
        else:
            token = config.auth_token or config._token_from_file() or config._token_from_claude_settings()
            kwargs["auth_token"] = token
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self.client = anthropic.Anthropic(**kwargs)

    def _call_with_retry(self, **kwargs) -> object:
        delay = 1.0
        last: Exception | None = None
        for _ in range(self.config.max_retries):
            try:
                msg = self.client.messages.create(**kwargs)
                self.usage.add(msg.usage)
                return msg
            except (anthropic.RateLimitError, anthropic.APIConnectionError,
                    anthropic.InternalServerError, anthropic.APITimeoutError) as e:
                last = e
                self.usage.errors += 1
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
        raise LLMUnavailable(f"model call failed after retries: {last}")

    def decide(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        """One model turn. Returns text and/or tool calls."""
        msg = self._call_with_retry(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            system=system,
            messages=messages,
            **({"tools": tools} if tools else {}),
        )
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        for block in msg.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append({"id": block.id, "name": block.name, "input": block.input})
        return LLMResponse(
            text="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            stop_reason=msg.stop_reason,
            raw=msg,
        )
