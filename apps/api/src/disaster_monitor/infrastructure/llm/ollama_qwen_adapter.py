"""Ollama adapter for a locally running Qwen model."""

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
    OLLAMA,
    ChatAdapter,
    chat_messages,
    chat_tools,
)


class OllamaQwenAdapter(ChatAdapter):
    """Translate the application model port to Ollama's local HTTP API."""

    _protocol = OLLAMA

    def __init__(
        self,
        model_name: str,
        base_url: str,
        timeout_seconds: float = 60.0,
        max_tokens: int = 512,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(model_name, base_url, timeout_seconds, max_tokens, client)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate one non-streaming answer from Ollama's chat endpoint."""
        request_payload: dict[str, Any] = {
            "model": self._model_name,
            "messages": chat_messages(request.messages),
            "stream": False,
            "think": False,
            "options": {
                "num_predict": request.max_tokens or self._max_tokens,
                "temperature": 0.2,
            },
        }
        if request.tools:
            request_payload["tools"] = chat_tools(request.tools)
        payload = await self._chat(
            request_payload,
            unavailable="The local Ollama service is unavailable or rejected "
            "the request.",
        )
        message = self._protocol.message(payload)
        generated_text = message.get("content") if message is not None else None
        tool_calls = self._tool_calls(
            message.get("tool_calls") if message is not None else None
        )
        if not isinstance(generated_text, str):
            generated_text = ""
        if not generated_text.strip() and not tool_calls:
            raise ModelResponseError("Ollama returned an empty response.")
        return ModelResponse(
            text=generated_text.strip(),
            model=self._model_name,
            tool_calls=tool_calls,
        )

    async def check_readiness(self) -> ModelReadiness:
        """Check the Ollama service and whether the configured model is installed."""
        available, model = await self._model_status()
        return ModelReadiness(available, model is not None, self._model_name)

    @staticmethod
    def _tool_calls(value: object) -> tuple[ModelToolCall, ...]:
        if value is None:
            return ()
        if not isinstance(value, list):
            raise ModelResponseError("Ollama returned invalid tool calls.")
        calls: list[ModelToolCall] = []
        for item in value:
            if not isinstance(item, dict):
                raise ModelResponseError("Ollama returned an invalid tool call.")
            function = item.get("function")
            if not isinstance(function, dict):
                raise ModelResponseError("Ollama returned an invalid tool function.")
            name = function.get("name")
            arguments = function.get("arguments")
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(arguments, dict)
                or any(not isinstance(key, str) for key in arguments)
            ):
                raise ModelResponseError("Ollama returned invalid tool arguments.")
            calls.append(ModelToolCall(name=name, arguments=dict(arguments)))
        return tuple(calls)
