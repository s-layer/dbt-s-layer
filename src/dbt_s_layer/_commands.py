"""
The `generate`, `check` and `export-ossie` commands (CLI-01, CLI-02, CLI-04).

Each loads the project through `check_artifacts` (CLI-05), picks the SQL dialect
(`resolve_adapter`) and renders its files in memory. `generate` writes them,
`check` compares them with the output directory, and `export-ossie` writes the
Ossie documents.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dbt_s_layer._paths import resolve_output_dir
from dbt_s_layer.errors import ArtifactIncompleteError, DbtSLayerError
from dbt_s_layer.output import (
    OSSIE_FILES,
    apply_output,
    diff_output,
    project_model_paths,
    render_output,
)
from dbt_s_layer.profiles import adapter_for_target
from dbt_s_layer.staleness import check_artifacts

if TYPE_CHECKING:
    from pathlib import Path

    from dbt_s_layer.output import OutputDiff, RenderedOutput
    from dbt_s_layer.project import SemanticProject


@dataclass(frozen=True)
class Options:
    """What `generate` and `check` share."""

    project_dir: Path
    output_dir: Path
    target: str | None = None
    adapter: str | None = None
    profiles_dir: Path | None = None
    # Refuse to write when the engine that wrote semantic_manifest.json left out a
    # declared semantic model, instead of warning: the pre-commit hook would
    # otherwise remove its files.
    missing_is_error: bool = False


def _out(message: str) -> None:
    print(message, file=sys.stdout)


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def resolve_adapter(options: Options, project: SemanticProject) -> str:
    """
    The adapter whose SQL dialect to write: `--adapter`, else `--target`'s, else the manifest's.

    Raises:
        ArtifactIncompleteError: None of the three names one.
    """
    adapter = options.adapter
    if adapter is None and options.target is not None:
        adapter = adapter_for_target(
            project.project_dir, options.target, profiles_dir=options.profiles_dir
        )
    adapter = adapter or project.dbt_manifest.metadata.adapter_type
    if adapter is None:
        raise ArtifactIncompleteError(
            "manifest.json has no metadata.adapter_type, so the SQL dialect is unknown; "
            "pass --adapter or --target."
        )
    return adapter


def _render(options: Options) -> tuple[RenderedOutput, Path]:
    checked = check_artifacts(options.project_dir)
    refused = checked.dropped if options.missing_is_error else ()
    for warning in checked.warnings:
        if warning not in refused:
            _err(f"WARN {warning}")
    if refused:
        raise ArtifactIncompleteError(
            "; ".join(refused) + ". Nothing was written, so no generated file is removed "
            "for it; parse the project with an engine that reads it."
        )
    project = checked.project
    output_dir = resolve_output_dir(project.project_dir, options.output_dir)
    model_paths = project_model_paths(project.project_dir)
    if not any(output_dir.is_relative_to(p) for p in model_paths):
        shown = ", ".join(str(p) for p in model_paths)
        _err(
            f"WARN output directory {output_dir} is not under the project's model-paths "
            f"({shown}), so dbt will not build the generated models."
        )
    files = render_output(project, adapter=resolve_adapter(options, project), output_dir=output_dir)
    for warning in files.warnings:
        _err(f"WARN {warning}")
    return files, output_dir


def _count(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def _summary(diff: OutputDiff) -> str:
    parts = [
        f"{len(names)} {label}"
        for names, label in (
            (diff.missing, "new"),
            (diff.changed, "changed"),
            (diff.stale, "removed"),
        )
        if names
    ]
    return ", ".join(parts)


def generate_project(options: Options) -> tuple[Path, OutputDiff] | None:
    """
    Write the generated files and print the summary line.

    Return the output directory and what changed, or None after printing an error.
    """
    try:
        files, output_dir = _render(options)
        diff = apply_output(files, output_dir)
    except DbtSLayerError as exc:
        _err(f"ERROR: {exc}")
        return None
    except OSError as exc:
        _err(f"ERROR: could not write to the output directory: {exc}")
        return None
    if diff.clean:
        _out(f"{output_dir} is up to date ({_count(len(files))}).")
    else:
        _out(f"Generated {_count(len(files))} in {output_dir} ({_summary(diff)}).")
    return output_dir, diff


def run_generate(options: Options) -> int:
    """Write the generated files; return the exit code."""
    return 1 if generate_project(options) is None else 0


def run_check(options: Options) -> int:
    """Compare the output directory with a fresh render; return 1 when they differ."""
    try:
        files, output_dir = _render(options)
        diff = diff_output(files, output_dir)
    except DbtSLayerError as exc:
        _err(f"ERROR: {exc}")
        return 1
    except OSError as exc:
        _err(f"ERROR: could not read the output directory: {exc}")
        return 1
    if diff.clean:
        _out(f"{output_dir} is up to date ({_count(len(files))}).")
        return 0
    _out(f"{output_dir} is out of date:")
    for label, names in (
        ("changed", diff.changed),
        ("missing", diff.missing),
        ("stale", diff.stale),
    ):
        for name in names:
            _out(f"  {label}: {name}")
    _out("Run `dbt-s-layer generate` with the same options to update it.")
    return 1


# The folder under the target directory that `export-ossie` writes by default.
OSSIE_DIR = "ossie"


def run_export_ossie(options: Options, ossie_dir: Path | None) -> int:
    """
    Write one Ossie document per generated semantic view; return the exit code.

    The documents go to `ossie_dir` (default: `<target-path>/ossie`). There the
    command owns the `sem__*.yaml` files whose first line is its header, as
    `generate` owns its files: it replaces them, removes those no longer written,
    and refuses to touch a `sem__*.yaml` it did not write.
    """
    from dbt_s_layer.artifacts import resolve_target_dir
    from dbt_s_layer.ossie import render_ossie

    try:
        checked = check_artifacts(options.project_dir)
        for warning in checked.warnings:
            _err(f"WARN {warning}")
        project = checked.project
        result = render_ossie(project, adapter=resolve_adapter(options, project))
        for warning in result.warnings:
            _err(f"WARN {warning}")
        if ossie_dir is None:
            out = resolve_target_dir(project.project_dir) / OSSIE_DIR
        else:
            out = resolve_output_dir(project.project_dir, ossie_dir)
        files = {document.file_name: document.text for document in result.documents}
        apply_output(files, out, OSSIE_FILES)
    except DbtSLayerError as exc:
        _err(f"ERROR: {exc}")
        return 1
    except OSError as exc:
        _err(f"ERROR: could not write the Ossie documents: {exc}")
        return 1
    count = len(result.documents)
    _out(f"Wrote {count} Ossie document{'' if count == 1 else 's'} in {out}.")
    return 0
