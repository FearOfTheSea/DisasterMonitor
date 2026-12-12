from pathlib import Path

from .architecture_support import imported_modules, imports_from_path


def test_relative_imports_resolve_outward_layer_access() -> None:
    imports = imported_modules(
        "from ...infrastructure import configuration\n"
        "from ... import infrastructure\n"
        "from .models import Event\n"
        "import httpx as client",
        module="disaster_monitor.application.incidents.query",
    )
    assert imports == (
        "disaster_monitor.infrastructure",
        "disaster_monitor.infrastructure",
        "disaster_monitor.application.incidents.models",
        "httpx",
    )


def test_package_relative_imports_resolve_from_the_package_itself() -> None:
    assert imported_modules(
        "from . import child", module="disaster_monitor.domain", is_package=True
    ) == ("disaster_monitor.domain.child",)


def test_package_imports_identify_the_imported_project_submodule(
    tmp_path: Path,
) -> None:
    application = tmp_path / "disaster_monitor" / "application"
    decisions = application / "decisions"
    decisions.mkdir(parents=True)
    (application / "incidents.py").touch()
    use_case = decisions / "use_case.py"
    use_case.write_text(
        "from disaster_monitor.application import incidents as active, Entity\n"
        "from .. import incidents as relative",
        encoding="utf-8",
    )

    assert imports_from_path(use_case, tmp_path) == (
        "disaster_monitor.application.incidents",
        "disaster_monitor.application",
        "disaster_monitor.application.incidents",
    )
