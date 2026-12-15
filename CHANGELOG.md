# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- DuckDB semantic views write exact percentiles as `QUANTILE_DISC(expr, p)` and
  `QUANTILE_CONT(expr, p)` instead of `PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY expr)`.
  The `semantic_views` extension 0.22 (the build DuckDB 2.0.1 installs) reads `ORDER` and
  `BY` in that clause as the view's dimensions when it has ones so named, such as an
  `order` entity, so the view failed to create. DuckDB computes both forms with the same
  function, so the numbers do not change; `sem__*.sql` files with an exact percentile
  change on the next `generate`.

## [1.1.0] - 2026-12-11

### Added

- `dbt-s-layer export-ossie` writes each generated semantic view as an Apache Ossie 0.1.1
  document (`target/ossie/sem__<semantic model>.yaml` by default), with members' `s_layer`
  blocks and dbt labels carried the way s-layer-semantic-formats 0.3 writes them. What Ossie
  0.1.1 cannot hold (semi-additive metrics, approximate percentiles in ANSI SQL, private
  metrics) is left out or changed with a warning. Like `generate`, it only replaces or removes
  the files in its folder that carry its header line.

### Changed

- The README installs the `duckdb_semantic_views` dbt package at its release tag `v0.4.0`
  (its first release on DuckDB 2.0) instead of at a commit.
- DuckDB export SQL no longer quotes 11 words that DuckDB does not reserve, such as `user`,
  `grant` and `current_date`. Export models that use them as column names or aliases change
  on the next `generate`, and still return the same results.

### Fixed

- Snowflake semantic views quote a primary key, unique key or relationship column that is a
  reserved word (`order`, `group`), as they already did for table and member names. It was
  written bare, so Snowflake rejected the DDL.
- DuckDB export SQL quotes a column named `lambda`, which DuckDB reserves. The export list of
  DuckDB reserved words now matches DuckDB's own, and the semantic views read the same list.
- `generate` no longer refuses a semantic model whose `manifest.json` entry has no `ref()`
  expression. dbt-s-layer writes the `ref()` from the model node, so it never needed that expression.
- `dbt-s-layer doctor` and the pre-commit hook accept dbt v2 installed with
  `pip install dbt-oss`, the Apache-2.0 distribution (and what
  `pip install dbt-core` installs from dbt-core 2.0 on). Its `dbt --version` prints
  `dbt-oss 2.0.15`, which was rejected with "no supported dbt engine found".
- The README's DuckDB table said DuckDB 1.5.6 gets extension 0.13. The community repository
  now installs 0.14 there, and older builds can't be installed from it any more, so 0.14 is
  the oldest extension tested with dbt Core.

## [1.0.0] - 2026-12-06

The first release. It needs Python 3.11 or later and pins metricflow 0.213.0.

### Added

- `dbt-s-layer generate` writes a dbt model per `saved_query` export, with SQL rendered by
  MetricFlow, for every adapter MetricFlow supports. `{{ ref() }}` calls keep the models in
  the DAG.
- Snowflake semantic views (`sem__*.sql`, built by the `Snowflake-Labs/dbt_semantic_view`
  package) and Databricks metric views (`sem__*.sql`, built by dbt-databricks >= 1.12.0), one
  per semantic model.
- `dbt-s-layer check` fails when the committed models no longer match the semantic YAML.
- `dbt-s-layer doctor` checks the dbt engine, metricflow, a project's parse artifacts and the
  warehouse packages the generated models need.
- A pre-commit hook that re-parses the project and regenerates the models when a commit touches
  semantic YAML.
- `dbt-s-layer --version`.
- Both dbt Core (>= 1.7) and dbt Fusion parse artifacts are supported, and produce the same
  files. Dimension `meta` reads the same from either engine: a column's `config.meta` is merged
  into its dimension's, as dbt Core does, although Fusion leaves it out of
  `semantic_manifest.json`.
- `s_layer` blocks in a metric's, dimension's or entity's `config.meta` are validated against
  the S-LAYER vocabulary ([s-layer-semantic-formats](https://github.com/s-layer/semantic-formats));
  `generate` and `check` stop on an invalid block, naming each one.
- Snowflake semantic view members with an `s_layer` block get its synonyms as `WITH SYNONYMS`
  and the tags `S_LAYER_KIND`, `S_LAYER_LABEL` and `S_LAYER_SPEC`, which say what each member
  means. The README shows the `on-run-start` hooks that create the tags.
- Databricks metric view fields with an `s_layer` block get its `synonyms`, and the Unity
  Catalog column tags `S_LAYER_KIND` and `S_LAYER_SPEC`, set by a post-hook after every build.
- DuckDB semantic views (`sem__*.sql`, built by the `duckdb_semantic_views` package with the
  `semantic_views` extension: 0.13 or later on dbt Core, and the 0.11 that dbt Fusion's DuckDB
  loads), one per semantic model. Every column an expression
  reads is qualified with its table, so a column two joined tables share stays unambiguous.
  Members with an `s_layer` block get its synonyms as `WITH SYNONYMS` and, on extension 0.17
  or later, the tags `S_LAYER_KIND`, `S_LAYER_LABEL` and `S_LAYER_SPEC`. Each model checks
  the loaded extension's version when it runs; the `s_layer_duckdb_tags` var overrides that.

### Known limitations

- In a DuckDB view of more than one table, a member whose expression holds a lambda, a
  subquery or a list comprehension is left out, with a warning.
- dbt Core drops a new-spec semantic model on a versioned model, and the metrics declared with
  it. dbt-s-layer warns, naming both, and suggests parsing with Fusion.
- Cumulative and conversion metrics, metric filters, and some percentile kinds are left out of
  semantic and metric views (see the README).

[Unreleased]: https://github.com/s-layer/dbt-s-layer/compare/v1.1.0...develop
[1.1.0]: https://github.com/s-layer/dbt-s-layer/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/s-layer/dbt-s-layer/releases/tag/v1.0.0
