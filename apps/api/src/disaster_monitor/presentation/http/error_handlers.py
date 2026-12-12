"""Stable HTTP translations for application errors."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from disaster_monitor.application.ports.monitoring import (
    ScheduledMonitoringUnavailableError,
)
from disaster_monitor.domain.errors import (
    ConversationChangedError,
    ConversationNotFoundError,
    InvalidQuestionError,
    ModelResponseError,
    ModelRuntimeError,
    MultimodalInputError,
)


@contextmanager
def lookup_errors(*, invalid_status: int = 422) -> Iterator[None]:
    """Map only lookup failures whose messages are part of the public API."""
    try:
        yield
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(invalid_status, str(error)) from error


@contextmanager
def input_errors() -> Iterator[None]:
    """Expose an application input error only within the scoped operation."""
    try:
        yield
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def register_error_handlers(app: FastAPI) -> None:
    """Keep domain and provider details out of HTTP responses."""

    @app.exception_handler(ScheduledMonitoringUnavailableError)
    async def handle_monitoring_unavailable(
        _request: Request, error: ScheduledMonitoringUnavailableError
    ) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(error)})

    @app.exception_handler(InvalidQuestionError)
    async def handle_invalid_question(
        _request: Request, error: InvalidQuestionError
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(ConversationNotFoundError)
    async def handle_conversation_not_found(
        _request: Request, _error: ConversationNotFoundError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"detail": "The requested conversation does not exist."},
        )

    @app.exception_handler(ConversationChangedError)
    async def handle_conversation_changed(
        _request: Request, _error: ConversationChangedError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": (
                    "The conversation changed while the assistant was responding. "
                    "Try your question again."
                )
            },
        )

    @app.exception_handler(ModelRuntimeError)
    async def handle_model_runtime_error(
        _request: Request, _error: ModelRuntimeError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "The configured model provider is unavailable. "
                    "Check /api/v1/ready for "
                    "model readiness and deployment status, then try again."
                )
            },
        )

    @app.exception_handler(MultimodalInputError)
    async def handle_multimodal_input_error(
        _request: Request, error: MultimodalInputError
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(ModelResponseError)
    async def handle_model_response_error(
        _request: Request, _error: ModelResponseError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content={
                "detail": "The configured model provider returned an invalid response."
            },
        )
