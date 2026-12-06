"""
dbt Core's engine runs the DuckDB that uv.lock pins, not whatever PyPI has newest.

dbt-duckdb leaves `duckdb` unpinned, so an engine virtualenv installed with only
`dbt-duckdb==...` picks up each DuckDB release the day it ships. The fixture projects'
on-run-start hooks run `INSTALL semantic_views FROM community`, and the community
registry publishes a semantic_views build for a new DuckDB some days later, so until
then `dbt build` fails. (On dbt Core 1.12.6 the hook's 404 is hidden behind an
`AttributeError: 'SavedQuery' object has no attribute 'schema'`, raised while dbt
marks the remaining nodes skipped.) DuckDB 2.0.1 broke the engines job that way on
2026-11-23 without any change in this repository.

Pinning the engine's DuckDB to the lockfile's means a new DuckDB reaches the engine
tests only through a uv.lock change, in a pull request that shows whether it works.
The engine comes from `DBT_S_LAYER_CORE`, else a dbt Core `dbt` with the duckdb
adapter on PATH; the test skips when there is none (and CI fails on that skip,
tests/ci_skips.py).
"""

from __future__ import annotations

import subprocess
from importlib.metadata import version

import pytest

from tests.engines import ENV, engine_python, find_engine

pytestmark = pytest.mark.engine

_PRINT_VERSION = "from importlib.metadata import version; print(version('duckdb'))"


def test_dbt_core_runs_the_locked_duckdb() -> None:
    binary = find_engine("dbt Core", "DBT_S_LAYER_CORE", "duckdb")
    if binary is None:
        pytest.skip("no dbt Core engine (set DBT_S_LAYER_CORE)")
    python = engine_python(binary)
    if python is None:
        pytest.skip(f"cannot find the Python interpreter {binary} runs under")

    result = subprocess.run(
        [python, "-c", _PRINT_VERSION],
        capture_output=True,
        text=True,
        timeout=60,
        env=ENV,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    engine_duckdb = result.stdout.strip()
    locked_duckdb = version("duckdb")
    assert engine_duckdb == locked_duckdb, (
        f"dbt Core at {binary} runs DuckDB {engine_duckdb}, but uv.lock pins {locked_duckdb}. "
        f"Install the engine with duckdb=={locked_duckdb}, as the quality workflow's "
        "`engines` job does."
    )
