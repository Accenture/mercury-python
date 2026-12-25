- [ ] **(blueprint) The Inbox dashboard's backend (RFC-0022 in mercury-composable, step 5 of its build): the
  Python half is on `main` (#123, merge `9879145`, MERGED 2026-12-24; its fix #124, merge `268dc5c`, MERGED
  2026-12-25), built and run as a process, and the Node.js twin is on its `main`; what is left.**
  The record of the maintainer's direction: "Please proceed with the build of RFC-0022" and "Start step 5", both
  in the Java repository's session. The contract is [[inbox-dashboard-backend]].
  (1) Done: the pull request for the Python half, mercury-python #123, opened on the maintainer's word "Open
  the PR" and merged the same day; its tests passed on Linux in CI.
  (2) Done: the Node.js twin, from the same vector file, byte for byte: started on the maintainer's word, "Please
  start the twin", and built in the Node.js pack's working tree (2026-12-25). **Its port found three defects
  of the backend as merged in #123**: the Kafka consumers could start before the store was open, the shared
  settings cases showed this pack's driver's names, and the feed read the rows and the comments after a cursor
  on two snapshots, so a change could be missed. Each is fixed with its control in mercury-python #124, opened
  on the maintainer's word "Open both PRs" with the twin's mercury-nodejs #178, which pins the digest of #124's
  vector file. Both were merged on 2026-12-25 (#124, merge `268dc5c`; mercury-nodejs #178, merge `4b97c88`),
  their tests passed in CI, and the two packs' `main` hold the same vector file.
  (3) In the Java repository: the published pages of the store contract and of the API, and the build notes of
  the design spec.
  (4) The maintainer's ruling: a message that arrives while the store does not answer for longer than the
  adapter's retries is a dead letter. Declared in the README, with the safe replay; the alternative is an intake
  that waits for its store.
  (5) Not run: the `oauth2` mode against an identity provider; a call relayed by an engine; the application
  beside a running engine, which is the live drive of RFC-0022's build.
  (6) The page that calls this backend (RFC-0024) and the retirement of `extensions/agent-question` are later
  steps of the build.
  (7) Done: step 8 of the build, the dashboard's half of the protocol's `comment` type (ADR-0043 in
  mercury-composable since 2026-12-25), on the maintainer's word "Start the packs": built on the branch
  `feat/inbox-dashboard-comments` with schema version 2 - the dashboard publishes the comments that are
  written in it and keeps those of every gateway - run on a live PostgreSQL and beside the Java engine's Simple
  inbox, and ported to the Node.js pack from the same vector file. Raised on the maintainer's word ("Please
  open the 4 PR") as #125; the twin is mercury-nodejs #179, the Java repository's pages are mercury-composable
  #775 and the Rust repository's texts are mercury #477. All four were merged on 2026-12-25 (#125, merge
  `b0a6a17`; mercury-nodejs #179, merge `0dc234d`), the tests passed in CI, and the two packs' `main` hold
  the same two vector files and the same two SQL files. Its record is 2026-12-25-220110.
  → serves: vision-mercury-python
  <!-- id: inbox-dashboard-python | created: 2026-12-24 | last_used: 2026-12-25 | uses: 3 | tier: working | origin: 2026-12-24-230918 -->
