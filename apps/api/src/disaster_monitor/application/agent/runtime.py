"""Small request-scoped disaster-agent runtime with explicit budgets."""

from disaster_monitor.application.agent.models import (
    AgentExecutionState,
    AgentStatus,
    InvestigationAction,
    InvestigationPlan,
    PlanStatus,
    ReviewDecision,
    TaskKind,
    ValidatedDisasterTask,
    ValidationStatus,
)
from disaster_monitor.application.agent.planning import (
    default_investigation_plan,
    validate_plan,
)
from disaster_monitor.application.agent.runtime_review import (
    MAX_MODEL_CALLS,
    AgentReviewCoordinator,
)
from disaster_monitor.application.agent.task_normalization import (
    deterministic_task_draft,
    is_obvious_non_disaster_map_question,
    validate_disaster_task,
)
from disaster_monitor.application.agent.tooling import ToolRegistry, execute_plan
from disaster_monitor.application.agent.tools import MAX_TOOL_CALLS
from disaster_monitor.application.agent.trace import TraceEventKind
from disaster_monitor.application.disaster import GeographicScope
from disaster_monitor.application.investigation.disaster_query_parser import (
    DisasterQueryParser,
)
from disaster_monitor.application.investigation.worldwide_disaster import (
    WorldwideDisasterReportService,
)
from disaster_monitor.application.ports.agent_model import AgentModel
from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.domain.errors import ModelRuntimeError
from disaster_monitor.domain.multimodal import MultimodalAsset


