"""OpenAI-compatible image analysis adapter sharing the strict local result parser."""

import base64

import httpx

from disaster_monitor.application.multimodal import (
    VisualAnalysisRequest,
    VisualModelPrediction,
)
from disaster_monitor.application.prompts.visual_analysis import (
    VISUAL_ANALYSIS_SYSTEM_PROMPT,
    visual_analysis_prompt,
)
from disaster_monitor.infrastructure.chat_transport import OPENAI_COMPATIBLE
from disaster_monitor.infrastructure.vision.ollama_vision_adapter import (
    OllamaVisionAdapter,
)

_SEED = 7


class OpenAICompatibleVisionAdapter(OllamaVisionAdapter):
    """Send image analysis requests to a compatible multimodal chat endpoint."""

    _protocol = OPENAI_COMPATIBLE

    def __init__(
        self,
        *,
        model_name: str,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 180.0,
        max_tokens: int = 384,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        owns_client = client is None
        client = client or httpx.AsyncClient(timeout=timeout_seconds, headers=headers)
        super().__init__(
            model_name,
            base_url,
            timeout_seconds=timeout_seconds,
            max_tokens=max_tokens,
            client=client,
            adapter_version="openai-compatible-vision-v1",
        )
        self._owns_client = owns_client

    async def analyze(self, request: VisualAnalysisRequest) -> VisualModelPrediction:
        image = base64.b64encode(request.asset.content).decode("ascii")
        image_url = f"data:{request.asset.media_type};base64,{image}"
        payload = await self._chat(
            {
                "model": self._model_name,
                "messages": [
                    {"role": "system", "content": VISUAL_ANALYSIS_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": visual_analysis_prompt(request.question),
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": image_url},
                            },
                        ],
                    },
                ],
                "max_tokens": self._max_tokens,
                "temperature": 0,
                "seed": _SEED,
                "response_format": {"type": "json_object"},
            },
            unavailable="The configured multimodal model provider is unavailable.",
        )
        message = self._protocol.message(payload)
        return self._predict_json(
            message.get("content") if message is not None else None
        )
