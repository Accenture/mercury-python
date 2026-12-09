# Vision — mercury-python

> The north star: the target future state of this package. **Ratified by the maintainer
> (Eric) on 2026-08-22**, drafted with Claude Code from the ratified polyglot-initiative
> design (D0–D8 plus the same-day scope refinements: minimalist utilities, `resources/` +
> `-D` config parity). **Versioning amended 2026-11-03 (Eric):** the pack catches up with the
> Java engine when functionality crosses from the engine to the language packs, and carries the Java
> release number it caught up to. **Subprocesses allowed for stdio MCP 2026-11-03 (Eric).**
> **Wording refreshed 2026-11-13 (Eric):** the legacy language pack lives in tagged releases.
> **Current-state line refreshed 2026-11-16:** v4.12.30 published.
> **REST automation added 2026-11-24 (Eric):** the pack becomes a full-service application
> development server - the engines' `rest.yaml` edge in front of its functions - for the field's
> utility apps, inspired by the AI SDLC work where utility functions run in the language packs
> (RFC-0018 in mercury-composable); the scope fence is unchanged.
> **Current-state line refreshed 2026-12-07:** v4.12.31 published.
> Treated as `core` (never decays) but re-confirmed on the
> invariant-verification cadence — a vision can go stale. The **Blueprint** (Open Threads
> tagged `(blueprint)` in `continuity.md`) tracks the gap from Current State to here;
> Designs and Implementations trace back to this `id`. See `DECAY.md` §12.
>
> <!-- id: vision-mercury-python | created: 2026-08-22 | last_used: 2026-08-22 | uses: 1 | tier: core -->

## Elevator statement

The **Python doorway into Mercury Composable**: a lightweight Event-over-HTTP wrapper
that lets developers write functions in the language that genuinely earns its place, and
— with REST automation — a full-service application development server, so a utility app
in Python is built and deployed as an engine application is, while the engines own all
orchestration.

## Current-state context

The Python member of the Mercury Composable polyglot initiative (August 2026): an Event
API host (`POST /api/event`), a thin `PostOffice` client, the standard event-envelope
codec (verified against the engines' shared golden vectors), the primitive in-process
event bus (route mailboxes + workers — dispatch, not orchestration), and engine-consistent
minimalist utilities. **v4.12.31 is on PyPI** (`pip install mercury-composable`, published
2026-12-01; the first public package was v4.12.1, 2026-09-01); the 4.12.x line carries the
`llm.chat` / `llm.stream` AI nodes, the pack's half of the engines' agent work (the loop contract,
the Bedrock backend, the MCP binding, the transcript audit store, the built-in agent tools,
ask-a-person with the agent-question app, a single call's attachments and audit, and REST
automation) and a constrained sdist. Tests green including the golden vectors; cross-wrapper
interop proven at the v4.12.0 progressive-rendering milestone. The legacy language pack
lives in tagged releases (v1.11.39–v2.5.0).

**Type:** Python library — polyglot function host + client

## What it should become

- The **reference-quality wrapper** of the engines' documented wire format and
  `/api/event` contract — already on PyPI, compatible by **protocol** ("implements the
  standard wire format") and numbered by the **Java release it caught up to**. The Java engine
  is the reference implementation. The pack catches up with it when functionality crosses from
  the engine to the language packs (telemetry, AI SDLC), so its number may trail Java further
  than the Rust port's, which catches up closely after each Java release (Eric, 2026-11-03).
- The **rapid-prototyping path**: `pip install mercury-composable` plus the
  `mercury-serve` one-liner; heavy libraries (pandas, ML) load once in a long-lived
  service.
- A **full-service application development server for utility apps (Eric, 2026-11-24):**
  the engines' REST automation in the pack — `rest.yaml` is the router, mapping a URL and
  its methods to a function with CORS, header transforms, an authentication function, a
  timeout, tracing and static content, in the engines' grammar and never a dialect of it —
  so the field's Python utility scripts become applications designed, configured and
  deployed in one consistent manner with the engines' applications, beside the AI SDLC's
  utility functions that already run here. Ingress, not orchestration: a `flow` binding is
  refused by name (RFC-0018 in mercury-composable).
- **Bidirectional and invisible in the architecture**: functions addressed from Event
  Script flows and MiniGraph tasks as if local (declarative map, zero caller code); the
  thin client calls engine or peer functions over the same protocol.
- An **engine-consistent developer experience**: the vocabulary mirror (`@preload`,
  `AppException`, `instances`) and the minimalist utilities (config, logging, telemetry —
  `resources/`, `${ENV:default}`, `-D` parity) so knowledge transfers across languages and
  nobody invents a second way to do foundational things.

## For whom

Developers on Mercury Composable systems who want Python for specific functions — data,
ML, rapid prototyping — without leaving the composable architecture; and the engine
teams, who gain polyglot reach with zero engine coupling.

## Success criteria

- A function written here runs from an Event Script flow or MiniGraph task **unchanged**,
  addressed as if local.
- Wire compatibility is **continuously proven**: shared golden vectors green, plus the
  live interop gate against both engines on every release.
- The dev loop stays one-liner simple; cross-language trace continuity gives one log
  aggregation.
- A `rest.yaml` written for an engine loads in the pack unchanged (a flow binding apart),
  and a utility app ships as REST endpoints, functions and a web bundle with no web
  framework of its own.

## Non-goals (what it must never become)

- **Never a composable foundation or full SDK** — no flows, no graphs, no persistence (in
  the package: the LLM helper's configurable transcript store is that application's,
  2026-11-03), no pub/sub broadcast, no orchestration. Those live in the engines (the
  ratified scope fence). This is **not** a ban on an in-process dispatch bus, nor on the
  HTTP edge: REST automation is ingress configuration in front of the pack's functions
  (2026-11-24), never a flow or a graph — a `flow` binding is refused by name.
- **The primitive in-process event bus is in scope** (ratified 2026-08-23, implemented):
  the single dispatch pipeline — one FIFO mailbox per route, `instances` worker tasks,
  `deliver` (RPC) and `publish` (drop-n-forget) only. HTTP and local `PostOffice` are thin
  ingress over it. Non-goals *of the bus*: no spill tier, no queue cap (back-pressure
  belongs to engine flows/graphs), not an application API (apps use `@preload` and
  `PostOffice` only).
- **Never subprocess or embedded-interpreter execution of a function** (Option A shelved;
  helper-style embedding explicitly not planned): a function runs in the pack's own process.
  **A subprocess is allowed for stdio MCP (Eric, 2026-11-03):** the pack may run an MCP server
  as its child process and talk to it over stdio. That is the reason the MCP client work moved
  from the engines to the packs (RFC-0011): no engine runs a child process.
- **Never released on the engine's cadence for its own sake**: a Java release with nothing that
  crosses to the language packs needs no pack release, and the pack never runs a version
  sequence of its own (amended 2026-11-03, Eric).
- **Not a license to scatter one application across processes** — polyglot where the
  language earns its place (the `kafka-mesh-opt-in` caution).

## Mental model

> Functions in your language; orchestration in the engines — one wire format and one
> `rest.yaml` grammar keep everyone honest.