class DisasterAgentRuntime:
    def __init__(
        self,
        *,
        country_catalog: CountryCatalog,
        query_parser: DisasterQueryParser,
        tool_registry: ToolRegistry,
        agent_model: AgentModel | None = None,
        worldwide_report: WorldwideDisasterReportService | None = None,
    ) -> None:
        self._country_catalog = country_catalog
        self._query_parser = query_parser
        self._tools = tool_registry
        self._agent_model = agent_model
        self._worldwide_report = worldwide_report
        self._reviews = AgentReviewCoordinator(agent_model, tool_registry)

    async def run(
        self,
        question: str,
        *,
        conversation_id: str | None = None,
        multimodal_assets: tuple[MultimodalAsset, ...] = (),
    ) -> AgentExecutionState:
        pending_model_events: list[tuple[TraceEventKind, str, bool]] = []
        model_calls = 0
        interpretation_failed = False
        unavailable = False
        if self._agent_model is not None and not is_obvious_non_disaster_map_question(
            question
        ):
            try:
                draft = await self._agent_model.interpret(question)
                counted = draft.canonical
                if counted:
                    model_calls += 1
                pending_model_events.append(
                    (TraceEventKind.MODEL_COMPLETED, "interpret", counted)
                )
            except Exception as error:
                unavailable = isinstance(error, (ModelRuntimeError, TimeoutError))
                interpretation_failed = True
                pending_model_events.append(
                    (TraceEventKind.MODEL_FAILED, "interpret", False)
                )
                draft = deterministic_task_draft(question)
        else:
            draft = deterministic_task_draft(question)
        task = validate_disaster_task(
            question,
            draft,
            country_catalog=self._country_catalog,
            query_parser=self._query_parser,
        )
        empty_plan = InvestigationPlan(
            "no-plan", task.question, (), status=PlanStatus.COMPLETED
        )

        if task.investigation_targets:
            if multimodal_assets:
                task = ValidatedDisasterTask(
                    question=task.question,
                    kind=TaskKind.INVESTIGATION,
                    requires_evidence=True,
                    validation_status=ValidationStatus.CLARIFICATION_REQUIRED,
                    detail=(
                        "Investigation Agent v1 does not admit multimodal assets for "
                        "a two-hazard investigation."
                    ),
                    information_needs=task.information_needs,
                    output_modalities=task.output_modalities,
                    response_language=task.response_language,
                    response_language_explicit=task.response_language_explicit,
                    operator_action_ids=task.operator_action_ids,
                )
            else:
                from disaster_monitor.application.agent.investigation_runtime import (
                    InvestigationRuntime,
                )

                return await InvestigationRuntime(self).execute(
                    task,
                    conversation_id=conversation_id,
                    model_call_count=model_calls,
                    model_events=pending_model_events,
                )

        def start(plan: InvestigationPlan) -> AgentExecutionState:
            state = AgentExecutionState(
                task,
                plan,
                conversation_id=conversation_id,
                model_call_count=model_calls,
                agent_model_unavailable=unavailable,
                allow_model_backed_specialists=not unavailable,
            )
            self._record_task_and_models(state, pending_model_events)
            return state

        if task.kind in {TaskKind.NON_DISASTER, TaskKind.GENERAL_KNOWLEDGE}:
            state = start(empty_plan)
            return state.finish(AgentStatus.DELEGATED, task.kind.value)
        if task.validation_status != ValidationStatus.VALID:
            state = start(empty_plan)
            state.capability_gaps.append(
                task.detail or "Task validation is incomplete."
            )
            status = (
                AgentStatus.COVERAGE_UNAVAILABLE
                if task.validation_status == ValidationStatus.CATALOG_LIMITATION
                else AgentStatus.CLARIFICATION_REQUIRED
            )
            return state.finish(status, task.validation_status.value)

        if task.geographic_scope is GeographicScope.WORLDWIDE:
            state = start(empty_plan)
            if self._worldwide_report is None or task.worldwide_query is None:
                state.capability_gaps.append(
                    "No worldwide event-reporting capability is configured."
                )
                return state.finish(
                    AgentStatus.COVERAGE_UNAVAILABLE, "coverage_unavailable"
                )
            try:
                state.workspace.report = await self._worldwide_report.execute(
                    task.worldwide_query,
                )
            except Exception:
                state.warnings.append(
                    "The bounded worldwide investigation stopped safely."
                )
                return state.finish(AgentStatus.FAILED, "worldwide_execution_failed")
            report = state.workspace.report
            state.actions.extend(
                InvestigationAction("worldwide", action)
                for action in report.investigation_actions
            )
            state.capability_gaps.extend(report.capability_gaps)
            state.workspace.source_ids.extend(
                source.source_id for source in report.sources
            )
            if report.selected_event is None:
                status = AgentStatus.COVERAGE_UNAVAILABLE
                fallback = "coverage_unavailable"
            elif report.partial:
                status = AgentStatus.PARTIAL
                fallback = "partial_event_evidence"
            else:
                status = AgentStatus.COMPLETED
                fallback = "completed"
            state.warnings.extend(report.warnings)
            return state.finish(status, report.termination_reason or fallback)

        plan = default_investigation_plan(
            task, multimodal_assets_available=bool(multimodal_assets)
        )
        plan_validated = False
        if (
            self._agent_model is not None
            and not unavailable
            and model_calls < MAX_MODEL_CALLS
        ):
            try:
                proposed = await self._agent_model.propose_plan(
                    task,
                    tuple(item.planning_text() for item in self._tools.descriptions),
                )
                plan = validate_plan(
                    proposed,
                    allowed_tools=self._tools.names,
                    requires_multimodal=bool(multimodal_assets),
                )
                plan_validated = True
                proposal_event = TraceEventKind.MODEL_COMPLETED
            except Exception as error:
                unavailable = isinstance(error, (ModelRuntimeError, TimeoutError))
                # A rejected proposal consumes the same budget as a failed call.
                proposal_event = TraceEventKind.MODEL_FAILED
            model_calls += 1
            pending_model_events.append((proposal_event, "propose_plan", True))
        if not plan_validated:
            try:
                plan = validate_plan(
                    plan,
                    allowed_tools=self._tools.names,
                    requires_multimodal=bool(multimodal_assets),
                )
                plan_validated = True
            except Exception:
                # The state still records the safe fallback plan; execution will
                # fail closed if a required allowlisted tool is absent.
                pass

        state = start(plan)
        state.workspace.multimodal_assets = multimodal_assets
        state.capability_gaps.extend(plan.capability_gaps)
        return await self._execute_investigation(
            state,
            plan_validated=plan_validated,
            interpretation_failed=interpretation_failed,
            multimodal_assets=multimodal_assets,
        )

    async def run_validated_task(
        self,
        task: ValidatedDisasterTask,
        *,
        conversation_id: str | None,
        initial_tool_call_count: int = 0,
        allow_model_backed_specialists: bool = True,
        maximum_tool_calls: int = MAX_TOOL_CALLS,
    ) -> AgentExecutionState:
        """Run one prevalidated single-hazard task without model orchestration.

        Investigation Agent v1 uses this narrow entry point for each already-built
        branch. It intentionally bypasses interpretation, planning proposals,
        review/replanning, visual work, and model-backed specialist findings.
        """
        if (
            task.validation_status is not ValidationStatus.VALID
            or task.disaster is None
            or task.query is None
            or task.investigation_targets
        ):
            raise ValueError("A validated single-hazard task is required.")
        plan = default_investigation_plan(task)
        state = AgentExecutionState(task, plan, conversation_id=conversation_id)
        state.tool_call_count = initial_tool_call_count
        state.allow_model_backed_specialists = allow_model_backed_specialists
        self._record_task_and_models(state, [])
        try:
            validate_plan(
                plan,
                allowed_tools=self._tools.names,
                requires_multimodal=False,
            )
        except Exception as error:
            state.capability_gaps.append(
                "The deterministic investigation plan is unavailable."
            )
            return state.finish(AgentStatus.FAILED, _safe_termination(error))
        return await self._execute_investigation(
            state,
            plan_validated=True,
            branch=True,
            maximum_tool_calls=maximum_tool_calls,
        )

    async def _execute_investigation(
        self,
        state: AgentExecutionState,
        *,
        plan_validated: bool,
        branch: bool = False,
        maximum_tool_calls: int = MAX_TOOL_CALLS,
        interpretation_failed: bool = False,
        multimodal_assets: tuple[MultimodalAsset, ...] = (),
    ) -> AgentExecutionState:
        """Run the evidence prefix, review it and compose exactly once on success."""
        plan = state.plan
        if plan_validated:
            state.trace.record(
                TraceEventKind.INITIAL_PLAN_VALIDATED,
                step_count=len(plan.steps),
                tools=tuple(step.tool_name for step in plan.steps),
            )

        def stop(error: Exception) -> AgentExecutionState:
            state.warnings.append(
                "The bounded investigation branch stopped safely."
                if branch
                else "The bounded investigation stopped safely."
            )
            return state.finish(AgentStatus.FAILED, _safe_termination(error))

        try:
            await execute_plan(
                state,
                self._tools,
                stop_before_composition=True,
                trace_phase="investigation_branch" if branch else "initial",
                maximum_tool_calls=maximum_tool_calls,
            )
        except Exception as error:
            return stop(error)

        assessment = self._reviews.assess(state, "initial")
        if branch:
            state.trace.record(
                TraceEventKind.REVIEW_DECISION,
                decision=ReviewDecision.FINISH.value,
                source="investigation_default_plan",
            )
        else:
            review = await self._reviews.review(
                state, assessment, interpretation_failed=interpretation_failed
            )
            if review is not None:
                await self._reviews.maybe_follow_up(
                    state, assessment, review, multimodal_assets
                )
            plan = state.plan

        try:
            composition_step = next(
                step
                for step in plan.steps
                if step.tool_name == "compose_disaster_answer"
            )
            await execute_plan(
                state,
                self._tools,
                step_ids=(composition_step.step_id,),
                trace_phase="investigation_branch_composition"
                if branch
                else "composition",
                maximum_tool_calls=maximum_tool_calls,
            )
            state.trace.record(
                TraceEventKind.COMPOSITION, step_id=composition_step.step_id
            )
        except Exception as error:
            return stop(error)
        report = state.workspace.report
        if report is None:
            return state.finish(AgentStatus.FAILED, "no_grounded_response")
        if report.response_type.endswith("coverage_unavailable"):
            return state.finish(
                AgentStatus.COVERAGE_UNAVAILABLE, "coverage_unavailable"
            )
        if report.partial:
            return state.finish(AgentStatus.PARTIAL, "partial_evidence")
        return state.finish(AgentStatus.COMPLETED, "grounded_answer_composed")

    @staticmethod
    def _record_task_and_models(
        state: AgentExecutionState,
        model_events: list[tuple[TraceEventKind, str, bool]],
    ) -> None:
        state.trace.record(
            TraceEventKind.TASK_VALIDATED,
            task_kind=state.task.kind.value,
            validation=state.task.validation_status.value,
        )
        for event_kind, operation, counted in model_events:
            state.trace.record(
                event_kind,
                operation=operation,
                counted=counted,
            )


def _safe_termination(error: Exception) -> str:
    text = str(error).lower()
    if "budget" in text:
        return "tool_call_budget_exhausted"
    if "prerequisite" in text or "sequencing" in text:
        return "invalid_tool_sequencing"
    if "unknown agent tool" in text:
        return "unknown_tool"
    return "tool_execution_failed"
