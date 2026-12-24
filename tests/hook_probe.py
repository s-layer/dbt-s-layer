"""
Run `python -m dbt_s_layer` and record the work that decides how long the hook takes.

tests/test_hook_scale.py runs the hook through this script, so it checks what the hook
did instead of timing it. Each event is one JSON line appended to the file named by
`DBT_S_LAYER_PROBE_LOG`, by this process or by a forked worker, with both their pids:

- `start`: this process began.
- `parse`: the hook started `dbt parse`; `metricflow` says whether metricflow had been
  imported by then (the parse is meant to run while metricflow loads).
- `setup`: a `MetricFlowEngine` was built.
- `explain_all`: the saved queries were handed to `jobs` processes.
- `pool`: a process pool of `max_workers` workers was started for them.
- `explain`: one saved query was explained.

Usage: python tests/hook_probe.py ARGS... (the arguments of `python -m dbt_s_layer`).
"""

from __future__ import annotations

import json
import os
import sys
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import PathFinder
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Sequence
    from importlib.machinery import ModuleSpec
    from types import ModuleType

LOG_ENV = "DBT_S_LAYER_PROBE_LOG"


def _record(event: str, **fields: object) -> None:
    line = json.dumps({"event": event, "pid": os.getpid(), "ppid": os.getppid(), **fields})
    # One write per line with O_APPEND, so lines from workers do not interleave.
    fd = os.open(os.environ[LOG_ENV], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, (line + "\n").encode())
    finally:
        os.close(fd)


def _patch_exports() -> None:
    """Record engine set-ups and explains; called once dbt_s_layer.exports is loaded."""
    from dbt_s_layer import exports

    engine = exports.MetricFlowEngine
    init = engine.__init__
    explain = engine.explain
    explain_all = exports._explain_all

    def recorded_init(self: Any, *args: Any, **kwargs: Any) -> None:
        _record("setup")
        init(self, *args, **kwargs)

    def recorded_explain(self: Any, mf_request: Any) -> Any:
        _record("explain", saved_query=mf_request.saved_query_name)
        return explain(self, mf_request)

    def recorded_explain_all(shared: Any, saved_queries: Sequence[str], jobs: int) -> Any:
        _record("explain_all", jobs=jobs, saved_queries=len(saved_queries))
        return explain_all(shared, saved_queries, jobs)

    class RecordedPool(exports.ProcessPoolExecutor):
        def __init__(self, max_workers: int | None = None, *args: Any, **kwargs: Any) -> None:
            _record("pool", max_workers=max_workers)
            super().__init__(max_workers, *args, **kwargs)

    engine.__init__ = recorded_init
    engine.explain = recorded_explain
    exports._explain_all = cast("Any", recorded_explain_all)
    exports.ProcessPoolExecutor = cast("Any", RecordedPool)


class _PatchAfterExec(Loader):
    def __init__(self, inner: Loader) -> None:
        self._inner = inner

    @override
    def create_module(self, spec: ModuleSpec) -> ModuleType | None:
        return self._inner.create_module(spec)

    @override
    def exec_module(self, module: ModuleType) -> None:
        self._inner.exec_module(module)
        _patch_exports()


class _ExportsFinder(MetaPathFinder):
    """Patch dbt_s_layer.exports when the hook imports it, not before (it loads metricflow)."""

    @override
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if fullname != "dbt_s_layer.exports":
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is not None and spec.loader is not None:
            spec.loader = _PatchAfterExec(spec.loader)
        return spec


def main() -> None:
    # Run as a script, this directory is first on sys.path; nothing here should shadow.
    if sys.path and Path(sys.path[0]).resolve() == Path(__file__).resolve().parent:
        del sys.path[0]
    _record("start")
    sys.meta_path.insert(0, _ExportsFinder())

    from dbt_s_layer import _hook

    start_parse = _hook._start_parse

    def recorded_start_parse(*args: Any, **kwargs: Any) -> Any:
        parse = start_parse(*args, **kwargs)
        _record("parse", metricflow="metricflow" in sys.modules)
        return parse

    _hook._start_parse = cast("Any", recorded_start_parse)

    from dbt_s_layer.cli import app

    app(sys.argv[1:])


if __name__ == "__main__":
    main()
