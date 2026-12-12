"""Deterministic bounded planning and plan validation."""

from uuid import NAMESPACE_URL, uuid5

from disaster_monitor.application.agent.models import (
    FollowUpOptionId,
    InvestigationPlan,
    PlanStep,
    ValidatedDisasterTask,
)

_DEFAULT_STEPS: tuple[tuple[str, str], ...] = (
    ("list_sources_for_task", "List suitable maintained sources and coverage gaps."),
    ("find_disaster_event", "Find and resolve the requested disaster event."),
    ("retrieve_situation_evidence", "Retrieve event-correlated situation evidence."),
    (
        "reconcile_disaster_evidence",
        "Reconcile normalized evidence and preserve conflicts.",
    ),
    ("compose_disaster_answer", "Compose the requested evidence-backed answer."),
)
_MULTIMODAL_STEPS = (
    (
        "analyze_multimodal_assets",
        "Associate and analyze already-admitted multimodal assets.",
    ),
    (
        "build_common_operational_picture",
        "Build a validated provenance-bearing operational picture.",
    ),
)
DEFAULT_TOOL_ORDER = tuple(name for name, _ in _DEFAULT_STEPS)
MULTIMODAL_TOOL_ORDER = tuple(name for name, _ in _MULTIMODAL_STEPS)

_BUILTIN_TOOL_PREREQUISITES = {
    "list_sources_for_task": (),
    "find_disaster_event": ("list_sources_for_task",),
    "retrieve_situation_evidence": ("find_disaster_event",),
    "reconcile_disaster_evidence": ("retrieve_situation_evidence",),
    "compose_disaster_answer": ("reconcile_disaster_evidence",),
    "analyze_multimodal_assets": ("reconcile_disaster_evidence",),
    "build_common_operational_picture": ("analyze_multimodal_assets",),
}


def _sequential_steps(
    prefix: str, tools: tuple[tuple[str, str], ...]
) -> tuple[PlanStep, ...]:
    """Link each application-built step to its immediate predecessor."""
    return tuple(
        PlanStep(
            step_id=f"{prefix}-{index}",
            tool_name=name,
            arguments=(),
            purpose=purpose,
            dependencies=() if index == 1 else (f"{prefix}-{index - 1}",),
        )
        for index, (name, purpose) in enumerate(tools, start=1)
    )


def default_investigation_plan(
    task: ValidatedDisasterTask, *, multimodal_assets_available: bool = False
) -> InvestigationPlan:
    plan_id = str(uuid5(NAMESPACE_URL, f"disaster-monitor:{task.question}"))
    tools = _DEFAULT_STEPS
    if multimodal_assets_available:
        tools = (*tools[:-1], *_MULTIMODAL_STEPS, tools[-1])
    steps = _sequential_steps("step", tools)
    gaps = []
    if not multimodal_assets_available and any(
        item.value == "images" for item in task.output_modalities
    ):
        gaps.append("No admitted disaster image was supplied for visual analysis.")
    if not multimodal_assets_available and any(
        item.value == "map" for item in task.output_modalities
    ):
        gaps.append(
            "No qualifying multimodal artifact exists for a generated map layer."
        )
    return InvestigationPlan(plan_id, task.question, steps, capability_gaps=tuple(gaps))


