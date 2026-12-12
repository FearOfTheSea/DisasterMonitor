import asyncio
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from conftest import FakeLanguageModel

from disaster_monitor.application.agent.investigation_cases import (
    CrossHazardAssessment,
    CrossHazardAssessmentStatus,
    InvestigationCaseArtifact,
    InvestigationCaseCountry,
    InvestigationCaseStatus,
    InvestigationTargetResult,
)
from disaster_monitor.application.agent.models import (
    AgentStatus,
    InformationNeed,
    InvestigationTarget,
    OutputModality,
)
from disaster_monitor.application.agent.operator_actions import (
    AutomaticOperatorAction,
    IncidentWatchOperatorAction,
    OperatorActionOperation,
    OperatorActionRisk,
    OperatorActionTarget,
    OperatorActionType,
)
from disaster_monitor.application.conversations.run_conversation_turn import (
    RunConversationTurn,
)
from disaster_monitor.application.disaster import DisasterQuery
from disaster_monitor.application.dto import AssistantAnswer, InvestigationSummary
from disaster_monitor.application.media import (
    DisasterMediaGallery,
    DisasterMediaItem,
    MediaAssociationStatus,
    MediaContentRole,
    MediaCreditKind,
    MediaRightsStatus,
    StoredMediaAsset,
)
from disaster_monitor.domain.conversation import (
    Conversation,
    ConversationMessage,
    ConversationRole,
)
from disaster_monitor.domain.disaster import Disaster, IncidentWatchScope
from disaster_monitor.infrastructure.composition import AppDependencyOverrides
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.conversations.memory_repository import (
    InMemoryConversationRepository,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.memory.memory_repository import (
    InMemoryMemoryRepository,
)
from disaster_monitor.main import create_app
from disaster_monitor.presentation.http.routes import get_conversation_turn

NOW = datetime(2026, 8, 21, 10, tzinfo=UTC)


@pytest.fixture
def local_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        operational_database_url=None,
        operational_blob_root=tmp_path / "blobs",
        discovery_collection_path=tmp_path / "collection.sqlite",
        discovery_scan_store_path=tmp_path / "scans",
    )


def _investigation_case() -> InvestigationCaseArtifact:
    country = StaticCountryCatalog().get_by_alpha3("JPN")
    assert country is not None
    targets = tuple(
        InvestigationTarget(
            target_id=f"investigation-target:v1:JPN:{index}:{disaster.value}",
            disaster=disaster,
            country=country,
            query=DisasterQuery(disaster, country, "recent", ("event_overview",)),
            information_needs=(InformationNeed.EVENT_OVERVIEW,),
            output_modalities=(OutputModality.TEXT,),
        )
        for index, disaster in enumerate(
            (Disaster.EARTHQUAKE, Disaster.LANDSLIDE), start=1
        )
    )
    first, second = targets
    return InvestigationCaseArtifact(
        "investigation-case:v1:http-fixture",
        InvestigationCaseCountry.from_country(country),
        (
            InvestigationTargetResult(
                first,
                AgentStatus.COMPLETED,
                None,
                (),
                (),
                (),
                False,
                "grounded_answer_composed",
            ),
            InvestigationTargetResult(
                second,
                AgentStatus.COVERAGE_UNAVAILABLE,
                None,
                (),
                ("No matching event.",),
                (),
                True,
                "coverage_unavailable",
            ),
        ),
        CrossHazardAssessment(
            CrossHazardAssessmentStatus.INSUFFICIENT_EVIDENCE,
            "One branch did not establish a selected event.",
            "Spatial and temporal proximity does not establish causation.",
        ),
        (),
        InvestigationCaseStatus.PARTIAL,
        True,
    )


