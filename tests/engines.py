"""Find and run real dbt engines for the compile integration tests."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from dbt_s_layer._doctor import Engine, parse_engine_version
from tests.conftest import PROJECTS

_TIMEOUT = 600
# No telemetry from the engines under test.
ENV = {**os.environ, "DO_NOT_TRACK": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}


def _probe(path: str) -> tuple[Engine | None, str]:
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    if result.returncode != 0:
        return None, ""
    return parse_engine_version(result.stdout, path), result.stdout


def find_engine(kind: str, variable: str, adapter: str) -> str | None:
    """
    Find a `kind` engine: the path in `variable`, else one on PATH.

    On PATH that is `dbtf` or a Fusion `dbt`, or a dbt Core `dbt` with `adapter` installed.
    """
    explicit = os.environ.get(variable)
    candidates = [explicit] if explicit else (["dbtf", "dbt"] if kind == "Fusion" else ["dbt"])
    for name in candidates:
        path = shutil.which(name)
        if path is None:
            continue
        engine, output = _probe(path)
        if engine is None or engine.kind != kind:
            continue
        if kind == "dbt Core" and f"{adapter}:" not in output:
            continue
        return path
    return None


def engine_python(binary: str) -> str | None:
    """
    The Python interpreter a dbt Core `binary` runs under, or None if it cannot be told.

    That is the interpreter in the console script's shebang (as pip and uv write it),
    else a `python` beside the script, as in a virtualenv's `bin`. A symlinked script (as
    pipx and `uv tool` install them) is followed to its target's directory first.
    """
    script = Path(binary)
    try:
        with script.open("rb") as handle:
            first = handle.readline().decode(errors="replace").strip()
    except OSError:
        return None
    if first.startswith("#!"):
        candidate = Path(first[2:].strip().split(" ")[0])
        if candidate.name.startswith("python") and candidate.is_file():
            return str(candidate)
    sibling = script.resolve().parent / "python"
    return str(sibling) if sibling.is_file() else None


def copy_project(project: str, tmp_path: Path) -> Path:
    """Copy a fixture project, leaving out what `dbt deps` or `dbt parse` left behind."""
    project_dir = tmp_path / project
    shutil.copytree(
        PROJECTS / project,
        project_dir,
        ignore=shutil.ignore_patterns("target", "logs", "dbt_packages", "package-lock.yml"),
    )
    return project_dir


def run(binary: str, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a dbt command with the project's own profiles."""
    return subprocess.run(
        [binary, *args, "--profiles-dir", str(cwd / "profiles")],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        env=ENV,
        check=False,
    )


def ok(result: subprocess.CompletedProcess[str]) -> None:
    """Fail the test with the command's output when it failed."""
    assert result.returncode == 0, f"{result.args}\n{result.stdout}\n{result.stderr}"