def validate_plan(
    plan: InvestigationPlan,
    *,
    allowed_tools: frozenset[str],
    requires_multimodal: bool = False,
    prior_tools: frozenset[str] = frozenset(),
    allow_followup: bool = False,
    require_composition: bool = True,
) -> InvestigationPlan:
    if not plan.steps or len(plan.steps) > min(plan.maximum_steps, 8):
        raise ValueError("The investigation plan has an invalid step count.")
    seen_steps: set[str] = set()
    seen_tools: set[str] = set()
    for step in plan.steps:
        if step.step_id in seen_steps:
            raise ValueError("The investigation plan has duplicate step IDs.")
        if step.tool_name not in allowed_tools:
            raise ValueError(f"Unknown agent tool: {step.tool_name}")
        if (
            step.tool_name in _BUILTIN_TOOL_PREREQUISITES
            and step.tool_name in seen_tools
        ):
            raise ValueError(
                "The investigation plan has duplicate trusted disaster tool steps."
            )
        if (
            step.tool_name in prior_tools
            and not allow_followup
            and step.tool_name in _BUILTIN_TOOL_PREREQUISITES
        ):
            raise ValueError(
                "The investigation plan repeats a trusted disaster tool without "
                "follow-up authorization."
            )
        if any(dependency not in seen_steps for dependency in step.dependencies):
            raise ValueError("The investigation plan has invalid sequencing.")
        required_tools = _BUILTIN_TOOL_PREREQUISITES.get(step.tool_name, ())
        if any(
            required_tool not in seen_tools and required_tool not in prior_tools
            for required_tool in required_tools
        ):
            raise ValueError(
                "The investigation plan has invalid sequencing for trusted "
                "disaster tools."
            )
        if step.arguments:
            raise ValueError(
                "Model-provided tool arguments are not accepted in phase 3."
            )
        seen_steps.add(step.step_id)
        seen_tools.add(step.tool_name)
    if require_composition and (
        seen_tools.intersection(_BUILTIN_TOOL_PREREQUISITES)
        and "compose_disaster_answer" not in seen_tools
    ):
        raise ValueError(
            "The investigation plan has invalid sequencing; trusted disaster plans "
            "must compose a grounded answer."
        )
    if "compose_disaster_answer" in seen_tools and plan.steps[-1].tool_name != (
        "compose_disaster_answer"
    ):
        raise ValueError(
            "The investigation plan has invalid sequencing; composition must be "
            "the final step."
        )
    if not require_composition and "compose_disaster_answer" in seen_tools:
        raise ValueError("A follow-up plan cannot compose the final answer.")
    if requires_multimodal and not set(MULTIMODAL_TOOL_ORDER).issubset(seen_tools):
        raise ValueError(
            "The investigation plan omitted required bounded multimodal tools."
        )
    if not requires_multimodal and set(MULTIMODAL_TOOL_ORDER).intersection(seen_tools):
        raise ValueError(
            "The investigation plan requested multimodal tools without an "
            "admitted asset."
        )
    if "analyze_multimodal_assets" in seen_tools and (
        "build_common_operational_picture" not in seen_tools
    ):
        raise ValueError("Multimodal analysis must finish through the COP safety gate.")
    return plan


def validate_follow_up_plan(
    plan: InvestigationPlan,
    *,
    allowed_tools: frozenset[str],
    prior_tools: frozenset[str],
) -> InvestigationPlan:
    return validate_plan(
        plan,
        allowed_tools=allowed_tools,
        prior_tools=prior_tools,
        allow_followup=True,
        require_composition=False,
    )


def follow_up_plan(
    option_id: str,
    *,
    replan_number: int = 1,
) -> InvestigationPlan:
    """Build the sole bounded follow-up plan from an admitted option ID."""
    try:
        option = FollowUpOptionId(option_id)
    except ValueError as error:
        raise ValueError("Unknown follow-up option.") from error
    if replan_number != 1:
        raise ValueError("Only the first follow-up plan is supported.")

    if option is FollowUpOptionId.RETRY_EVENT_DISCOVERY:
        tools: tuple[tuple[str, str], ...] = (
            ("find_disaster_event", "Retry the bounded event-discovery lookup."),
            (
                "retrieve_situation_evidence",
                "Retrieve situation evidence for the recovered event.",
            ),
            ("reconcile_disaster_evidence", "Reconcile the recovered event evidence."),
        )
    else:
        tools = (
            (
                "retrieve_situation_evidence",
                "Retry the bounded situation-evidence lookup.",
            ),
            (
                "reconcile_disaster_evidence",
                "Reconcile the retried situation evidence.",
            ),
        )
    steps = _sequential_steps(f"followup-{replan_number}", tools)
    return InvestigationPlan(
        plan_id=f"followup-{replan_number}-{option.value}",
        objective=f"Execute the bounded {option.value} recovery path.",
        steps=steps,
    )
