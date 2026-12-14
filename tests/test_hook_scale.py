"""
The hook on 100 semantic models and 50 exports, with a real dbt engine (HOOK-02).

Writes the project with `scripts/make_scale_project.py`, then runs
`dbt-s-layer pre-commit` the way pre-commit does (a fresh process, the staged
file as argument, the project as working directory): once to create the files,
again after editing one semantic YAML file, and a third time, which must change
nothing.

HOOK-02 asks for under 5 seconds with Fusion. This test does not time the hook, since a
wall-clock limit passes or fails with the machine's load. It checks instead the work
that set the time, which 05-RESEARCH measured on this project, on every run:

- one `dbt parse`, started before metricflow loads (each extra dbt Core start-up is
  3.2 s; loading metricflow is about a second, which the parse runs alongside),
- one `MetricFlowEngine` set-up (an engine per saved query took `generate` to 34 s),
- each saved query explained once, in a pool of forked workers, one per CPU up to 8
  (one process takes about 4 s for all 50).

The hook runs through tests/hook_probe.py, which records that work as it happens, and
`dbt` through a shell script that logs each call. With dbt Core the hook takes 10 to 12 s
(its own `dbt parse` is 5.4 s, start-up bound, 05-RESEARCH finding 1), but the work
checked is the same. Engines come from `DBT_S_LAYER_FUSION` / `DBT_S_LAYER_CORE`, else
PATH, as in test_snowflake_compile.py; each engine's test skips when it is not found. CI
runs both in its `engines` job, where a skip fails the run (tests/ci_skips.py).
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shlex
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from scripts.make_scale_project import write_project

from dbt_s_layer.exports import JOBS_ENV
from tests.engines import ENV, find_engine
from tests.hook_probe import LOG_ENV

PROBE = Path(__file__).with_name("hook_probe.py")
EDITED = "models/marts/fact_007.yml"
SAVED_QUERIES = 50

pytestmark = pytest.mark.engine


class _Hook:
    """Runs the hook in `project` and returns what it did."""

    def __init__(self, binary: str, project: Path, scratch: Path) -> None:
        self.project = project
        self._probe_log = scratch / "probe.jsonl"
        self._dbt_log = scratch / "dbt.log"
        # The engine as `dbt` and `dbtf`, each call logged first. The hook gets it as
        # --dbt; it is also first on PATH, so a probe of the engines there is logged too.
        shims = scratch / "bin"
        shims.mkdir()
        for name in ("dbt", "dbtf"):
            shim = shims / name
            shim.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$*\" >> {shlex.quote(str(self._dbt_log))}\n"
                f'exec {shlex.quote(binary)} "$@"\n'
            )
            shim.chmod(0o755)
        self._dbt = shims / "dbt"
        # The default worker count, not one set where the tests run.
        self._env = {k: v for k, v in ENV.items() if k != JOBS_ENV}
        self._env[LOG_ENV] = str(self._probe_log)
        self._env["PATH"] = os.pathsep.join([str(shims), ENV.get("PATH", "")])

    def run(self) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]], list[str]]:
        self._probe_log.write_text("")
        self._dbt_log.write_text("")
        result = subprocess.run(
            [
                sys.executable,
                str(PROBE),
                "pre-commit",
                "--dbt",
                str(self._dbt),
                "--profiles-dir",
                "profiles",
                EDITED,
            ],
            cwd=self.project,
            capture_output=True,
            text=True,
            timeout=600,
            env=self._env,
            check=False,
        )
        events = [json.loads(line) for line in self._probe_log.read_text().splitlines()]
        return result, events, self._dbt_log.read_text().splitlines()


def _expected_jobs() -> int:
    """
    How many workers the hook should explain the saved queries in, without `JOBS_ENV`.

    Worked out here, not by `worker_count`, so a change to its default fails this test:
    one per CPU, at most 8, where processes can be forked (Linux, macOS).
    """
    if "fork" not in multiprocessing.get_all_start_methods():
        return 1
    return min(os.cpu_count() or 1, 8)


def _assert_work(events: list[dict[str, Any]], dbt_calls: list[str], jobs: int) -> None:
    """The run did the work 05-RESEARCH budgeted for, and no more."""
    by_event: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_event.setdefault(event["event"], []).append(event)

    def only(name: str) -> dict[str, Any]:
        found = by_event.get(name, [])
        assert len(found) == 1, f"{len(found)} {name!r} events, expected one"
        return found[0]

    hook = only("start")["pid"]

    assert len(dbt_calls) == 1, dbt_calls
    assert dbt_calls[0].split()[0] == "parse", dbt_calls
    assert only("parse")["metricflow"] is False, "metricflow was imported before dbt parse started"

    setups = by_event.get("setup", [])
    assert [s["pid"] for s in setups] == [hook], f"{len(setups)} MetricFlowEngine set-ups"

    explain_all = only("explain_all")
    assert explain_all["saved_queries"] == SAVED_QUERIES
    assert explain_all["jobs"] == jobs

    explains = by_event.get("explain", [])
    counts = Counter(e["saved_query"] for e in explains)
    assert len(counts) == SAVED_QUERIES, sorted(counts)
    assert set(counts.values()) == {1}, {name: n for name, n in counts.items() if n > 1}
    workers = {e["pid"] for e in explains}
    if jobs > 1:
        # One pool of `jobs` workers, which the hook forked, explained every saved query.
        assert only("pool")["max_workers"] == jobs
        assert hook not in workers
        assert {e["ppid"] for e in explains} == {hook}
        assert len(workers) <= jobs
    else:
        assert "pool" not in by_event
        assert workers == {hook}


@pytest.mark.parametrize("kind", ["Fusion", "dbt Core"])
def test_hook_on_100_semantic_models_and_50_exports(kind: str, tmp_path: Path) -> None:
    variable = "DBT_S_LAYER_FUSION" if kind == "Fusion" else "DBT_S_LAYER_CORE"
    binary = find_engine(kind, variable, "snowflake")
    if binary is None:
        pytest.skip(f"no {kind} engine (set {variable})")
    project = tmp_path / "scale"
    write_project(project)
    hook = _Hook(binary, project, tmp_path)
    jobs = _expected_jobs()

    created, events, dbt_calls = hook.run()
    assert created.returncode == 1, created.stdout + created.stderr
    out = project / "models" / "semantic"
    assert len(list(out.glob("exp__*.sql"))) == SAVED_QUERIES
    assert len(list(out.glob("sem__*.sql"))) == 100
    _assert_work(events, dbt_calls, jobs)

    path = project / EDITED
    path.write_text(path.read_text().replace("agg: sum", "agg: max"))
    edited, events, dbt_calls = hook.run()
    assert edited.returncode == 1, edited.stdout + edited.stderr
    assert "changed: models/semantic/" in edited.stdout
    _assert_work(events, dbt_calls, jobs)

    again, events, dbt_calls = hook.run()
    assert again.returncode == 0, again.stdout + again.stderr
    assert "up to date" in again.stdout
    _assert_work(events, dbt_calls, jobs)
