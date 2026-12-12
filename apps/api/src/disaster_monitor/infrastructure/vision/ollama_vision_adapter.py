"""Focused Ollama adapter for deterministic local vision-language analysis."""

import base64
import json
from typing import Any

import httpx

from disaster_monitor.application.multimodal import (
    VisualAnalysisRequest,
    VisualModelPrediction,
    VisualModelReadiness,
)
from disaster_monitor.application.prompts.visual_analysis import (
    VISUAL_ANALYSIS_PROMPT_VERSION,
    VISUAL_ANALYSIS_SYSTEM_PROMPT,
    visual_analysis_prompt,
)
from disaster_monitor.domain.errors import ModelResponseError
from disaster_monitor.domain.multimodal import (
    DamageLevel,
    VisualAnalysisConfiguration,
)
from disaster_monitor.infrastructure.chat_transport import OLLAMA, ChatAdapter

ADAPTER_VERSION = "ollama-vision-adapter-v2"
ANALYSIS_VERSION = "bounded-damage-vqa-v1"
PREPROCESSING_VERSION = "original-png-jpeg-bytes-v1"
TEMPERATURE = 0.0
SEED = 7

_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "damage_level",
        "damage_confidence",
        "damage_cues",
        "answer",
        "answerable",
        "answer_confidence",
        "answer_cues",
    ],
    "properties": {
        "damage_level": {
            "type": "string",
            "enum": [item.value for item in DamageLevel],
        },
        "damage_confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "damage_cues": {
            "type": "array",
            "maxItems": 4,
            "items": {"type": "string", "maxLength": 160},
        },
        "answer": {"type": ["string", "null"], "maxLength": 200},
        "answerable": {"type": "boolean"},
        "answer_confidence": {
            "type": ["number", "null"],
            "minimum": 0,
            "maximum": 1,
        },
        "answer_cues": {
            "type": "array",
            "maxItems": 4,
            "items": {"type": "string", "maxLength": 160},
        },
    },
}


class OllamaVisionAdapter(ChatAdapter):
    """Use one configured local VLM without exposing model choice to the agent."""

    _protocol = OLLAMA

    def __init__(
        self,
        model_name: str,
        base_url: str,
        *,
        timeout_seconds: float = 180.0,
        max_tokens: int = 384,
        client: httpx.AsyncClient | None = None,
        adapter_version: str = ADAPTER_VERSION,
    ) -> None:
        super().__init__(model_name, base_url, timeout_seconds, max_tokens, client)
        self._adapter_version = adapter_version
        self._model_digest: str | None = None

    async def analyze(self, request: VisualAnalysisRequest) -> VisualModelPrediction:
        encoded = base64.b64encode(request.asset.content).decode("ascii")
        payload = await self._chat(
            {
                "model": self._model_name,
                "messages": [
                    {"role": "system", "content": VISUAL_ANALYSIS_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": visual_analysis_prompt(request.question),
                        "images": [encoded],
                    },
                ],
                "format": _OUTPUT_SCHEMA,
                "stream": False,
                "think": False,
                "options": {
                    "num_predict": self._max_tokens,
                    "temperature": TEMPERATURE,
                    "seed": SEED,
                },
            },
            unavailable="The configured local visual model is unavailable.",
        )
        if payload.get("model") not in {None, self._model_name}:
            raise ModelResponseError("Ollama returned an unexpected visual model ID.")
        message = self._protocol.message(payload) or {}
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            content = message.get("thinking")
        return self._predict_json(content)

    def _predict_json(self, content: object) -> VisualModelPrediction:
        provider = self._protocol.response_name
        if not isinstance(content, str) or not content.strip():
            raise ModelResponseError(f"{provider} returned no visual JSON content.")
        try:
            item = json.loads(content)
        except json.JSONDecodeError as error:
            raise ModelResponseError(
                f"{provider} returned invalid visual JSON."
            ) from error
        return self._prediction(item)

    async def check_readiness(self) -> VisualModelReadiness:
        available, model = await self._model_status()
        if available and self._protocol is OLLAMA:
            digest = model.get("digest") if model is not None else None
            self._model_digest = digest if isinstance(digest, str) else None
        return self._readiness(available, model is not None)

    def _readiness(
        self, runtime_available: bool, model_available: bool
    ) -> VisualModelReadiness:
        return VisualModelReadiness(
            runtime_available=runtime_available,
            model_available=model_available,
            model_id=self._model_name,
            model_digest=self._model_digest,
            adapter_version=self._adapter_version,
            prompt_version=VISUAL_ANALYSIS_PROMPT_VERSION,
            preprocessing_version=PREPROCESSING_VERSION,
        )

    def _prediction(self, item: object) -> VisualModelPrediction:
        if not isinstance(item, dict) or set(item) != set(_OUTPUT_SCHEMA["required"]):
            raise ModelResponseError("The visual result has an invalid shape.")
        try:
            damage_level = DamageLevel(item["damage_level"])
        except (ValueError, TypeError) as error:
            raise ModelResponseError("The visual damage label is invalid.") from error
        damage_confidence = _confidence(item["damage_confidence"])
        answer_confidence = _confidence(item["answer_confidence"])
        answer = item["answer"]
        answerable = item["answerable"]
        if answer is not None and (not isinstance(answer, str) or len(answer) > 200):
            raise ModelResponseError("The visual answer is invalid.")
        if not isinstance(answerable, bool):
            raise ModelResponseError("The visual answerability flag is invalid.")
        if not answerable and (answer is not None or answer_confidence is not None):
            raise ModelResponseError("An unanswerable visual result must abstain.")
        return VisualModelPrediction(
            damage_level=damage_level,
            damage_confidence=damage_confidence,
            damage_cues=_cues(item["damage_cues"]),
            answer=answer.strip() if isinstance(answer, str) else None,
            answerable=answerable,
            answer_confidence=answer_confidence,
            answer_cues=_cues(item["answer_cues"]),
            configuration=VisualAnalysisConfiguration(
                model_id=self._model_name,
                model_digest=self._model_digest,
                adapter_version=self._adapter_version,
                analysis_version=ANALYSIS_VERSION,
                prompt_version=VISUAL_ANALYSIS_PROMPT_VERSION,
                preprocessing_version=PREPROCESSING_VERSION,
                maximum_output_tokens=self._max_tokens,
                temperature=TEMPERATURE,
                seed=SEED,
            ),
        )


def _confidence(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ModelResponseError("Visual confidence must be numeric or null.")
    result = float(value)
    if not 0 <= result <= 1:
        raise ModelResponseError("Visual confidence is outside zero through one.")
    return result


def _cues(value: object) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or len(value) > 4
        or any(
            not isinstance(item, str) or not item.strip() or len(item) > 160
            for item in value
        )
    ):
        raise ModelResponseError("Visual cues must be bounded non-empty strings.")
    return tuple(item.strip() for item in value)
