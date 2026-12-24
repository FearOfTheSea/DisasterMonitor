"""Adapter for providers implementing the OpenAI-compatible chat API."""

import json
from typing import Any

import httpx

from disaster_monitor.application.dto import (
    ModelReadiness,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
)
from disaster_monitor.domain.errors import ModelResponseError
from disaster_monitor.infrastructure.chat_transport import (
    OPENAI_COMPATIBLE,
    ChatAdapter,
    chat_messages,
    chat_tools,
)


class OpenAICompatibleAdapter(ChatAdapter):
    """Call any configured provider exposing ``/chat/completions``."""

    _protocol = OPENAI_COMPATIBLE

    def __init__(
        self,
        *,
        model_name: str,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_tokens: int = 512,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            model_name, base_url, timeout_seconds, max_tokens, client, api_key=api_key
        )

    async def generate(self, request: ModelRequest) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": self._model_name,
            "messages": chat_messages(request.messages),
            "max_tokens": request.max_tokens or self._max_tokens,
        }
        if request.tools:
            payload["tools"] = chat_tools(request.tools)
            payload["tool_choice"] = "auto"
        body = await self._chat(
            payload,
            unavailable="The configured model provider is unavailable or rejected "
            "the request.",
        )
        message = self._protocol.message(body)
        if message is None:
            raise ModelResponseError("The model provider returned no chat message.")
        if body["choices"][0].get("finish_reason") in ("length", "content_filter"):
            raise ModelResponseError("The model provider returned a partial answer.")
        content = message.get("content")
        text = content if isinstance(content, str) else ""
        calls = self._tool_calls(message.get("tool_calls"))
        if not text.strip() and not calls:
            raise ModelResponseError("The model provider returned an empty response.")
        model = body.get("model")
        return ModelResponse(
            text=text.strip(),
            model=model if isinstance(model, str) else self._model_name,
            tool_calls=calls,
        )

    async def check_readiness(self) -> ModelReadiness:
        available, model = await self._model_status()
        return ModelReadiness(available, model is not None, self._model_name)

    @classmethod
    def _tool_calls(cls, value: object) -> tuple[ModelToolCall, ...]:
        if value is None:
            return ()
        if not isinstance(value, list):
            raise ModelResponseError("The model provider returned invalid tool calls.")
        result: list[ModelToolCall] = []
        for item in value:
            function = item.get("function") if isinstance(item, dict) else None
            name = function.get("name") if isinstance(function, dict) else None
            arguments = (
                function.get("arguments") if isinstance(function, dict) else None
            )
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError as error:
                    raise ModelResponseError(
                        "The model provider returned invalid tool arguments."
                    ) from error
            if not isinstance(name, str) or not name or not isinstance(arguments, dict):
                raise ModelResponseError(
                    "The model provider returned invalid tool calls."
                )
            result.append(ModelToolCall(name=name, arguments=arguments))
        return tuple(result)
