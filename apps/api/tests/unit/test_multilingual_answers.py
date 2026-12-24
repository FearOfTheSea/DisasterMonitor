from dataclasses import replace
from datetime import UTC, datetime

import pytest

from disaster_monitor.application.agent.diagnostics import (
    AgentCapability,
    AgentCapabilityDiagnostic,
)
from disaster_monitor.application.agent.models import (
    AgentExecutionState,
    AgentStatus,
    InvestigationPlan,
    PlanStatus,
    TaskKind,
    ValidatedDisasterTask,
)
from disaster_monitor.application.disaster import DisasterReport
from disaster_monitor.application.dto import ModelReadiness, ModelResponse
from disaster_monitor.application.investigation.run_disaster_agent import (
    RunDisasterAgent,
)
from disaster_monitor.domain.disaster import Disaster


class LocalizerFailure:
    async def interpret(self, question):
        raise AssertionError("interpretation is supplied by the fake runtime")

    async def propose_plan(self, task, tool_descriptions):
        raise AssertionError("planning is supplied by the fake runtime")

    async def review_progress(self, task, completed_steps):
        raise AssertionError("review is supplied by the fake runtime")

    async def localize_grounded_response(self, report, language):
        raise ValueError("localizer unavailable")


class FixedRuntime:
    language = "vi"

    async def run(self, question: str, **kwargs) -> AgentExecutionState:
        task = ValidatedDisasterTask(
            question,
            TaskKind.INVESTIGATION,
            True,
            disaster=Disaster.EARTHQUAKE,
            response_language=self.language,
        )
        state = AgentExecutionState(
            task,
            InvestigationPlan("fixed", question, (), status=PlanStatus.COMPLETED),
        )
        state.workspace.report = DisasterReport(
            message=(
                "## Situation summary\n42 people were affected. "
                "Source: Example Agency (https://example.test/report)."
            ),
            response_type="current_disaster",
            selected_event=None,
            retrieval_time=datetime.now(UTC),
            sources=(),
            warnings=(),
            sections=(),
        )
        state.final_status = AgentStatus.COMPLETED
        return state


class EnglishRuntime(FixedRuntime):
    async def run(self, question: str, **kwargs) -> AgentExecutionState:
        state = await super().run(question, **kwargs)
        state.task = replace(state.task, response_language="en")
        return state


class EnglishLocalizerMustNotRun(LocalizerFailure):
    async def localize_grounded_response(self, report, language):
        raise AssertionError("English deterministic reports need no localization.")


class FixedLocalizer(LocalizerFailure):
    async def localize_grounded_response(self, report, language):
        return report.message.replace("Situation summary", "Tóm tắt tình hình")


class UnusedGeneralModel:
    async def generate(self, request):
        raise AssertionError("general model is not used")


class RecordingDiagnostics:
    def __init__(self) -> None:
        self.items: list[AgentCapabilityDiagnostic] = []

    def record(self, diagnostic: AgentCapabilityDiagnostic) -> None:
        self.items.append(diagnostic)


class RecordingGeneralModel:
    def __init__(self) -> None:
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return ModelResponse("回答", "fake-qwen")

    async def check_readiness(self):
        return ModelReadiness(True, True, "fake-qwen")


class GeneralRuntime:
    async def run(self, question: str, **kwargs) -> AgentExecutionState:
        task = ValidatedDisasterTask(
            question,
            TaskKind.GENERAL_KNOWLEDGE,
            False,
            response_language="ko",
            response_language_explicit=True,
        )
        state = AgentExecutionState(
            task,
            InvestigationPlan("general", question, (), status=PlanStatus.COMPLETED),
        )
        state.final_status = AgentStatus.DELEGATED
        return state


@pytest.mark.asyncio
async def test_grounded_answer_is_preserved_when_localization_fails() -> None:
    diagnostics = RecordingDiagnostics()
    answer = await RunDisasterAgent(
        FixedRuntime(),
        UnusedGeneralModel(),
        agent_model=LocalizerFailure(),
        diagnostics=diagnostics,
    ).execute("質問", conversation_id="test")

    assert "42 people were affected" in answer.message
    assert len(diagnostics.items) == 1
    assert diagnostics.items[0].capability is AgentCapability.RESPONSE_LOCALIZATION
    assert diagnostics.items[0].attempt_count == 3


@pytest.mark.asyncio
async def test_english_grounded_answer_skips_model_localization() -> None:
    answer = await RunDisasterAgent(
        EnglishRuntime(),
        UnusedGeneralModel(),
        agent_model=EnglishLocalizerMustNotRun(),
    ).execute("Question", conversation_id="test")

    assert "42 people were affected" in answer.message
    assert not any("localization" in item.casefold() for item in answer.warnings)


