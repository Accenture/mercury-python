# Continuity — mercury-python

> Shared ground truth for project state across all agents and sessions.
> Update at the end of every session. Never delete — only archive (see `REVIEW.md`).
>
> Each fact carries a metadata footer in an HTML comment, maintained by the review
> ritual — invisible when rendered, read/written by agents:
> `<!-- id: kebab-id | created: YYYY-MM-DD | last_used: YYYY-MM-DD | uses: N | tier: active -->`
> See `.agent/schema.md` for the fields and `memory/decay-policy.md` for the windows.

---

## Project State

- **project:** mercury-python (PyPI: `mercury-composable`)
- **status:** **v4.12.33 PUBLISHED to PyPI 2026-12-11 and VERIFIED** (PR #113 merge `2f523a2`, the tag `v4.12.33` on the merge
  commit, the GitHub release 04:51:45Z, every check green on the pull request; the wheel uploaded 05:06:58Z and the sdist
  05:06:59Z, `mercury-composable` 4.12.33 the latest; both files' SHA-256 equal the built files'; the wheel's 26
  `src/mercury_composable` files identical to the tag's 26 and the sdist's 139 files to the tag's, `PKG-INFO` generated;
  `Requires-Python >=3.11`, the license shipped as `LICENSE`). The 4.12.33 line carries the pack's half of the engines'
  4.12.33, the pack having stayed at 4.12.31 through the engines' 4.12.32: the log rules of ADR-0040 with the elective
  `extensions/log-masking`, the trace of a function that answers for itself, `headers` for an entry of `ask.graphs`, a
  health check for each of the LLM helper's two stores; the log rules and the filter driven live from both engines on
  2026-12-06, the rest merged after that drive and not driven from an engine ([[release-4-12-33]]) — the
  Python member of the Mercury Composable polyglot initiative: a lightweight Event-over-HTTP function host + thin client,
  repurposed August 2026 (legacy language pack in tagged releases v1.11.39–v2.5.0).
- **last_enabled:** 2026-08-22
- **last_review:** 2026-12-07 | through 2026-12-07-181553.md (on the maintainer's word, with the cadence counter at
  13 of 10 and continuity at 619 lines of 600. Archived 1 faded fact, `examples-one-folder-per-app` (21). Kept 2
  as declaration gaps and re-affirmed them: [[platform-on-shutdown-hook]] (28; the move of the device stream onto
  `rest.yaml`, 2026-11-25-030239, kept the hook that ends it) and [[llm-helper-app]] (20, and 21 with the review's
  own log; the loose-ends round of 2026-11-30 changed the helper's readers inside its contract and its shared
  vector file). Swept 3 completed threads (bp-publish-interop-gate 22, bp-question-record-and-ui 28,
  close-stalled-threads-20261125 22) → 2026-Q4. [[agent-question-app]] condensed to its present shape; two open
  threads brought up to date, and [[bp-agent-tools-python]] has every step shipped and waits for the
  maintainer's word to close. Invariants not due (12 of 40); stalled none; contradictions none. Live facts
  38 → 34; continuity 619 → 588 lines. Smoke test not run.)
  Prior: 2026-11-25 | through 2026-11-25-034258.md (cadence: 1 superseded and 1 faded fact archived, 1 thread
  swept, the invariant gate `reverify-invariants-20261125` raised and walked the same day).
  Earlier reviews, each through the named log and summarized in the session log that follows it:
  2026-11-25-001547 (the stalled-thread gate raised and closed the same day), 2026-11-19-060911,
  2026-11-13-030139, 2026-11-03-010131 (the first invariant gate raised), 2026-09-23-004552, 2026-09-05-211409.
- **last_invariant_check:** 2026-11-25 | 2026-11-25-042423.md (COMPLETE - the second re-verify, prompted by the review 2026-11-25-034612
  after 44 sessions; Eric confirmed all four invariants and the Vision, walked with the REST automation edge in mind; no wording
  changed, core stays 4; the next is due 40 sessions after this one)
  Prior: 2026-11-03 | 2026-11-03-012600.md (COMPLETE - the first re-verify; Eric confirmed all four invariants and
  the Vision as walked in 2026-11-03-012056, two wordings refreshed, core stays 4; the next is due 40 sessions after this one)
- **repo:** ~/sandbox/mercury-python (origin: github.com/Accenture/mercury-python)

## Stack & Tools

> Canonical live home for the current stack — language version, dependencies, tool
> versions. `instructions.md` keeps only a high-level descriptor and points here.

