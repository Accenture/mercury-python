- [ ] **(blueprint) Minimalist Kafka in the packs (RFC-0022 in mercury-composable, step 4 of its build): the
  Python extension is on `main` (#121, merge `548d01f`, MERGED 2026-12-24), built and run against a local
  broker; what is left.**
  The record of the maintainer's direction: "Please proceed with the build of RFC-0022" and "Start the Python
  pack", both in the Java repository's session. The contract is [[minimalist-kafka-extension]].
  (1) Done: the pull request for the Python extension, mercury-python #121, opened on the maintainer's word
  "Open the PR" and merged the same day.
  (2) Done: the Node.js twin, from the same vector file, byte for byte: mercury-nodejs #176 (merge `abad3b6`,
  MERGED 2026-12-24), on a Kafka client written in JavaScript by the maintainer's choice of that day, where it
  was first built on the Node.js package of this client's family.
  (3) A correction of one sentence of the design spec in mercury-composable: the producer is the client's
  ordinary one, since the asyncio producer of `confluent-kafka` sends no headers.
  (4) The run between the runtimes - a record of an engine's `ask-person` extension consumed here, and a record
  of the pack consumed by an engine - which is the live drive of RFC-0022's build.
  (5) Not run, and declared in the guide: SASL and TLS against a secured cluster.
  (6) Not looked at: the Rust engine's log with no broker, on the same client family.
  (7) Done: the health probe takes `enable.ssl.certificate.verification` (2026-12-24, mercury-python #122 on the
  maintainer's word, merge `e79381e`, MERGED the same day): the key begins with none of the security prefixes
  and was left out, so a template that switched the verification off had a probe that verified. A case of the
  shared file holds it, and the file is 207 cases with a new digest, the same in the Node.js pack since
  mercury-nodejs #177 (merge `e98b078`). The Rust engine applies the list of names to the template of an
  application that only produces, and its fix is mercury #472, open.
  → serves: vision-mercury-python
  <!-- id: minimalist-kafka-python | created: 2026-12-24 | last_used: 2026-12-24 | uses: 2 | tier: working | origin: 2026-12-24-032845 -->
