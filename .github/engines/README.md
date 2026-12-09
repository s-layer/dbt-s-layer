# dbt engines for the real-engine tests

The `engines` job in `quality.yml` installs these, one virtualenv per directory, and
runs the tests marked `engine` against them.

- `dbt-core/requirements.txt`: dbt Core with the duckdb and snowflake adapters.
- `dbt-databricks/requirements.txt`: dbt Core with dbt-databricks, in its own
  virtualenv because dbt-databricks pins an older dbt-core.
- `fusion.env`: the dbt Fusion release and the SHA-256 of its Linux x86_64 tarball.
- `dbt-oss/requirements.txt`: dbt-oss, the Apache-2.0 distribution of dbt v2 (the
  Fusion engine). dbt-core 2.0 installs it, so the Fusion-engine tests run on it too.

Dependabot bumps the requirement files (one grouped PR per directory, so a dbt-core
bump in one never moves the other), and the PR's CI runs the real engines on
the new versions. Dependabot leaves dbt-core in `dbt-databricks/` alone, since it
doesn't check dbt-databricks' cap: when a dbt-databricks bump needs a newer dbt-core,
its PR fails to install and the dbt-core pin there is moved by hand. The weekly workflow's `fusion` job watches the Fusion `stable`
channel and opens a PR that updates `fusion.env`.
