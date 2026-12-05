# db-health-mcp

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/MySQL-8-4479A1?logo=mysql&logoColor=white" alt="MySQL 8">
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 16">
  <img src="https://img.shields.io/badge/tests-60%20passing-brightgreen" alt="60 tests passing">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license">
  <img src="https://img.shields.io/badge/MCP-server-purple" alt="MCP server">
</p>

<p align="center"><b>Your database looks fine. Probably.</b></p>

**One call. One health report for your database.** An MCP server that lets
Claude, Cursor, or any MCP client run a real checkup on your **MySQL**
database — slow queries, missing indexes, fragmentation, dead-weight
indexes — and returns a single scored report with a concrete fix for every
finding. PostgreSQL is supported too.

> Ask your agent: **"What's wrong with my database?"** — and watch it run
> `health_report` instead of guessing.

<p align="center">
  <img src="docs/health-card.svg" alt="Health report card from a real run against MySQL 8.0.46: score 69/100, grade C; slow queries warning −7, missing indexes warning −7, table bloat high −15, unused indexes info −2" width="640">
</p>

## How it works

```mermaid
flowchart LR
    A["💬 You ask:<br/>'What's wrong with my database?'"] --> B["🤖 MCP client<br/>(Claude, Cursor, ...)"]
    B -->|health_report| C["🩺 db-health-mcp"]
    C -->|read-only SELECTs| D[("MySQL 8 / PostgreSQL 16<br/>performance_schema · sys · pg_stat")]
    C --> E["📋 Scored report<br/>0–100 + grade · findings by severity<br/>fix SQL for every finding"]
```

## The headline: `health_report`

Most database MCP servers hand the agent a bag of small tools and let it
improvise. `health_report` runs every check at once and folds the results
into one report:

- **Score 0–100 with a letter grade** (transparent heuristic: severity
  deductions, capped per category — see `src/db_health_mcp/report.py`)
- **Findings sorted by severity**, each with the numbers behind it
- **A suggested fix per finding**, as SQL text — e.g. the exact
  `CREATE INDEX` / `OPTIMIZE TABLE` / `DROP INDEX` statement. The server is
  read-only: it proposes fixes, it never executes them.
- **Low-noise by default**: a statement only counts as a slow-query finding
  when it averages >= 100 ms *and* has run at least 5 times, so one-off bulk
  loads, migrations and fast queries do not drag the score down. Identical
  statement texts are merged, and the server's own catalog queries are
  excluded.
- **Index suggestions name the column**: when statement statistics are
  available, the missing-index fix uses the column the workload actually
  filters or joins on (e.g. `CREATE INDEX ... (customer_id)`), with the
  other candidates and an example statement listed alongside.

### What you get back

`health_report` returns the structured findings (JSON) plus `report_text`,
a ready-to-show Markdown report. This is the unabridged `report_text` of a
real run against MySQL 8.0.46, seeded with
[`examples/seed_mysql.py`](examples/seed_mysql.py) (one planted problem
per check):

````markdown
# Database health report: 69/100 (grade C)

MySQL 8.0.46 · database `healthdemo` · 19.1 MB · 2 connections · largest table `healthdemo.logs` (13.1 MB)

**4 findings**: 1 high, 2 warning, 1 info.

| Check | Status | Findings | Points lost |
| --- | --- | ---: | ---: |
| Slow queries | 🟠 WARNING | 1 | −7 |
| Missing indexes | 🟠 WARNING | 1 | −7 |
| Table bloat / fragmentation | 🔴 HIGH | 1 | −15 |
| Unused indexes | 🔵 INFO | 1 | −2 |

## Findings

### 1. 🔴 HIGH · Table bloat / fragmentation: `healthdemo.logs`

75% of the table's allocated space is free (39.0 MB of 52.1 MB), left behind by deletes/updates.

**What to do:** OPTIMIZE TABLE rebuilds the table and returns the free space to the tablespace; it locks the table (or works online for InnoDB in most cases), so run it in a quiet window.

```sql
OPTIMIZE TABLE `healthdemo`.`logs`;
```

### 2. 🟠 WARNING · Slow queries: `` SELECT `SLEEP` (?) ``

Mean **150 ms** over 6 calls (902 ms in total, 1.0 rows per call).

```sql
SELECT `SLEEP` (?)
```

**What to do:** Run EXPLAIN ANALYZE on this query and look for full table scans (type: ALL) or bad row estimates.

### 3. 🟠 WARNING · Missing indexes: `healthdemo.orders`

Full table scans have read 4,000,000 rows from this ~48,868-row table (82 full passes). Captured statements filter or join on `customer_id` most often (80 calls), e.g. `SELECT COUNT ( * ) FROM orders WHERE customer_id = ?`

