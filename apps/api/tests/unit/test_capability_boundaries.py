"""Executable ownership constraints for the capability-organized application."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "disaster_monitor"


def test_application_consumers_do_not_require_the_complete_operational_repository() -> (
    None
):
    violations = []
    for path in (ROOT / "application").rglob("*.py"):
        if "ports" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.Name) and node.id == "OperationalRepository"
            for node in ast.walk(tree)
        ):
            violations.append(str(path.relative_to(ROOT)))
    assert violations == []


def test_http_routes_delegate_application_queries() -> None:
    forbidden_types = {
        "ConversationStore",
        "MonitoringReadinessReader",
        "OperationalRepository",
        "SnapshotReader",
    }
    forbidden_dependencies = {"conversation_store", "operational_repository"}
    violations = []
    for path in (ROOT / "presentation" / "http").glob("*_routes.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(
            (isinstance(node, ast.Name) and node.id in forbidden_types)
            or (isinstance(node, ast.Attribute) and node.attr in forbidden_dependencies)
            for node in ast.walk(tree)
        ):
            violations.append(path.name)
    assert violations == []


def test_severity_policy_is_owned_by_domain() -> None:
    assert (ROOT / "domain" / "hazards" / "incident_priority.py").is_file()


# Explicit cross-capability collaboration; ports and boundary DTOs are shared.
CAPABILITY_DEPENDENCIES = {
    "historical_loss": set(),
    "humanitarian": set(),
    "exposure": set(),
    "ground_imagery": set(),
    "field_reports": {"incidents"},
    "interoperability": {"incidents"},
    "operator_workspace": set(),
    "warnings": set(),
    "localization": set(),
    "planning": set(),
    "social_signals": set(),
    "sources": {"agent"},
    "evidence": {"agent", "sources", "warnings"},
    "decision": set(),
    "learning": set(),
    "media_analysis": set(),
    "incidents": {"evidence", "ground_imagery", "sources"},
    "conversations": {"agent"},
    "ingestion": {"decision", "evidence", "incidents"},
    "investigation": {
        "agent",
        "conversations",
        "evidence",
        "incidents",
        "learning",
        "sources",
    },
    "agent": {
        "conversations",
        "decision",
        "evidence",
        "incidents",
        "investigation",
        "media_analysis",
        "sources",
    },
}


def test_each_application_capability_declares_its_dependencies() -> None:
    capabilities = {
        path.name
        for path in (ROOT / "application").iterdir()
        if path.is_dir() and any(path.rglob("*.py"))
    } - {"ports", "prompts"}

    assert capabilities == CAPABILITY_DEPENDENCIES.keys()


def test_application_capabilities_obey_declared_dependencies() -> None:
    from .architecture_support import imports_from_path

    violations = []
    for capability, allowed in CAPABILITY_DEPENDENCIES.items():
        for path in (ROOT / "application" / capability).rglob("*.py"):
            for module in imports_from_path(path, ROOT.parent):
                if not module.startswith("disaster_monitor.application."):
                    continue
                target = module.split(".")[2]
                if (
                    target in CAPABILITY_DEPENDENCIES
                    and target != capability
                    and target not in allowed
                ):
                    violations.append(f"{path.relative_to(ROOT)} imports {module}")
    assert violations == []
