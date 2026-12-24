import httpx
import pytest

from disaster_monitor.application.dto import ModelRequest
from disaster_monitor.domain.errors import ModelResponseError
from disaster_monitor.infrastructure.llm.openai_compatible_adapter import (
    OpenAICompatibleAdapter,
)


@pytest.mark.parametrize("reason", ["length", "content_filter"])
async def test_incomplete_hosted_answers_are_not_returned_as_complete(reason):
    def respond(request):
        choice = {"finish_reason": reason, "message": {"content": "Partial answer"}}
        return httpx.Response(200, json={"choices": [choice]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAICompatibleAdapter(
            model_name="fixture", base_url="https://model.example/v1", client=client
        )
        with pytest.raises(ModelResponseError):
            await model.generate(ModelRequest(messages=()))
