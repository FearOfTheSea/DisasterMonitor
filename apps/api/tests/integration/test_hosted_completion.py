import json

import httpx
import pytest

from disaster_monitor.application.dto import ModelRequest
from disaster_monitor.domain.errors import ModelResponseError
from disaster_monitor.infrastructure.llm.openai_compatible_adapter import (
    OpenAICompatibleAdapter,
)


@pytest.fixture
def settings(tmp_path):
    from disaster_monitor.infrastructure.configuration import Settings

    return Settings(
        _env_file=None,
        news_sensing_enabled=False,
        country_catalog_automatic_updates=False,
        operational_database_url=None,
        discovery_scan_store_path=tmp_path / "scans",
        discovery_collection_path=tmp_path / "reports.sqlite",
        country_catalog_root=tmp_path / "geography",
    )


@pytest.mark.parametrize("reason", ["length", "content_filter", "error", None])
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
    [
        ("length", 502),
        ("content_filter", 502),
        ("unclosed", 502),
        ("timeout", 503),
        ("rate", 503),
    ],
)
async def test_hosted_failures_preserve_http_error_kind_and_transcript(
    settings, outcome, status
):
    from disaster_monitor.infrastructure.composition import AppDependencyOverrides
    from disaster_monitor.main import create_app

    prompts = []

    def respond(request):
        prompts.append(json.loads(request.content)["messages"][0]["content"])
        if outcome == "timeout":
            raise httpx.ReadTimeout("private upstream detail")
        if outcome == "rate":
            return httpx.Response(429, json={"error": "private upstream detail"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop" if outcome == "unclosed" else outcome,
                        "message": {"content": "<think>private upstream detail"},
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAICompatibleAdapter(
            model_name="fixture", base_url="https://model.example/v1", client=client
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
            assert prompts and "application has no live" not in prompts[0].lower()
            assert response.status_code == status
            assert "private upstream detail" not in response.text
            assert (await api.get("/api/v1/conversations")).json() == []


@pytest.mark.parametrize("failure", ["timeout", "rate"])
async def test_unavailable_model_is_not_retried_during_grounded_investigation(
    settings, failure
):
    from assistant_http_fixtures import CURRENT_PROMPT, build_current_service

    from disaster_monitor.infrastructure.composition import AppDependencyOverrides
    from disaster_monitor.infrastructure.llm.structured_agent_model import (
        StructuredAgentModel,
    )
    from disaster_monitor.main import create_app

    requests = []

    def respond(request):
        requests.append(request.url.path)
        if failure == "timeout":
            raise httpx.ReadTimeout("provider detail")
        return httpx.Response(429, json={"error": "provider detail"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAICompatibleAdapter(
            model_name="fixture", base_url="https://model.example/v1", client=client
        )
        app = create_app(
            settings,
            overrides=AppDependencyOverrides(
                model=model,
                agent_model=StructuredAgentModel(model),
                investigation=build_current_service(),
            ),
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api,
        ):
            result = await api.post(
                "/api/v1/assistant", json={"question": CURRENT_PROMPT}
            )
            assert result.status_code == 200
            body = result.json()
            assert body["selected_event"]["event_id"] == "global-catalog:fixture-event"
            assert "Buildings damaged" in body["message"]
            assert "provider detail" not in result.text
            transcript = await api.get(
                "/api/v1/conversations/" + body["conversation_id"]
            )
            assert transcript.json()["messages"][-1]["content"] == body["message"]
            assert requests == ["/v1/chat/completions"]


@pytest.mark.parametrize("sections", [True, False])
async def test_localization_uses_bounded_chunks_of_the_actual_grounded_message(
    sections,
):
    from datetime import UTC, datetime

    from disaster_monitor.application.disaster import DisasterReport, ReportSection
    from disaster_monitor.infrastructure.llm.structured_agent_model import (
        MAX_LOCALIZATION_CHUNK,
        StructuredAgentModel,
    )

    citation = "https://example.org/source/observations-2026"
    text = ("Rain " * ((MAX_LOCALIZATION_CHUNK - 15) // 5)) + citation + " (source)."
    message = text + "\n\nCoverage is incomplete."
    report = DisasterReport(
        message=message,
        response_type="current_disaster",
        selected_event=None,
        retrieval_time=datetime.now(UTC),
        sources=(),
        warnings=(),
        sections=(ReportSection("Summary", text),) if sections else (),
    )
    chunks = []
    rejected = []

    def respond(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        chunk = prompt.split("Grounded report:\n", 1)[1]
        if sections and not rejected:
            rejected.append(chunk)
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "invalid"}}]}
            )
        chunks.append(chunk)
        content = json.dumps({"message": chunk.replace("Rain", "Mưa")})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAICompatibleAdapter(
            model_name="fixture", base_url="https://model.example/v1", client=client
        )
        localized = await StructuredAgentModel(model).localize_grounded_response(
            report, "vi"
        )
    if sections:
        assert chunks[0] == rejected[0]
    assert all(len(chunk) <= MAX_LOCALIZATION_CHUNK for chunk in chunks)
    assert citation in localized
    assert localized.endswith("Coverage is incomplete.")
    assert " ".join(" ".join(chunks).split()) == " ".join(message.split())
