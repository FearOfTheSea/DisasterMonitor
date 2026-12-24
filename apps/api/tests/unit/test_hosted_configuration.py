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
        {"cdse_client_id": "client"},
        {"cdse_client_secret": "fixture-secret"},
        {"iom_dtm_subscription_key": "fixture-secret"},
        {"iom_dtm_api_url": "https://example.org/data"},
        {
            "iom_dtm_api_url": "http://example.org/data",
            "iom_dtm_subscription_key": "fixture-secret",
        },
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


def test_blank_optional_provider_values_leave_sources_disabled(monkeypatch):
    for key in (
        "HDX_HAPI_APP_IDENTIFIER",
        "IOM_DTM_SUBSCRIPTION_KEY",
        "CDSE_CLIENT_ID",
        "CDSE_CLIENT_SECRET",
        "NASA_FIRMS_MAP_KEY",
    ):
        monkeypatch.setenv(key, "  ")
    settings = Settings(_env_file=None)
    assert settings.hdx_hapi_app_identifier is None
    assert settings.iom_dtm_subscription_key is None
    assert settings.cdse_client_id is settings.cdse_client_secret is None
    assert settings.nasa_firms_map_key is None
