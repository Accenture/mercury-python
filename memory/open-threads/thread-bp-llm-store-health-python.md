- [ ] **(blueprint) Health checks for the LLM helper's two stores (issue #107, a contributor's proposal; the
  maintainer, 2026-12-10: "please create a branch to implement this enhancement").** `llm.health` connects to no
  store, so a transcript store or an audit store that refused the helper's sign-in left `/health` at `UP`.
  - **The maintainer's rule (2026-12-10):** "a health check for a data store should use the lightest mean to test
    if the database is available. If authentication is required, it should use the given access token or
    credentials from the environment variables."
  - **Step 1 BUILT 2026-12-10 as PR #111, MERGED the same day (merge `e9672b2`); issue #107 closed as completed
    on the maintainer's word, with a comment that names #111:**
    `llm.transcript.health` (`PING`) and `llm.audit.health` (`SELECT 1`), each one round trip through the store's
    own client and pool, so with the store's sign-in and no credential or connection of its own; both always
    registered, a store that is not configured answering "not in use"; a 503 that names a failure by its type and
    SQLSTATE, the driver's first line in the log, one line for each kind of failure since the store last answered;
    a deadline of its own, `llm.transcript.health.timeout.ms` (1000), four fifths of it the pool's to hand out a
    connection; one probe in flight per store, never cancelled at the deadline; both listed under
    `optional.health.dependencies` in the shipped `application.yml`.
  - **Proof:** `tests/test_llm_store_health.py` (17 tests, each failing before the code; a mutation that cancels
    the probe at the deadline is caught) and a live drive against Redis 7 and PostgreSQL 17 in containers -
    stalled, stopped, both down, refusing the sign-in and accepting it again without a restart, a mandatory check
    with `/livenessprobe`, ten checks at once (one `PING` reached the store), the shipped configuration.
  - **Set without a ruling, each can change before the merge:** both checks optional in the shipped file (the
    issue suggests the transcript store mandatory; `/livenessprobe` follows `/health`, so mandatory restarts every
    copy while a shared store is down); the route names as the issue proposes them; one key for both deadlines
    and its default; the connection share of four fifths; no cache; the probe left to end after the deadline;
    the reply by type alone.
  - **What the drive taught:** redis-py retries a refused sign-in for about four seconds, so at a one-second
    deadline the reply says `TimeoutError` and only a probe that is left to end tells the log
    `AuthenticationError`; a stopped PostgreSQL first answers `AdminShutdown sqlstate=57P01` on the pooled
    connections and then `PoolTimeout`; `/health` with both stores down answers in 1.8 s.
  - **Step 2 BUILT 2026-12-10 as PR #112 (commit `d0d1734`, open; the twin built on
    `feat/llm-helper-store-health` in mercury-nodejs and not committed, the maintainer: "then proceed with node
    twin."):**
    `tests/vectors/llm-health-vectors.json`, the same file in both packs (17 cases, 11 values of the deadline's
    key at start), each pack running it on a stand-in of its own that plays a case's script; what a pack's
    drivers alone decide - the pool's four fifths here, a system error's `code=` there - stays in that pack's
    own tests. With it, the findings of the maintainer's local scan of #111's code, fixed with no behaviour
    change and re-scanned ([[conv-kept-finding-says-why-and-rescan]]).
  - **Next:** the twin's pull request, on the maintainer's word; the audit's lag, read from what the sweep finds
    and never scanned by a probe; the maintainer's rulings on the points set without one. **Deferred:** a
    required audit - it would change ADR-0035, so it starts as an RFC in mercury-composable.
  → serves: vision-mercury-python
  <!-- id: bp-llm-store-health-python | created: 2026-12-10 | last_used: 2026-12-10 | uses: 1 | tier: working | origin: 2026-12-10-183313 -->
