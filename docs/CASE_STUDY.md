# Case study: an AI metadata catalog that a privacy team can trust

**Live demo:** https://ai-metadata-catalog.vercel.app · **Code:** this repository

## The problem

Before a company can protect personal data, it has to know where that data is.
In most teams that knowledge lives in people's heads: a column called `ref_no`
turns out to hold card numbers, a free-text `notes` field collects customer
emails, and nobody remembers which tables are safe to hand to an analyst.

Building a data catalog by hand means someone reads every column, writes a
description and decides how sensitive it is. It is slow, it goes stale, and it
is exactly the kind of judgement work where a language model helps, as long as
its mistakes can be caught. For a catalog, the costly mistake is marking
personal, financial or health data as safe.

So the goal was not "generate descriptions with an LLM". It was: **produce a
catalog a data protection officer can act on, measure how often it misses
sensitive data, and keep a human in control of the final answer.**

## What it does

1. **Ingest** a CSV, SQL DDL in any common dialect, or a live PostgreSQL or
   MySQL database (read-only).
2. **Profile** every column with pandas and pattern detectors (email, phone,
   Aadhaar, PAN, card numbers with a Luhn check, IP addresses).
3. **Classify, describe and verify** each table with a four-step model chain,
   with every output checked against a schema.
4. **Review:** a queue ordered by likely errors; a person approves or corrects
   each column, and corrections are reused as examples for similar columns.
5. **Use the catalog:** RAG chat over it, a SQL agent that cannot leak
   sensitive columns, a DPDP Act / GDPR exposure report, exports to dbt and
   OpenMetadata, and an MCP server so AI assistants can look columns up.

## Architecture

```
CSV / DDL / live DB ──► profiler + PII detectors ──► masked samples
                                                        │
                          ┌─────────────────────────────┘
                          ▼
        classify ──► describe ──► verify ──► repair     (one call per table per step,
            │                                            Pydantic-validated output)
            ▼
      rule floor: a confident detector can raise a level, never lower it
            │
            ▼
   catalog in MongoDB ──► review queue ──► corrections become few-shot examples
            │
            ├──► RAG chat (bge-small embeddings, Atlas Vector Search)
            ├──► SQL agent (tool calling + query guard, read-only)
            ├──► privacy report (rules, no LLM)
            ├──► dbt schema.yml / OpenMetadata export
            └──► MCP server (thin client of the HTTP API)
```

FastAPI on Render, React on Vercel, MongoDB Atlas, Groq-hosted open models
(`gpt-oss-120b`, with `gpt-oss-20b` for routing experiments).

## Decisions and what drove them

### Batching per table, because of a real rate limit
The first design called the model three or four times per column. On Groq's
free tier (10 requests a minute) a 10-column file took **83 seconds and still
had failed columns**. Running each step once per table, with retries that wait
as long as the provider asks, brought the same file to **about 29 seconds with
no failures**. When a batch does come back malformed, it is split in half and
retried down to single columns, so one bad reply no longer fails a whole table.

### No raw personal data goes to the model
The model sees the shape of a value, not the value: `Aaaa Aaaaaa` for a name,
`9999 9999 9999 9999` for a card. The evaluation below shows this costs
nothing measurable in accuracy and uses about 5% fewer tokens. It is the kind
of control a customer's security review asks about first.

### Rules where repeatability matters, models where judgement matters
Pattern detectors set a minimum sensitivity level the model cannot go below.
The privacy report uses no model at all: the same catalog always gives the
same report, every finding names its evidence, and it costs nothing to run.
Testing the rules on the evaluation tables caught real false matches
(`ip_address` read as a postal address, a 12-digit bank account number matching
the Aadhaar pattern), which led to the rule "the column name decides; value
patterns only count when the name says nothing".

### A guard, not a prompt, keeps the SQL agent safe
The agent writes SQL with a single tool. Before anything runs, a guard parses
the query with sqlglot and checks it against the catalog: exactly one
read-only `SELECT`, catalog tables only, no system functions, a capped
`LIMIT`, and High-sensitivity columns may only be counted. Hidden lookups such
as `COUNT(CASE WHEN email LIKE 'a%' ...)` are refused too. In testing the model
tried `substring(email ...)` to count email domains; the guard rejected it, the
model read the reason and explained the limit to the user instead.

### Live database access treated as a security boundary
Connectors run inside read-only transactions with a statement time limit,
sample a capped number of rows, never store the connection string, strip
passwords from error messages, and refuse private and cloud-metadata addresses
so the backend cannot be used to reach internal machines. An `INSERT` is
refused even for the database's root user.

### Humans stay in charge, and their decisions compound
The review queue puts likely errors first (failed verification, low model
confidence, detector disagreement, High columns). A correction keeps the
model's original answer for audit and is retrieved as an example the next
time a similar column is classified. Exports carry the same distinction:
OpenMetadata tags from a person are `Confirmed`, the model's are `Suggested`.