@pytest.mark.asyncio
async def test_assistant_http_exposes_and_persists_a_bounded_investigation_case(
    local_settings: Settings,
) -> None:
    repository = InMemoryConversationRepository()

    class Assistant:
        async def execute(self, question: str, *, conversation_id: str, **kwargs):
            return AssistantAnswer(
                message="Two-hazard report.",
                conversation_id=conversation_id,
                model="fixture-agent",
                response_type="current_disaster_investigation_case",
                partial=True,
                investigation_case=_investigation_case(),
            )

    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(
            model=FakeLanguageModel(),
            conversation_repository=repository,
        ),
    )
    app.dependency_overrides[get_conversation_turn] = lambda: RunConversationTurn(
        Assistant(), repository
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/assistant", json={"question": "Investigate both hazards."}
        )
        conversation_id = created.json()["conversation_id"]
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")

    assert created.status_code == 200
    case = created.json()["investigation_case"]
    assert created.json()["selected_event"] is None
    assert case["case_id"] == "investigation-case:v1:http-fixture"
    assert [target["disaster"] for target in case["targets"]] == [
        "earthquake",
        "landslide",
    ]
    assert case["cross_hazard_assessment"]["status"] == "insufficient_evidence"
    assert (
        loaded.json()["messages"][1]["assistant_response"]["investigation_case"] == case
    )


@pytest.mark.asyncio
async def test_assistant_http_exposes_and_persists_typed_operator_actions(
    local_settings: Settings,
) -> None:
    repository = InMemoryConversationRepository()

    class Assistant:
        async def execute(self, question: str, *, conversation_id: str, **kwargs):
            return AssistantAnswer(
                message="Operator action proposal.",
                conversation_id=conversation_id,
                model="fixture-agent",
                operator_actions=(
                    AutomaticOperatorAction(
                        action_id="open:watches",
                        action_type=OperatorActionType.OPEN_PANEL,
                        risk=OperatorActionRisk.AUTOMATIC,
                        operation=OperatorActionOperation.OPEN,
                        target=OperatorActionTarget.PANEL,
                        value="watches",
                        user_safe_label="Open Incident Watches",
                    ),
                    IncidentWatchOperatorAction(
                        action_id="create-watch:900",
                        action_type=OperatorActionType.CREATE_INCIDENT_WATCH,
                        risk=OperatorActionRisk.CONFIRMATION_REQUIRED,
                        disaster=Disaster.EARTHQUAKE,
                        scope=IncidentWatchScope.country("JPN", "Japan"),
                        refresh_interval_seconds=900,
                        user_safe_label=(
                            "Create a 15-minute earthquake watch for Japan"
                        ),
                    ),
                ),
            )

    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(
            model=FakeLanguageModel(),
            conversation_repository=repository,
        ),
    )
    app.dependency_overrides[get_conversation_turn] = lambda: RunConversationTurn(
        Assistant(), repository
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/assistant", json={"question": "Open watches"}
        )
        conversation_id = created.json()["conversation_id"]
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")

    assert created.status_code == 200
    assert created.json()["operator_actions"] == [
        {
            "action_id": "open:watches",
            "action_type": "open_panel",
            "risk": "automatic",
            "operation": "open",
            "target": "panel",
            "value": "watches",
            "label": "Open Incident Watches",
        },
        {
            "action_id": "create-watch:900",
            "action_type": "create_incident_watch",
            "risk": "confirmation_required",
            "disaster": "earthquake",
            "scope": {
                "kind": "country",
                "country_code": "JPN",
                "country_name": "Japan",
            },
            "refresh_interval_seconds": 900,
            "label": "Create a 15-minute earthquake watch for Japan",
        },
    ]
    assert (
        loaded.json()["messages"][1]["assistant_response"]["operator_actions"]
        == (created.json()["operator_actions"])
    )


