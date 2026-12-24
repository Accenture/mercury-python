- [ ] **(blueprint) Minimalist Kafka in the packs (RFC-0022 in mercury-composable, step 4 of its build): the
  Python extension is on `main` (#121, merge `548d01f`, MERGED 2026-12-24), built and run against a local
  broker; what is left.**
  The record of the maintainer's direction: "Please proceed with the build of RFC-0022" and "Start the Python
  pack", both in the Java repository's session. The contract is [[minimalist-kafka-extension]].
  (1) Done: the pull request for the Python extension, mercury-python #121, opened on the maintainer's word
  "Open the PR" and merged the same day.
  (2) The Node.js twin on `@confluentinc/kafka-javascript`, from the same vector file, byte for byte: what its
  client reports with no broker and for a broker without the consumer protocol is read from the client, not
  assumed from this one.
  (3) A correction of one sentence of the design spec in mercury-composable: the producer is the client's
  ordinary one, since the asyncio producer of `confluent-kafka` sends no headers.
  (4) The run between the runtimes - a record of an engine's `ask-person` extension consumed here, and a record
  of the pack consumed by an engine - which is the live drive of RFC-0022's build.
  (5) Not run, and declared in the guide: SASL and TLS against a secured cluster.
  (6) Not looked at: the Rust engine's log with no broker, on the same client family.
  → serves: vision-mercury-python
  <!-- id: minimalist-kafka-python | created: 2026-12-24 | last_used: 2026-12-24 | uses: 1 | tier: working | origin: 2026-12-24-032845 -->