**What to do:** Index the column the hot statements filter on. Check with EXPLAIN that the index is picked up; if several columns are always filtered together, a composite index may fit better (other candidates: none).

```sql
CREATE INDEX idx_orders_customer_id ON `healthdemo`.`orders` (`customer_id`);
```

### 4. 🔵 INFO · Unused indexes: `idx_orders_note_unused` on `healthdemo.orders`

Index has never been used since the server started (per sys.schema_unused_indexes), but still costs write overhead on every insert/update.

**What to do:** Candidate for removal. Confirm the server has been up long enough for statistics to be meaningful, then drop it during a quiet window.

```sql
DROP INDEX `idx_orders_note_unused` ON `healthdemo`.`orders`;
```

---

_Score: start at 100; each finding costs 15 (high), 7 (warning) or 2 (info) points, capped at 30 per check. Suggested fixes are never executed._
````

The card at the top of this page is the same run, rendered by the server
itself. To get one, pass `card_path` (a path ending in `.svg`) to
`health_report`, or use the command line:

```bash
db-health-mcp report --url mysql://user:pass@localhost:3306/mydb \
    --card health-card.svg          # also: -o report.md, --json report.json
```

Each bar shows the points that check costs, out of the 30-point cap per
check. Without arguments `db-health-mcp` runs the MCP server, as MCP clients
expect.

Verified end to end against live **MySQL 8.0.46** and **PostgreSQL 16.16**
(all six tools, both engines; reproduce with the scripts in
[`examples/`](examples/)), plus 60 unit tests with mocked rows.

## Individual check tools

For follow-up questions, each check is also a tool of its own:

| Tool | MySQL source | PostgreSQL source |
| --- | --- | --- |
| `db_overview` | version, size, connections, largest tables | same |
| `slow_queries` | `performance_schema` statement digests | `pg_stat_statements` |
| `missing_indexes` | `sys.schema_tables_with_full_table_scans` | sequential-scan stats |
| `table_bloat` | InnoDB fragmentation (`information_schema.data_free`) | dead-tuple ratio |
| `index_usage` | `sys.schema_unused_indexes` | `pg_stat_user_indexes` |

The engine is picked automatically from the connection-string scheme
(`mysql://` vs `postgresql://`), and every tool accepts an optional
`database_url` argument, so one server instance can check several
databases.

**Read-only by design.** Sessions are opened read-only
(`SET SESSION TRANSACTION READ ONLY` / `default_transaction_read_only=on`)
with a statement timeout, and every query is a `SELECT` against
catalog/statistics views. The server cannot modify your database.

## Quick start

```bash
pip install db-health-mcp   # or: pip install -e . from a clone
```

### Claude Code

```bash
claude mcp add db-health \
  -e DATABASE_URL=mysql://user:pass@localhost:3306/mydb \
  -- db-health-mcp
```

### Cursor / other MCP clients

```json
{
  "mcpServers": {
    "db-health": {
      "command": "db-health-mcp",
      "env": {
        "DATABASE_URL": "mysql://user:pass@localhost:3306/mydb"
      }
    }
  }
}
```

PostgreSQL works the same way with a `postgresql://` URL.

Then just ask:

- "What's wrong with my database?"
- "Give my database a health check and list the fixes in priority order."
- "Which tables are missing indexes?"
- "Are there any indexes I can safely drop?"

## Notes

- MySQL checks need MySQL 8 with `performance_schema` and the `sys` schema
  enabled (both are defaults). If statement digests are unavailable,
  `slow_queries` tells you how to enable them instead of failing; the other
  checks still run.
- PostgreSQL `slow_queries` needs the `pg_stat_statements` extension; same
  deal — you get enable instructions, not an error.
- The `slow_queries` tool lists the slowest statements whatever their call
  count (`min_calls` defaults to 1); `health_report` applies the stricter
  filter described above before scoring.
- Index-column inference is a text heuristic over the captured statements,
  validated against the table's real columns. It never invents a column,
  but check the suggestion with `EXPLAIN` before creating the index.
- Statistics accumulate over time (MySQL: since server start; PostgreSQL:
  since the last stats reset) — on a freshly restarted database the
  scan/index findings need some real traffic before they mean much.
- Use a least-privilege, read-only database user for extra safety.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                      # unit tests (mocked rows, no live DB needed)
python scripts/selftest.py  # MCP handshake + tool list + error paths
```

## Roadmap

- [ ] MariaDB compatibility pass (the `sys` schema and `max_execution_time` differ slightly)
- [ ] SQLite quick-check for local dev databases
- [ ] `explain_query` tool: run `EXPLAIN` on a query and interpret the plan
- [ ] Lock contention and long-running transaction checks
- [ ] Replication lag check
- [ ] A sibling project: cloud capacity/quota checks for AWS/GCP

## License

MIT
