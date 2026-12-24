"""HTTP transport and envelopes shared by text and vision chat adapters."""

from dataclasses import dataclass
from typing import Any

import httpx

from disaster_monitor.application.dto import ModelMessage, ModelTool
from disaster_monitor.domain.errors import ModelResponseError, ModelRuntimeError


@dataclass(frozen=True, slots=True)
class ChatProtocol:
    chat_path: str
    models_path: str
    models_key: str
    model_id_key: str
    response_name: str
    invalid_payload: str
    completion_choices: bool = False

    def payload(self, response: httpx.Response) -> dict[str, Any]:
        try:
            result = response.json()
        except (ValueError, RecursionError) as error:
            raise ModelResponseError(
                f"{self.response_name} returned invalid JSON."
            ) from error
        if not isinstance(result, dict):
            raise ModelResponseError(self.invalid_payload)
        return result

    def message(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self.completion_choices:
            choices = payload.get("choices")
            choice = choices[0] if isinstance(choices, list) and choices else None
            if not isinstance(choice, dict):
                return None
            # Some compatible providers omit the field. When supplied,
            # require a terminal success before accepting text or tool calls.
            if choice.get("finish_reason", "stop") not in ("stop", "tool_calls"):
                raise ModelResponseError(
                    "The model provider returned a partial answer."
                )
            message = choice.get("message")
        else:
            if (
                payload.get("done", True) is not True
                or payload.get("done_reason", "stop") != "stop"
            ):
                raise ModelResponseError("The local runtime returned a partial answer.")
            message = payload.get("message")
        return message if isinstance(message, dict) else None


OLLAMA = ChatProtocol(
    chat_path="/api/chat",
    models_path="/api/tags",
    models_key="models",
    model_id_key="name",
    response_name="Ollama",
    invalid_payload="Ollama returned an invalid response payload.",
)
OPENAI_COMPATIBLE = ChatProtocol(
    chat_path="/chat/completions",
    models_path="/models",
    models_key="data",
    model_id_key="id",
    response_name="The model provider",
    invalid_payload="The model provider returned an invalid payload.",
    completion_choices=True,
)


class ChatAdapter:
    _protocol: ChatProtocol

    def __init__(
        self,
        model_name: str,
        base_url: str,
        timeout_seconds: float,
        max_tokens: int,
        client: httpx.AsyncClient | None,
        *,
        api_key: str | None = None,
    ) -> None:
        self._model_name = model_name
        self._base_url = base_url.rstrip("/")
        self._max_tokens = max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds, headers=headers
        )
        self._owns_client = client is None

    async def _chat(
        self, payload: dict[str, Any], *, unavailable: str
    ) -> dict[str, Any]:
        try:
            response = await self._client.post(
                f"{self._base_url}{self._protocol.chat_path}", json=payload
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise ModelRuntimeError(unavailable) from error
        return self._protocol.payload(response)

    async def _model_status(self) -> tuple[bool, dict[str, Any] | None]:
        try:
            response = await self._client.get(
                f"{self._base_url}{self._protocol.models_path}"
            )
            response.raise_for_status()
            payload = self._protocol.payload(response)
        except (httpx.HTTPError, ModelResponseError):
            return False, None
        models = payload.get(self._protocol.models_key)
        if not isinstance(models, list):
            return True, None
        for item in models:
            if isinstance(item, dict) and item.get(self._protocol.model_id_key) == (
                self._model_name
            ):
                return True, item
        return True, None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def chat_messages(messages: tuple[ModelMessage, ...]) -> list[dict[str, str]]:
    return [{"role": item.role, "content": item.content} for item in messages]


def chat_tools(tools: tuple[ModelTool, ...]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]