- Python >= 3.11 (the floor since 2026-11-25: 3.10 reached end of life on 2026-10-01, Eric's direction from the
  developer guide's schedule; CI tests the floor and the newest release, 3.14); build backend hatchling, the wheel
  from `src/mercury_composable`. Runtime deps: `aiohttp` >=3.10,<4 (Event API host), `msgpack` >=1,<2 (envelope codec),
  `PyYAML` >=6,<7 (config); dev: `pytest` >=8 + `pytest-asyncio` >=0.23 (`asyncio_mode=auto`), `ruff` >=0.9, and
  the helper's backends for its tests (`anthropic[bedrock]`, `redis`, `fakeredis[lua]` >=2.41, the first that works over redis-py 8.2.1);
  optional extras, all for the LLM helper (`extensions/llm-helper`; the package itself stays SDK-free): `llm` = `anthropic`
  >=1,<2 (`pip install 'mercury-composable[llm]'`; `google-genai` was removed 2026-10-01 with the Gemini provider, PR #38),
  `bedrock` = `anthropic[bedrock]` >=1,<2 (the AWS Bedrock backend, PR #43), `redis` = `redis` >=8,<9 (since 2026-12-18; >=5,<9 before; the transcript
  store, PR #47), `postgres` = `psycopg[binary,pool]` >=3.2,<4 (the transcript audit store, 2026-11-17), and for the
  built-in agent tools (`extensions/agent-tools`): `graph` = `neo4j` >=6,<7 (the knowledge-graph tools over Bolt) and
  `documents` = `pypdf` >=6,<7 + `python-docx` >=1.1,<2 (`file.extract`), both 2026-11-17, and for the ask-a-person
  main flow (`extensions/ask-person`): `ask` = `PyJWT[crypto]` >=2.9,<3 (the reply page's `oauth2` mode), 2026-11-19
  **The license file is `LICENSE` at the project root (renamed from `LICENSE.txt` by the maintainer on 2026-12-01, the
  name the family's other repositories use; #94, merge `d1d01ff`).** `pyproject.toml` names it in `license-files` and
  in the sdist's `only-include`. Hatchling does not fail when either names a file that does not exist: with the file
  renamed and the manifest unchanged it built both distributions without the license text and without a
  `License-File` line, and CI does not build the package. `tests/test_packaging.py` holds the manifest to files that
  exist. **How to apply:** a file the manifest names is renamed together with the manifest; `uv build --offline`
  builds from the local cache when nothing may be downloaded, and the distributions are read for what they carry.
  <!-- id: stack-deps-aiohttp-msgpack | created: 2026-08-22 | last_used: 2026-12-18 | uses: 14 | tier: active | origin: 2026-08-22-171555 -->

## Architectural Invariants

> Hard constraints that must never change. These never decay (treated as `core`).

- **Wrapper only — no orchestration.** This package intentionally contains no flows, no
  graphs, no persistence and no pub/sub broadcast; orchestration lives in the Mercury
  engines. It provides functions, the primitive in-process event bus (route mailboxes +
  workers — dispatch, not orchestration; ratified 2026-08-23), and minimalist foundation
  utilities (README "Scope", amended with the bus). The LLM helper (`extensions/llm-helper/`) is an
  application on the package, not part of it, so its configurable transcript store leaves the
  package persistence-free (re-verified 2026-11-03).
  <!-- id: scope-wrapper-no-orchestration | created: 2026-08-22 | last_used: 2026-08-22 | uses: 1 | tier: core | origin: 2026-08-22-171555 -->
- **Standard wire format, proven by shared vectors.** The codec implements the standard
  event-envelope wire format, verified against the golden conformance vectors shared with
  the Java and Rust engines (`tests/vectors/vectors.json`); the classic compact format is
  detected and rejected with a teaching error.
  <!-- id: wire-standard-golden-vectors | created: 2026-08-22 | last_used: 2026-08-22 | uses: 1 | tier: core | origin: 2026-08-22-171555 -->
- **Engine-consistent conventions.** Config keys, `${ENV_VAR:default}` substitution, `-D`
  runtime overrides, `resources/` layout, and the reference log presentation mirror the
  engines so a polyglot installation stays uniform — divergence here is a bug, not a style
  choice. Event API semantics mirror EventApiService (x-ttl bound, x-async 202
  drop-n-forget, reserved-header hygiene, engine-identical error messages).
  <!-- id: engine-consistent-conventions | created: 2026-08-22 | last_used: 2026-08-22 | uses: 1 | tier: core | origin: 2026-08-22-171555 -->
- **Functions are stateless.** Anything a handler must keep belongs to the caller's flow
  model or state machine; intentional errors travel as `AppException(status, message)` —
  the portable error contract. **The LLM helper's `llm.chat` is configurable by design (Eric,
  2026-11-03):** a stateless chat, or, with `tools`, one turn of a multi-turn tool-use loop whose
  transcript lives in the configured transcript store (`llm.transcript.store`: `memory` for one
  process, `redis` shared by replicas; RFC-0011). That store is part of the function's configured
  contract, not an exception to this rule.
  <!-- id: stateless-functions-contract | created: 2026-08-22 | last_used: 2026-08-22 | uses: 1 | tier: core | origin: 2026-08-22-171555 -->

## Key Decisions

- **The OpenTelemetry forwarder is a zero-dependency port of the Rust engine's hand-written OTLP encoder, attached
  at the engines' extension route (Eric, 2026-09-22).** `mercury_composable.otel`: with `otel.forwarding=true` the
  bus hands every emitted trace dataset to `distributed.trace.forwarder` — delivered WITHOUT a trace, so the
  forwarder's own execution emits none (the engines' zero-tracing forwarder without a new flag) — and the built-in
  forwarder (private, two workers; an application's own function on the route wins) maps it to one span with the
  host's exact W3C ids and exports it over OTLP/HTTP protobuf, retrying transport failures and 408/429/502/503/504
  on the SDK backoff and re-reading the credential headers per export. Same `otel.*` keys as Java/Rust; deltas:
  `otel.exporter.otlp.connect.timeout` is honoured, scope `mercury-composable-python`. Rejected: the OTel SDKs as an
  optional extra (~ten packages against this package's three dependencies; Dynatrace takes protobuf only, so JSON
  was never an option). Shipped: PR #33, merge `697f5df4` (2026-09-22); Node twin next.
  **Kind rule since 2026-09-22 (PR #36 MERGED, `cbf1f7f6`):** SERVER iff the record's `service` is `http.request` — an
  engine edge's round-trip record — and every function execution is INTERNAL; a record's `from` no longer decides the kind
  (the engines' connected-span-tree fix, mercury-composable/mercury `fix/connected-edge-spans`).
  <!-- id: otel-forwarder-python | created: 2026-09-22 | last_used: 2026-12-06 | uses: 7 | tier: archive-candidate | origin: 2026-09-22-164128 -->

- **The LLM helper is a dedicated function host on the Anthropic SDK: the engines stay LLM-free, the AI node is a bounded
  function, and one contract is proven by a vector file shared with the Node pack (Eric's rulings, 2026-10-01; PR #38, merge
  `c6cda5ab`).** `examples/llm-helper/llm_helper.py` serves `llm.chat` (one answer, optional JSON-schema structured output
  returned as `data`), `llm.stream` (the model's token batches over the multi-shot reply contract) and `llm.health` (a credential
  check, no network traffic). Claude only: the Gemini provider and `google-genai` are gone (the contract stays provider-neutral
  through `params.provider`, which accepts only `anthropic`). Default model `claude-opus-5-5` (`llm.model`), server-side refusal
  fallbacks on (`llm.fallbacks=off`), and a `Backend` seam (`get_backend()`) for the planned AWS Bedrock route
  (`llm-helper-bedrock-iam`). **The contract:** a `params` allowlist (`provider`, `model`, `max_tokens`, `timeout_ms`, `effort`,
  `stop_sequences`; anything else is a 400 and no sampling parameter is forwarded), a schema on `llm.stream` is a 400, **a reply
  that carries nothing usable is a 422 and never an empty success**, and every failure is an `AppException` whose message the
  Node twin repeats. **Progressive rendering is never buffered** (Eric's requirement): each batch leaves as its own segment the
  moment it arrives, a test pins it (the fake model refuses batch k until the caller holds batches 0..k-1), and the certified
  drives showed the helper and both engines add nothing (batches equal frames, 4-10 ms offset). The cadence a viewer sees is the
  API's and depends on the model (Haiku 4.5 about 25 ms continuous, Sonnet 5.5 about 350 ms bursts, Opus 5.5 about 600 ms
  bursts). **Opus 5.5 thinks first and thinking tokens count against `max_tokens`:** a few hundred can end with no text (the
  422), so the engines' demos ask for 2000, the helper's default is 16000, and Haiku (`llm.model: claude-haiku-4-5`) is the
  documented choice for smooth rendering; the default STAYS Opus (Eric, 2026-10-01). **Proof:** `tests/vectors/llm-helper-vectors.json`
  (byte-identical in mercury-nodejs, 63 cases against SDK fakes) plus `tests/test_llm_helper.py` (86 tests), and a live
  certification through the Java and Rust engines (`docs/test-reports/llm-helper-certification.md`: 124 model calls, every batch
  its own frame, every trace one tree). No prompt or completion text reaches a log; usage rides the trace record.
  **Extended 2026-10-14 (the AI SDLC epic's first sprint, Eric's direction; PR #43 merged `c25ba35`, the Node twin mercury-nodejs #111 merged `def1e3a`, both 2026-10-14):**
  `llm.backend: 'bedrock'` reaches the same models through the SDK's `AsyncAnthropicBedrockMantle` - the AWS credential chain through
  IAM, or a Bedrock API key in `AWS_BEARER_TOKEN_BEDROCK`; the region from `llm.aws.region` or `AWS_REGION` (none: `503 AWS region
  missing`); a bare model id prefixed `anthropic.`, an id already spelled for Bedrock kept; no server-side fallbacks (Bedrock offers
  none); an empty credential chain `503 AWS credential missing` by name; `llm.health` reporting `region`. `backend_for(name, client)`
  holds a route's shape, and the vector harness installs its fake under the backend a case names (66 cases). The `bedrock` extra adds
  boto3. **Driven live 2026-10-14 (PR #44 merge `03c5f57`, the Node twin mercury-nodejs #112 merge `0ece23f`, both MERGED 2026-10-14):** negative controls first, then chat, a structured
  verdict and a progressive stream on Haiku 4.5, and the Java engine's shipped triage graph and streaming relay in front of the
  helper - all through IAM, no vendor key. What the drive taught: Bedrock has TWO SURFACES an account may be enabled for separately,
  so `llm.aws.api` selects `mantle` (the default, the Anthropic-shaped endpoint, the `anthropic.` prefix) or `runtime` (the classic
  one, every model id sent as written - an inference profile id as the account lists it); model access is a one-time use case plus a
  per-model agreement (`CreateFoundationModelAgreement`), and a model generation can be gated at the account on top;
  `GetFoundationModelAvailability` tells the four gates apart; the SDK's
  empty-chain error reads `Could not resolve AWS credentials from session` (mapped by its words); Bedrock sends no `request-id`.
  Closed [[llm-helper-bedrock-iam]].
  **Extended 2026-11-02 (RFC-0011 build plan step 1; MERGED 2026-11-03, #46 merge `13cf394` and #47 merge `8f9ae34`):**
  the helper graduates to `extensions/llm-helper/` (Eric), and a request with `tools` is one turn of the engines' agent loop: the transcript stays
  in the helper's store (`llm.transcript.store`: `memory` or `redis`), the loop holds `conversation` and `turn`, a stale or
  ended turn is a 409, the model is pinned at the first turn and no server-side fallback is sent; a second shared vector
  file, `llm-loop-vectors.json`, pins it ([[llm-chat-loop-contract]]).
  <!-- id: llm-helper-app | created: 2026-10-01 | last_used: 2026-12-18 | uses: 16 | tier: active | origin: 2026-10-02-001146 -->

- **A traced call into the pack leaves the records a Java or Rust callee leaves, so a span lineage is continuous from an
  engine into the pack (2026-11-14; Eric's criterion: for OpenTelemetry to be certified, the span lineage ought to be
  continuous end to end).** The live drive of the engines' agent loop through both packs found the pack legs absent from the
  trace: the calling engine's `async.http.request` leg is in `skip.rpc.tracing` by default, and the host suppressed the
  worker-side record of every RPC-served execution with no callee-side record to replace it, so `llm.chat` and
  `diagram.render.mcp` showed only as time inside the engine's `llm.run` and `diagram.render`. Now `server.py` records, for a
  traced call at `/api/event`, `http.request` (`POST /api/event`, the edge's round trip; parent the caller's span from the
  envelope, else the `traceparent` header; the backend's SERVER span), `event.api.service` (the ingress; parent the edge)
  and, for an RPC, the function's round-trip record (parent the service; the responder's span from the reply, `exec_time`
  and `round_trip`); the relayed envelope carries the service's span, so a drop-n-forget or streaming function parents onto
  it; a refusal or a timeout leaves the edge record with its status; an untraced call records nothing. `bus.py` puts the
  execution's span on the reply (`WorkerHandler` parity) and `client.py` records a local RPC round trip as `InboxBase` does;
  the worker-side record of an RPC-served execution stays suppressed. Re-driven the same day on the `diagram-assistant`
  graph: 20 records per run, every parent owned by a record, in both packs (the engines'
  `docs/test-reports/agent-loop-trace-lineage.md`). PR #53 MERGED 2026-11-14 (merge `7d75573`); the Node twin is
  mercury-nodejs #120. **How to apply:** the rule is who emits a
  record, never whether one exists - every traced execution leaves exactly one; before changing a host or client path, ask
  which side records it in the Java engine and mirror that side; a lineage check parses every record of the trace from every
  process and verifies each parent is a span some record owns.
  **Extended 2026-12-05 (the twin of the engines' fix for their HTTP client, mercury-composable #715 and #716):**
  a function that answers for itself is recorded by the same rule. `stamp_answer` in `bus.py`, called by
  `registry.send_event`, gives an interceptor's answer - an unmarked envelope sent from inside the execution to the
  request's reply address - the execution's span, annotations and elapsed time, and the sender and the trace where it
  has none; the host writes the function's round trip for an interceptor called with the `rpc` tag; a caller's record
  holds its annotations under `annotations` (`notes` in 4.12.30 and 4.12.31). A new reply path goes through
  `send_event`, never around it. #98, merge `df90f71`, MERGED 2026-12-05; the Node twin is mercury-nodejs #158.
  **An answer carries the annotations of its execution and no others (the maintainer, 2026-12-05: the packs follow
  the Java reference implementation):** the worker and `stamp_answer` set an answer's annotations from the
  execution, as the Java engine's `WorkerHandler` does; this pack had merged them, and the Node pack the other way
  round. A returned envelope transports its body, its headers and its status. An execution without a trace
  answers with its annotations too, as the Java worker attaches them; a test pins it. #99, merge `c79d0a5`,
  MERGED 2026-12-05; the Node twin is mercury-nodejs #159.
  <!-- id: trace-records-engine-parity | created: 2026-11-14 | last_used: 2026-12-06 | uses: 6 | tier: archive-candidate | origin: 2026-11-14-115310 -->

- **The transcript audit store: every model turn recorded by a composable function behind a local event, off the
  turn's path, into PostgreSQL beside the working store (RFC-0012 in mercury-composable, Eric's rulings of 2026-11-17;
  built here as PR #59, MERGED 2026-11-17, merge `a2f53dfe3`).** `llm.transcript.audit: postgres` registers `transcript.audit` at boot - private, ONE
  instance, so its mailbox orders a conversation's writes and its check without a lock. The working record is version
  2: beside the messages it carries each turn's facts (trace id and path, correlation id, UTC bounds, status, stop
  reason, request id, usage, `messages: [first request message, response]`), the first turn's system prompt, catalog,
  correlation id and the loop's `x-graph-id` and `x-node`, and the closing `retention`, all saved inside the
  compare-and-set. After a compare-and-set accepted turn N, `llm.chat` sends `{conversation, turn: N}` through a local
  `PostOffice().send`; a closing turn adds `{conversation, check: true}` behind it and the record waits with
  `llm.transcript.audit.grace` (`1d`) instead of `retention`. The function reads the record, writes the rows the store
  lacks in one transaction (the conversation row upserted, the turn rows `ON CONFLICT DO NOTHING`, the totals
  recomputed from the turn rows) and marks the record `audited` - a third hash field the compare-and-set never
  touches; a check releases a closed record to its `retention` first and marks it after, a closing write leaves both to
  its check, an open record is only filled. A sweep (`llm.transcript.audit.sweep.ms`, 60 s, `SET NX PX` on
  `transcript:audit:sweep`) sends a check for every record whose mark lags. Failures are logged by type and SQLSTATE,
  never by message (a constraint violation quotes the row), and never refuse a turn. The rows: `request` is the array
  of messages the turn sent, `response` the array of assistant blocks, `calls` the normalized tool calls; JSON travels
  as text cast to `jsonb` and stamps as text cast to `timestamptz`, so the Node twin runs the same statements.
  `MemoryAuditStore` keeps the reference semantics in the module for tests and parity, not configurable. The schema
  (`schema/postgres.sql`, `purge.sql`) is byte-identical across the packs; retention and purge are the installation's
  (`expires_at` from `llm.transcript.audit.retention`, `365d`; `dev/audit-purge.sh` the sample). **How to apply:** a
  new audit fact is a field of the turn's facts written in `_turn_facts` and a column in both packs' schema and the
  published page, never a second key or a second write; anything the audit must know at the end of a run travels in
  the record, since the check reads nothing else; the shipped yml takes the database credential from `${ENV}` references
  (since #60 a `-D` value resolves them too). **Driven live 2026-11-17** (mercury-composable
  `docs/test-reports/transcript-audit-live-drive.md`): every turn recorded off the turn's path, a stopped database repaired by
  the sweep; #62 added a server-side `statement_timeout` from `.timeout.ms`, because a paused database stalls a pooled
  statement where a stopped one fails it.
  <!-- id: transcript-audit-store-python | created: 2026-11-17 | last_used: 2026-12-18 | uses: 15 | tier: active | origin: 2026-11-17-080036 -->

- **Ask a person, the main flow: the pack carries an agent loop's wait to a person and brings the decision back, knowing
  no channel and keeping no store (RFC-0014 in mercury-composable, build plan step 1; Eric's concept and rulings R1-R8 of
  2026-11-19; built here 2026-11-19).** `extensions/ask-person/ask_person.py` serves `person.ask`: the graph's hold path
  calls it before `graph.suspend` with the graph id, a description, the correlation id, the turn, the waiting calls as the
  loop returned them and the suspension's ttl; the function issues a signed, stateless ticket (`v1.<payload>.<mac>`,
  HMAC-SHA256 over the canonical JSON of `{g, c, t, k, e}`, a previous key verifying after a rotation), builds the resume
  link `<ask.reply.url>/ask/<ticket>` and sends the whole message as one event to every route in `ask.channels` - the
  agent-question app's intake, a chat poster, a mail sender, a topic publisher - best effort, a failure logged by type and
  never failing the hold; `kind: advice` is a notification with no ticket and no link. The link opens the wait on the
  pack's reply page (`GET /ask/{ticket}`, read from the engine by the reference graph's re-advice, never resuming); only
  `POST /ask/reply` with `{ticket, decisions}` resumes, through the `ask.graphs` allowlist (graph id to engine entry,
  never an address a message told it), with `[who at time]` prefixed to each tool call's note so the audit store carries
  who decided. Identity is `ask.reply.auth`: `none` in development, `proxy` (the gateway's trusted header) or `oauth2`
  (PyJWT against the issuer's keys), and a channel app's bearer with `decided_by`. The host gained `Platform.add_routes`
  for an extension's own pages and streams. Pinned by `tests/vectors/ask-person-vectors.json` (72 cases), shared with the
  Node twin, and 100 tests. **How to apply:** the engine waits and the pack delivers and collects - never make a tool wait
  for a person; a new channel is a route in `ask.channels`, never code here; a reply path is always the link; the
  agent-question app (step 3) is a separate application that receives the event and automates the click.
  **Round 4 (Eric's sprint of 2026-11-20; PR #74, MERGED 2026-11-20):** the main flow keeps the question record - the main flow records
  and the channels deliver. `question.audit`, a private function of this process registered at boot with
  `ask.audit.instances` workers behind local requests, writes every wait and advice `person.ask` sends (before the
  channels are told) and every answer the reply endpoint brings back (the stamped decisions, who decided, when, the
  engine's outcome) to the `question` table of the audit database, order-independently: a wait upserts on its key unless
  an older message lands late, an advice appends with no state, the first accepted answer stands; a sweeper expires
  open waits. The contract `QuestionStore` is published - PostgreSQL out of the box (`ask.audit: postgres`,
  `schema/postgres.sql` version 2), memory for the tests (the default, with a boot warning), another database by the
  contract. Identity is `none` or `oauth2` - `proxy` removed, the field's installations use 3-legged SSO and OAuth 2.0
  access tokens - and the reply page signs the person in by Authorization Code with PKCE (a shell, `GET /ask/config`,
  the wait read from `GET /ask/{ticket}/wait`). **How to apply (amended):** "keeping no store" means no state of the
  wait - the record is an audit log, never consulted to render a wait; the agent-question app reads it.
  **2026-11-25:** the page and the endpoints are `rest.yaml` entries behind private functions, the identity an
  authentication function's finding in the session map; nothing is mounted on the host ([[rest-automation-python]]).
  **2026-12-07 (the maintainer's ruling):** an entry of `ask.graphs` takes `headers` for an access token, and a
  user id and a password in `ask.reply.url` or in an entry stop the start ([[log-lines-by-the-engines-rules]]);
  the vector file is version 6.
  <!-- id: ask-person-main-flow | created: 2026-11-19 | last_used: 2026-12-10 | uses: 10 | tier: archive-candidate | origin: 2026-11-19-054804 -->

- **The agent-question app is the first channel of RFC-0014: the backend of the React UI for the person an agent
  asks, a standalone application on the package that the main flow knows nothing of (build plan step 3, built
  2026-11-19; reshaped by Eric's sprint of 2026-11-20, PR #75 and #76, both MERGED 2026-11-20).**
  `extensions/agent-question/agent_question.py` serves `agent.question.inbox`, the intake of the main flow's
  message event. The app reads the question record and writes nothing: the main flow's recorder writes the
  `question` table ([[ask-person-main-flow]]), and this app reads it and the transcript audit tables under a
  reader's role (`question.store: postgres`; `memory` for the tests, where nothing writes it at run time). The
  intake wakes the feed, which polls the record's change sequence (`question.poll`, 1 s) and tells every
  connected device. The person's side is `rest.yaml` entries behind private functions since 2026-11-25
  ([[rest-automation-python]]; nothing is mounted on the host): the replay `GET /questions?since=<seq>` that a
  reconnecting device calls first; `GET /questions?before=<seq>`, the history newest first for the infinite
  scroll; the stream `GET /questions/events`, a streaming entry whose interceptor opens at once and follows the
  feed from a task, the row's `seq` the cursor, nulls kept; the automated click `POST /questions/{id}/decide` to
  the link's own base under the app's bearer with `decided_by`, answered with the row as the recorder left it;
  `GET /transcripts` and `GET /transcripts/{conversation}` over the audit store; and `GET /questions/config`,
  which tells the UI how to sign in. Identity `question.auth`: `none` or `oauth2`. Pinned by
  `tests/vectors/agent-question-vectors.json`, version 3 (`intake_cases`, `click_cases`, `feed_cases`), shared
  with the Node twin.
  **The first-decision rule (the live drive of 2026-11-19, RFC-0014 step 5, mercury-composable
  `docs/test-reports/ask-a-person-live-drive.md`):** two devices deciding one card at the same moment both reach
  the engine, which resumes at most once; a decision's write applies when the row is still open or when the
  engine accepted it, so `answered` always wins and the losing device gets the row as it stands.
  **The person's side is the React UI (Eric, 2026-11-19 and 2026-11-20):** built and maintained in the Node pack
  only (mercury-nodejs `extensions/agent-question-ui`, #141) - never a second front-end here. Its bundle is
  committed in `resources/public` and served at `/` by the host ([[static-content-resources-public]]), the
  engines' actuator endpoints beside it for Kubernetes probes. Driven live 2026-11-20 (mercury-composable
  `docs/test-reports/agent-question-ui-live-drive.md`); the streams end when the application stops
  ([[platform-on-shutdown-hook]]). The bundle carries its license notices (2026-11-30, the maintainer: "Please
  add"; #93, merge `9745acb`; the twin of mercury-nodejs #154, merge `7978554`; both MERGED 2026-12-01):
  `resources/public/assets/THIRD-PARTY-LICENSES.md`, written by the UI's build in the Node.js pack and deployed
  here with the bundle - generated, never edited here; `tests/test_agent_question.py` fails when it is missing
  or lacks the entry of one of the UI's four dependencies.
  **Gone since the sprint of 2026-11-20 and the move of 2026-11-25 (the narrative is in the logs from
  2026-11-19-071444):** the app's own inbox with its schema and change sequence, the `seen` state and the app's
  sweeper, the generated page `GET /questions/app`, the `proxy` identity, and the routes mounted through
  `Platform.add_routes`.
  **How to apply:** the app is one channel among equals - a chat, mail or a topic adapter takes the same event
  and keeps its own buffer; the app never talks to the engine, only to the reply endpoint the link names; it
  never writes the record - a new fact of a row is the recorder's and the schema's; a new read for the UI is an
  endpoint here, in both packs and in the vectors; a wait decided elsewhere stays open on a card until a device
  tries it (410 → expired) or it expires - the acknowledgement advice beside it tells the person.
  <!-- id: agent-question-app | created: 2026-11-19 | last_used: 2026-12-07 | uses: 10 | tier: archive-candidate | origin: 2026-11-19-071444 -->

- **The host serves static web content from `resources/public` next to the application file - the engines' `public`
  folder (Eric, 2026-11-20; PR #73, the Node twin mercury-nodejs #138).** `static.html.folder` is honoured as the Java
  engine's key with the Rust engine's location as its default, under the resources rule
  ([[conv-resources-next-to-the-application-file]]): a GET or HEAD that no host path, extension route or function claims
  is answered with the file it names, `index.html` for a folder (so a folder's `index.html` replaces the embedded
  landing page at `/`), the content type from the engines' table by extension, an ETag with 304 on `If-None-Match`,
  `Cache-Control: no-cache` for HTML; a hidden segment, a link out of the folder or anything that is not a regular file
  is not found, in the engines' error shape; `file:` prefixes an absolute path, an empty value turns the service off;
  `AppConfig.app_dir` names the application file's folder. Withdraws the 2026-08-24 note that the wrappers serve no
  static files (session 2026-08-24-015208): a pack application now ships a web front-end beside its functions as the
  engines' Playground does - the first is the agent-question app's React UI, built in the Node pack and deployed into
  both packs' `resources/public`, served by each backend from its own origin, so no CORS ([[bp-question-record-and-ui]]).
  Not ported: the Java engine's static-content filter, its `no-cache-pages` list and its `mime.types` section.
  **How to apply:** a web bundle goes into `resources/public` next to the application file and nothing else is
  configured; a host path or an extension route always wins over a file of the same name; a relative folder is never
  the working directory's.
  <!-- id: static-content-resources-public | created: 2026-11-20 | last_used: 2026-11-25 | uses: 5 | tier: archive-candidate | origin: 2026-11-20-075621 -->

- **`Platform.on_shutdown` runs the moment the application starts to stop - aiohttp's `on_shutdown`, while the host
  still holds its connections and before it waits for the requests in flight - and an extension that holds a stream
  or a socket ends it there (2026-11-20, PR #76 MERGED 2026-11-20; the Node twin `Platform.onShutdown`, mercury-nodejs #141, merged the same minute).** Found by
  the React UI's live drive: after SIGTERM the host stopped listening within two seconds but waited for a device's
  agent-question stream, which never ends on its own, and the process was still there 75 seconds later - in a
  container, the manager's grace period and a SIGKILL on every rollout. The agent-question app ends every device's
  stream in the hook (`close_streams`: the wake-ups close, a stream opened while stopping ends at once) and the devices
  reconnect to the next instance from their last sequence; the cleanup (`on_cleanup`) still closes the stores after
  the last request. **How to apply:** a stream or a socket ends in `on_shutdown`, a store closes in `on_cleanup`;
  never a shorter `shutdown_timeout` as the remedy - only the extension knows a response is a stream.
  <!-- id: platform-on-shutdown-hook | created: 2026-11-20 | last_used: 2026-12-07 | uses: 2 | tier: archive-candidate | origin: 2026-11-20-094019 -->

- **REST automation in the pack: `rest.yaml` is the router in front of the functions, the engines' grammar and never a
  dialect (RFC-0018 in mercury-composable, agreed by Eric 2026-11-25; built here the same day as build plan step 1,
  Python first).** `rest.automation: true` (off by default) reads one `yaml.rest.automation` location -
  `classpath:/rest.yaml` is `resources/rest.yaml` next to the application file - and the edge (`rest_automation.py`, an
  aiohttp middleware in front of the host's routes) serves the entries on the one server: `POST /api/event` and the
  actuators are the engines' default entries a user entry may override; the function receives the engines'
  `AsyncHttpRequest` map (`async_http_request.py`, exported) and replies with a value or an envelope; the pure half
  (`rest_routing.py`: the parser and its refusals, the matching with the engines' precedence, the header transforms,
  the body dispatch by content type, the `Accept` negotiation, the response mapping) is pinned by
  `tests/vectors/rest-automation-vectors.json`, shared with the Node twin. Version 1 is the Rust port's subset;
  refused by name at load: a flow binding, the HTTP relay, the A/B dual service; `upload: true` is the pack's
  bounded form (the files' bytes in the request map within `rest.upload.max.bytes`, `AsyncHttpRequest.files()`;
  the LLM helper's `llm.upload` the first intake, 2026-11-25). The edge records
  `http.request` and the function's round trip as the engines do, so the forwarder's SERVER kind holds. **MERGED
  2026-11-25:** step 1 as PR #83 (`b4f9c09`), upload as PR #84 (`2cda53f`); the CI matrix as PR #85 (`86d1367`); the
  Node twin mercury-nodejs #146 the same day. **First adopters 2026-11-25 (Eric's direction):** the ask-person and
  agent-question extensions moved their hand-mounted routes onto `rest.yaml` - private functions behind the entries,
  authentication functions resolving the identity into the session map, the device stream a streaming entry whose
  interceptor opens at once and follows the feed from a task; `Platform.add_routes` stays as the escape hatch for
  what an entry cannot express (PR #87, MERGED 2026-11-25, `a0fd5fa`; the Node twin mercury-nodejs #148 the same day).
  **Extended 2026-11-30 (the loose-ends round, PR #92, merge `00e9afb`):** an upload is read by the pack's own
  reader, `parse_upload` in `rest_routing.py`, in place of aiohttp's multipart reader - the same function in both
  packs, pinned by 76 shared cases that run over the reader and over HTTP; aiohttp's handling of a `_charset_`
  field could not be bypassed through a public interface, and its behaviour moves with the aiohttp version the
  pack allows. A file's bytes are the bytes that arrived: a part without a `Content-Transfer-Encoding`, or with
  `7bit`, `8bit` or `binary`, is taken as it is, and `base64` or `quoted-printable` is refused by name, as the
  Java engine's decoder refuses it (this pack had handed a base64 file through undecoded, the twin had decoded
  it). That is the design, confirmed by the maintainer after the merge ("I am good with the current design"): a
  binary file travels as its own bytes, checked with curl and a browser-style form against both packs.
  `filename*` and `name*` are taken as RFC 5987 writes them, in UTF-8 or ISO-8859-1. An entry's flags and
  `timeout` and the host's settings are read
  by [[conv-one-rule-and-a-bound]], the file itself by [[conv-yaml-1-2-2-python]]. The client returns an edge's
  JSON error as an envelope from `request()` and `send()`, as `stream()` did.
  **How to
  apply:** a new endpoint is a `rest.yaml` entry and a `@preload` function reading `AsyncHttpRequest(body)`, never a
  mounted route; a behaviour of the edge is first a vector case, then code, in both packs; the grammar's messages
  are the engines' and a pack never grows a dialect; what the engines defer stays deferred until a field request.
  <!-- id: rest-automation-python | created: 2026-11-25 | last_used: 2026-12-06 | uses: 9 | tier: archive-candidate | origin: 2026-11-25-005844 -->

- **`graph.ingest` reaches a node through the label `_Ingested` and its uniqueness constraint; a match on `key`
  without a label is never written (2026-11-27, PR #89, merge `9aae5f3`, MERGED; the Node twin mercury-nodejs #150,
  the engines' page mercury-composable #684).** A field report: a write slowed with the size of the graph. The ingest
  matched a relationship's ends, and checked them, by `key` alone; a database index belongs to a label, so the
  database read every node (Neo4j 5, 180,000 nodes, 150 relationships: 9.6 s, at the edge of the default 10 s
  deadline; 67 ms at 300 nodes; an index on every label changed nothing). Now every ingested node carries
  `_Ingested` (`INGEST_LABEL`; a caller's label starts with a letter, so the name is reserved by the grammar) and
  `mercury_ingested_key` makes `(:_Ingested {key})` unique: about 30 ms whatever the size; a key names one node (a
  second label is a 400, where it was a silent second node and a relationship reached both); a concurrent `MERGE`
  of one key is safe. The first ingest of a process prepares the graph, each step its own transaction: is the
  constraint there, else label every node with a `key`, then create it - label first, since a merge through the
  label would not find an unlabelled node and would write it a second time. A 409 for a key on several nodes, a 503
  without the privilege, a 408 for a labelling over the deadline, each naming its repair, each before anything is
  merged. `graph.schema` leaves the label out; two rows changed with their catalog files, byte-identical across the
  packs. A database that refuses Neo4j's constraint commands (Memgraph, inside a transaction) is labelled and
  matched, with one warning; its index is the installation's. **How to apply:** a statement that finds an ingested
  node names the label; a new graph tool that writes nodes with a `key` adds it; a schema change never shares a
  transaction with a write; a refusal names its repair; measure on a graph of production size, since 300 nodes
  hide a scan.
  <!-- id: graph-ingest-label-and-constraint | created: 2026-11-27 | last_used: 2026-11-27 | uses: 1 | tier: archive-candidate | origin: 2026-11-27-205521 -->

- **The LLM helper's transcript store runs on a regular Redis with replicas and on a Redis Cluster, and follows a
  failover of either (the maintainer's rule for the family, 2026-12-18: "all redis client in the mercury repos
  (Java, Rust, Python and Node) should support both regular Redis with replicas for failover and Redis cluster for
  sharding").** The store is this pack's one Redis client. It takes the engines' three cluster keys under its
  prefix: `cluster.detect: auto` asks the server at the first command (`INFO cluster`) and uses redis-py's cluster
  client for a cluster; any other value leaves the choice to `cluster.mode`; `cluster.nodes` names the seeds. A
  write that a read-only replica refuses - a role swap under an open connection - closes the client's connections
  and is sent once more, at most once a second. **How to apply:** every operation of the store stays one command
  or one script on one key, and never a command over two keys; a new write goes through `_write`, a read does
  not; the refusal has two forms for a script, `READONLY` from Redis 7 on and `-READONLY` inside
  `ERR Error running script` on an older server; a setting that is wrong still stops the start, so the client for
  one server is built at start and the question is asked at the first command; the token sign-in's retry class is
  set where the cluster client makes its connections (`connection_kwargs`, and the nodes it starts from), read
  again in the source when the extra's range grows - the extra asks for redis-py 8 since 2026-12-18, on the
  maintainer's ruling ("Keep 8 and above"; #120, merge `962d90f`, MERGED 2026-12-18), after the older major versions had been read and not run; a change to the store's client is run on a
  cluster and on a primary with a replica in containers, with the client for one server forced onto a cluster
  node as the control, and across a failover in four forms - connections dropped, a role swap with the connection
  left open, a manual failover of a cluster shard, a cluster master stopped. The engines' facts are
  `redis-clients-regular-and-cluster` (mercury-composable) and `redis-clients-regular-and-cluster-rust`
  (mercury), the Node.js pack's is `redis-store-both-topologies-nodejs`. Shipped as #119 (merge `4662bea`, MERGED
  2026-12-18), the Node.js twin as mercury-nodejs #173 (merge `5214dd4`, the same minute). Relates
  [[llm-helper-app]], [[store-token-sign-in]].
  <!-- id: redis-store-both-topologies-python | created: 2026-12-18 | last_used: 2026-12-18 | uses: 2 | tier: active | origin: 2026-12-18-203033 -->

## Conventions

- **Quality gates (adopted 2026-08-23, Eric's IDE review round): ruff + basedpyright +
  pytest, config lives in pyproject.toml.** ruff: line-length 100, py311 (the floor rose from 3.10 on
  2026-11-25, 3.10 being end of life since 2026-10-01 - Eric, from the developer guide's schedule), isort extend.
  basedpyright: standard mode + reportMissingParameterType=error, TESTS INCLUDED (Eric's
  ruling — test signatures are annotated; handlers take `(dict[str, str], Body)`).
  `agent-skills/` excluded from both (tool-managed by agent-memory — style fixes belong
  upstream). Run: `uvx ruff check .` / `uvx basedpyright` / `.venv/bin/pytest -q`.
  **The type check is run for the floor too, `uvx basedpyright --pythonversion 3.11` (2026-12-06):** the local
  interpreter is 3.14, and the plain command checks against it alone. #101's Python 3.11 job failed on a
  filter type that the standard library widened in 3.12; a CI job stops at its first failing step, so its
  unit tests had not run either.
  Unused contract params take the underscore prefix; deliberate suppressions carry
  rationale comments (PyBroadException / noqa only where the rule actually fires).
  <!-- id: conv-python-quality-gates | created: 2026-08-23 | last_used: 2026-12-18 | uses: 37 | tier: active | origin: 2026-08-23-005709 -->
- Engine-mirrored configuration/logging/trace conventions (see the invariant above and
  `instructions.md`); GitHub flow with tests + a CHANGELOG entry per change
  (CONTRIBUTING.md).
  <!-- id: conv-github-flow-changelog | created: 2026-08-22 | last_used: 2026-12-18 | uses: 28 | tier: active | origin: 2026-08-22-171555 -->

- **The `resources` folder is resolved next to the application file - the file `mercury-serve` is given, or the script Python
  ran (`python app.py`) - and the working directory is never searched (Eric's rule, 2026-10-14; PR #45 merge `a3c5a26`).** The engines' classpath
  convention: the configuration travels with the application and does not depend on the launch directory. `AppConfig(path, argv,
  app_dir)` resolves `resources/application.yml|yaml|properties` under `app_dir`, defaulting to `main_script_dir()`
  (`__main__.__file__`; an interactive session has no script and loads nothing); the CLI passes the app's folder; `--config` names
  another file; the companion `app-log-context.yaml` lives in `resources_dir`, the one folder beside an explicit file or next to
  the app; `source` is the absolute path found and the startup log reports `Configuration: <path>`. Found when a direct
  `python llm_helper.py` from the repository root started unconfigured during the Bedrock drive ([[llm-helper-app]]); pinned by
  subprocess tests that run from a decoy working directory. Lock-step with the Node pack (`process.argv[1]`, mercury-nodejs #113 merge `f4132d4`).
  Upgrade: a layout that kept `resources/` in the working directory with the app elsewhere passes `--config` or moves the folder.
  <!-- id: conv-resources-next-to-the-application-file | created: 2026-10-14 | last_used: 2026-12-06 | uses: 7 | tier: archive-candidate | origin: 2026-10-14-015420 -->

- **The live interop gate is a release convention (Eric, 2026-11-25; closes the Blueprint gap [[bp-publish-interop-gate]]).**
  Every pack release is driven live against both engines before it is published - the Vision's success criterion met by
  practice, never tracked as a gap: 4.12.0 (progressive rendering across the wrappers), 4.12.15 (the four-runtime Dynatrace
  drive of 2026-09-22), 4.12.21 (the LLM helper certified through both engines), 4.12.30 (the agent loop's pack half and
  the MCP binding driven live from the Java engine). **How to apply:** a release thread names the live drive and the report
  it left before the publication, and a release with no drive is not cut; the cadence and the supply-chain posture stay
  Eric's (design P5/D6).
  <!-- id: conv-release-interop-gate | created: 2026-11-25 | last_used: 2026-12-11 | uses: 3 | tier: archive-candidate | origin: 2026-11-25-002254 -->

- **A finding kept on purpose says why on its line, and a code-quality round is re-scanned with the IDE's own analyzer
  (the maintainer's ruling in the round of 2026-11-29: "keep the NOSONAR comments with reasons").** A by-design finding
  left unannotated comes back in the next scan beside what is new. A kept finding ends its line with
  `# NOSONAR - <reason>`: a method that is `async` because its interface is
  (`# NOSONAR - async by contract: the sweep awaits it`), a `list()` copy the loop needs
  (`# NOSONAR - copy: the loop changes the collection`), a false positive with what makes it one. **How to apply:**
  - Fix what can be fixed with the same behaviour first: a function over the complexity limit is split along its
    seams, every check in its order with its message; a `list()` copy goes when the loop only replaces values and
    stays, with its reason, when the loop changes the size; `\w` for a spelled-out `[A-Za-z0-9_]` needs `re.ASCII`,
    without which it matches about 143,000 characters where the class had 63; a pattern over the regex limit is
    built from named parts, its `.pattern` and `.flags` compared with the old one's.
  - A marker goes on the line the analyzer reports - for a function its `def` line, so a long signature is wrapped
    to keep the marker on it - and only where the analyzer does report. PyCharm's own inspections (type narrowing,
    "Use logging.exception()") do not read the marker: there the reason is a plain comment, or a local beside the
    existing guard settles the finding.
  - A `# noqa` carries the code alone (`# noqa: BLE001`), its reason on the line above.
  - Re-scan with the analyzer bundled in SonarQube for IDE, run headless (the `sonar-python` jar of the PyCharm
    plugin, the checks of its default profile). A clean result counts once the same run has reproduced the round's
    findings on the files as they were (432 rows in that round). The harness treats every file as main code, so on
    a test file it also prints rules the IDE applies to main code only: compare with the same file at the last
    commit.
  - An extracted helper is checked for a name that was a local where the code stood and is the module's where it
    stands now (`symtable`, the old file against the new, with a planted control).
  - `agent_tools.py`, `tests/test_agent_tools.py` and `tests/test_mcp_recipes.py` are `ruff format` clean and stay
    so; the other files are not, and are not reformatted for it (`ruff format` is not a gate).
  - **The rounds of 2026-12-06 and 2026-12-10:** the runner is not committed and is rebuilt for a round from the
    plugin's jar, in some eighty lines of Java: the jar carries `org.sonar.python.TestPythonVisitorRunner`
    (`globalSymbols`, `createContext`) and `OpenSourceCheckList`. With the project's symbols the analyzer raises
    "Use logging.exception()" (S8572) on a `log.error` in an `except` block, so that finding takes the marker.
    A check's own `scope()` says whether it applies to a test file (`MAIN`: main code only); with every rule on
    every file, compare the counts per rule with the last commit's. A helper annotated `BaseException | None`
    whose result is assigned to `__cause__` is reported (S5707): keep the cause's expression in the function
    that assigns it, or return it in a tuple. A re-scan is run after every change of the round, the last too.
  The Node pack holds the twin of this rule.
  <!-- id: conv-kept-finding-says-why-and-rescan | created: 2026-11-30 | last_used: 2026-12-10 | uses: 8 | tier: archive-candidate | origin: 2026-11-30-031840 -->

- **A value is read by one rule in both packs and a wrong one is refused by name; a text someone else controls never
  decides how long a tool runs (the loose-ends round, 2026-11-30; PR #92, merge `00e9afb`; the Node twin is
  mercury-nodejs #153, merged the same day).** Two principles, each with the Node pack as its other half.
  **One rule.** A whole number is a JSON number with a whole value, or the digits 0 to 9 as text, at most
  9007199254740991, the 24 white-space characters both runtimes' trim take ignored around it and none inside. A
  duration is a number and an optional unit (`ms`, `s`, `m`, `h`, `d` in the host and in ask-person; seconds with
  `s`, `m`, `h`, `d` in the LLM helper). A switch is the boolean, or the text `true` or `false` in any letter case;
  no value is the default, and any other value (`yes`, `on`, `1`) is refused by the key's name. A timer holds at
  most 2147483647 ms and a port is 1 to 65535. A time needs `Z` or an offset and an upper-case `T`. A URL of the
  agent tools is read, written and resolved by the tools' own code, in one form, 8192 characters at most. A
  setting is read when the application starts and stops the start by its key's name - it is never read as a
  default or as off - and the keys of a feature that is off are not read. An argument of an agent tool is typed
  as its catalog row types it (`"5"` is a 400); a field of the LLM helper and of ask-person takes digits as text,
  as their documents say. The readers: `whole_number`, `duration_ms`, `switch_value` and `property_text` in
  `config.py`, and each extension's own (`_whole_number` and `_switch` in the LLM helper; `whole_number`,
  `duration_ms` and `switch_value` in ask-person and agent-question).
  **A bound.** A model's regular expression, a site's `robots.txt` and a page's link are texts someone else
  writes. Each is matched in a time bounded by its length and the subject's - a glob and a host pattern
  (`_match_run`), a `robots.txt` rule (`_in_order`), a literal search - or it runs outside the host and is ended
  at a bound: a search by regular expression runs in a child interpreter and ends at
  `tools.file.search.timeout.ms` with a 408, because `re` holds the interpreter and cannot be stopped from a
  thread. A walk looks at 20,000 entries at most and says `truncated`.
  **How to apply:** a new setting or field goes through the module's reader, never `int()`, `float()`, `bool()`,
  `datetime.fromisoformat`, `urlsplit` or `urljoin`; a new reading is first a case in the shared vectors, then
  code in both packs, with the same message; the pair is checked from the outside - generated inputs through
  both packs, and against a reference written without either pack's code where there is a standard. For a new
  tool input, ask who writes the text and what bounds the work, and time the worst case: the rule's length times
  the subject's is the shape to look for (a `robots.txt` reader written in this round took 32 seconds a question
  before it was replaced). A test of a refusal picks a case that a count decides, never a depth of nesting or a
  clock: the twin's CI failed on an expression that one platform's stack refused and another's compiled.
  <!-- id: conv-one-rule-and-a-bound | created: 2026-11-30 | last_used: 2026-12-10 | uses: 6 | tier: archive-candidate | origin: 2026-11-30-083700 -->

- **Every YAML file is read by YAML 1.2.2 - the core schema - and written to it (the maintainer's rulings of
  2026-11-29; PR #92, merge `00e9afb`; the engine's fact is mercury-composable's `conv-yaml-1-2-2`).** The
  rulings: `yes`/`no` as a boolean need no support in the packs, "because yes/no as boolean is not documented as
  supported. It is just the Java YAML reader being more relaxed"; and, after reading both specifications, "In
  YAML 1.2, it drops some 1.1 quirks to make it compatible with JSON. Therefore, it makes sense to adhere to
  newer specs v1.2.2". PyYAML is a YAML 1.1 library without a 1.2 mode, so `config.py` keeps it as the parser and
  replaces every resolver and constructor for a plain scalar with the core schema's rows (`_Loader`, `_ROWS`):
  `true` and `false` in three letter cases are the booleans, and `yes`, `no`, `on` and `off` are text; `010` is
  10 and `0o10` is 8; `16_000`, `1:30` and `0b101` are text; an unquoted date is text; `<<` is an ordinary key; a
  tag outside the core schema fails the load. Kept from the Java engine's `ConfigReader`, outside YAML 1.2.2: a
  tab is read as two spaces, the last of two equal keys wins, and a key whose references leave it empty takes
  its default. `tests/vectors/config-vectors.json`, shared with the Node pack, pins the reader. Against a
  reference of the core schema 239 probes agree, and 308 of 126,316 generated scalars differ, all in what
  PyYAML's parser does before a scalar is resolved (U+0085, U+2028 and U+2029 as line breaks, a limit on anchor
  names, a comment right after a quoted scalar). **How to apply:** a YAML file is read through `load_yaml`,
  never `yaml.safe_load`; a guide, an example or a fixture writes `true`/`false`, a plain decimal without a
  leading zero (the Java engine reads `010` as 8, the Rust engine as text) and quotes around text that could be
  read as something else; a switch written `yes` stops the start by name, by [[conv-one-rule-and-a-bound]];
  *Write YAML 1.2.2, and none of the additional syntax of YAML 1.1* in the configuration reference is the page
  to point to. "The Java engine does it" binds this pack where a guide or a shipped file states the behaviour,
  never where it is the leniency of the engine's library.
  <!-- id: conv-yaml-1-2-2-python | created: 2026-11-30 | last_used: 2026-12-06 | uses: 2 | tier: archive-candidate | origin: 2026-11-30-083700 -->

- **The pack writes its own log lines by the engines' rules for credentials and personal data, and the masks are
  a best effort (RFC-0019 in mercury-composable, work package 8; the maintainer: "please proceed with WP8 for the
  language packs"; built 2026-12-06 and merged the same day, #100 and #101 - [[log-credential-hardening-python]]).**
  The stance is the maintainer's: a credential in a function's input or in the configuration is not the issue,
  one in the application log is. The rules: the trace path at a `rest.yaml` entry is the method and the path,
  never the query string; a URL in a line, an annotation or a refusal goes through `mask_url()` (`log.py`,
  public, `tests/vectors/mask-url-vectors.json` byte for byte the engines'); an endpoint that holds a user id
  and a password is refused by a text that does not repeat it - `PostOffice` with a 400 before anything is
  sent, the OpenTelemetry forwarder when it starts; the host's access line leaves the query string out
  (`AccessLogger` in `server.py`); the trace record is written whatever the level says, through the logger
  (`TRACE_RECORD_LOGGER`). What the pack does not mask is declared in *What the log holds, and what the pack
  masks* of the configuration, logging and actuators guide. For the lines of an application there is the
  elective `extensions/log-masking` (`install()`, a rule file in `resources`), on the pack's hook
  `add_log_filter()`; its rules are held by `tests/vectors/log-masking-vectors.json`, the engines' file.
  **How to apply:** a new line that writes a URL passes it through `mask_url()`, and a new refusal names the
  key and not the value; a credential for a peer travels in a request header; no refusal is added for a URL
  of a protocol that carries no user id and password in it - the maintainer's ruling of 2026-12-06 for OTLP
  and MCP, so the `url` of an MCP server has none; a new line is checked against
  the page's table and list, and a value that is written as it is gets declared there; no page and no entry
  says "guaranteed"; a test credential is a placeholder word; run the application once and read its log,
  since a library's line - the access line was one - does not show in the pack's code; a change to the URL
  rule or to the masking rules is first a case in the shared vector file, in the four repositories.
  **Accepted as ADR-0040 on 2026-12-06** (mercury-composable #723), after a live drive of the four runtimes.
  **Extended 2026-12-07 (the maintainer's rulings, quoted in [[log-credential-hardening-python]]; merged as
  pull request #104, merge `411d708`):** a URL
  setting that this framework reads is refused when it holds a user id and a password, as an Event-over-HTTP
  target is - `ask.reply.url` and the `entry` of a graph in `ask.graphs` stop the start - and the credential
  for an engine's entry is an access token in the entry's `headers`. The line for a failure that no caller
  waits for writes a map or a list as a JSON string. **How to apply (added):** a URL setting of the pack or
  of an extension gets the refusal, by a text that names the key and never the URL, and where the peer may
  need a credential it gets a `headers` map that no line and no health answer writes; a rule for such a
  setting is the same text in both packs, and a request it shapes is a case of the shared vector file.
  <!-- id: log-lines-by-the-engines-rules | created: 2026-12-06 | last_used: 2026-12-11 | uses: 6 | tier: active | origin: 2026-12-06-161356 -->

- **A test replaces an attribute of an extension's module through `set_attribute()` of `tests/patching.py` (the
  round of 2026-12-06, on the maintainer's scan note).** The tests of an extension load its module from a file
  path and type it `Any`. An IDE reads the literal name in `monkeypatch.setattr(target, "name", value)` as a
  reference to resolve and reports each one on such a module as an unresolved reference, an error.
  `set_attribute(monkeypatch, target, name, value)` makes the same call with the name as an argument: nothing
  is left to resolve, pytest still refuses a name that the target does not have, and the attribute is put back
  when the test ends. **Why not** a variable for the name at each call (142 of them), a fixture (it changes
  every test's signature and every helper that passes `monkeypatch` on), or `monkeypatch.setitem(vars(module),
  ...)` (it creates a name that the module does not have, so a renamed attribute no longer fails its tests).
  **How to apply:** a target reached through a module that the test file loaded with `importlib` goes through
  `set_attribute`; a module imported in the ordinary way keeps `monkeypatch.setattr`, where the IDE can check
  the name; a new test file of an extension imports `from patching import set_attribute`. That the IDE no
  longer reports the references was not seen in the IDE: it follows from no literal name being left in such a
  call. Merged as #102 (merge `65d48c5`, 2026-12-07).
  <!-- id: conv-test-patch-through-set-attribute | created: 2026-12-07 | last_used: 2026-12-16 | uses: 3 | tier: active | origin: 2026-12-07-181553 -->

## Open Threads

> Open Threads live **one per file** in `memory/open-threads/` (`thread-<id>.md`;
> filename = the thread's fact id) so concurrent thread work never merge-conflicts
> (v4.39.0). List that directory to see them; unchecked `- [ ]` threads are the live
> workstreams and never decay. Mark a completed thread `- [x]` in its file and leave
> it — the review sweeps it to the archive once older than `archive_window` sessions.
> Don't archive by hand. See `.agent/schema.md`.


## User Preferences

(none recorded yet — record ONLY what the user explicitly states; never infer)

## Team / Members

(none recorded yet)