@pytest.mark.asyncio
async def test_conversation_turn_persists_typed_memory_and_deletion_hides_it(
    local_settings: Settings,
) -> None:
    conversations = InMemoryConversationRepository()
    memories = InMemoryMemoryRepository()

    class Assistant:
        async def execute(self, question: str, *, conversation_id: str, **kwargs):
            return AssistantAnswer(
                message="A current source-backed answer.",
                conversation_id=conversation_id,
                model="fixture-agent",
                investigation=InvestigationSummary(
                    status="completed",
                    task_summary=question,
                    disaster="flood",
                    country="TST",
                    information_needs=("event_overview",),
                    output_modalities=("text",),
                    actions=("Retrieved current evidence.",),
                    source_ids=("test-source",),
                    evidence_count=1,
                    capability_gaps=(),
                    termination_reason="grounded_answer_composed",
                    physical_event_id="physical-event:test",
                    evidence_state_version="state:current",
                ),
            )

    app = create_app(
        settings=local_settings.model_copy(
            update={"long_term_memory_enabled": True, "event_media_enabled": False},
        ),
        overrides=AppDependencyOverrides(
            model=FakeLanguageModel(),
            conversation_repository=conversations,
            memory_repository=memories,
        ),
    )
    conversation_turn = RunConversationTurn(
        Assistant(),
        conversations,
        clock=lambda: NOW,
        memory_store=memories,
        memory_enabled=True,
    )
    app.dependency_overrides[get_conversation_turn] = lambda: conversation_turn

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/assistant", json={"question": "What changed?"}
        )
        conversation_id = created.json()["conversation_id"]
        stored = await memories.list_for_scope(conversation_id, "physical-event:test")
        deleted = await client.delete(f"/api/v1/conversations/{conversation_id}")

    assert created.status_code == 200
    assert len(stored) == 1
    assert stored[0].world_state_version == "state:current"
    assert stored[0].may_satisfy_current_evidence is False
    assert deleted.status_code == 204
    after_delete = await memories.list_for_scope(conversation_id, "physical-event:test")
    assert after_delete == ()