@pytest.mark.asyncio
async def test_localized_answer_retains_original_grounded_text() -> None:
    answer = await RunDisasterAgent(
        FixedRuntime(), UnusedGeneralModel(), agent_model=FixedLocalizer()
    ).execute("Câu hỏi", conversation_id="test")

    assert "Tóm tắt tình hình" in answer.message
    assert answer.original_message is not None
    assert "Situation summary" in answer.original_message
    assert answer.response_language == "vi"


@pytest.mark.asyncio
async def test_explicit_output_language_reaches_general_model_prompt() -> None:
    model = RecordingGeneralModel()
    answer = await RunDisasterAgent(GeneralRuntime(), model).execute(
        "일반적인 설명을 해 주세요.", conversation_id="test"
    )

    assert answer.message == "回答"
    assert "language tag ko" in model.requests[0].messages[0].content


@pytest.mark.parametrize(
    "replacement",
    [
        "142 people",
        "42.5 people",
        "-42 people",
        "42% people",
        "42 people and 9 animals",
        "42 people and 42 homes",
    ],
)
async def test_translation_cannot_modify_or_add_impact_counts(replacement):
    class ChangedCount(LocalizerFailure):
        async def localize_grounded_response(self, report, language):
            return report.message.replace("42 people", replacement)

    answer = await RunDisasterAgent(
        FixedRuntime(), UnusedGeneralModel(), agent_model=ChangedCount()
    ).execute("Câu hỏi", conversation_id="test")
    assert "42 people were affected." in answer.message
    assert answer.original_message is None
    assert any("localization" in warning for warning in answer.warnings)


async def test_translation_cannot_extend_a_source_url():
    class ChangedSource(LocalizerFailure):
        async def localize_grounded_response(self, report, language):
            return report.message.replace("/report", "/report-other")

    answer = await RunDisasterAgent(
        FixedRuntime(), UnusedGeneralModel(), agent_model=ChangedSource()
    ).execute("Câu hỏi", conversation_id="test")
    assert "https://example.test/report)" in answer.message
    assert "report-other" not in answer.message


async def test_exact_count_can_be_adjacent_to_translated_words():
    class JapaneseRuntime(FixedRuntime):
        language = "ja"

    class JapaneseLocalizer(LocalizerFailure):
        async def localize_grounded_response(self, report, language):
            return "被災者42人。Example Agency (https://example.test/report)"

    answer = await RunDisasterAgent(
        JapaneseRuntime(), UnusedGeneralModel(), agent_model=JapaneseLocalizer()
    ).execute("質問", conversation_id="test")
    assert "被災者42人" in answer.message
    assert answer.original_message is not None


async def test_unavailable_localizer_does_not_retry_or_log_details(
    caplog,
):
    from disaster_monitor.domain.errors import ModelRuntimeError

    class OfflineLocalizer(LocalizerFailure):
        calls = 0

        async def localize_grounded_response(self, report, language):
            self.calls += 1
            raise ModelRuntimeError("sensitive-upstream-detail")

    model = OfflineLocalizer()
    diagnostics = RecordingDiagnostics()
    answer = await RunDisasterAgent(
        FixedRuntime(), UnusedGeneralModel(), agent_model=model, diagnostics=diagnostics
    ).execute("Câu hỏi", conversation_id="test")
    assert "42 people were affected" in answer.message
    assert "sensitive-upstream-detail" not in caplog.text
    assert model.calls == 1
    assert diagnostics.items[0].attempt_count == 1
    assert diagnostics.items[0].exception_type == "ModelRuntimeError"


async def test_earlier_agent_outage_skips_localization_for_this_turn():
    class OfflineRuntime(FixedRuntime):
        async def run(self, question, **kwargs):
            state = await super().run(question, **kwargs)
            state.agent_model_unavailable = True
            return state

    diagnostics = RecordingDiagnostics()
    answer = await RunDisasterAgent(
        OfflineRuntime(),
        UnusedGeneralModel(),
        agent_model=LocalizerFailure(),
        diagnostics=diagnostics,
    ).execute("Câu hỏi", conversation_id="test")
    assert "42 people were affected" in answer.message
    assert any("localization was unavailable" in warning for warning in answer.warnings)
    assert not diagnostics.items


async def test_echoed_report_does_not_claim_successful_translation():
    class Echo(LocalizerFailure):
        async def localize_grounded_response(self, report, language):
            return "  " + report.message + "\n"

    answer = await RunDisasterAgent(
        FixedRuntime(), UnusedGeneralModel(), agent_model=Echo()
    ).execute("Câu hỏi", conversation_id="test")
    assert answer.response_language is None
    assert answer.original_message is None
    assert any("localization was unavailable" in warning for warning in answer.warnings)
