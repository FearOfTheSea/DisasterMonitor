"""Resolve static Python imports without executing project code."""

import ast
from importlib.util import resolve_name
from pathlib import Path


def imported_modules(
    source: str,
    *,
    module: str,
    is_package: bool = False,
    source_root: Path | None = None,
) -> tuple[str, ...]:
    package = module if is_package else module.rpartition(".")[0]
    result: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            result.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                name = resolve_name("." * node.level + name, package)
            imported: dict[str, None] = {}
            for alias in node.names:
                child = f"{name}.{alias.name}"
                if node.module is None or _is_project_module(child, source_root):
                    imported[child] = None
                else:
                    imported[name] = None
            result.extend(imported)
    return tuple(result)


def _is_project_module(name: str, source_root: Path | None) -> bool:
    if source_root is None:
        return False
    path = source_root.joinpath(*name.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def imports_from_path(path: Path, source_root: Path) -> tuple[str, ...]:
    relative = path.relative_to(source_root).with_suffix("")
    is_package = relative.name == "__init__"
    module = ".".join(relative.parts[:-1] if is_package else relative.parts)
    return imported_modules(
        path.read_text(encoding="utf-8"),
        module=module,
        is_package=is_package,
        source_root=source_root,
    )
