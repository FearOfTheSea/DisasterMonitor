"""Hosted deployments require a single secure origin and model endpoint."""

import pytest
from pydantic import ValidationError

from disaster_monitor.infrastructure.configuration import Settings


@pytest.mark.parametrize(
    "invalid",
    [
        {"allowed_origins": "*"},
        {"allowed_origins": "http://monitor.example.org"},
        {"allowed_origins": "https://monitor.example.org/extra"},
        {"allowed_origins": "https://monitor.example.org,https://other.example.org"},
        {"model_base_url": "http://api.example.org/v1"},
        {"model_base_url": "https://user:pass@api.example.org/v1"},
        {"model_base_url": "https://api.example.org/v1?key=fixture-secret"},
        {"model_base_url": "https://api.example.org:99999/v1"},
        {"model_api_key": "  "},
    ],
)
def test_invalid_deployment_settings_do_not_disclose_secrets(invalid):
    values = {
        "allowed_origins": "https://monitor.example.org",
        "model_api_key": "fixture-secret",
        "require_hosted_https": True,
        **invalid,
    }
    with pytest.raises(ValidationError) as failure:
        Settings(_env_file=None, **values)
    assert "fixture-secret" not in str(failure.value)


def test_local_fixture_and_secure_hosted_settings_are_supported():
    Settings(_env_file=None, model_base_url="http://127.0.0.1:19442/v1")
    Settings(
        _env_file=None,
        require_hosted_https=True,
        allowed_origins="https://monitor.example.org:8443",
        model_base_url="https://model.example.org/v1",
        model_api_key="fixture-secret",
    )
