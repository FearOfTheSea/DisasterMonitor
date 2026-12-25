"""Protect the restart policy of long-running Compose services."""

import json
import os
import subprocess
from pathlib import Path

import pytest

COMPOSE_FILE = Path(__file__).resolve().parents[4] / "compose.yaml"
LOCAL_MODEL_COMPOSE_FILE = (
    Path(__file__).resolve().parents[4] / "compose.local-model.yaml"
)


def test_long_running_compose_services_have_restart_policy() -> None:
    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
    )
    services = json.loads(result.stdout)["services"]

    for name in ("postgres", "api", "scheduler", "worker", "web"):
        assert services[name]["restart"] == "unless-stopped", name
    for name in ("api", "scheduler", "worker"):
        assert services[name].get("init") is True, name


def test_hosted_stack_requires_no_gpu_or_local_model() -> None:
    default_result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
        env={**os.environ, "MODEL_PROVIDER": "openai-compatible"},
        check=True,
        capture_output=True,
        text=True,
    )
    default_services = json.loads(default_result.stdout)["services"]
    assert "ollama" not in default_services
    assert "ollama-pull" not in default_services
    for name in ("api", "worker"):
        assert (
            default_services[name]["environment"]["MODEL_PROVIDER"]
            == "openai-compatible"
        )
        assert "deploy" not in default_services[name]


@pytest.mark.skipif(
    not LOCAL_MODEL_COMPOSE_FILE.exists(), reason="optional local GPU overlay"
)
def test_model_is_private_gpu_service_and_api_waits_for_model_pull() -> None:

    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "-f",
            str(LOCAL_MODEL_COMPOSE_FILE),
            "config",
            "--format",
            "json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    services = json.loads(result.stdout)["services"]
    ollama = services["ollama"]

    assert ollama["image"] == "ollama/ollama:0.33.2"
    assert "ports" not in ollama
    assert any(
        mount["source"] == "ollama-models" and mount["target"] == "/root/.ollama"
        for mount in ollama["volumes"]
    )
    assert ollama["deploy"]["resources"]["reservations"]["devices"][0][
        "capabilities"
    ] == ["gpu"]
    assert services["ollama-pull"]["command"] == [
        "pull",
        "qwen3:4b-instruct-2507-q4_K_M",
    ]
    assert services["ollama-pull-vision"]["command"] == ["pull", "qwen3-vl:2b"]
    for service in ("api", "worker"):
        assert services[service]["environment"]["MODEL_PROVIDER"] == "ollama"
        assert (
            services[service]["environment"]["OLLAMA_BASE_URL"] == "http://ollama:11434"
        )
        assert services[service]["environment"]["OLLAMA_MODEL"] == (
            "qwen3:4b-instruct-2507-q4_K_M"
        )
        assert services[service]["depends_on"]["ollama-pull"]["condition"] == (
            "service_completed_successfully"
        )
        assert services[service]["depends_on"]["ollama-pull-vision"]["condition"] == (
            "service_completed_successfully"
        )


@pytest.mark.parametrize("enabled", [False, True])
def test_hosted_deployment_routes_and_persistence(enabled: bool) -> None:
    shared = {
        "CDSE_CLIENT_ID": "fixture-client",
        "CDSE_CLIENT_SECRET": "fixture-only-secret",
        "NASA_FIRMS_MAP_KEY": "fixture-map-key",
        "RELIEFWEB_APP_NAME": "fixture-app",
    }
    api_only = {
        "HDX_HAPI_APP_IDENTIFIER": "fixture-identifier",
        "IOM_DTM_API_URL": "https://example.org/displacement",
        "IOM_DTM_SUBSCRIPTION_KEY": "fixture-subscription",
    }
    optional = shared | api_only
    supplied = (
        {"DM_" + key: value for key, value in optional.items()} if enabled else {}
    )
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "-f",
            str(COMPOSE_FILE.with_name("compose.aws.yaml")),
            "--profile",
            "tools",
            "config",
            "--format",
            "json",
        ],
        env={
            "PATH": os.environ["PATH"],
            "DM_DB_PASSWORD": "fixture-only",
            "DM_ORIGIN": "https://monitor.example.org",
            "DM_MODEL_KEY": "test-key",
            "DM_MODEL_URL": "https://model.example.org/v1",
            "DM_MODEL_NAME": "fixture",
            "CDSE_CLIENT_SECRET": "unrelated-local-secret",
            **supplied,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(result.stdout)["services"]
    assert "ports" not in services["postgres"]
    assert services["postgres"]["environment"]["POSTGRES_PASSWORD"] == "fixture-only"
    assert services["api"]["environment"]["SCHEDULED_MONITORING_ENABLED"] == "true"
    for name in ("api", "web"):
        assert all(port["host_ip"] == "127.0.0.1" for port in services[name]["ports"])
        assert services[name]["healthcheck"]["test"]
    assert services["web"]["build"]["args"]["NEXT_PUBLIC_API_BASE_URL"] == "/api/v1"
    assert (
        services["api"]["environment"]["ALLOWED_ORIGINS"]
        == "https://monitor.example.org"
    )
    for name in ("api", "worker", "scheduler"):
        assert (
            services[name]["depends_on"]["migrate"]["condition"]
            == "service_completed_successfully"
        )
    for name in ("api", "worker", "scheduler", "migrate", "backup-tool"):
        env = services[name]["environment"]
        assert env["PGPASSWORD"] == "fixture-only"
        assert "fixture-only" not in env["OPERATIONAL_DATABASE_URL"]
        assert "@postgres:5432" in env["OPERATIONAL_DATABASE_URL"]
        if name in ("api", "worker"):
            assert env["MODEL_API_KEY"] == "test-key"
            assert env["REQUIRE_HOSTED_HTTPS"] == "true"
            assert env["MODEL_PROVIDER"] == "openai-compatible"
        else:
            assert "MODEL_API_KEY" not in env
    volumes = {v["source"] for v in services["backup-tool"]["volumes"]}
    assert {v["source"] for v in services["api"]["volumes"]} <= volumes
    for name, service in services.items():
        environment = service.get("environment", {})
        for key, value in optional.items():
            expected = enabled and (
                name == "api" or (name == "worker" and key in shared)
            )
            assert environment.get(key, "") == (value if expected else "")
