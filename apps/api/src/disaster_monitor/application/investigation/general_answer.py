"""Prepare and validate local model answers for general map questions."""

from uuid import uuid4

from disaster_monitor.application.agent.models import ValidatedDisasterTask
from disaster_monitor.application.agent.operator_actions import resolve_operator_actions
from disaster_monitor.application.dto import AssistantAnswer
from disaster_monitor.application.incidents.map_navigation import MapNavigationService
from disaster_monitor.application.investigation.prompt_preparation import (
    clean_model_text,
    prepare_model_request,
)
from disaster_monitor.application.ports.language_model import LanguageModel
from disaster_monitor.domain.conversation import ConversationMessage
from disaster_monitor.domain.errors import ModelResponseError, ModelRuntimeError
from disaster_monitor.domain.models import MapQuestion


def answer_conversation_id(value: str) -> str:
    return str(uuid4()) if value == "local-session" else value


async def general_answer(
    model: LanguageModel,
    question: MapQuestion,
    conversation_history: tuple[ConversationMessage, ...],
    *,
    task: ValidatedDisasterTask | None = None,
    navigation: MapNavigationService | None = None,
) -> AssistantAnswer:
    operator_actions = resolve_operator_actions(task) if task else ()
    request = prepare_model_request(
        question,
        tools=(navigation.model_tools() if navigation is not None else ()),
        conversation_history=conversation_history,
        response_language=task.response_language if task else None,
    )
    try:
        response = await model.generate(request)
    except (ModelRuntimeError, ModelResponseError):
        raise
    except Exception as error:
        raise ModelRuntimeError(
            "The local model runtime could not answer the question."
        ) from error
    map_action = (
        navigation.execute_model_calls(response.tool_calls, admitted_text=question.text)
        if navigation is not None
        else None
    )
    message = clean_model_text(response.text)
    if not message and map_action is not None:
        message = f"Showing {map_action.label} on the map."
    if not message and operator_actions:
        message = "The requested operator actions are ready to apply."
    if not message and task is not None and response.tool_calls:
        message = "I could not safely apply that map change."
    if not message:
        raise ModelResponseError("The local model returned an empty response.")
    return AssistantAnswer(
        message,
        answer_conversation_id(question.conversation_id),
        response.model,
        map_action=map_action,
        operator_actions=operator_actions,
    )
