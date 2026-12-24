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


@pytest.mark.parametrize(
    "outcome,status",
    [("length", 502), ("content_filter", 502), ("timeout", 503), ("rate", 503)],
)
async def test_hosted_failures_preserve_http_error_kind_and_transcript(
    tmp_path, outcome, status
):
    from disaster_monitor.infrastructure.composition import AppDependencyOverrides
    from disaster_monitor.infrastructure.configuration import Settings
    from disaster_monitor.main import create_app

    def respond(request):
        if outcome == "timeout":
            raise httpx.ReadTimeout("private upstream detail")
        if outcome == "rate":
            return httpx.Response(429, json={"error": "private upstream detail"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": outcome,
                        "message": {"content": "private upstream detail"},
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAICompatibleAdapter(
            model_name="fixture", base_url="https://model.example/v1", client=client
        )
        settings = Settings(
            _env_file=None,
            news_sensing_enabled=False,
            country_catalog_automatic_updates=False,
            operational_database_url=None,
            discovery_scan_store_path=tmp_path / "scans",
            discovery_collection_path=tmp_path / "reports.sqlite",
            country_catalog_root=tmp_path / "geography",
        )
        app = create_app(settings, overrides=AppDependencyOverrides(model=model))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api,
        ):
            response = await api.post(
                "/api/v1/assistant", json={"question": "How do I zoom on the map?"}
            )
            assert response.status_code == status
            assert "private upstream detail" not in response.text
            assert (await api.get("/api/v1/conversations")).json() == []
