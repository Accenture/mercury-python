# Agent Instructions — mercury-python

## What This Project Is

The **Python member of the Mercury Composable polyglot initiative** (repurposed August
2026): a deliberately **lightweight wrapper of the engines' Event-over-HTTP protocol**, so
decoupled Python functions can be orchestrated by the Mercury Composable engines (Java, and
the official Rust port) from Event Script flows and MiniGraph knowledge graphs — with no
orchestration code in Python at all. It provides an Event API host (`POST /api/event`), a
thin `PostOffice` client, the standard event-envelope wire-format codec, and the engines'
minimalist utilities (config, logging, distributed-trace context). Orchestration stays in
the engines by design. The legacy pre-composable language pack lives in tagged releases
(v1.11.39–v2.5.0).

**Type:** Library — polyglot function host + client (PyPI package `mercury-composable`)
**Primary language:** Python (async-first; sync handlers run in a thread-pool executor)
**Framework / stack:** aiohttp host, MsgPack envelope codec — see continuity `## Stack & Tools`

> High-level only. The precise dependency list and current versions live in
> `memory/continuity.md` → `## Stack & Tools` (the live source of truth) — keep this
> section enduring and don't duplicate them here.

## Repository Structure

- `src/mercury_composable/` — the package: `server.py` (Event API host), `client.py`
  (`PostOffice`), `envelope.py` (wire-format codec), `registry.py` (`@preload`),
  `config.py` (`AppConfig`), `log.py`, `trace.py`, `exceptions.py` (`AppException`),
  `cli.py` (`mercury-serve`); `py.typed` ships type information.
- `tests/` — pytest suite; `tests/vectors/vectors.json` holds the **golden conformance
  vectors shared with the Java and Rust engines** (the wire-compatibility proof).
- `examples/demo-app/demo_app.py` — the minimal runnable function app (README and `resources/` beside it).
- `extensions/llm-helper/llm_helper.py` — the LLM helper (`llm.chat`, `llm.stream`, `llm.health` on the
  Anthropic SDK), graduated from `examples/` to an extension on 2026-11-02 (Eric).
- Root `README.md` — the consumer-facing guide (quick start, function contract,
  configuration, wire compatibility); the root `AGENTS.md` fork routes consumers there.

## How an engine calls a function here (the wiring)

Zero caller code: an engine application's declarative **`yaml.event.over.http` map** binds
a route name (e.g. `hello.python`) to this app's `POST /api/event` URL
(config-substituted per environment). Any Event Script task or MiniGraph `graph.task`
node naming that route then executes the Python function registered here with
`@preload(route=...)` exactly as if it were local, with trace context carried end to end.

## Two audiences, two paths

Root `AGENTS.md` forks readers: **contributors** follow `memory/PROTOCOL.md` (this memory
layer); **consumers** — developers writing polyglot functions against this package — start
at `README.md` and never load contributor memory.

## Conventions Observed

- **Engine consistency is the house style:** configuration keys (`application.name`,
  `rest.server.port`, `log.format`, `log.level`), `${ENV_VAR:default}` substitution,
  `-D` runtime overrides, `resources/` config layout, and the Java reference engine's log
  presentation are all mirrored deliberately — a polyglot installation must stay uniform.
- Intentional errors raise `AppException(status, message)` — the portable error contract
  on the wire; handlers are stateless.
- Contribution flow (CONTRIBUTING.md): standard GitHub flow, write tests, update
  `CHANGELOG.md` with each change.

## Tone & Style

- Be concise unless detail is explicitly requested.
- Prefer prose over bullet lists for explanations.
- When suggesting code changes, match the existing style and patterns in this repo.
- Always check `memory/continuity.md` for prior decisions before suggesting
  architectural changes.

## Core Rules

1. Never modify files outside the project scope without asking.
2. Follow the existing code style — do not reformat files unnecessarily.
3. When in doubt about a pattern or convention, ask rather than assume.
4. Record all significant decisions in the session log and continuity file.
5. If you see a TODO, open thread, or obvious issue, note it in continuity.md.
6. **Compartmentalize downstream secrets (standing instruction, Eric, 2026-09-30).** This
   repository and its siblings — `mercury`, `mercury-composable`, `mercury-python`,
   `mercury-nodejs`, `mercury-go` — are open source. Nothing that identifies a downstream
   adopter may enter them: **customer or company names and brands, project and repository
   names, people's names, and other project-identifiable data** (pilot lengths and dates,
   internal RFC/ticket ids, business-domain specifics, hostnames, cloud accounts). This
   covers code, tests, docs, commit messages, PR text, and above all `memory/` — session
   logs, `continuity.md`, `open-threads/`, archives, and any ADR/RFC entries. A downstream
   brand name is never recorded in session memory or in any open thread.
   - **Refer to it generically:** "a downstream adopter", "the field" (client production
     installations that consume Mercury releases through their own governed pipelines), "a
     field installation". Describe the *technical* need, not whose need it was or what
     business it serves; generalize a domain-specific example (e.g. "financial contracts",
     not the adopter's industry niche).
   - **Input documents from a downstream project** (feature requests, design drafts) may name
     their origin. Read them, but scrub before anything is copied into this repo: names,
     "prepared in <their repo>", their internal RFC numbers, adopter-specific use cases.
     Cite them in memory only as "a downstream design draft" — never by path or repo name.
   - **Scan before committing or opening a PR:** `git diff` (and staged memory) for any
     identifier from the source material. If something leaks, stop and tell Eric before
     pushing; history on `main` is append-only, so a leak cannot be quietly undone.
   - **The field's infrastructure cost and setup issues are out of scope too (Eric, 2026-10-16):**
     an API credit balance, cloud account setup, expired credentials, model access gating and
     similar matters are outside this open-source project's control and are escalated to the
     field admin. They are never logged here, in memory or in docs; a record says what the
     project did and learned, not what the field's infrastructure did.
   - Applies to every agent and every session, including lightweight logs. The rule's history
     lives in mercury-composable (`memory/instructions.md` Core Rule 6, fact
     `conv-compartment-downstream-secrets`).

## Testing

pytest ≥8 with pytest-asyncio (`asyncio_mode = auto`), `testpaths = ["tests"]`. Wire-format
changes must stay green against the shared golden vectors (`tests/vectors/vectors.json`) —
they are the cross-engine compatibility contract, not ordinary fixtures.

## CI / CD

Package quality gate is `.github/workflows/ci.yml`, on every pull request and on a push to
`main`: ruff, basedpyright and pytest on the supported Python floor and on the newest
Python release the package declares (Linux), a strict MkDocs build, and gh-pages on a push
to `main` once both pass. It installs the newest release of each dependency, so a
dependency's floor is not run there, and it does not build the package; nothing publishes
to PyPI from CI. The workflows of a pull request from a first-time contributor's fork wait
for a maintainer's approval. The agent-memory advisory CI floor
(`.github/workflows/agent-memory.yml`) checks the memory layer.

## Editing These Instructions

Only modify this file if the user explicitly asks to change the project
description, rules, or conventions. Treat it as stable configuration.