## Evaluation

66 labelled columns across 8 tables, with values in real formats and
deliberate traps (card numbers in `ref_no`, emails inside free-text notes).
Labels follow a written guide created before any results. The headline metric
is **High-sensitivity recall**: of the columns that truly are High, how many
were marked High.

| Configuration (golden set, `gpt-oss-120b`) | High recall | Tag accuracy | Level accuracy |
|---|---|---|---|
| Shipped: policy prompt, masked samples, rules on | **1.000** | 0.985 | 0.924 |
| Rules off | 1.000 | 0.985 | 0.939 |
| Raw samples, no masking | 1.000 | 0.985 | 0.939 |

What the numbers changed:

- **The first prompt missed health data.** It rated blood group, diagnosis and
  medication as Medium. Putting the written labelling policy into the prompt,
  with no column-specific rules, fixed it.
- **Masking was kept** because it costs nothing measurable.
- **The rule layer showed no measurable gain** on this set, because the model
  already agreed with every confident detector. It stays as a cheap safety net,
  and the write-up says so rather than claiming an improvement.
- **The golden numbers are optimistic**, because the prompt was revised after
  seeing golden-set errors. A separate 29-column held-out set from other
  domains (loans, telecom, students, shipments) gives the honest estimate.

**On unseen tables** (29 columns from loans, telecom, students and shipments),
the same configuration scored High recall 1.0 in one run and 0.909 in the
next. The difference is one column: `cibil_score`, a credit score, flips
between High and Medium. No pattern detector can catch a bare number, so this
is the kind of column the review queue exists for. Reporting a range from
repeated runs is more honest than quoting the better run.

**Routing** easy columns to the small model kept High recall at 1.0 on the
golden set with only 13.6% of columns escalated, using about 93% fewer
large-model tokens. Every extra error was in the safe direction (employee codes
rated PII/High), which costs reviewers time but never hides sensitive data.

**The review-loop evaluation found a bug.** Simulating stewards who had
corrected five golden-set columns, every held-out column received those
corrections as examples, though none was the same kind of column. The
embedding scored unrelated column descriptions at 0.72-0.80, above the 0.6
threshold, and the injected examples visibly changed answers (two date columns
copied a corrected `visit_date` and went up to Medium). Calibrating on pairs of
same-kind columns (0.83-0.90) and different-kind columns (0.72-0.78) moved the
threshold to 0.82; the rerun injected nothing. A first reading of that run
blamed the corrections for the `cibil_score` miss; the rerun, with no examples
at all, missed it too, which is how the run-to-run variation above was found.
Full tables are in [`eval/README.md`](../eval/README.md).

## Engineering practice

- 150+ backend tests that run offline with a fake model and embedder, plus live
  tests against real Postgres and MySQL in CI.
- GitHub Actions: backend tests, MCP server tests over the MCP protocol,
  frontend lint and build.
- `docker compose up` runs the whole stack with a local database, so testing
  never touches production.
- Per-user rate limits, a CORS allow-list, size limits on uploads and
  messages, and error responses that do not leak internals.
- Token and latency tracking on every model call, returned with each catalog.

## Limits, stated plainly

- Sign-in is optional, so guests still use a random per-browser workspace ID
  that works like a password for that workspace's catalogs; the MCP server
  only supports guest workspaces so far.
- The SQL agent runs on Postgres and MySQL; other engines would need their own dialect and dangerous-function list in the guard.
- The catalog sees a sample of rows, so suggested dbt tests are limited to ID
  columns that were complete and unique in the sample.
- The privacy report is triage, not legal advice.
- Free-tier hosting: the backend sleeps when idle, so the first request can
  take up to a minute.

## What I would do next

1. Repeat every evaluation several times and report mean and spread, and add a
   held-out table that shares column kinds with stored corrections, to measure
   the gain a correction gives when it does apply.
2. MCP access for signed-in accounts (personal access tokens).
3. Extend the SQL agent's guard to MySQL.
4. Scheduled re-scans of connected databases that flag new or changed columns
   for review.

## Three-minute demo

1. **Open the "Retail and payments" sample** (or upload your own CSV). It
   opens instantly because it was catalogued in advance; mention that only
   masked value shapes reach the model.
2. **Catalog:** filter to High. Show `ref_no` caught as Financial/High by the
   card-number detector despite its name.
3. **Review:** open the queue and correct `payments.ifsc_code` (the model says
   Public/Low; the policy says Financial/Medium), then show the "model
   originally said" note. The Aadhaar description says "14-digit" because the
   model counted the spaces in `9999 9999 9999`: a real error to fix live.
4. **Privacy report:** the linkage flag and the GDPR / DPDP guidance; download
   the Markdown.
5. **Ask your database** (Postgres): ask for customer emails and show it
   refusing and explaining why, then ask for customers per city and show the SQL and result.
6. **Export** to dbt and show the generated `schema.yml`.