@pytest.mark.asyncio
async def test_conversation_http_lifecycle_and_assistant_persistence(
    local_settings: Settings,
) -> None:
    model = FakeLanguageModel(response_text="A persisted answer.")
    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(
            model=model,
            conversation_repository=InMemoryConversationRepository(),
        ),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/assistant", json={"question": "  First   question? "}
        )
        conversation_id = created.json()["conversation_id"]
        continued = await client.post(
            "/api/v1/assistant",
            json={
                "question": "Follow-up?",
                "conversation_id": conversation_id,
            },
        )
        listed = await client.get("/api/v1/conversations")
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")

    assert created.status_code == 200
    assert continued.status_code == 200
    assert listed.status_code == 200
    assert listed.json()[0]["conversation_id"] == conversation_id
    assert listed.json()[0]["preview"] == "First question?"
    assert loaded.status_code == 200
    assert [message["content"] for message in loaded.json()["messages"]] == [
        "First question?",
        "A persisted answer.",
        "Follow-up?",
        "A persisted answer.",
    ]
    assert len(model.requests) == 2
    assert [message.role for message in model.requests[1].messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert [message.content for message in model.requests[1].messages[1:3]] == [
        "First question?",
        "A persisted answer.",
    ]
    assert "First question?" not in model.requests[1].messages[3].content


@pytest.mark.asyncio
async def test_overlapping_turn_returns_conflict_for_superseded_context(
    local_settings: Settings,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class Assistant:
        async def execute(self, question, *, conversation_id, **_):
            if question == "Slow follow-up":
                started.set()
                await release.wait()
            return AssistantAnswer(
                message=f"Answer to {question}",
                conversation_id=conversation_id,
                model="fixture",
            )

    repository = InMemoryConversationRepository()
    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(conversation_repository=repository),
    )
    use_case = RunConversationTurn(Assistant(), repository, clock=lambda: NOW)
    app.dependency_overrides[get_conversation_turn] = lambda: use_case
    first = await use_case.execute("First")
    conversation_id = first.conversation_id

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        slow = asyncio.create_task(
            client.post(
                "/api/v1/assistant",
                json={"question": "Slow follow-up", "conversation_id": conversation_id},
            )
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            fast = await client.post(
                "/api/v1/assistant",
                json={"question": "Fast follow-up", "conversation_id": conversation_id},
            )
        finally:
            release.set()
            superseded = await slow
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")

    assert fast.status_code == 200
    assert superseded.status_code == 409
    assert [item["content"] for item in loaded.json()["messages"]] == [
        "First",
        "Answer to First",
        "Fast follow-up",
        "Answer to Fast follow-up",
    ]


@pytest.mark.asyncio
async def test_conversation_http_rejects_unknown_and_deletes_cascade(
    local_settings: Settings,
) -> None:
    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(
            model=FakeLanguageModel(),
            conversation_repository=InMemoryConversationRepository(),
        ),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post("/api/v1/assistant", json={"question": "Question"})
        conversation_id = created.json()["conversation_id"]
        unknown = await client.post(
            "/api/v1/assistant",
            json={"question": "Question", "conversation_id": "missing"},
        )
        deleted = await client.delete(f"/api/v1/conversations/{conversation_id}")
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")
        deleted_again = await client.delete(f"/api/v1/conversations/{conversation_id}")

    assert unknown.status_code == 404
    assert deleted.status_code == 204
    assert loaded.status_code == 404
    assert deleted_again.status_code == 404


@pytest.mark.asyncio
async def test_reloaded_conversation_reconstructs_media_report_and_legacy_text(
    local_settings: Settings,
) -> None:
    repository = InMemoryConversationRepository()
    media_id = "media:" + "a" * 64 + ":png"
    media_bytes = b"persisted-image"

    class Store:
        def put(self, media):
            raise AssertionError("The fixture answer already references stored media.")

        def get(self, requested_id):
            if requested_id != media_id:
                return None
            return StoredMediaAsset(media_id, media_bytes, "image/png", "a" * 64)

    class Assistant:
        async def execute(self, question: str, *, conversation_id: str, **kwargs):
            item = DisasterMediaItem(
                media_id=media_id,
                event_id="event-1",
                physical_event_id="physical-event-1",
                source_id="source-1",
                publisher="Publisher",
                source_page_url="https://example.test/article",
                caption="Rescue crews after the earthquake.",
                credit="Agency",
                credit_kind=MediaCreditKind.AGENCY,
                published_at=NOW,
                captured_at=None,
                license_name=None,
                license_url=None,
                rights_status=MediaRightsStatus.SOURCE_PREVIEW,
                role=MediaContentRole.RESCUE_EFFORT,
                association_status=MediaAssociationStatus.CORROBORATED,
                association_rule_ids=("media.association.publication_window",),
                association_detail="The event metadata agrees.",
                uncertainty="Contextual source media.",
                content_sha256="a" * 64,
                width=640,
                height=360,
            )
            return AssistantAnswer(
                message="Source-backed report.",
                conversation_id=conversation_id,
                model="fixture-agent",
                response_type="current_disaster_earthquake",
                warnings=("Report warning",),
                media_gallery=DisasterMediaGallery(
                    event_id="event-1",
                    physical_event_id="physical-event-1",
                    generated_at=NOW,
                    items=(item,),
                    rejected_count=2,
                    provider_ids=("fixture-media",),
                    warnings=("Gallery warning",),
                ),
            )

    class Discovery:
        async def discover(self, context):
            return None

    app = create_app(
        settings=local_settings,
        overrides=AppDependencyOverrides(
            model=FakeLanguageModel(),
            conversation_repository=repository,
            media_asset_store=Store(),
            event_media=Discovery(),
        ),
    )
    conversation_turn = RunConversationTurn(Assistant(), repository, clock=lambda: NOW)
    app.dependency_overrides[get_conversation_turn] = lambda: conversation_turn
    await repository.create(Conversation("legacy", NOW, NOW))
    await repository.append(
        ConversationMessage(
            "legacy-message",
            "legacy",
            ConversationRole.ASSISTANT,
            "Legacy answer.",
            NOW,
        )
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/assistant", json={"question": "What happened?"}
        )
        conversation_id = created.json()["conversation_id"]
        loaded = await client.get(f"/api/v1/conversations/{conversation_id}")
        legacy = await client.get("/api/v1/conversations/legacy")
        gallery_url = loaded.json()["messages"][1]["assistant_response"][
            "media_gallery"
        ]["items"][0]["image_url"]
        image = await client.get(gallery_url)

    historical = loaded.json()["messages"][1]["assistant_response"]
    assert historical == created.json()
    assert historical["warnings"] == ["Report warning"]
    assert historical["media_gallery"]["rejected_count"] == 2
    assert historical["media_gallery"]["warnings"] == ["Gallery warning"]
    assert historical["media_gallery"]["items"][0]["source_id"] == "source-1"
    assert historical["media_gallery"]["items"][0]["image_url"] == gallery_url
    assert image.content == media_bytes
    assert legacy.json()["messages"] == [
        {
            "id": "legacy-message",
            "role": "assistant",
            "content": "Legacy answer.",
            "created_at": legacy.json()["messages"][0]["created_at"],
            "assistant_response": None,
        }
    ]
