"""Each generated semantic view as an Apache Ossie 0.1.1 document (`export-ossie`)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

import jsonschema
import pytest
from ruamel.yaml import YAML
from s_layer_semantic_formats import parse_block, read_ossie
from typer.testing import CliRunner, Result

from dbt_s_layer.cli import app
from dbt_s_layer.errors import SemanticViewError, SLayerBlockError
from dbt_s_layer.ossie import dialect_for, dump_yaml, ossie_document, render_ossie
from dbt_s_layer.project import load_project
from dbt_s_layer.semantic_views import (
    DerivedMetricSpec,
    DimensionSpec,
    MetricRef,
    MetricSpec,
    NonAdditiveSpec,
    PercentileSpec,
    RelationshipSpec,
    RenderedView,
    SemanticViewSpec,
    TableSpec,
    render_semantic_views,
    view_renderer,
)
from tests.conftest import DATABRICKS_SETS, DUCKDB_SETS, SNOWFLAKE_SETS, MakeProject

if TYPE_CHECKING:
    from collections.abc import Callable

SCHEMA = json.loads(
    (Path(__file__).parent / "data" / "ossie" / "ossie-0.1.1.schema.json").read_text("utf-8")
)
SNAPSHOTS = Path(__file__).parent / "snapshots" / "ossie"
ADAPTER_SETS = {
    **dict.fromkeys(DUCKDB_SETS, "duckdb"),
    **dict.fromkeys(SNOWFLAKE_SETS, "snowflake"),
    **dict.fromkeys(DATABRICKS_SETS, "databricks"),
}

Node = dict[str, object]

ORDERS = TableSpec(
    alias="orders",
    semantic_model="orders",
    ref="{{ ref('orders') }}",
    primary_key="order_id",
    relation="db.marts.orders",
)
CUSTOMERS = TableSpec(
    alias="customers",
    semantic_model="customers",
    ref="{{ ref('customers') }}",
    primary_key="id",
    unique_keys=("email",),
    comment="One row per customer",
    relation="db.marts.customers",
)
ORDERS_TO_CUSTOMERS = RelationshipSpec(
    name="orders_to_customers",
    child="orders",
    child_column="customer_id",
    parent="customers",
    parent_column="id",
    entity="customer",
)
REVENUE = MetricSpec(table="orders", name="revenue", agg="sum", expr="amount")
ORDERED_AT = DimensionSpec(table="orders", name="ordered_at", expr="ordered_at", time=True)
STATUS = DimensionSpec(table="orders", name="status", expr="status")


def _view(**changes: object) -> SemanticViewSpec:
    view = SemanticViewSpec(
        name="orders", tables=(ORDERS,), dimensions=(ORDERED_AT, STATUS), metrics=(REVENUE,)
    )
    return replace(view, **changes)  # pyright: ignore[reportArgumentType]


def _document(view: SemanticViewSpec, dialect: str = "ANSI_SQL") -> tuple[Node, tuple[str, ...]]:
    document, warnings = ossie_document(view, dialect=dialect)
    jsonschema.validate(document, SCHEMA)
    return document, warnings


def _model(document: Node) -> Node:
    return cast("list[Node]", document["semantic_model"])[0]


def _metrics(document: Node) -> dict[str, Node]:
    return {cast("str", m["name"]): m for m in cast("list[Node]", _model(document)["metrics"])}


def _sql(node: Node) -> str:
    expression = cast("Node", node["expression"])
    return cast("str", cast("list[Node]", expression["dialects"])[0]["expression"])


def _fields(document: Node, dataset: str) -> dict[str, Node]:
    datasets = cast("list[Node]", _model(document)["datasets"])
    found = next(d for d in datasets if d["name"] == dataset)
    return {cast("str", f["name"]): f for f in cast("list[Node]", found.get("fields", []))}


# --- the document --------------------------------------------------------------------


def test_one_table_view() -> None:
    document, warnings = _document(_view(comment="Orders and their revenue"))
    assert warnings == ()
    assert document["version"] == "0.1.1"
    assert document["dialects"] == ["ANSI_SQL"]
    model = _model(document)
    assert model["name"] == "sem__orders"
    assert model["description"] == "Orders and their revenue"
    assert model["datasets"] == [
        {
            "name": "orders",
            "source": "db.marts.orders",
            "primary_key": ["order_id"],
            "fields": [
                {
                    "name": "ordered_at",
                    "expression": {
                        "dialects": [{"dialect": "ANSI_SQL", "expression": "ordered_at"}]
                    },
                    "dimension": {"is_time": True},
                },
                {
                    "name": "status",
                    "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": "status"}]},
                    "dimension": {"is_time": False},
                },
            ],
        }
    ]
    assert "relationships" not in model
    # A metric names its columns with its dataset, as Ossie model metrics do.
    assert _sql(_metrics(document)["revenue"]) == "SUM(orders.amount)"


def test_joined_tables_and_their_keys() -> None:
    customer = DimensionSpec(table="orders", name="customer", expr="customer_id", entity=True)
    customer_key = DimensionSpec(table="customers", name="customer", expr="id", entity=True)
    country = DimensionSpec(table="customers", name="country", expr="country")
    document, _ = _document(
        _view(
            tables=(ORDERS, CUSTOMERS),
            relationships=(ORDERS_TO_CUSTOMERS,),
            dimensions=(customer, STATUS, country, customer_key),
        )
    )
    model = _model(document)
    assert model["relationships"] == [
        {
            "name": "orders_to_customers",
            "from": "orders",
            "to": "customers",
            "from_columns": ["customer_id"],
            "to_columns": ["id"],
        }
    ]
    datasets = cast("list[Node]", model["datasets"])
    assert datasets[1]["unique_keys"] == [["email"]]
    assert datasets[1]["description"] == "One row per customer"
    # The joined table's key is the root's `customer` entity: one field, not two.
    assert set(_fields(document, "orders")) == {"customer", "status"}
    assert set(_fields(document, "customers")) == {"country"}


@pytest.mark.parametrize(
    ("expr", "sql"),
    [
        ("amount", "SUM(orders.amount)"),
        ("amount * quantity", "SUM(orders.amount * orders.quantity)"),
        (
            "CASE WHEN is_paid THEN amount END",
            "SUM(CASE WHEN orders.is_paid THEN orders.amount END)",
        ),
        ("orders.amount", "SUM(orders.amount)"),
    ],
)
def test_metric_columns_are_qualified(expr: str, sql: str) -> None:
    document, _ = _document(_view(metrics=(replace(REVENUE, expr=expr),)))
    assert _sql(_metrics(document)["revenue"]) == sql


def test_metric_whose_columns_cannot_be_told_apart_is_left_out() -> None:
    lambda_expr = "list_sum(list_transform(items, x -> x.amount))"
    document, warnings = _document(_view(metrics=(replace(REVENUE, expr=lambda_expr),)))
    assert "metrics" not in _model(document)
    assert warnings == (
        "ossie: sem__orders: left out metric 'revenue': dbt-s-layer cannot tell which names "
        f"in its expr are columns ({lambda_expr!r}), and an Ossie metric names each column with "
        "its dataset.",
    )


@pytest.mark.parametrize("dialect", ["SNOWFLAKE", "DATABRICKS"])
@pytest.mark.parametrize(
    ("expr", "sql"),
    [
        ("payload:amount::number", "SUM(orders.payload:amount::number)"),
        ("payload:items[0].price", "SUM(orders.payload:items[0].price)"),
        ("payload:amount * qty", "SUM(orders.payload:amount * orders.qty)"),
    ],
)
def test_path_after_a_single_colon_is_not_a_column(dialect: str, expr: str, sql: str) -> None:
    document, warnings = _document(_view(metrics=(replace(REVENUE, expr=expr),)), dialect)
    assert _sql(_metrics(document)["revenue"]) == sql
    assert warnings == ()


def test_duckdb_slice_bound_after_a_colon_is_a_column() -> None:
    document, _ = _document(_view(metrics=(replace(REVENUE, expr="len(xs[1:n])"),)))
    assert _sql(_metrics(document)["revenue"]) == "SUM(len(orders.xs[1:orders.n]))"


@pytest.mark.parametrize(
    "expr", ["`amount` * `qty`", 'CASE WHEN status = "done" THEN amount END', "`amount`"]
)
def test_databricks_quoted_names_and_strings_are_left_out(expr: str) -> None:
    document, warnings = _document(
        _view(metrics=(replace(REVENUE, expr=expr), replace(REVENUE, name="kept"))),
        "DATABRICKS",
    )
    assert set(_metrics(document)) == {"kept"}
    assert warnings == (
        "ossie: sem__orders: left out metric 'revenue': dbt-s-layer cannot qualify the "
        f"backtick-quoted names or tell double-quoted strings from names in {expr!r}, and an "
        "Ossie metric names each column with its dataset.",
    )


def test_snowflake_double_quoted_names_are_qualified() -> None:
    document, _ = _document(_view(metrics=(replace(REVENUE, expr='"Amount" * qty'),)), "SNOWFLAKE")
    assert _sql(_metrics(document)["revenue"]) == 'SUM(orders."Amount" * orders.qty)'


@pytest.mark.parametrize(
    ("agg", "sql"),
    [
        ("count_distinct", "COUNT(DISTINCT orders.amount)"),
        ("average", "AVG(orders.amount)"),
        ("sum_boolean", "SUM(CASE WHEN orders.amount THEN 1 ELSE 0 END)"),
    ],
)
def test_aggregations(agg: str, sql: str) -> None:
    document, _ = _document(_view(metrics=(replace(REVENUE, agg=agg),)))  # pyright: ignore[reportArgumentType]
    assert _sql(_metrics(document)["revenue"]) == sql


@pytest.mark.parametrize(
    ("percentile", "dialect", "sql"),
    [
        (
            PercentileSpec(0.9, discrete=False, approximate=False),
            "ANSI_SQL",
            "PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY orders.amount)",
        ),
        (
            PercentileSpec(0.5, discrete=True, approximate=False),
            "ANSI_SQL",
            "PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY orders.amount)",
        ),
        (
            PercentileSpec(0.9, discrete=False, approximate=True),
            "SNOWFLAKE",
            "APPROX_PERCENTILE(orders.amount, 0.9)",
        ),
        (
            PercentileSpec(0.9, discrete=True, approximate=True),
            "DATABRICKS",
            "APPROX_PERCENTILE(orders.amount, 0.9)",
        ),
    ],
)
def test_percentiles(percentile: PercentileSpec, dialect: str, sql: str) -> None:
    metric = replace(REVENUE, agg="percentile", percentile=percentile)
    document, warnings = _document(_view(metrics=(metric,)), dialect)
    assert warnings == ()
    assert _sql(_metrics(document)["revenue"]) == sql


def test_approximate_percentile_has_no_ansi_form() -> None:
    metric = replace(
        REVENUE, agg="percentile", percentile=PercentileSpec(0.9, discrete=False, approximate=True)
    )
    document, warnings = _document(_view(metrics=(metric,)))
    assert "metrics" not in _model(document)
    assert warnings == (
        "ossie: sem__orders: left out metric 'revenue': an approximate percentile has no "
        "ANSI_SQL form.",
    )


def test_non_additive_metric_and_its_derived_metrics_are_left_out() -> None:
    balance = MetricSpec(
        table="orders",
        name="balance",
        agg="sum",
        expr="amount",
        non_additive=NonAdditiveSpec(dimension="ordered_at", latest=True),
    )
    share = DerivedMetricSpec(
        name="share",
        parts=(MetricRef("orders", "balance"), " / ", MetricRef("orders", "revenue")),
    )
    document, warnings = _document(_view(metrics=(REVENUE, balance), derived_metrics=(share,)))
    assert set(_metrics(document)) == {"revenue"}
    assert warnings == (
        "ossie: sem__orders: left out metric 'balance': Ossie 0.1.1 cannot say it is "
        "non-additive, and as a plain aggregate it would give other numbers.",
        "ossie: sem__orders: left out metric 'share': its input 'balance' was left out.",
    )


def test_derived_metric_names_its_inputs() -> None:
    order_count = MetricSpec(table="orders", name="order_count", agg="count", expr="order_id")
    aov = DerivedMetricSpec(
        name="aov",
        parts=(
            MetricRef("orders", "revenue"),
            " / NULLIF(",
            MetricRef("orders", "order_count"),
            ", 0)",
        ),
    )
    document, _ = _document(_view(metrics=(REVENUE, order_count), derived_metrics=(aov,)))
    assert _sql(_metrics(document)["aov"]) == "revenue / NULLIF(order_count, 0)"


def test_private_metrics_are_written_with_a_warning() -> None:
    hidden = replace(REVENUE, private=True)
    document, warnings = _document(_view(metrics=(hidden,)))
    assert set(_metrics(document)) == {"revenue"}
    assert warnings == (
        "ossie: sem__orders: Ossie 0.1.1 cannot mark a metric private, so these are written "
        "as public: 'revenue'.",
    )


def test_table_with_no_relation_is_refused() -> None:
    with pytest.raises(SemanticViewError, match="'orders' has no relation"):
        ossie_document(_view(tables=(replace(ORDERS, relation=None),)), dialect="ANSI_SQL")


# --- s_layer blocks ------------------------------------------------------------------------


def test_blocks_read_back_with_the_dbt_label() -> None:
    block = parse_block({"value": {"kind": "currency", "currency": "USD"}, "synonyms": ["sales"]})
    metric = replace(REVENUE, s_layer=block, label="Revenue", comment="Order value")
    status = replace(STATUS, s_layer=parse_block({"value": {"kind": "category"}}))
    document, _ = _document(_view(metrics=(metric,), dimensions=(ORDERED_AT, status)))
    revenue = _metrics(document)["revenue"]
    assert revenue["description"] == "Order value"
    assert revenue["ai_context"] == {"synonyms": ["sales"]}
    read = read_ossie(revenue, member_type="metric")
    assert read == block.model_copy(update={"label": "Revenue"})
    assert (
        read_ossie(_fields(document, "orders")["status"], member_type="dimension") == status.s_layer
    )
    assert read_ossie(_fields(document, "orders")["ordered_at"]) is None


def test_label_the_block_cannot_hold_is_left_out() -> None:
    block = parse_block({"value": {"kind": "count"}})
    metric = replace(REVENUE, s_layer=block, label="x" * 1000)
    document, warnings = _document(_view(metrics=(metric,)))
    assert read_ossie(_metrics(document)["revenue"]) == block
    assert len(warnings) == 1
    assert warnings[0].startswith(
        "ossie: sem__orders: metric 'revenue': the dbt label is left out of its s_layer block"
    )


# --- fixture projects -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("adapter", "dialect"),
    [
        ("snowflake", "SNOWFLAKE"),
        ("databricks", "DATABRICKS"),
        ("duckdb", "ANSI_SQL"),
        ("postgres", "ANSI_SQL"),
    ],
)
def test_dialect_for(adapter: str, dialect: str) -> None:
    assert dialect_for(adapter) == dialect


def test_views_the_renderer_refuses_are_left_out(
    make_project: MakeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = load_project(make_project("core_duckdb"))
    everything = render_ossie(project, adapter="duckdb")
    real = view_renderer("duckdb")
    assert real is not None

    def refuse_orders(view: SemanticViewSpec) -> RenderedView:
        if view.name == "orders":
            raise SemanticViewError("sem__orders: DuckDB cannot hold it.")
        if view.name == "customers":
            raise SLayerBlockError("too long for the warehouse", problems=("x",))
        return real(view)

    def renderer(adapter: str) -> Callable[[SemanticViewSpec], RenderedView]:
        assert adapter == "duckdb"
        return refuse_orders

    monkeypatch.setattr("dbt_s_layer.ossie.view_renderer", renderer)
    result = render_ossie(project, adapter="duckdb")
    assert [d for d in everything.documents if d.view != "orders"] == list(result.documents)
    assert "ossie: skipped sem__orders: DuckDB cannot hold it." in result.warnings


def test_adapter_with_no_view_renderer_gets_ansi_documents(make_project: MakeProject) -> None:
    project = load_project(make_project("core_duckdb"))
    result = render_ossie(project, adapter="postgres")
    assert {d.view for d in result.documents} == {
        d.view for d in render_ossie(project, adapter="duckdb").documents
    }
    for document in result.documents:
        assert "dialects:\n- ANSI_SQL\n" in document.text


@pytest.mark.parametrize(("set_name", "adapter"), ADAPTER_SETS.items())
def test_fixture_documents_are_valid_ossie(
    set_name: str, adapter: str, make_project: MakeProject
) -> None:
    result = render_ossie(load_project(make_project(set_name)), adapter=adapter)
    assert result.documents
    for document in result.documents:
        loaded = cast("Node", YAML(typ="safe", pure=True).load(document.text))  # pyright: ignore[reportUnknownMemberType]
        jsonschema.validate(loaded, SCHEMA)
        assert loaded["dialects"] == [dialect_for(adapter)]
        header, body = document.text.split("\n", 1)
        assert header == (
            f"# Generated by dbt-s-layer export-ossie from semantic model {document.view!r}. "
            "Do not edit: change the semantic YAML and run `dbt-s-layer export-ossie`."
        )
        assert dump_yaml(loaded) == body


@pytest.mark.parametrize(("set_name", "adapter"), ADAPTER_SETS.items())
def test_snapshots(set_name: str, adapter: str, make_project: MakeProject) -> None:
    result = render_ossie(load_project(make_project(set_name)), adapter=adapter)
    rendered = {d.file_name: d.text for d in result.documents}
    folder = SNAPSHOTS / set_name
    if os.environ.get("UPDATE_SNAPSHOTS"):
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.yaml"):
            old.unlink()
        for name, text in rendered.items():
            (folder / name).write_text(text)
    on_disk = {p.name: p.read_text() for p in sorted(folder.glob("*.yaml"))}
    assert on_disk == rendered, "re-run with UPDATE_SNAPSHOTS=1 and review the diff"


def test_snapshots_exist() -> None:
    folders = {p.name for p in SNAPSHOTS.iterdir() if any(p.glob("*.yaml"))}
    assert folders == set(ADAPTER_SETS)


# --- the command ---------------------------------------------------------------------------


OURS = "# Generated by dbt-s-layer export-ossie from semantic model 'gone'.\nversion: x\n"


def _export(project_dir: Path, *args: str) -> Result:
    return CliRunner().invoke(app, ["export-ossie", "--project-dir", str(project_dir), *args])


def _on_disk(folder: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(folder.glob("sem__*.yaml"))}


def _expected(project_dir: Path, adapter: str) -> dict[str, str]:
    result = render_ossie(load_project(project_dir), adapter=adapter)
    return {d.file_name: d.text for d in result.documents}


def test_export_ossie_writes_one_document_per_view(make_project: MakeProject) -> None:
    project_dir = make_project("core_duckdb")
    out = project_dir / "target" / "ossie"
    out.mkdir()
    (out / "sem__gone.yaml").write_text(OURS)
    (out / "sem__orders.yaml").write_text(OURS)
    (out / "notes.txt").write_text("not ours")
    (out / "sem__other.yml").write_text("not ours either")
    result = _export(project_dir)
    assert result.exit_code == 0, result.output
    expected = _expected(project_dir, "duckdb")
    assert "sem__orders.yaml" in expected
    assert _on_disk(out) == expected
    assert (out / "notes.txt").read_text() == "not ours"
    assert (out / "sem__other.yml").read_text() == "not ours either"
    assert f"Wrote {len(expected)} Ossie documents in {out}." in result.output


@pytest.mark.parametrize("name", ["sem__legacy.yaml", "sem__orders.yaml"])
def test_export_ossie_never_touches_a_document_it_did_not_write(
    make_project: MakeProject, name: str
) -> None:
    project_dir = make_project("core_duckdb")
    out = project_dir / "semantic"
    out.mkdir()
    foreign = "# Written by hand\nversion: 0.1.1\n"
    (out / name).write_text(foreign)
    result = _export(project_dir, "--ossie-dir", "semantic")
    assert result.exit_code == 1
    assert f"{out / name} is not generated by dbt-s-layer" in result.output
    assert "dbt-s-layer owns sem__*.yaml in this directory." in result.output
    assert _on_disk(out) == {name: foreign}


def _rename_semantic_model(project_dir: Path, old: str, new: str) -> None:
    for name, models in (("semantic_manifest.json", "list"), ("manifest.json", "dict")):
        path = project_dir / "target" / name
        raw = json.loads(path.read_text())
        found = raw["semantic_models"]
        for model in found if models == "list" else found.values():
            if model["name"] == old:
                model["name"] = new
        path.write_text(json.dumps(raw))


def test_export_ossie_skips_the_views_generate_would_not_make(make_project: MakeProject) -> None:
    project_dir = make_project("core_databricks")
    # A metric view cannot join a table named `source`, so the views joining it are refused.
    _rename_semantic_model(project_dir, "stores", "source")
    out = project_dir / "target" / "ossie"
    out.mkdir()
    (out / "sem__orders.yaml").write_text(OURS)
    result = _export(project_dir)
    assert result.exit_code == 0, result.output
    for view in ("order_items", "orders"):
        assert (
            f"WARN ossie: skipped sem__{view}: semantic model 'source' cannot be joined in a "
            "metric view, where 'source' names the root table. Rename the semantic model."
            in result.output
        )
    assert set(_on_disk(out)) == {"sem__customers.yaml", "sem__source.yaml"}
    assert _on_disk(out) == _expected(project_dir, "databricks")
    views = render_semantic_views(load_project(project_dir), adapter="databricks").models
    assert {v.file_name for v in views} == {"sem__customers.sql", "sem__source.sql"}
    # DuckDB takes the name, so there every view gets its document.
    assert "sem__orders.yaml" in _expected(project_dir, "duckdb")


def test_export_ossie_adapter_and_directory(make_project: MakeProject) -> None:
    project_dir = make_project("core_duckdb")
    result = _export(project_dir, "--adapter", "snowflake", "--ossie-dir", "docs/ossie")
    assert result.exit_code == 0, result.output
    expected = _expected(project_dir, "snowflake")
    assert expected != _expected(project_dir, "duckdb")
    assert _on_disk(project_dir / "docs" / "ossie") == expected


def test_export_ossie_target_names_the_adapter(make_project: MakeProject) -> None:
    project_dir = make_project("core_duckdb")
    profiles = project_dir / "profiles" / "profiles.yml"
    profiles.write_text(
        profiles.read_text() + "    warehouse:\n      type: databricks\n      schema: marts\n"
    )
    result = _export(project_dir, "--profiles-dir", str(profiles.parent), "--target", "warehouse")
    assert result.exit_code == 0, result.output
    assert _on_disk(project_dir / "target" / "ossie") == _expected(project_dir, "databricks")


def test_export_ossie_without_an_adapter(make_project: MakeProject) -> None:
    project_dir = make_project("core_duckdb")
    manifest = project_dir / "target" / "manifest.json"
    raw = json.loads(manifest.read_text())
    del raw["metadata"]["adapter_type"]
    manifest.write_text(json.dumps(raw))
    result = _export(project_dir)
    assert result.exit_code == 1
    assert (
        "ERROR: manifest.json has no metadata.adapter_type, so the SQL dialect is unknown; "
        "pass --adapter or --target." in result.output
    )
    assert not (project_dir / "target" / "ossie").exists()
