"""
`tests.engines.engine_python` finds the interpreter a dbt Core console script runs under.

tests/test_engine_duckdb.py asks that interpreter which DuckDB it imports, so a wrong
answer here makes that test fail (or pass) for the wrong reason. These build fake
console scripts under `tmp_path`; the interpreters are empty files, since only their
paths matter.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.engines import engine_python

if TYPE_CHECKING:
    from pathlib import Path


def _venv(root: Path, shebang: str) -> tuple[Path, Path]:
    """A fake virtualenv `bin` holding `python` and a `dbt` script with `shebang`."""
    bin_dir = root / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.touch()
    script = bin_dir / "dbt"
    script.write_text(f"{shebang}\nimport sys\n")
    return script, python


def test_direct_shebang_names_the_interpreter(tmp_path: Path) -> None:
    other = tmp_path / "elsewhere" / "python3.12"
    other.parent.mkdir()
    other.touch()
    script, _ = _venv(tmp_path, f"#!{other}")

    assert engine_python(str(script)) == str(other)


def test_env_shebang_falls_back_to_the_python_beside_the_script(tmp_path: Path) -> None:
    script, python = _venv(tmp_path, "#!/usr/bin/env python3")

    assert engine_python(str(script)) == str(python)


def test_sh_trampoline_falls_back_to_the_python_beside_the_script(tmp_path: Path) -> None:
    # pip and uv write this when the interpreter path is too long for a shebang.
    script, python = _venv(tmp_path, "#!/bin/sh")

    assert engine_python(str(script)) == str(python)


def test_symlinked_script_uses_the_python_beside_its_target(tmp_path: Path) -> None:
    # As pipx and `uv tool` link ~/.local/bin/dbt to a script in their own venv. A `python`
    # in the link's directory belongs to something else and must not be picked.
    script, python = _venv(tmp_path, "#!/usr/bin/env python3")
    link_dir = tmp_path / "local" / "bin"
    link_dir.mkdir(parents=True)
    (link_dir / "python").touch()
    link = link_dir / "dbt"
    link.symlink_to(script)

    assert engine_python(str(link)) == str(python)


def test_no_shebang_interpreter_and_no_python_beside_it_is_none(tmp_path: Path) -> None:
    script = tmp_path / "dbt"
    script.write_text("#!/usr/bin/env python3\n")

    assert engine_python(str(script)) is None


def test_missing_script_is_none(tmp_path: Path) -> None:
    assert engine_python(str(tmp_path / "missing")) is None
