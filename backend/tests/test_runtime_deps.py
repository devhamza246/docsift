"""Every third-party module imported by app/ must be a runtime dependency (not dev-only).

Regression: app/llm/client.py imported httpx while httpx was only in the dev extra, so the production image
started without it and the API crashed on import. Tests run with the dev extra installed and cannot see this.
"""
import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# import name -> distribution name where they differ
DIST = {"fitz": "pymupdf", "pymupdf": "pymupdf", "psycopg": "psycopg", "multipart": "python-multipart",
        "pydantic_settings": "pydantic-settings", "rapidfuzz": "rapidfuzz", "botocore": "boto3", "yaml": "pyyaml",
        "starlette": "fastapi"}  # starlette ships with fastapi (pinned there)
# imported only under TYPE_CHECKING or optional/dev-only helpers are not expected here
IGNORE = {"app", "evals"}


def _runtime_dists() -> set[str]:
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    return {re.split(r"[\[=<>!~ ;]", d, maxsplit=1)[0].lower().replace("_", "-") for d in deps}


def _third_party_imports() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in (ROOT / "app").rglob("*.py"):
        if "migrations" in path.parts and path.name != "env.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for n in names:
                if n not in sys.stdlib_module_names and n not in IGNORE:
                    found.setdefault(n, str(path.relative_to(ROOT)))
    return found


def test_every_third_party_import_in_app_is_a_runtime_dependency():
    runtime = _runtime_dists()
    missing = {
        mod: where
        for mod, where in _third_party_imports().items()
        if DIST.get(mod, mod).lower().replace("_", "-") not in runtime
    }
    assert not missing, f"imported by app/ but not in [project].dependencies: {missing}"
