"""
Each generated semantic view as an Apache Ossie 0.1.1 document (`export-ossie`).

One document describes one semantic view: its join closure as datasets and
relationships, its dimensions and entities as fields, and its metrics as Ossie
metrics. Members with an `s_layer` block carry it the way s-layer-semantic-formats
writes it (`write_ossie`). Ossie 0.1.1 has no slot for some of what a semantic view
holds; each such member is left out or changed with a warning, never silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import StringIO
from typing import TYPE_CHECKING, cast

from ruamel.yaml import YAML
from s_layer_semantic_formats import OSSIE_VERSION, SLayerValidationError, write_ossie

from dbt_s_layer.duckdb_views import qualify
from dbt_s_layer.errors import SemanticViewError
from dbt_s_layer.semantic_views import (
    DerivedMetricSpec,
    DimensionSpec,
    MetricRef,
    MetricSpec,
    SemanticViewSpec,
    _Builder,  # pyright: ignore[reportPrivateUsage]
    is_bare_identifier,
)
from dbt_s_layer.snowflake import SIMPLE_AGGREGATIONS

if TYPE_CHECKING:
    from dbt_s_layer.project import SemanticProject

# The Ossie 0.1.1 dialect each adapter's SQL is written in. 0.1.1 has no DuckDB
# dialect, so DuckDB (and any other adapter) writes ANSI_SQL, as dbt Core does.
DIALECTS = {"snowflake": "SNOWFLAKE", "databricks": "DATABRICKS"}
ANSI_SQL = "ANSI_SQL"

Node = dict[str, object]


def dialect_for(adapter: str) -> str:
    """Return the Ossie 0.1.1 dialect that `adapter`'s SQL is written in."""
    return DIALECTS.get(adapter, ANSI_SQL)


@dataclass(frozen=True)
class OssieDocument:
    """One semantic view's Ossie document: its file name and its YAML text."""

    view: str
    # sem__<semantic_model>.yaml
    file_name: str
    text: str


@dataclass(frozen=True)
class OssieResult:
    """The Ossie documents of a project, sorted by file name, and what they left out."""

    documents: tuple[OssieDocument, ...]
    warnings: tuple[str, ...]


class _Writer:
    def __init__(self, view: SemanticViewSpec, dialect: str) -> None:
        self.view = view
        self.dialect = dialect
        self.warnings: list[str] = []

    def _warn(self, text: str) -> None:
        self.warnings.append(f"ossie: sem__{self.view.name}: {text}")

    def _skip(self, name: str, why: str) -> None:
        self._warn(f"left out metric {name!r}: {why}.")

    def expression(self, sql: str) -> Node:
        return {"dialects": [{"dialect": self.dialect, "expression": sql}]}

    def member(
        self,
        node: Node,
        member: DimensionSpec | MetricSpec | DerivedMetricSpec,
        what: str,
    ) -> Node:
        """`node` with the member's description, and its `s_layer` block with its dbt label."""
        if member.comment is not None:
            node["description"] = member.comment
        block = member.s_layer
        if block is None:
            return node
        data = block.normal_form()
        # Ossie 0.1.1 has no display label slot, so the dbt label rides in the block.
        if member.label is not None:
            data["label"] = member.label
        try:
            return write_ossie(node, data)
        except SLayerValidationError as exc:
            self._warn(f"{what}: the dbt label is left out of its s_layer block ({exc}).")
            return write_ossie(node, block)

    def fields(self, table: str) -> list[Node]:
        root = self.view.tables[0].alias
        joined_through = {r.parent: r.entity for r in self.view.relationships}
        fields: list[Node] = []
        for dimension in self.view.dimensions:
            if dimension.table != table:
                continue
            # A joined table's key is the entity of the same name on the table it joins from.
            if table != root and dimension.name == joined_through.get(table):
                continue
            node: Node = {
                "name": dimension.name,
                "expression": self.expression(dimension.expr),
                "dimension": {"is_time": dimension.time},
            }
            kind = "entity" if dimension.entity else "dimension"
            fields.append(self.member(node, dimension, f"{kind} {dimension.name!r} of {table!r}"))
        return fields

    def datasets(self) -> list[Node]:
        datasets: list[Node] = []
        for table in self.view.tables:
            if table.relation is None:
                raise SemanticViewError(
                    f"sem__{self.view.name}: semantic model {table.alias!r} has no relation "
                    "in semantic_manifest.json, so its Ossie dataset has no source."
                )
            node: Node = {"name": table.alias, "source": table.relation}
            if table.primary_key is not None:
                node["primary_key"] = [table.primary_key]
            if table.unique_keys:
                node["unique_keys"] = [[column] for column in table.unique_keys]
            if table.comment is not None:
                node["description"] = table.comment
            fields = self.fields(table.alias)
            if fields:
                node["fields"] = fields
            datasets.append(node)
        return datasets

    def relationships(self) -> list[Node]:
        return [
            {
                "name": r.name,
                "from": r.child,
                "to": r.parent,
                "from_columns": [r.child_column],
                "to_columns": [r.parent_column],
            }
            for r in self.view.relationships
        ]

    def aggregate(self, metric: MetricSpec, expr: str) -> str | None:
        if metric.agg != "percentile":
            return SIMPLE_AGGREGATIONS[metric.agg].format(expr)
        percentile = metric.percentile
        if percentile is None:
            self._skip(metric.name, "it has no percentile value")
            return None
        # Seven significant digits: Fusion stores `0.9` as the float32 0.8999999761581421.
        value = f"{percentile.value:.7g}"
        if not percentile.approximate:
            function = "PERCENTILE_DISC" if percentile.discrete else "PERCENTILE_CONT"
            return f"{function}({value}) WITHIN GROUP (ORDER BY {expr})"
        if self.dialect in (DIALECTS["snowflake"], DIALECTS["databricks"]):
            # Each adapter's builder has already refused the variant it lacks.
            return f"APPROX_PERCENTILE({expr}, {value})"
        self._skip(metric.name, f"an approximate percentile has no {self.dialect} form")
        return None

    def metric(self, metric: MetricSpec) -> Node | None:
        if metric.non_additive is not None:
            self._skip(
                metric.name,
                "Ossie 0.1.1 cannot say it is non-additive, and as a plain aggregate it "
                "would give other numbers",
            )
            return None
        table = metric.table
        if is_bare_identifier(metric.expr):
            expr = f"{table}.{metric.expr}"
        else:
            qualified = qualify(metric.expr, table)
            if qualified is None:
                self._skip(
                    metric.name,
                    "dbt-s-layer cannot tell which names in its expr are columns "
                    f"({metric.expr!r}), and an Ossie metric names each column with its dataset",
                )
                return None
            expr = qualified
        aggregate = self.aggregate(metric, expr)
        if aggregate is None:
            return None
        return self.member(
            {"name": metric.name, "expression": self.expression(aggregate)},
            metric,
            f"metric {metric.name!r}",
        )

    def derived(self, metric: DerivedMetricSpec, available: set[str]) -> Node | None:
        for part in metric.parts:
            if isinstance(part, MetricRef) and part.name not in available:
                self._skip(metric.name, f"its input {part.name!r} was left out")
                return None
        expr = "".join(p.name if isinstance(p, MetricRef) else p for p in metric.parts)
        return self.member(
            {"name": metric.name, "expression": self.expression(expr)},
            metric,
            f"metric {metric.name!r}",
        )

    def metrics(self) -> list[Node]:
        metrics: list[Node] = []
        for metric in self.view.metrics:
            node = self.metric(metric)
            if node is not None:
                metrics.append(node)
        available = {cast("str", m["name"]) for m in metrics}
        for metric in self.view.derived_metrics:
            node = self.derived(metric, available)
            if node is not None:
                metrics.append(node)
        private = sorted(
            m.name
            for m in (*self.view.metrics, *self.view.derived_metrics)
            if m.private and m.name in {cast("str", n["name"]) for n in metrics}
        )
        if private:
            self._warn(
                "Ossie 0.1.1 cannot mark a metric private, so these are written as public: "
                + ", ".join(repr(name) for name in private)
                + "."
            )
        return metrics

    def document(self) -> Node:
        model: Node = {"name": f"sem__{self.view.name}"}
        if self.view.comment is not None:
            model["description"] = self.view.comment
        model["datasets"] = self.datasets()
        relationships = self.relationships()
        if relationships:
            model["relationships"] = relationships
        metrics = self.metrics()
        if metrics:
            model["metrics"] = metrics
        return {"version": OSSIE_VERSION, "dialects": [self.dialect], "semantic_model": [model]}


def ossie_document(view: SemanticViewSpec, *, dialect: str) -> tuple[Node, tuple[str, ...]]:
    """
    Return `view` as an Ossie 0.1.1 document, with what the document leaves out.

    Raises:
        SemanticViewError: A table of the view has no relation to name as its source.
    """
    writer = _Writer(view, dialect)
    document = writer.document()
    return document, tuple(writer.warnings)


def dump_yaml(document: Node) -> str:
    """Return `document` as YAML, keys in the order they were written."""
    yaml = YAML()
    yaml.default_flow_style = False
    yaml.width = 4096
    stream = StringIO()
    yaml.dump(document, stream)  # pyright: ignore[reportUnknownMemberType]
    return stream.getvalue()


def render_ossie(project: SemanticProject, *, adapter: str) -> OssieResult:
    """
    Return one Ossie document per semantic view the project generates for `adapter`.

    A view whose document cannot be written is left out with a warning naming it; the
    others are still written.
    """
    builder = _Builder(project, adapter)
    dialect = dialect_for(adapter)
    documents: list[OssieDocument] = []
    warnings = set(builder.warnings)
    for name in sorted(builder.models):
        # One view that cannot be described must not stop the others.
        try:
            view, build_warnings = builder.view(name)
            document, view_warnings = ossie_document(view, dialect=dialect)
        except SemanticViewError as exc:
            reason = str(exc).removeprefix(f"sem__{name}: ")
            warnings.add(f"ossie: skipped sem__{name}: {reason}")
            continue
        warnings |= build_warnings
        warnings.update(view_warnings)
        documents.append(
            OssieDocument(
                view=view.name, file_name=f"sem__{view.name}.yaml", text=dump_yaml(document)
            )
        )
    return OssieResult(documents=tuple(documents), warnings=tuple(sorted(warnings)))
