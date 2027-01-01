# Changelog

## Unreleased

### Added

1. **The LLM helper's stores sign in with a token instead of a password.** `llm.transcript.redis.auth` and
   `llm.transcript.audit.postgres.auth` take `password` (the default, as before) or a token source: each new
   connection then signs in as the store's user with a short-lived token made from the identity the deployment
   already gives the process, so nothing is stored or rotated. The stores know only a user and a token, renewed a
   minute before it expires; a source is a function in `TOKEN_SOURCES`, so another cloud's joins without a change to
   them. The first source is `aws`: an IAM authentication token presigned locally from the AWS credential chain,
   which Amazon ElastiCache and Amazon RDS for PostgreSQL accept for 15 minutes (`llm.transcript.redis.aws.cache`
   names the replication group; the `aws` extra adds boto3). A token is signed for the region its store runs in: a
   store in another region than the Bedrock calls names it with its own `aws.region` key, else `llm.aws.region`
   applies, else `AWS_REGION`, else what boto3 finds (`AWS_DEFAULT_REGION`, the profile). A missing user, a password beside the token, no TLS, or what the source needs stops the start by name.
   A sign-in that Redis refuses is tried once more after a second with a new token - for a new connection and for
   one that a command opens again - because the first IAM sign-in to ElastiCache after a quiet period was refused
   once and the next accepted. `tests/test_llm_store_auth.py` pins the ElastiCache token against botocore's own
   presigner with fixed credentials and a fixed clock, and the retry over redis-py's own connection class.
   `tests/vectors/llm-store-auth-vectors.json`, the same file in the Node.js pack, holds what both packs say: how
   each store signs in for 30 sets of settings, every refusal that stops the start, and six tokens of the source
   `aws`, which both packs sign to the same text.
2. **The LLM helper's transcript store runs on a Redis Cluster, and follows a failover of a regular Redis that
   swaps the roles.** The maintainer's rule for the family: every Redis client supports a regular Redis with
   replicas for failover and a Redis Cluster for sharding. The store's client was redis-py's for one server:
   pointed at a node of a Redis Cluster, 217 of 322 steps of the store failed with `MOVED` and the audit's sweep
   saw 13 of 40 records. The store now takes the engines' three cluster keys under its own prefix.
   `llm.transcript.redis.cluster.detect: auto`, the default, asks the server which one it is at the first
   command (`INFO cluster`) and uses redis-py's cluster client for a cluster; any other value asks nothing and
   leaves the choice to `llm.transcript.redis.cluster.mode`; `llm.transcript.redis.cluster.nodes` names the
   seeds. Every operation of the store is one command or one script on one key, so the record, its key and the
   scripts are unchanged and a mixed fleet is unaffected. The token sign-in and its one retry apply to every
   node of a cluster. **A failover:** where the old primary of a regular Redis stays up as a replica and a
   connection to it stays open, every write was refused with `READONLY` for as long as the application ran - 36
   of 36 writes after the swap, and no conversation could continue. The store now closes its connections on
   that reply and sends the refused write once more, which the address leads to the new primary; the server
   refused it before running it, so it is not applied twice. The refusal is read in the two forms a server gives
   a script: `READONLY` from Redis 7 on, and inside `ERR Error running script` on an older server. Until the
   address has moved the write is a `503 transcript store unreachable - ReadOnlyError: …`, and the connections
   are opened again at most once a second. Run on Redis 7.4.12 in containers, a cluster of three masters with a
   replica each and a primary with a replica behind a relay that plays a managed primary endpoint: the store's
   322 steps on the primary and on a cluster node, detected and with seeds; the loop contract's 64 cases on
   both, where the released test fails all 64 on the cluster; a role swap with the connection left open (44 of
   44 writes accepted, every conversation continued); connections dropped at a failover and a manual failover
   of a cluster shard (no failed write, as before); a cluster master stopped (four writes to its shard failed
   in the 4.6 seconds until its replica was promoted, and every conversation continued).
   `tests/test_llm_store_topology.py` pins the choice of the client, its settings, the seeds, the sign-in on a
   cluster and the rule, with stand-ins for the server; four of its tests fail with the refusal not read.
   Run with redis-py 8.1.0 and, after the client's update (Changed 2), with 8.2.1.
   **Upgrade note - READ:** with the default `cluster.detect: auto` the store sends one `INFO cluster` at its
   first command. A Redis ACL user that may not run `INFO` gets one WARN line and the client for one server, as
   before; set `llm.transcript.redis.cluster.detect: off` to ask nothing. An installation whose `host` names a
   Redis Cluster now gets the cluster client, which is the purpose. A cluster is database 0:
   `llm.transcript.redis.database` is not applied to it.
3. **`extensions/minimalist-kafka`, Kafka for an application on the pack.** An application subscribes to topics
   and publishes to them as an engine application does (RFC-0022 in the mercury-composable repository; the twin of
   the engines' Minimalist Kafka). It is opt-in: `pip install 'mercury-composable[kafka]'`, copy
   `minimalist_kafka.py` next to the application file and import it.
   **Inbound:** `yaml.kafka.flow.adapter` names a `kafka-flow-adapter.yaml` in the engines' grammar. A pack runs no
   flows, so a binding names its function through the routing rules (`flows: ['default -> task://inbox.intake']`,
   or rules on a header or on a key of the decoded body, with an exact, a wildcard or a `regex:` matcher). The
   function receives the dataset an engine's flow receives - `header`, `metadata`, `body` - and the offset is
   committed after it returns, so delivery is at least once. Version 1 serves `topic`, `group`,
   `serializer: 'json'`, `ttl`, the rules and `dlq-topic`, with the engines' retry keys
   (`kafka.flow.max.retries`, `kafka.flow.retry.backoff.ms`, `kafka.dlq.timeout.ms`): a failure is retried, then
   written to the dead-letter topic with `dlq.origin.topic` and `dlq.error`, and without one the record is dropped
   with a `DATA LOSS` line. A record's `traceparent` continues its trace and its `cid` is the business
   correlation id of the call.
   **Outbound:** `simple.kafka.notification` publishes an event to the topic of its `topic` header - the other
   headers as Kafka headers, the body as bytes or as JSON - and answers when the broker has acknowledged the
   record. **Health:** `kafka.health`, one Metadata request. Its probe reads how the cluster is reached from
   the template - the servers, the client's name, the keys that begin with `security.`, `sasl.` and `ssl.`, and
   `enable.ssl.certificate.verification`. The last was left out at first, since its name begins like no other
   security setting: a template that switched the verification of the server's certificate off had consumers
   that reached the cluster and a health check that reported it as down. A case of the shared vector file now
   holds it in both packs.
   **The client** is `confluent-kafka` over librdkafka, the client family of the Rust engine: the templates
   `kafka-consumer.properties` and `kafka-producer.properties` hold librdkafka's keys, the keys that only a Java
   client has are left out with a line each, and `group.protocol=auto` starts with the consumer protocol of
   KIP-848 and falls back to `classic` once when the broker refuses it. The producer is the client's ordinary
   one, since its asyncio producer sends no headers.
   **Refused by name when the application starts:** a `flow` binding and a `flow://` target, a `topic-pattern`,
   partition pinning, auto-commit, a poll batch size, the Schema Registry and the header-name keys.
   `tests/vectors/minimalist-kafka-vectors.json`, the same file in the Node.js pack, holds the pure half - 67
   adapter files with every refusal, the routing rules, the dataset, the publish, the client's settings and the
   outcome of a delivery - and `scripts/generate-minimalist-kafka-vectors.py` writes it. The routing rules agree
   with the Java engine's `RoutingRuleSet` on the 69 records of the file.
   **Run against a local broker:** a publish through the function, the record back through a binding with its
   trace and correlation id, a refused record on the dead-letter topic, a clean stop. Three runs without a
   working broker changed the code: the asyncio consumer awaits its error callback, so one that is no coroutine
   failed every poll; a client that cannot reach its broker reports every attempt, a consumer about twenty times
   a second, so a line of one kind is written once in 30 seconds with a count (an application with two
   bindings wrote 1,375 lines in 20 seconds without a broker, and now 22); and a broker without the consumer
   protocol is reported as a fatal error whose code says only fatal, so the fallback reads the client's text.
   **Not run:** SASL and TLS against a secured cluster.
   The page is [Minimalist Kafka](docs/guides/minimalist-kafka.md).
4. **`extensions/inbox-dashboard`, the Inbox dashboard's backend.** A gateway of the ask-a-person protocol
   (RFC-0022 in the mercury-composable repository, sections 10 and 12): a standalone application that keeps the
   record of every question, answer and notification an engine publishes, sends a signed-in person's answer to
   the question's resume link, and keeps the comments people leave on a question. It is built beside
   `extensions/agent-question`, which stays until the protocol's retirement step, and it is the backend alone:
   the page that calls it is a later step.
   **Intake:** the Kafka flow adapter binds the question topic and the notify topic to `inbox.intake` under the
   consumer group `inbox-dashboard`. A message is read by the protocol's rule for a consumer, with the engines'
   reasons word for word: the 14 `consume` cases of the engines' contract file, copied byte for byte as
   `tests/vectors/ask-person-protocol-vectors.json`, pass. Every message is a row: a message whose id the inbox
   holds changes nothing, an answer may arrive before its question, and of two answers the earlier one stands
   whichever arrives first.
   **States:** a question is `open`, then `pending` once a person submits an answer here, and `answered` only
   when its answer message arrives from the notify topic; `expired` once its expiry has passed while it was open.
   A reply that the engine does not accept returns the question to `open` with the engine's reason, and a
   question that stays pending past `inbox.pending.timeout` is open again.
   **The token:** a question's `resume` object stays in the row while the question is open or pending and leaves
   it when the wait is over. No call of the API returns it, and no log line holds the token, the link, a
   person's name or a comment's text. A reply follows no redirect.
   **The API** is `resources/rest.yaml` under `/api/inbox/`: the page's configuration, a page of messages with
   filters and a text search, the replay of every change after a cursor, one message with its answer, comments
   and notifications, the stream of changes, the answer, a comment that may ask another person to follow up,
   and the transcripts of a case. The stream's first event is `ready` with its cursor, and without a cursor it
   starts at the present: the inbox is a record that keeps growing, so the list reads what it holds.
   **Who is at the page** is decided by one function, `inbox.identity`, as the authentication function of the
   entries and when each function asks it for itself - an engine that relays a call does not pass this
   application's `rest.yaml`, so no function reads the request's session map. A field installation registers its
   own function under that route. The sample is `inbox.auth`: `none` for development, or `oauth2`, an access
   token validated against the issuer's published keys.
   **The store** is PostgreSQL (`schema/postgres.sql`, in the database of the transcript audit tables) or memory.
   Every write takes one advisory lock for its transaction, so the change sequence is in the order of the
   commits. The rows and the comments after a cursor are read as of one instant, in one transaction that begins
   with a repeatable-read snapshot: read on two snapshots, a comment written between the two statements could be
   told while the row written before it was not, and a reader that went on from the comment's sequence would
   never be told that row. The dashboard deletes nothing; `schema/purge.sql` is the purge an installation
   schedules.
   `inbox.health` reads the store, so `/health` answers DOWN when the database cannot be read. The store is
   open before the Kafka extension starts its consumers: the application registers its own start-up hook
   first, where a consumer that started first could hand a record to the intake before the store of the
   configuration was there.
   `tests/vectors/inbox-dashboard-vectors.json`, the same file byte for byte in the Node.js pack, holds the pure
   half in 498 cases - a connection in a settings case is shown by the names of the configuration, which both
   packs read the same, and without its password - and `scripts/generate-inbox-dashboard-vectors.py` writes it
   with the expected values computed by the extension.
   **Run as a process** against a local broker and a PostgreSQL container, the engine's messages produced to the
   two topics and a stand-in for the resume link: a question answered and commented through the API; a refused
   reply; a link that does not answer; an expiry by the sweep; a redelivery; an answer before its question; three
   refused messages on the dead-letter topic; two instances on one database, where a change written through one
   reached the other's stream within the one-second poll; a store paused for a few seconds, and for longer than
   the adapter's retries, after which the message was a dead letter and was published to its topic again
   without harm. None of 19 tokens, names and texts of the run is in the 793 lines the application logged. On
   the live database 24 questions and their answers, written at the same moment, left every question answered
   in each of 5 runs, and in none of 5 runs with the lock taken out.
   **To know:** a message that the intake refuses, and a message that arrives while the store does not answer
   for longer than the adapter's retries, is written to `inbox-dashboard-dlq`; publishing a dead letter to its
   topic again is safe.
   **Not run:** the `oauth2` mode against an identity provider (a stand-in issuer in the tests), a call relayed
   by an engine over Event-over-HTTP (the request map in the tests), and the application beside a running
   engine, which is the protocol's live drive.
   The page is [`extensions/inbox-dashboard/README.md`](extensions/inbox-dashboard/README.md).

5. **The Inbox dashboard publishes its comments and keeps those of every gateway (step 8 of the build of ADR-0043 in
   the mercury-composable repository, the dashboard's half; schema version 2).** A comment is the protocol's fourth
   message (section 9.7 of the design record): a note on a question, by a person or an agent, which may ask somebody
   to follow up. In version 1 a comment stayed in the dashboard where it was written.
   **Intake:** `inbox.intake` accepts a `comment` of `ask-person/1` from the notify topic and keeps it once, under its
   message's id, with who wrote it, of which kind and through which gateway (`by`), its time as its gateway wrote it,
   and whoever it asks to follow up. A comment may arrive before its question. One without its question, its text or
   its writer is refused, with the engines' reasons word for word: `tests/vectors/ask-person-protocol-vectors.json` is
   the engines' contract file of 109 cases, byte for byte.
   **The comment call:** `POST /api/inbox/messages/{id}/comments` turns a person's comment into a comment message,
   publishes it to the notify topic through `simple.kafka.notification` - the record headers `type`, `spec` and
   `graph_id`, no key - and keeps it then, so the comment that comes back from the topic changes nothing. A broker
   that does not take it within 10 seconds is a 503, `the comment could not be published`, and nothing is kept.
   **Follow-up:** `refer_to` is a name, or `human` or `ai` for a hand-over that names nobody, and it sets the
   question's `assigned_to`. A question is assigned to whoever the latest comment that asks for a follow-up names, by
   the comment's time and then its message's id, whatever the order in which the comments and the question arrive.
   **The store:** `schema/postgres.sql` is version 2. `inbox_comment` gains `message_id`, `kind`, `via` and
   `received_at`, and a unique index on the message's id. Applied to a database of version 1 the file adds the columns
   and marks the comments it finds as a person's, written here; every statement is safe to repeat. The store does not
   open on an earlier version, and its refusal names the file. A comment's write looks for its message's id first,
   inside the write's advisory lock, and inserts then. The writer's role reads `inbox_schema` when the dashboard
   starts, and the file's role comments grant it. `schema/purge.sql` gains a third statement: a comment whose question
   the inbox does not hold goes once the inbox has held it for the retention.
   **Configuration:** `inbox.comment.topic` (`notify-person`) names the topic a comment is published to. Without an
   adapter file a comment is kept and not published, and the boot says so.
   `tests/vectors/inbox-dashboard-vectors.json` is version 2, 536 cases, byte for byte the Node.js pack's: 21 intake
   cases of a comment; 12 new state cases - a comment delivered twice, one that comes back from the topic, one before
   its question, a question that arrives answered or expired, and two comments that ask for a follow-up in either
   order of arrival and at one instant; and 4 cases of the message a comment is published as.
   `scripts/generate-inbox-dashboard-vectors.py` writes it.
   **Run on a live PostgreSQL:** a database of version 1 that held a comment was refused by name, and one without the
   schema by the failure's type; the file, applied twice, brought it to version 2, and its comment read back as a
   person's; every state case ran step by step; 24 comments, each written twice at the same moment, were kept once
   each in each of 3 runs, and failed on the unique index in each of 3 runs with the lock taken out of the comment's
   write. The store of the released dashboard ran on the version 2 database beside this one: each read the other's
   comments and assignments.
   **Run as a process** on a local broker with the Java engine's Playground example and the Java Simple inbox, the
   topics created first: a hand-over written into the question's file became a comment here - by `autopilot`, `ai`,
   through `simple-inbox` - and assigned the question to `human`; a comment written here became a line of the file;
   each gateway held each comment once, and after 40 seconds the notify topic held the two comments and no other; an
   answered question took a further comment; 20 of 20 checks held. With the broker stopped, the call answered 503
   after 10 seconds and nothing was kept. The dashboard's log held no token, no comment's text and no name.
   **Upgrade:** apply `schema/postgres.sql`, then replace the instances. Until the last instance of version 1 is gone,
   a comment that it takes from the topic is ignored and not kept, and a comment written through it is not published.
   The dashboard's Kafka principal needs the right to write to the notify topic.
   **To know:** a comment is published and then kept, so a store that fails after the broker took the comment answers
   503, and the comment is kept when it arrives from the topic; a person who sends it again writes a second comment.
   Who commented is a statement of the gateway that published the comment.
   **Not run:** the `oauth2` mode; a broker with TLS or SASL; a record that the Kafka client delivers after the 10
   seconds; and dashboards of both packs at once.

### Changed

1. **Tests and one README example write out no database URL with a password; no behaviour change.** A
   repository credential scanner reports a database URL that is written out with a user id and a password,
   whatever the password is; the field's gate reported such examples in a design spec of the engine
   repository. Here, `tests/test_mask_url.py` and the graph sandbox's address test put their URL together at
   run time, and the example URL of the live PostgreSQL tests - in three skip reasons and in
   `extensions/llm-helper/README.md` - takes its password from `POSTGRES_PASSWORD`, as
   `extensions/llm-helper/dev/postgres-up.sh` does. The tests assert what they asserted, and the shared
   vector file `tests/vectors/mask-url-vectors.json` is unchanged.

2. **The `redis` extra asks for redis-py 8, and the transcript store was run again with its newest release (the
   maintainer, 2026-12-18).** The extra and the `dev` group say `redis>=8,<9`, where they said `>=5,<9`: the
   store's two clients, for one server and for a Redis Cluster, are developed and run with redis-py 8, and the
   older major versions were never run on a cluster. The helper drops its one fallback for redis-py 5 and the
   notes on the older versions. Run again with redis-py 8.2.1 on Redis 7.4.12 in containers, a cluster of three
   masters with a replica each and a primary with a replica behind a relay: the store's operations on the
   pair, on a cluster node and from two seeds (322 steps each, none failed, where the client for one server
   forced onto a cluster master failed 177); the loop contract's 64 cases on the pair and on a cluster node; a
   role swap with the connection left open (44 of 44 writes accepted, where the helper before the cluster
   change had 36 of 36 refused with the same client); connections dropped at a failover and a manual failover
   of a cluster shard (no failed write); a cluster master stopped (one write to its shard failed in the 4.9
   seconds until its replica was promoted, and every conversation continued). The `dev` group asks for
   `fakeredis[lua]>=2.41`: with fakeredis 2.40.0 and redis-py 8.2.1, 68 tests fail inside the stand-in, and
   with 2.41.0 the suite passes.
   **Upgrade note - ACTION:** an application that installs the `redis` extra beside a pin on redis-py 5, 6 or
   7 moves the pin to 8. redis-py 8 needs Python 3.11, which is this package's floor.

3. **The package asks for aiohttp 3.14.5, the release it is developed and run with (the maintainer,
   2027-01-01).** The dependency says `aiohttp>=3.14.5,<4`, where it said `>=3.10,<4`. CI installs the newest
   aiohttp, so the older releases that the bound allowed were never run, and with them the host did not do
   what its tests hold. With aiohttp 3.10.0 to 3.11.18 a host without REST automation served no file of the
   static content folder: a response object counts as false there, so the host went on to the landing page
   or to the 404. With a release before 3.14.0 a request body of exactly the limit, 16777216 bytes, was
   refused with the 413 of a body over it. The REST and static content tests on Python 3.11: 5 failed with
   aiohttp 3.10.0 and with 3.11.18, 1 failed with 3.13.5, and none with 3.14.0 and with 3.14.5. No code is
   changed.
   **Upgrade note - ACTION:** an application that pins aiohttp below 3.14.5 moves the pin. aiohttp 3.14.5 runs
   on Python 3.11, which is this package's floor.

### Fixed

1. **A query value with an encoded `%` arrives as it was sent (issue #126).** The REST edge decoded the query string
   twice, so `?next=https%3A%2F%2Fshop.example%2Fs%3Fq%3Dred%2520shoes` reached the function as `...?q=red shoes`
   instead of `...?q=red%20shoes`. Each name and value is now decoded once, as in the Java engine, for a function
   and for the static content filter. `AsyncHttpRequest.query_string` is now the raw query string the guide
   describes; it was the decoded one, so a function that parses it itself has to decode it.
   **Upgrade note - ACTION:** a caller that encodes a value twice to get round this now encodes it once.

2. **An error the REST edge answers carries the entry's CORS headers (issue #129).** A timeout (408), a refused
   sign-in (401, or the status the authentication function raises), a body the edge refuses (400, 413), a service
   not reachable (503), a failure an interceptor sends as its only reply and a reply that cannot be rendered (500)
   left out the `headers` lines of the entry's `cors` block, so a browser on another origin hid the status and the
   message from the page. They are now on these answers too, as in the Java engine and as the guide says.

## Version 4.12.33, 12/10/2026

The pack's half of the engines' 4.12.33, in lockstep with the Node.js pack. The pack had nothing to catch up at the
engines' 4.12.32 and moves from 4.12.31 to 4.12.33. **Credentials and personal data in the log (ADR-0040 in
mercury-composable, raised as RFC-0019):** the pack masks what its own lines write, as a best effort, by the rules of
the two engines. The trace path is the method and the path (Security 1); a URL in a line is written by `mask_url()`
(Security 2); an endpoint that holds a user id and a password is refused, and so are `ask.reply.url` and a graph's
entry, which takes `headers` for a credential (Security 3 and 6, Added 4); the host's access line leaves the query
string out (Security 4); a trace record is written whatever the log level says (Security 5); and
`extensions/log-masking` is an elective filter for an application's own lines, on the logger's new hook (Added 1 to
3). **Traces:** the answer of a function that answers for itself carries its execution, and a record holds the
annotations of its own execution, under `annotations` (Fixed 1 to 3). **The LLM helper's stores:** a health check
for the transcript store and one for the audit store (Added 5), and the audit store and the question record are
reached once their database answers, even when it did not answer at start (Fixed 5 and 6). Also: the line for a
failure that no caller waits for writes a structured error body as JSON (Fixed 4), the README's Scope section
(Changed 2), and two local code-quality rounds with no behaviour change (Changed 1 and 3). Driven live from both
engines through this pack on 2026-12-06, with the released 4.12.31 as the control: the log rules and the filter
(`log-content-live-drive.md` in the engine repository). Merged after that drive and not driven from an engine:
Added 4 and 5, Fixed 4 to 6 and Security 6; the stores' health checks were driven against Redis and PostgreSQL in
containers.

**Upgrade notes - ACTION:** an application that put a user id and a password into a `PostOffice` endpoint passes
the credential as `security_headers`, and one that put them into `otel.exporter.otlp.endpoint` moves them to
`otel.exporter.otlp.headers` (Security 3); an installation that put them into an entry of `ask.graphs` sends an
access token in the entry's `headers`, and one that put them into `ask.reply.url` takes them out (Security 6,
Added 4). **READ:** a trace path and the host's access line hold no query string (Security 1 and 4); an application
that runs at `WARN` or `ERROR` writes its trace records (Security 5); a log query that reads `notes` of a
`distributed.tracing` record reads `annotations`, the record of a request-response call to an interceptor gains
`exec_time`, `span_id` and its annotations, and a function that returned an envelope carrying annotations answers
without them (Fixed 1 to 3); a log query that reads a map or a list from the line of a failure that no caller waits
for reads JSON (Fixed 4); under `mercury-serve`, a file in the application's folder that has the name of an
installed module is the one imported (Added 3); an installation with its own `application.yml` adds the two health
routes to its health dependencies to see them in `/health` (Added 5). Each entry carries its own note.

### Added

1. **`extensions/log-masking`, an elective filter for the logger.** The pack masks what its own lines write
   (Security 1 to 5); what the lines of an application's functions hold is the application's to know. The extension
   applies the rules of a `log-masking.yaml` file to a line before the pack's handler writes it: to a line's message
   after its arguments are formatted, to each text value of a structured message such as a trace record, and to the
   text of an attached exception, its cause, its notes and the members of a group. A rule has a `name`, a `pattern`
   and an optional `replacement` (`***`) and `ignore.case`; it replaces what its pattern matches or, when the pattern
   has a capture group, its first group only, so `password=sample-word` is written `password=***`. A text longer
   than `masking.max.length` (8192) is written cut at that length, with a mark. An application copies
   `log_masking.py` next to its file and a rule file into its `resources` folder and calls `log_masking.install()`;
   a rule file that is not there, or that holds a rule which cannot be used, stops the start by the rule's name. The
   Python twin of the Java engine's `extensions/log-masking` and of the Rust engine's `mercury-log-masking` crate
   (RFC-0019 in mercury-composable), with the same rule file, the same sample and the same vector file,
   `tests/vectors/log-masking-vectors.json` (27 texts, 6 structured messages and 15 refused rule files). It is
   elective and a best effort: nothing is filtered until an application adopts it, it masks what its rules match
   and nothing else, and the sample file is a few rules to start from. It does not reach the `context` block of the
   JSON formats, the frames of a stack trace, a line that a library prints without the logger, an exported span or
   the transcript audit store. Measured through a handler that formats each line and writes nowhere: about 155,000
   lines per second without the filter and about 85,000 with the four sample rules. The guide is *Log Masking*.
   **Upgrade note:** none - nothing changes for an application that does not adopt it.
2. **`add_log_filter()`, the hook of the pack's logger.** It adds a filter - a `logging.Filter`, or a callable that
   takes the record - to the handler that the pack installs on the root logger, through which every line of the
   application passes, the trace records included. A filter that an application added stays when logging is set up
   again. **Upgrade note:** none.
3. **A module next to the application file is importable under `mercury-serve`.** `mercury-serve app.py` puts the
   folder of `app.py` first on the module search path, as `python app.py` does, so an application imports a file
   beside it - the copy of `log_masking.py` among them - under either command. **Upgrade note:** read - under
   `mercury-serve`, a file in the application's folder that has the name of an installed module is now the one
   imported, as it is under `python app.py`.
4. **An entry of `ask.graphs` takes `headers`.** An engine entry that needs authentication had one place for a
   credential, its URL, which is now refused (Security 6). An entry of the list form takes `headers`, a map of
   header names to values, and the reply endpoint sends them with the re-advice and the resume, beside
   `x-correlation-id`, `content-type` and `accept`, which are the reply's own and which an entry may not set. A
   name is an HTTP header name, read without regard to case; a value is a text of printable ASCII characters. A
   value and the `entry` take a `${NAME:default}` reference, which a list entry did not resolve before, so a token
   stays in an environment variable. A header whose variable is not set, a name set twice and a `headers` that is
   no map stop the start by a text that names the graph and the header and never a value, and no line and no
   health answer writes a header's value. The `id=url` text of a `-D` override names entries alone. The shared
   vector file, `tests/vectors/ask-person-vectors.json`, is version 6, the same file in the Node.js pack: 7 cases
   of a re-advice and 2 of a reply with an entry's headers. **Upgrade note:** none - an entry without `headers`
   is read as before.

5. **The LLM helper has a health check for each of its two stores (issue #107).** `llm.health` tells whether a
   call to the model could be sent and connects to no store, so a transcript store or an audit store that
   refused the helper's sign-in left `/health` at `UP` while every loop turn answered
   `503 transcript store unreachable` and the audit's failures showed in the log alone. Two functions follow the
   maintainer's rule for a data store's health check - the lightest means to test that the database is
   available, signed in with the credentials the store is given: `llm.transcript.health` sends `PING` through
   the transcript store's own client, and `llm.audit.health` runs `SELECT 1` on a connection of the audit
   store's own pool. A check holds no credential and opens no connection of its own, and its result is not
   cached. A store that is not configured answers that it is not in use. A store that does not answer is a 503
   that names the failure by its type and the database's SQLSTATE and never by the driver's message, which names
   the host, the port and the user; the log has its first line, one line for each kind of failure since the
   store last answered and one when it answers again. A check answers within
   `llm.transcript.health.timeout.ms` (one second), whatever the store's own timeout is, and one probe is in
   flight per store; a probe that outlasts the deadline is left to end, so the log names the cause when a
   client retries a refused sign-in for longer than that. The shipped `application.yml` lists both under
   `optional.health.dependencies`, so a store that does not answer is reported and `/health` stays `UP`; an
   installation lists one under `mandatory.health.dependencies` to let it decide `/health`, and the README says
   what that means while `/livenessprobe` follows `/health`. The Node.js pack's helper has the same two checks,
   with the names of its own drivers' errors in a reply, and `tests/vectors/llm-health-vectors.json`, the same
   file in both packs, holds what both answer: 17 cases of checks against a store that answers, fails, hangs or
   answers late, and 11 values of the deadline's key at start. Not in this change: the audit's lag.
   **Upgrade note:** read - an installation with its own `application.yml` adds the
   two routes to `optional.health.dependencies` or `mandatory.health.dependencies` to see them in `/health`; a
   probe of a container manager needs a timeout above the sum of the checks' deadlines.

### Fixed

1. **The answer of a function that answers for itself carries its execution.** An interceptor answers through its
   reply address, and the caller writes the trace record of a request-response call from that answer. An answer that
   a handler built and sent with `registry.send_event()` carried nothing of the execution: the record held no
   `exec_time`, no `span_id` and no annotations, and an engine that called the function through `/api/event` read an
   answer without them. The answer carried no trace either, so a function that received it through a reply route ran
   untraced. An unmarked envelope sent from inside an interceptor's execution to the request's reply address now
   takes the execution's span, its annotations and the time since the execution started, and the sender and the trace
   where it has none; the error envelope of an uncaught exception takes them too. An envelope to another route is not
   touched, a stream's segments stay the stream writer's, and an answer passed on from another function keeps that
   function's `exec_time` and sender. For a request-response call that arrives at `/api/event`, the host now writes
   the function's round-trip record for an interceptor as it does for a function that returns its answer, also when
   the call times out; a call without the `rpc` tag keeps the one record its execution writes. The twin of the
   engines' fix for their HTTP client (mercury-composable #715 and #716). Not covered: a handler that returns before
   its answer is sent - the worker's own record, written for a call with a reply route, holds the time until the
   handler returned. **Upgrade note:** read - the record of a request-response call to an interceptor gains
   `exec_time`, `span_id` and its annotations; a wire request-response call to an interceptor leaves one more record,
   the function's; a function that an interceptor answers through a reply route is traced, as the child of the
   interceptor's span.
2. **A caller's trace record holds its annotations under `annotations`.** The record that the caller's side writes
   for a request-response call - the `PostOffice` for a local call, the host for a wire call - has held the
   responder's annotations under the key `notes` since the record was introduced in 4.12.30. Every other record, the
   Node.js pack and the engines write `annotations`, and the OpenTelemetry forwarder reads that key, so the
   annotations of such a call were on the log line under another name and on no exported span. **Upgrade note:**
   read - a log query that reads `notes` of a `distributed.tracing` record reads `annotations`.
3. **An answer carries the annotations of its execution, and no others.** The worker merged the execution's
   annotations into those of an envelope that a function returned, so a key that the envelope carried and the
   execution did not write stayed on the answer. The Node.js pack merged them the other way round: a key that both
   wrote ended with the execution's value here and with the envelope's value there. The Java engine's worker does
   neither. A returned envelope transports its body, its headers and its status, and the answer's annotations are
   those the execution wrote; the Rust engine does the same. Both packs now follow that rule, with or without a
   trace, for a returned answer and for the answer an interceptor sends. **Upgrade note:** read - a function that
   returned an envelope carrying annotations, such as the reply of a call it passed on, answers without them; an
   annotation is written with `annotate_trace()`.
4. **The line for a failure that no caller waits for writes a structured error body as a JSON string.** When a
   function fails and nothing waits for its answer, the worker writes
   `Async event <route> ended with status <n> - <body>`, and the host writes
   `Interceptor <route> ended with status <n> - <body>` for an interceptor. A body that is a map or a list was
   written as Python prints it, `{'reason': 'sample'}`, where the Node.js pack wrote `[object Object]` for a map
   and a list's items joined by commas. Both packs now write a map or a list as one JSON string, compact and with
   its characters as they are, `{"reason":"sample"}`, and a text as before - the Java engine's worker writes the
   error's text in that place. **Upgrade note:** read - a log query that reads a map or a list from that line
   reads JSON.

5. **The transcript audit store is reached once its database answers, even when it did not answer at start.** The
   helper opened the store's connection pool and waited for its first connection, `llm.transcript.audit.postgres.timeout.ms`
   (5 s). psycopg_pool closes a pool whose wait gives up, and a closed pool cannot be opened again, so a database that
   was down, slow or refusing the sign-in when the helper started was never written to: every write and every sweep
   failed with `PoolClosed` until the process restarted, although the log said "the sweep repairs what the outage
   defers". The pool is now opened without waiting, so it keeps connecting in the background, and the first connection
   is checked apart, which raises without closing it. A test opens psycopg_pool's own pool against a port where nothing
   listens and checks that it stays open. **Upgrade note:** none.

6. **The question record is reached once its database answers, even when it did not answer at start.** The
   ask-person extension opened the record's connection pool and waited for its first connection,
   `ask.audit.postgres.timeout.ms` (5 s). psycopg_pool closes a pool whose wait gives up, and a closed pool cannot
   be opened again, so a database that was down, slow or refusing the sign-in when the application started was
   never written to: every wait, advice and answer, and every sweep of the expired waits, failed with `PoolClosed`
   until the process restarted, although the start treats a database that does not answer as an outage ("the
   writes then fail by type until it does"). The pool is now opened without waiting, so it keeps connecting in
   the background, and the first connection is checked apart, which raises without closing it - the defect and
   the change of item 5, in the one other store that opens its pool that way and keeps running. The
   agent-question app is not affected: it stops when its database does not answer at start. Tests open
   psycopg_pool's own pool against a port where nothing listens, by itself and through the extension's start,
   and check that it stays open. **Upgrade note:** none.

### Changed

1. **Code quality: the findings of a local SonarQube and IDE round (2026-12-06) on this release's code, with no
   behaviour change** - beside the Node pack's round of the same day. Two functions above the cognitive-complexity
   threshold of 15 are split along their seams, every check in the order it ran: the stand-in of an exception in
   `extensions/log-masking` (its cause and context, its notes, a group, a plain exception), and the host's dispatch to
   an interceptor (a first reply that did not come in time, and the single-shot reply). In the extension a rule's
   spans, a map and a list are copied without a variable that is `None` until the first change, which the IDE could
   not follow; what is written is the same, and so is the object that is returned when nothing changed. In the tests a
   `pytest.raises` block holds the one call that must raise (six blocks), and an attribute of an extension's module is
   replaced through `set_attribute()` of the new `tests/patching.py` (142 calls in nine files). Those modules are
   loaded from a file path; an IDE reads the literal name in `monkeypatch.setattr(module, "name", value)` as a
   reference and reported each one as unresolved; the helper passes the name as an argument, and pytest still refuses
   a name that the module does not have. One finding is kept and says why on its line: the static-content filter's
   `log.error`, one line without a traceback as the engines write it, where the analyzer asks for
   `logging.exception()`. **Upgrade note:** none.
2. **The README's Scope section describes the extensions as they are.** It had not followed four changes: the
   MCP binding was "one composable route per allowlisted remote tool", where a tool is a composable function
   bound in code; the agent tools were listed without the knowledge-graph tools; the ask-a-person main flow was
   "keeping no store", where it holds no state of a wait and keeps the question record; and the agent-question
   app was "a store-and-forward channel", where it is the backend of the React UI and reads that record.
   Documentation only. **Upgrade note:** none.
3. **Code quality: the findings of a local SonarQube and IDE scan (2026-12-10), with no behaviour change.** In
   `extensions/ask-person` the reading of an entry's `headers` was above the cognitive-complexity threshold of 15:
   the checks of one header are a function of their own, `_entry_header`, each in the order it ran with its
   message, as the Node.js twin has them; the pattern for a `${NAME}` reference loses an escape it did not need;
   and two places tell an IDE the type it could not follow - a local for the settings that `configure()` returns,
   and a message's `kind` checked to be a text before it is looked up. In `extensions/llm-helper` the `href` of
   the three health functions' info maps is one constant. In `tests/test_llm_store_health.py` the pool that has no
   connection to give is a context manager of its own with no statement after its `raise`, the stand-ins of the
   drivers' errors are built by the name of their type, so the file imports no driver, and the scripted store
   records the statements it is given. **Upgrade note:** none.

### Security

The pack's half of RFC-0019 in mercury-composable, credentials and personal data in the application log: the pack
writes its own lines by the rules of the Java and Rust engines. The masks are a best effort, and
*What the log holds, and what the pack masks* in the configuration, logging and actuators guide lists what is
written as it is.

1. **The trace path is the method and the path.** At a `rest.yaml` entry the edge built the trace path from the
   method, the path and the query string, so a token or a person's identifier in a query parameter went into the
   `path` of every trace record of the request, into `trace_path` in the `context` block of the JSON log formats,
   into the `path` attribute of an exported span and into the `trace_path` column of the transcript audit store.
   The trace path is now `GET /api/profile/100`: the query string and a fragment are left out, as at the engines'
   edge, and a function reads its parameters from the request as before. **Upgrade note:** read - a log query or a
   dashboard that reads a query string from a trace path finds none; the request's parameters are in the function's
   input.
2. **A URL in a line is written by one rule, `mask_url()`.** A user id and a password become `***`, and the query
   string and the fragment are left out. The function is public and reads a text, so it takes a `redis://`, a
   `mongodb://` and a `jdbc:` URL as it takes an `https://` one; `tests/vectors/mask-url-vectors.json` is the file
   the two engines and the Node.js pack hold too. The pack's lines that wrote a URL as configured now go through
   it: the start-up line of the OpenTelemetry forwarder, the line of `ask-person` for a graph that does not answer
   and its start-up line, and the refusals that quote `otel.exporter.otlp.endpoint` and `tools.graph.uri`.
   **Upgrade note:** none - a line names the same host and path.
3. **An endpoint that holds a user id and a password is refused.** `PostOffice` sent such an Event-over-HTTP
   endpoint's credential as HTTP basic authentication, and a malformed one was repeated in the HTTP library's error
   text; the Node.js pack's runtime refuses such a URL by a text that repeats it. A call to an endpoint such as
   `http://user:password@peer:8085/api/event` is now refused with a 400 before anything is sent, by the engines'
   text: `Event-over-HTTP target must not contain a user id or a password - send an access token or an API key in a
   request header`. The same for the OpenTelemetry forwarder: `otel.exporter.otlp.endpoint` with a user id and a
   password stops the start, by a text that names the key and `otel.exporter.otlp.headers`. **Upgrade note:**
   action - an application that put a user id and a password into a `PostOffice` endpoint passes the credential as
   `security_headers`, and one that put them into `otel.exporter.otlp.endpoint` moves them to
   `otel.exporter.otlp.headers`.
4. **The host's access line leaves the query string out.** The host ran with the HTTP library's default access
   logger, which writes the request line of every request at INFO, query string included, and the `Referer` header
   as it arrived. The line keeps its logger, `aiohttp.access`, and its shape; the request target is written without
   its query string and the `Referer` header by the rule for a URL. **Upgrade note:** read - a log query that reads
   a query string from the access line finds none.
5. **A trace record is written whatever the log level says.** The record was an INFO line under the root level, so
   `LOG_LEVEL=WARN` silenced every trace record of the application together with its INFO lines. The
   `distributed.tracing` logger now has the level INFO of its own, as the engines write the record at any level.
   The record still passes through the logger and its handler, so a filter there reads it. **Upgrade note:** read -
   an application that runs at `WARN` or `ERROR` writes its trace records from this version on; whether a request
   is traced stays the `tracing` flag of its `rest.yaml` entry and the caller's trace.

6. **A user id and a password in `ask.reply.url` or in a graph's entry stop the start.** The resume link is
   `<ask.reply.url>/ask/<ticket>`. It goes to every channel, into the `link` column of the question record and
   into the result that `person.ask` returns to the graph, and `ask.health` answers with its base, so a credential
   in that setting went to each of them; the mask of (2) covered the log alone. The `entry` of a graph in
   `ask.graphs` is the engine's address, and the HTTP library sent a user id and a password in it as HTTP basic
   authentication. Both now stop the start, by the rule of an Event-over-HTTP target (3) and by a text that names
   the key - for an entry, the graph - and never the URL:
   `ask.reply.url must not contain a user id or a password - a person signs in through ask.reply.auth` and
   `ask.graphs: the entry of <id> must not contain a user id or a password - send an access token in the entry's
   headers`. **Upgrade note:** action - an installation that put a user id and a password into an entry of
   `ask.graphs` sends an access token in the entry's `headers` (Added 4); one that put them into `ask.reply.url`
   takes them out, and a person signs in through `ask.reply.auth`.

## Version 4.12.31, 11/30/2026

The pack's half of the agent work the engines release as 4.12.31, in lockstep with the Node.js pack, and the pack as an
application server. **The audit:** every model turn of an agent loop is recorded in a transcript audit store on
PostgreSQL, off the turn's path (Added 1; ADR-0035 in mercury-composable); a single call without tools joins it behind
a switch (Added 11), and so do the questions, answers and advices of ask-a-person (Added 8). **Tools for an agent
loop:** twelve built-in tools - files inside one workspace, the web inside an allowlist, a knowledge graph inside one
database and a clock - each with a published catalog row (Added 2 and 3; ADR-0036), and recipes for the tools of
existing MCP servers (Added 4). **Ask a person:** `person.ask` carries a loop's wait to a person and brings the
decision back through a signed resume link (Added 5), and the agent-question app is the inbox, with its React UI
(Added 6 and 9, Changed 1 to 4). **Documents:** a single `llm.chat` call takes images and PDF pages by reference
(Added 12), and the helper takes uploads into the folder they are read from (Added 14). **The application server:**
`rest.yaml` is the router of a Python application as it is of an engine application (Added 13 and 14, Changed 10,
Documentation 1), the host serves static content (Added 7) and tells an application when it starts to stop
(Added 10). **One rule for a value:** every YAML file is read by YAML 1.2.2, and a setting, a number, a time and a
switch are read by one rule in both packs, a wrong value stopping the start by its key's name (Fixed 4 to 12). The
floor is Python 3.11 (Changed 9). Driven live from the engines through this pack: the transcript audit store, the
agent tools, ask-a-person with its UI, and a pack's functions as the provider of a hot-deployed graph
(`transcript-audit-live-drive.md`, `agent-tools-live-drive.md`, `ask-a-person-live-drive.md`,
`agent-question-ui-live-drive.md` and `hot-deploy-live-drive.md` in the engine repository).

**Upgrade notes - READ:** a configuration file is read by YAML 1.2.2: `yes`, `no`, `on` and `off` are text and `010`
is 10, so a switch or a flag written that way stops the start (Fixed 11); the LLM helper reads its settings when it
starts, so a wrong value it never exercised stops the start (Fixed 9); an installation on Python 3.10 stays on 4.12.30
(Changed 9); a `-D` value that held a literal `${...}` is resolved (Changed 6); the distributions carry the license as
`LICENSE` (Changed 12). For an application that ran the unreleased extensions from `main`, the entries under Fixed and
Changed carry their own notes, `graph.ingest`'s first (Fixed 3).

### Added

1. **The transcript audit store: a durable, queryable record of every model turn (RFC-0012 in mercury-composable).**
   The LLM helper's transcript store is a working store - its time to live is the transaction's, and `retention` deletes
   a record at the end of the run by default - so an audit had no store to ask. `llm.transcript.audit: postgres` adds
   one beside it. Every turn is recorded asynchronously, off the turn's path: after the compare-and-set accepted a turn,
   `llm.chat` sends one local event to `transcript.audit`, a private composable function of the helper's process with one
   instance, whose mailbox orders the writes and the end-of-run check of a conversation without a lock. The function
   reads the working record - version 2 now, carrying each turn's facts inside the same compare-and-set (trace id and
   path, correlation id, the UTC bounds of the model call, outcome, usage) with the system prompt, the catalog and the
   graph context stored once - and writes the rows PostgreSQL lacks: a conversation row (identity, status, turn count,
   times, token totals, the first-turn snapshot) and a turn row per model turn (the messages the turn sent as `request`,
   the assistant content blocks as `response`, the normalized `calls`), the provider's format as sent and as returned.
   A closing turn sends the integrity check behind its write: the turns the record holds are counted against the rows
   the store holds, the missing ones written, and only then is the working record released to the `retention` it
   carried (`0` deletes it); until then it waits with `llm.transcript.audit.grace` (`1d`). A sweep
   (`llm.transcript.audit.sweep.ms`, 60 s, one replica per interval on Redis) sends a check for every record whose
   audited mark - a third hash field beside `turn` and `record` - lags its turn count: the runs the loop stopped and the
   writes a dying process lost. A failed write is logged by type and SQLSTATE, never by content, and never refuses a turn.
   The `postgres` extra adds psycopg 3 (`pip install 'mercury-composable[llm,postgres]'`); a configured driver that is not
   installed stops the application by name, a database that does not answer at boot is logged and repaired by the sweep.
   `extensions/llm-helper/schema/postgres.sql` and `purge.sql` ship the reference schema and the purge (retention and
   purge are the installation's; `expires_at` is written from `llm.transcript.audit.retention`, `365d`),
   `dev/postgres-up.sh`, `postgres-down.sh` and `audit-purge.sh` the development setup on Colima with pgweb as the SQL
   browser. `llm.chat` records the loop's `x-graph-id` and `x-node` headers at the first turn; `llm.health` reports
   `transcript_audit`. Pinned by `tests/test_transcript_audit.py` (28 tests on the memory store and a recording fake of
   the connection pool) and a live test gated on `LLM_TRANSCRIPT_AUDIT_TEST_URL`; the shared loop vector file is
   unchanged, since the audit is a side effect of a turn and not part of the loop contract. The Node.js pack carries
   the twin. **Upgrade note:** none without `llm.transcript.audit`. A record saved by the previous helper (version 1)
   continues under the new one; its turns before the upgrade carry no facts, and the check logs them as unaudited.

2. **The built-in agent tools: files inside one workspace, the web inside an allowlist, and a clock (RFC-0013 in
   mercury-composable, build plan step 1).** `extensions/agent-tools/agent_tools.py` serves seven composable functions
   an agent loop names in its tool catalog: `file.read`, `file.write` (the one writer, `write: true`, `create` the
   default and refusing an existing file), `file.list` and `file.search` inside `tools.file.root` - every path
   relative to the root, resolved with symbolic links followed and refused outside it, hidden entries invisible unless
   `tools.file.hidden=true`; `web.fetch` and `web.crawl` inside `tools.web.allow` - https unless a host is listed with
   `http://`, the host resolved and checked against the loopback, private, link-local and multicast ranges before the
   request is made to the checked address, every redirect checked again, the body cut at `tools.web.max.bytes`, HTML
   reduced to readable text or Markdown by a small in-house parser, a crawl same-host, breadth-first, `robots.txt`
   honoured, bounded by pages, depth, an include prefix and a delay; and `time.now`. A tool whose sandbox is not
   configured does not register, so an unconfigured tool is a 404 to the loop's pre-flight check; every refusal is a
   400 naming the rule and the key, which the loop returns to the model as the call's error. Each tool ships its
   catalog row - the name the model sees, the description, the closed input schema, the route and the write mark - as a
   constant, as a file under `extensions/agent-tools/catalog/` (shared byte for byte with the Node.js twin) and through
   `python agent_tools.py describe`, which also says what registers under the current configuration. `tools.health`
   reports the registered routes, the workspace and the allowed sites. No new dependency: aiohttp fetches, the standard
   library parses. Pinned by `tests/test_agent_tools.py` (97 tests: a workspace with an escaping link, a fixture site
   served in-process with redirects to private and foreign hosts, the allowlist and address rules without a network).
   The knowledge-graph tools and `file.extract` follow as step 2, the Node.js twin as step 3.

3. **The knowledge-graph tools and `file.extract` complete the built-in agent tools' version 1 (RFC-0013 build plan
   step 2).** `graph.schema`, `graph.query`, `graph.write` and `graph.ingest` reach one graph database over the Bolt
   protocol (`tools.graph.uri`; the `graph` extra installs the official driver, which reaches Neo4j and Memgraph alike)
   in openCypher: the reads register when the URI is set, the writers only with `tools.graph.write=true`, and `DELETE`,
   `DETACH DELETE` and `DROP` are refused unless `tools.graph.delete=true`. The schema comes from the database's own
   procedures (Neo4j's `db.schema.*`, else Memgraph's `schema.*`) with counts; a query runs in a read transaction, is
   refused before sending when it carries a write clause outside a string or a comment, and returns its rows capped by
   `tools.graph.max.rows` with nodes, relationships and paths rendered for the model; a write returns the counters; an
   ingest merges a model's extraction - nodes by key and label, relationships between existing keys, every value a
   parameter, `source` stamped on each - idempotently, in one transaction that checks the endpoints before any
   relationship is written. Every statement carries the configured timeout server-side; a database failure comes back
   by its own code as a 400 the model can act on, a timeout as a 408, an unreachable database as a 503 logged by type
   only. `file.extract` (PDF and Word to text with page markers, a page range and a character cap; HTML and text files
   too) registers with the file tools when the `documents` extra (`pypdf`, `python-docx`) is installed.
   `dev/graph-up.sh` and `graph-down.sh` run Neo4j Community on Colima for development; the live test runs against it
   when `TOOLS_GRAPH_TEST_URI` is set. The five new catalog rows join the `catalog/` folder and `describe`.

4. **Recipes for tools from existing MCP servers (RFC-0013 in mercury-composable, step 5).**
   `extensions/mcp-binding/resources/mcp-recipes.yml` holds one ready server-file entry for each server of the engines'
   page *Tools from MCP Servers* - the reference servers Git, Time, Fetch and Filesystem (`uvx` and `npx`, versions
   pinned), Neo4j's Cypher server, GitHub's hosted server and Playwright's browser - with every environment-specific
   value a `${NAME:default}` reference and every credential a reference without a default. The binding does not load
   the file; an entry is copied into `mcp-servers.yml` and its tools declared with `bind` as before.
   `tests/vectors/mcp-recipes.json`, shared byte for byte with the Node.js pack, pins the input-schema digests of all
   seven servers (95 tools, read 2026-11-18 through both packs' `describe`, identical; GitHub's hosted server with a
   maintainer's token - 39 tools of its three default toolsets, 22 of them under the read-only header), and
   `tests/test_mcp_recipes.py` loads the recipes file on every run and, with `MCP_RECIPES_LIVE=1`, starts each server
   through the binding's own probe and compares the digests (GitHub's when `GITHUB_MCP_TOKEN` is set, in both modes), so
   a recipe that rots fails by name.

5. **Ask a person, the main flow (RFC-0014 in mercury-composable, build plan step 1).**
   `extensions/ask-person/ask_person.py` serves `person.ask`, the composable function a graph's hold path calls before
   it suspends for a person: the message names the graph (`graph_id`, `description`, `node`), the transaction
   (`correlation_id`, `turn`), the waiting `calls` as the loop returned them and the suspension's `ttl`; the function
   issues a signed, stateless ticket (`v1.<payload>.<mac>`, the canonical payload and its HMAC-SHA256 under
   `ask.ticket.key`, a previous key verifying after a rotation), builds the resume link and sends the whole message as
   one event to every route in `ask.channels` - the agent-question app's intake, a chat poster, a mail sender, a topic
   publisher - knowing nothing of what a route does with it; a channel that fails is logged by type and never fails the
   hold. A third kind, `advice`, is a notification with no decision (a status update of a long run, an acknowledgement
   after a response): no ticket, no link. The resume link opens the wait on the process's reply page, `GET
   /ask/{ticket}`, read from the engine by the reference graph's re-advice and never resuming - link unfurlers click
   links; `POST /ask/reply` with `{ticket, decisions}` - a person's browser, or a channel app under its bearer with
   `decided_by` - verifies the ticket, maps the graph id to the engine's entry through the `ask.graphs` allowlist (never
   to an address a message told it), prefixes who decided and when to each tool call's note, sends the resume (`{turn,
   decisions}` with the correlation id) and returns the engine's outcome; an expired ticket is a 410 without a call to
   the engine. Who may answer is `ask.reply.auth`: `none` in development, `proxy` (the gateway's trusted header, the
   installation's SSO) or `oauth2` (an access token validated against the issuer's published keys; the new `ask` extra
   adds PyJWT). The host gains `Platform.add_routes`, the hook an extension mounts its own pages and streams with, after
   the host's paths and before the catch-all. Pinned by `tests/vectors/ask-person-vectors.json` (72 cases: the ticket
   issued, verified, tampered, expired and rotated; the message validated and the event built; the re-advice and the
   resume requests; the outcomes), shared byte for byte with the Node twin, and `tests/test_ask_person.py` (the function
   on the bus with channels that take, refuse and miss the event; the page and the endpoint against a fake engine; the
   three auth modes with a signed token; the hook). **Upgrade note:** none - `add_routes` is additive.

6. **The agent-question app: a store-and-forward inbox for the person an agent asks (RFC-0014, build plan step 3).**
   `extensions/agent-question/agent_question.py` is a standalone application on the package and the first channel of the
   ask-a-person design, standing beside a chat, a mail server or a topic as one channel among equals; the main flow
   (`person.ask`, step 1) knows nothing of it and sends it the message event like any route. `agent.question.inbox` is
   the intake: a wait (an approval or a question) is upserted on `(graph_id, correlation_id, turn)`, so a re-advice for
   the same turn updates the card rather than adding one, and an advice (a status update, an acknowledgement, an
   outcome) is appended; the row is committed before any push. The person's side runs under the host through
   `Platform.add_routes`: `GET /questions/app` is the page, `GET /questions?since=<seq>` the replay a reconnecting
   device calls first - every row that changed since its cursor, with the cursor to continue from - and `GET
   /questions/events` the stream a connected device holds, each event carrying a changed row and `Last-Event-ID` the
   same cursor, so a browser's reconnect misses nothing. The person selects which card to answer, in any order; the
   card's button automates the click: `POST /questions/{id}/decide` posts `{ticket, decisions, decided_by}` to the main
   flow's reply endpoint - the link's own base, under this app's bearer (`question.reply.token`) - records the outcome
   on the row and tells every connected device; a decision the engine accepted leaves the row `answered`, nothing
   waiting leaves it `expired`, a refusal or an endpoint that did not answer leaves it `open` with the outcome shown.
   `POST /questions/{id}/seen` marks an advice read. Open waits past their expiry are marked `expired` by a sweeper
   (`question.sweep`, 30 s) and before every replay. The inbox is memory (development; a restart forgets) or PostgreSQL
   (`question.inbox: postgres`, the `postgres` extra; `schema/postgres.sql` with the change sequence
   `question_inbox_seq`, the partial unique index that makes waits upsert and advices append, `purge.sql` as the
   installation's retention; `dev/schema-apply.sh` applies the schema to the helper's development database). Who may use
   the page is `question.auth`: `none` in development (the page offers a name field), `proxy` (the gateway's trusted
   header) or `oauth2` (an access token against the issuer's keys). Rows are never deleted by the app. Pinned by
   `tests/vectors/agent-question-vectors.json` (30 cases: the row a message becomes, the state an outcome leaves, the
   request the click sends, and the reference inbox on a scripted sequence with its ids and change sequence), shared
   with the Node twin, and `tests/test_agent_question.py` (48 tests: the intake on the bus, the replay and the stream
   with keep-alives, a decision forwarded to a fake reply endpoint and broadcast, an advice seen, expiry, the proxy
   mode, the PostgreSQL statements on a recording fake, the hooks and the boot; a live PostgreSQL gated on
   `AGENT_QUESTION_TEST_URL`). **Upgrade note:** none - a new application; the main flow lists it in `ask.channels`.

7. **Static web content: the host serves the files of `static.html.folder` - the Java engine's key, with the Rust
   engine's location as its default, `resources/public` next to the application file (Eric, 2026-11-20).** A `GET` or
   `HEAD` that no host path, extension route or function claims is answered with the file the path names inside the
   folder, `index.html` for a folder, so a folder's `index.html` replaces the embedded landing page at `/` while
   `/info`, `/health` and the other host paths stay the host's. The content type comes from the engines' table by
   extension (`text/javascript`, `text/css`, `image/svg+xml`, the fonts and images a bundle ships;
   `application/octet-stream` otherwise); every file carries an ETag and answers `If-None-Match` with 304, and
   `text/html` is served `Cache-Control: no-cache`, so a redeployed page is revalidated while hashed assets stay
   cached. A path with a hidden segment (one starting with `.`, so `..` too), a symbolic link that leaves the folder,
   or anything that is not a regular file is not found, in the engines' error shape as before. A relative value of
   the key is under the application file's folder, never the working directory (`AppConfig.app_dir` names that
   folder now); `file:` prefixes an absolute path as in the Java engine; an empty value turns the service off. Not
   ported: the Java engine's static-content filter, its `no-cache-pages` list and its `mime.types` section. The
   first consumer is the agent-question app's React front-end, built in the Node.js pack and deployed into both
   packs' `resources/public`; the 2026-08-24 note that the wrappers serve no static files is withdrawn.

8. **The question record: the questions, answers and advices of ask-a-person join the transcript audit log, decoupled
   from the channels (RFC-0014 round 4, Eric's sprint of 2026-11-20; build plan step 9).** The main flow records and the
   channels deliver: every wait and every advice `person.ask` sends, whatever channel delivers it, and every answer
   `POST /ask/reply` brings back - the stamped decisions, who decided, when, the engine's outcome - is written to the
   `question` table of the audit database by `question.audit`, a private composable function of the ask-person process
   behind local events (the transcript audit's pattern), off the request path: a recorder that fails is logged by type and
   never fails a hold or a reply. The row is written before the channels are told, so a device finds the row it is told
   of. The writes are order-independent, so `ask.audit.instances` may exceed 1: a wait upserts on `(graph_id,
   correlation_id, turn)` unless an older message lands late, an advice appends, and an answer applies while the row is
   open or when the engine accepted it (the first accepted decision stands); a sweeper (`ask.audit.sweep`, 30 s) expires
   open waits past their expiry. The store contract is published: PostgreSQL out of the box (`ask.audit: postgres`,
   `extensions/ask-person/schema/postgres.sql` with `question_seq` as the change sequence, `purge.sql` the installation's
   retention, the `dev/` scripts on the helper's container), a memory implementation with the same interface as the
   pattern for the tests (`ask.audit: memory`, the default: a restart forgets and no other process reads it), another
   database by the contract. An advice has no state (`seen` is the device's, kept by the UI); a question joins its
   transcript by correlation id and graph id; an AI node's and a deterministic node's record are one shape. The shared
   vectors are version 2 with `record_cases`, `answer_cases` and `transition_cases` (the inbox's transitions, moved
   here, plus a late older message and an answer with no recorded wait). The agent-question app becomes a reader of
   this record in the next step; until then it keeps its own inbox.

9. **The React UI's bundle, committed in `extensions/agent-question/resources/public` (RFC-0014 round 4, section
   21.4; build plan step 11).** The front-end of the agent-question app - the question-and-answer panel, the history
   with infinite scroll and the transcript browser - is built and maintained in the Node.js pack only (mercury-nodejs
   `extensions/agent-question-ui`; Eric, 2026-11-19: one app to maintain in one place), and its bundle is deployed here
   by that subproject's release script and committed, so this backend serves it from its own origin at `/` through the
   host's static content service - no CORS, nothing configured. Sign-in follows `GET /questions/config`: a name field
   under `none`, Authorization Code with PKCE against the configured issuer under `oauth2`, the bearer on every call and
   on the stream; an *Actuator* panel offers the host's `/info`, `/info/routes`, `/health`, `/env` and `/livenessprobe`
   as a menu, which stay at their paths beside the bundle - a host path always wins over a file - so Kubernetes probes
   work unchanged. A change to the UI is a build there and a commit of the bundle here; the test checks the committed
   bundle is served (`/`, the hashed script and stylesheet, `/favicon.svg`) and the five actuator endpoints answer
   beside it.

10. **`Platform.on_shutdown(callback)`: the moment the application starts to stop, while the host still holds its
    connections and before it waits for the requests in flight - aiohttp's `on_shutdown`, the place to end a
    long-lived response; in lockstep with the Node.js pack's `Platform.onShutdown`.** The live drive of the React UI
    (2026-11-20) found that a device holding the agent-question stream kept a stopping backend alive: after SIGTERM
    the host stopped listening within two seconds but waited for the stream, which never ends on its own, and the
    process was still there 75 seconds later - in a container, the manager's grace period and a SIGKILL. The
    agent-question app now ends every connected device's stream in that hook (`close_streams`: the wake-ups close, a
    stream opened while stopping ends at once) and the devices reconnect to the next instance from their last
    sequence, missing nothing; the cleanup (`on_cleanup`) still closes the stores after the last request. **How to
    apply:** an extension that holds a stream or a socket open ends it in `on_shutdown` and closes its stores in
    `on_cleanup`.

11. **The audit of a single call: `llm.transcript.audit.single` records a call without `tools` in the transcript audit
    store (RFC-0015 in mercury-composable, build plan step 1; issue #77).** The audit store held an agent loop's turns
    only, so a graph whose model calls are bounded AI nodes - a classification, an extraction against a schema - had no
    audit of its model use. With the switch on, a call on `llm.chat` or `llm.stream` is recorded as a conversation of
    one turn, carried the way a loop's turns are: once the model has answered, the helper saves a closed version 2
    record under a new reference with the audit's grace as its time to live and sends the check event;
    `transcript.audit` is unchanged, writes the conversation row and the turn row from the record and releases it, and
    the sweep sends a check that failed again, so a database outage costs a delay and not a gap. The reply never waits
    for the save, and no content crosses the bus. The row has `turns` 1 and `tools` null, which a loop's row never has,
    so `tools IS NULL` selects the single calls with no change to the schema. `status` is the model's outcome (`done`,
    `refusal`, `cap`; any other stop reason is `done`) and `model` the model that answered; a refusal, a cut-off reply
    and a reply the helper judged unusable (its 422) are recorded with their cost, and a call that failed before the
    model answered leaves no row. Pinned by the new shared file `tests/vectors/llm-audit-vectors.json` (25 cases, run
    through the save, the check event and the function behind its mailbox) and six tests beside it; sixteen mutations
    of the code and the file were each caught by a test. The Node.js pack carries the twin. **Upgrade note:** none
    without the switch; it is off by default, because it multiplies what the audit store holds. With it on,
    `llm.transcript.store` must be set (the shipped `application.yml` sets `memory`), or the application stops at
    start by name.

12. **Attachments on a single `llm.chat` call: images and PDF pages named by reference and read by the helper
    (RFC-0016 in mercury-composable, build plan step 1; issue #78).** A bounded AI node that has to read a page - a
    scanned form, a table printed as an image, a chart, chosen pages of a long PDF - could not give the model what it
    had to read: `llm.chat` took text only. A request may now carry `attachments`, a non-empty list whose entries are a
    path inside `llm.attachments.root` or `{path, pages}`. The request names a file and never carries one: the helper
    reads the file in its folder and sends its bytes to the model as an `image` block (PNG, JPEG, GIF, WebP) or a
    `document` block (PDF) before the text of the last turn, the kind decided by the file's first bytes and never by
    its name. `pages` (`13`, `1-3,7`) sends a new PDF with only those pages, in the order named (the `documents`
    extra's pypdf). The folder is one, resolved once at start, with the agent tools' workspace rules: a relative path,
    the resolved path inside the folder - so a path that climbs out and a link that leads out are refused - no hidden
    entry, a regular file. The helper refuses before any model call what the provider would refuse, by name: more
    files than `llm.attachments.max.count` (20), more bytes of files than `llm.attachments.max.bytes` (20 MB, from the
    files' sizes before they are read), an image over the backend's limit base64-encoded (10 MB on the Claude API, 5 MB
    on Amazon Bedrock), an encrypted or unreadable PDF, a page the document does not have. No folder configured is a
    503 that names the key; a folder that is not one stops the application at start; `pages` without the extra is a 503
    that names it. The files are read off the event loop and inside the call's deadline (`params.timeout_ms`); a log
    line and the trace carry the count and the bytes (`llm_attachments`, `llm_attachment_bytes`), never a path or a
    file's content. With the audit of a single call switched on, the turn's `request` keeps each file as a reference
    with the size and the SHA-256 of the source file as it was read, never its bytes. Not on `llm.stream` and not on a
    loop turn (400). Pinned by the new shared file `tests/vectors/llm-attachments-vectors.json` (48 cases) over the
    fixture files of `tests/fixtures/attachments`, and six tests beside it; thirty-one mutations of the code, the
    vector file and a fixture were each caught by a test. The Node.js pack carries the twin. **Read:** the folder is
    readable through the model by every caller that can reach the helper, and its files are sent to the provider -
    choose it as deployment configuration and give it only what a graph may show a model. **Upgrade note:** none
    without `attachments`; a call without the field reads no folder and sends text as before.

13. **REST automation: `rest.yaml` as the router of a Python application (RFC-0018 in mercury-composable, build
   plan step 1).** With `rest.automation: true` the host reads one `yaml.rest.automation` location (default
   `classpath:/rest.yaml`, the `resources/rest.yaml` next to the application file; `file:` an absolute path) in the
   engines' grammar and serves its entries on the one server: a URL and its methods mapped to a function, which
   receives the whole request as the engines' `AsyncHttpRequest` map (the class is exported for reading it); CORS
   blocks with the preflight; request and response header transforms; an `authentication` function whose `true`
   verdict lets the request through and whose headers ride as the session map; the entry's `timeout` riding the
   request as `x-ttl` (an inbound one wins) and answering 408; `tracing` from a W3C `traceparent`, the trace-id
   header or a fresh id with the per-entry header-name overrides, leaving the edge's `http.request` record and the
   function's round-trip record as the engines leave them; the correlation id always ensured, delivered as
   `my_correlation_id` and echoed on the response; the request body parsed by its declared content type, repeated
   query parameters as a list, cookies as a map; the response content type the function's or negotiated from
   `Accept`, a failure as the standard error body, a returned envelope setting the status and headers;
   `stream: true` rendering an interceptor's segments as Server-Sent Events or chunked text; `POST /api/event` and
   the actuators as the engines' default entries a user entry may override; the `static-content` block's
   `no-cache-pages` and `filter` over the static folder. An entry whose function is not registered at the end of
   the boot is skipped with the engines' warning, never a live URL. Refused by name at load, so the grammar shows the
   scope fence: a flow binding, the HTTP relay, the A/B dual service and `upload`; deferred as in the Rust port:
   `custom.content.types`, `mime.types` and XML. Off by default: without the switch the host is unchanged. Pinned
   by `tests/vectors/rest-automation-vectors.json` (new, 126 cases over the pure half, shared with the Node pack)
   and the 45 tests of `tests/test_rest_automation.py` over HTTP; the demo app gains `hello.rest` at
   `GET /api/hello/{name}` with its `resources/rest.yaml`. No new dependency.

14. **Upload in REST automation, and the LLM helper's document intake (RFC-0018; Eric's direction of 2026-11-25:
   documents uploaded to the helper for a model to read).** `upload: true` on a `POST` entry is the pack's bounded form
   of the engines' streaming upload: the files of a `multipart/form-data` body arrive in the request map under the
   engines' keys (`filename`, `file_type`, `file_length`, the `upload` tags, `size`) with their bytes in `contents` -
   the stream routes the engines send replaced by the bytes - all together within `rest.upload.max.bytes` (16 MiB; a
   413 the moment they exceed it), the form's text fields as query parameters, the body absent; a non-multipart body
   on such an entry dispatches as usual. `AsyncHttpRequest.files()` reads them as `UploadedFile` (name, content type,
   size, tag, bytes), both exported. The LLM helper gains `llm.upload` behind `POST /api/llm/upload`
   (`resources/rest.yaml`, `rest.automation: true` in its `application.yml`): each file is saved under `uploads/`
   inside `llm.attachments.root` under a new name and the references returned - the `path` a later `llm.chat` call
   names in `attachments`, the kind by the first bytes, the size, the SHA-256 the audit keeps and `attachable`,
   whether the model takes the file as it is or a conversion comes first. Pinned by the vector file at version 2
   (an upload entry accepted, the request map and the accessors with the bytes as base64 in the file), four tests
   over HTTP and `tests/test_llm_upload.py`. The host's static-content rules and the rest of the edge are unchanged.

### Fixed

1. **The agent-question app keeps the first accepted decision when two devices decide one card at the same moment**
   (RFC-0014 step 5, the live drive of 2026-11-19). Both clicks pass the open check and reach the engine, which resumes at
   most once; the device that lost got `nothing waiting`, and the row took whichever outcome landed last - so a late 410
   could overwrite the accepted decision and its operator. A decision's write now applies when the row is still open or
   when the engine accepted the decision (`state = 'answered'`), in the memory inbox and in `SQL_DECIDED` alike; a
   refused write answers the losing device with the row as it stands, so it sees who decided, and nothing is broadcast
   for it. The shared vectors are version 2 with the two-devices transition case (`tests/vectors/agent-question-vectors.json`,
   31 cases); a race test with a scripted reply endpoint pins both orderings. **Upgrade note:** none - the schema is
   unchanged.

2. **A direct `python extensions/mcp-binding/mcp_binding.py` now connects its servers.** The binding attached its boot
   and shutdown hooks to the platform only when loaded by `mercury-serve`; run directly, the Event API started with no
   server connected and every bound route answered 503. Both entry points attach the hooks now, so a bad server file
   stops the direct run by name as it stops the served one.

3. **`graph.ingest` finds a node by an index on its key: the cost of a write no longer grows with the database (a
   field report).** The ingest matched each end of a relationship, and checked that the ends exist, by `key` without a
   label. A database index belongs to a label, so no index could serve those matches and the database read every node
   for each end: on Neo4j 5 with 180,000 nodes, 150 relationships took 9.6 s through `graph.ingest` - at the edge of
   the default `tools.graph.timeout.ms` of 10 s - against 67 ms on 300 nodes, and an index on every label changed
   nothing. The node `MERGE` had no index either and read every node of its label. Now every node the ingest writes
   carries the label `_Ingested` beside its own, one uniqueness constraint `mercury_ingested_key` on
   `(:_Ingested {key})` gives the index, and the node `MERGE`, the check of the ends and the relationship `MERGE` all
   go through the label: the same 150 relationships take about 30 ms, whatever the size of the graph. The constraint
   makes the key what the row says it is, unique across the graph: the same key under another label is a 400 where it
   was written as a second node (and a relationship to that key reached both), and two ingests of one key at the same
   moment merge into one node. The first ingest of a process prepares the graph, each step in its own transaction:
   when the constraint is missing, every node with a `key` takes the label (0.4 s for 180,000 nodes) and the
   constraint is created; a key on more than one node is a 409 naming the query that lists them, a process without
   the privilege a 503 naming the statement, a labelling over the deadline a 408 naming it, each before anything is
   merged. `graph.schema` leaves the label out; the `graph_query` row tells the model to find a node by key through
   it, and the `graph_ingest` row that a key names one node, so the two catalog files change. A database that does
   not take Neo4j's constraint commands is labelled and matched by the label, with one warning, and its index is the
   installation's (driven on Memgraph). Pinned by five new tests and the gated live round trip, which now carries a
   node written before the label and the refusal of a second label; driven on Neo4j 5 Community and Memgraph. The
   Node twin makes the same change. **Upgrade note - READ:** the first ingest after the upgrade labels the nodes of
   an existing graph and creates the constraint, so the process's database user needs the privilege to create a
   constraint once, or an administrator runs the statement the README gives. A graph that holds one key on several
   nodes is refused with a 409 until the extra nodes are removed. A node written by `graph.write` is an end of an
   ingested relationship only when it carries the label `_Ingested` and a key. A query that listed a node's labels
   now sees `_Ingested` among them.

4. **The agent tools' address check and globs follow one rule in both packs, and a pattern is matched in bounded time
   (the code-quality round of 2026-11-29, in lockstep with the Node.js pack).**
   - *Addresses.* The web tools asked the `ipaddress` module which addresses are private, and its lists differ from
     one Python version to the next; the Node.js twin kept a shorter list of its own and read an IPv4-mapped IPv6
     address written in hex as public. Both packs carry one table now, the same text. An IPv4 address is refused
     inside the special-purpose blocks that are not globally reachable and the shared address space
     (`100.64.0.0/10`, new here). An IPv6 address is reached only inside the global unicast block `2000::/3`,
     outside `2001::/23`, `2001:db8::/32`, `2002::/16` and `3fff::/20`: every other IPv6 address is refused, an
     IPv4-mapped one in any spelling among them.
   - *Globs.* `file.list` and `file.search` used `Path.glob`, whose reading of `**` changed between Python 3.12 and
     3.13, and the twin returned nothing for a pattern that ends in `**`. Both packs compile a glob by one grammar
     and walk the workspace themselves: `**` is any run of folders and, at the end of a pattern, everything beneath;
     a slash at the end names folders only; a symbolic link is an entry and is never descended into; `..` and an
     absolute pattern are a 400 by name. A name is matched item by item, so the time is bounded by the pattern's
     length times the name's however many stars the pattern has, and the walk enters only the folders a pattern can
     still match beneath. The host patterns of `tools.web.allow` are matched by the same function.
   - *Smaller differences.* `file.list` skips a symbolic link whose target is gone; `file.write` under a file is 400
     `<path> is not a directory`; an address on a page that cannot be read stays as written and its link is skipped,
     and a redirect to one is a 400, where each was a 500; a link's scheme is read in any letter case; `file.search`
     counts lines by the line feed; `pages` takes the digits 0 to 9 only; an allowlist entry that starts with a
     class (`[ab].example.com`) is a pattern.

   **Upgrade note:** the agent tools are new in this release. For an application that ran them from `main`: an address
   in `100.64.0.0/10` and an IPv4-mapped address are refused unless `tools.web.allow.private=true`, and a glob no
   longer reaches beneath a symbolic link to a folder.

5. **The LLM helper reads a number, a duration and a page list by one rule in both packs, and a wrong
   `llm.transcript.audit.grace` or `llm.transcript.audit.retention` stops the start.** A number in a request or a
   setting was read by each pack's own reader: digits of any script were taken here (`"٣"` was 3, and `"²"` raised
   while the request was prepared, a 500 where the contract says 400) and the JSON float `16000.0` was refused,
   while the Node.js twin, which cannot tell it from `16000`, accepted it. One rule now: a JSON number with a whole
   value, or a string of the digits 0 to 9, with white space ignored around it, at most 9007199254740991; a duration
   and a page list follow it, and the refusals keep their messages. The audit's grace and retention were read inside
   the save of a loop's closing turn - a 503 after the model had been called, the turn unsaved; they are read when
   the helper starts, and a wrong value stops the start by name as the other settings do. The shared vectors gain a
   `numbers` section of 98 probes. **Upgrade note:** a request that sends a whole number as a float is accepted; one
   that sends digits of another script, or a number above 9007199254740991, is a 400.

6. **ask-person and agent-question: one rule for a well-formed ticket, and one for a row id and a stream's cursor.**
   The packs answered a mangled ticket differently, and this one verified a part that ended in a newline. A ticket
   is well-formed when it has its three parts, the payload and the signature are canonical unpadded base64url from
   start to end, and the signature is the 32 bytes of the MAC: anything else is 400 `Ticket is malformed`, and a
   well-formed ticket whose MAC does not verify is 403 `Ticket signature is invalid`. A second spelling of a valid
   ticket - one that differs only in the unused bits of a last character - was accepted by both packs and is a 400.
   In agent-question a row id and `Last-Event-ID` went through `int()` (`" 7 "`, `-3`, `+7` and `1_0` passed); both
   packs read 1 to 19 digits from start to end, at most 9223372036854775807, and answer the 400 that was there for
   anything else. The shared vectors are `ask-person-vectors.json` version 3 (146 cases) and
   `agent-question-vectors.json` version 4 (111 cases). **Upgrade note:** none for a ticket the pack issued or an id
   it returned.

7. **REST automation and the host: an entry's flags as the Java engine reads them, the upload bound in bytes, and
   the engines' error body where the web framework answered its own.**
   - A flag of an entry (`tracing`, `stream`, `upload`) was on only for the YAML boolean, so `tracing: "true"` and
     `tracing: ${TRACING:true}` stayed off without a word. The boolean or the text `true` in any letter case turns
     it on, as in the Java engine; `false`, no value and an empty one leave it off; any other value, which the
     engine reads as off silently, fails the start: `rest[N] 'tracing' must be true or false`.
   - The upload bound counted a text field by the length of its text; it counts the bytes of every part as they
     arrive.
   - A keep-alive comment is written only when a keep-alive interval has passed, so a stream that is not
     Server-Sent Events never carries one and `event.stream.keep.alive: 0` writes none.
   - A reply the serializer refuses is 500 `Reply cannot be rendered` in the engines' error body, with the edge's
     `http.request` record, and a streamed segment fails the stream in band; it was the web framework's own page,
     with no record.
   - A body over the 16 MiB the host reads into memory is 413 `Request body exceeds 16777216 bytes` in the engines'
     error body, and an envelope on `POST /api/event` without REST automation; it was the web framework's
     `text/plain` page.
   - A part of an upload that is multipart itself is 400
     `Upload takes text fields and files, not a nested multipart part`; it failed the upload or was dropped, by its
     place in the body.

   **Upgrade note:** an entry whose flag is written as anything but `true` or `false` stops the start - write `true`
   or `false`. A text field of an upload counts toward `rest.upload.max.bytes` by its bytes, so a long field in
   another script counts for more than before.

8. **The agent tools: one reader of a URL and of `robots.txt` in both packs, a search by regular expression that
   ends at a bound, and settings read by one rule.** The web tools read a URL with each runtime's own reader, and
   103 of 210 probe URLs came out differently in the two packs: `http://0177.0.0.1/` was kept here and was
   127.0.0.1 in the Node.js twin, and one page was fetched once for each spelling of its link. Both packs now take
   a URL apart by one set of rules and write it back in one form - `http` or `https`, no credentials, a host that is
   a name, an IPv4 address in dotted decimal or an IPv6 address in brackets, a port in the digits 0 to 9, the path
   and the query percent-encoded one way and without `.` and `..` segments, at most 8192 characters - refuse
   anything else by name, and ask a site for exactly what was checked. `robots.txt` is read by the tools' own
   RFC 9309 reader in place of `urllib.robotparser`, whose answers changed with the Python version, and a rule is
   matched part by part between its stars, so its time is bounded by its length plus the path's. `file.search` with `regex: true` runs the expression in a child
   interpreter that is ended at `tools.file.search.timeout.ms` (10 s by default) with a 408 - `(a+)+$` against
   forty letters did not finish, with the event loop held - and a literal is a substring test in the host. Smaller:
   a byte-order mark at the start of a text is no part of it; a walk looks at 20,000 entries at most and says
   `truncated`; the port of an allowlist entry and a page number are the digits 0 to 9; a number argument above
   9007199254740991 is a 400; a `tools.*` setting that is no number or no switch stops the start by name.
   **Upgrade note:** a host outside letters, digits, hyphen, dot and underscore is refused, so an internationalized
   name is written in its `xn--` form; a URL in a result is in the one form and may be spelled differently than
   before; a switch written `yes`, `on` or `1`, and a number written with a sign or an underscore, stop the start; a workspace of more than 20,000 entries is listed and searched up to there; a search by regular
   expression starts one interpreter, about 55 ms, and answers a 408 at its bound.

9. **The LLM helper reads its settings when it starts, and a switch, a time in milliseconds and a page list by one
   rule.** A wrong `llm.provider`, `llm.backend`, `llm.max.tokens`, `llm.timeout.ms`, `llm.max.retries`,
   `llm.effort`, `llm.fallbacks`, `llm.transcript.ttl` or `llm.transcript.retention` was refused by the first
   request that needed it. A start-up step now reads them, and builds the transcript store when one is named, so a
   wrong one stops the application by name (`llm.helper cannot start - llm.max.tokens must be a whole number >= 1`);
   the attachment limits and the audit's sweep and switches are read by their own steps. A switch
   (`llm.log.batches`, `llm.transcript.audit.single`, the two `ssl` keys) is `true` or `false`: `yes`, `on` and `1`
   were read as off without a word - TLS written `yes` was no TLS - and now stop the start. A time in milliseconds
   is at most 2147483647, the longest wait the Node.js twin's timers hold; the audit's retention is at most
   `1000000d`, since a longer one overflowed the expiry's date in the closing turn; a port is at most 65535. In a
   page list white space is ignored around a number and refused inside one: `"1 3"` was page 13. A path is blank
   by the same 24 characters in both packs. An attachment is read a mebibyte at a time: one read of the whole
   allowance was a `MemoryError` under a very large `llm.attachments.max.bytes`. The shared vectors gain `switches`
   (22 values) and `start` (47 cases). **Upgrade note:** a deployment with a wrong value it never exercised no
   longer starts; `llm.transcript.store: redis` without its client stops the start, where it was a 503 on the first
   loop turn; an empty `llm.transcript.audit.postgres.ssl` is its default, TLS on, where it was off; `"1 3"` as
   pages is a 400.

10. **ask-person and agent-question: one reader of a time, a number, a duration and a switch, a signed payload with
    one spelling, and a wait that always has an expiry both packs can write.** A time without an offset was UTC
    here and local time in the Node.js twin, and each pack took spellings the other refused; a time is now a date,
    `T`, a time to the minute or the second, and `Z` or an offset, read to the millisecond by one rule, for
    `requested_at`, a wait's `expires_at` at the intake and the transcripts' `before`. A `ttl` whose expiry is past
    the year 9999 was an unhandled `OverflowError`; it is a 400, `ttl must end before the year 10000`. `turn`, `ttl`,
    `GET /questions`' `since`, `before` and `limit`, and every setting follow the number and duration rule, where
    digits of another script were taken here and a 5,000-digit value raised; a switch that is neither `true` nor
    `false` stops the boot, where `ask.enabled: yes` was on and `ask.audit.postgres.ssl: no` was read as on. The
    bytes under a ticket's signature must be the canonical JSON of its five fields: both packs took other spellings,
    and agree with a reference on 200,074 generated payloads now. A `graph_id` or `correlation_id` with a lone
    surrogate raised `UnicodeEncodeError` and is a 400. A setting that sets a timer is at most 2147483647 ms, a
    port at most 65535, a `turn` at most 2147483647, the record's column; a required text is blank by the same 24
    characters in both packs; a bearer token with a character past ASCII raised `TypeError` and is compared by its
    bytes. **Upgrade note:** a time without an offset, with white space around it or with a lower-case `t` or `z` is
    a 400; `"2 d"` with a space before its unit is refused; `ask.enabled` and the `ssl` switches take `true` or
    `false` only, and an empty `ask.enabled` is its default, on, where it was off; a ticket minted outside the packs
    with another JSON spelling is malformed; `turn` as text digits (`"2"`) is taken.

11. **Every YAML file is read by YAML 1.2.2 in both packs, and a setting of the host by one rule (the maintainer's
    ruling of 2026-11-29).** The configuration file was read by each pack's YAML library - PyYAML reads YAML 1.1,
    the Node.js twin's library YAML 1.2 - and 130 of 239 probe scalars came out differently through the two packs:
    `yes` was a boolean here and text there, `010` was 8 and 10, `16_000` and `1:30` were numbers here only, `1e3` a
    number there only, a date a `datetime.date`, and the text of a boolean `True`. One reader per pack now resolves
    a plain scalar by the core schema of YAML 1.2.2: `true` and `false` are the booleans, `010` is 10, `0o10` is 8,
    and `yes`, `on`, `16_000`, `1:30`, `0b101`, a date and the merge key are text or an ordinary key. It reads
    `application.yml`, `rest.yaml`, `app-log-context.yaml` and the MCP binding's file; a reference written from the
    specification agrees with both packs on 239 probes, and on 126,316 generated scalars but for what the two
    parsers take differently before a scalar is resolved. As text a boolean is `true` or `false` and a float keeps
    its point. A key with no value takes its default, and so does one whose references leave it empty
    (`'${NAME:}'`), as in the Java engine; a `${key}` reference sees a `-D` or `set` override; a reference that
    leads back to itself is logged and has no value, where it was a `RecursionError`. A setting of the host that is
    no number, no duration or no switch stops the start by name instead of being read as a default or as off:
    `rest.automation`, `rest.server.port`, `rest.upload.max.bytes`, `event.stream.keep.alive`, an entry's `timeout`,
    `otel.forwarding` and `app.log.context`. The guides say how a file is read and recommend YAML 1.2.2 to whoever
    writes one - a developer or an AI assistant - with the spellings the Java engine's YAML 1.1 reader takes
    another way (Configuration Reference, the AI agent guide's checklist, `llms.txt`). **Upgrade note:** in a
    file, `yes`, `no`, `on` and `off` are text, so a switch or a flag written that way stops the start - write
    `true` or `false`; `010` is 10, not 8; `16_000`, `1:30` and `0b101` are text; `<<` merges nothing; a file with
    a tag such as `!!binary` or `!!timestamp` does not load. An entry's `timeout` of `5 s`, `-5s` or a word stops
    the start, where it was 5 s or the default, and `1h` is an hour held to the five-minute cap, where it was the
    default. `get_property` of a boolean is `true`, not `True`.

12. **REST automation and the host: an upload is read by the pack's own reader, the same in both packs, and an
    edge failure is the failure the caller sees.** The two packs read a `multipart/form-data` body with their web
    framework's reader and differed on a file without a content type, a first field named `_charset_` (a 500 page
    here), a field that is not UTF-8, a declared ISO-8859-1, a part without a name, an empty filename and a
    transfer encoding. `parse_upload` now reads the body in both packs, pinned by 76 shared cases that run over the
    reader and over HTTP: a file without a content type is `application/octet-stream`; a text field is UTF-8, or
    the ISO-8859-1 or US-ASCII its part declares; `filename*` and `name*` are taken as RFC 5987 writes them, which
    some HTTP clients send for a name that is not ASCII; a part whose transfer or content encoding
    changes its bytes is refused by name. The client's `request()` and `send()` return an edge's JSON error as the
    failure it carries, as `stream()` did, where they raised `Invalid event-over-http response`. A reply the wire
    codec refuses on `POST /api/event`, and a static-content filter's reply that cannot be rendered, are the
    engines' 500 `Reply cannot be rendered`, where they were the web framework's own page with the edge recorded
    at 200. A traced request the edge refuses while it reads the body - a 400, a 413 - leaves its record, as the
    Java engine's edge does. An `x-ttl` is a whole number or counts as none. **Upgrade note:** a part with
    `Content-Transfer-Encoding: base64` was decoded and is refused, and so is a part with a content encoding,
    whose bytes were cut at 256 KiB without a word.

13. **The agent-question UI's bundle carries the license notices of the packages compiled into it.** The bundle in
    `extensions/agent-question/resources/public`, built in the Node.js pack and committed in both packs, compiles
    in six npm packages of other parties - React, `react-dom`, `scheduler` and `jwt-decode` under the MIT
    license, `oidc-client-ts` and the Material Design icon paths of `@mdi/js` under the Apache License 2.0 -
    whose licenses ask for the notice to accompany every copy. The minified chunk carried none. The UI's build
    now writes them to `assets/THIRD-PARTY-LICENSES.md`, one entry per package with its version, its license and
    the license text, and the deploy brought the file here beside the chunk: it is the Node.js pack's file byte
    for byte, and no other file of the bundle changed. A test in `tests/test_agent_question.py` holds the bundle
    to it. **Upgrade note:** none - the source distribution carries the file with the bundle.

### Changed

1. **The agent-question app reads the question record and writes nothing: the backend of the React UI (RFC-0014
   round 4, section 21.3; build plan step 10).** Its own inbox (`question_inbox`, `schema/`, `dev/`) is gone: the main
   flow's recorder writes the `question` table and this app reads it under a reader's role (`question.store: postgres`,
   the audit store's connection keys under `question.store.postgres.*`; `memory` for the tests, where nothing writes it
   at run time). The intake `agent.question.inbox` checks the event and wakes the feed, which reads the record's change
   sequence every `question.poll` (1 s) or at once on a wake-up and tells every connected device; `GET /questions?before=<seq>&limit=`
   pages the history newest first for an infinite scroll beside the replay's `since`; `GET /transcripts` and
   `GET /transcripts/{conversation}` browse the transcript audit store (the conversations newest first, by time,
   correlation id or graph; one conversation with its turns); `GET /questions/config` tells the UI the auth mode, the
   title and, under `oauth2`, the issuer, the public client id (`question.auth.oauth2.client-id`), the scopes and the
   audience. The click posts to the reply endpoint as before and answers with the row as the recorder then left it;
   `POST /questions/{id}/seen` is gone with the `seen` state (an advice has no state - whether a person read it is the
   device's), and `question.sweep` with the sweeper (the recorder's). Identity is `none` or `oauth2` (`proxy` removed,
   R12). The shared vectors are version 3: `intake_cases`, `click_cases` and `feed_cases`; the development page loses
   its Seen button and stays the fallback until the React UI lands.

2. **The reply endpoint's identity modes are `none` and `oauth2`; `proxy` is removed (RFC-0014 round 4, R12: the field's
   installations use 3-legged SSO and OAuth 2.0 access tokens).** The reply page signs a person in itself under `oauth2`:
   `GET /ask/{ticket}` is now a shell whose script reads `GET /ask/config` (the auth mode and, under `oauth2`, the issuer,
   the public client id `ask.reply.auth.oauth2.client-id`, the scopes `ask.reply.auth.oauth2.scopes` and the audience -
   no secret, since a public client has none), runs Authorization Code with PKCE against the issuer when asked to, keeps
   the token for the tab, and reads the wait from `GET /ask/{ticket}/wait` - the re-advice of the engine, never a resume,
   now a JSON endpoint under the same identity as the reply - before it renders the form and posts the decision with the
   bearer. A ticket that cannot be used is still told so on the page itself, before any sign-in. `ask.reply.auth.header`
   is gone with the mode; a channel app's bearer with `decided_by` works in every mode as before.

3. **The agent-question page separates what waits from the history (Eric, 2026-11-19).** A sticky header carries the
   person's name and the count of open cards (also in the tab's title); *Waiting for you* lists the cases with an open
   card - a wait to decide or an advice to read - newest activity first; *History* is a scrollable panel with the closed
   cases, newest first, that keeps its scroll position while new cards arrive, so the whole inbox stays in reach without
   pushing the open work away. The page is one vanilla HTML file still, byte-identical in the Node.js twin. The
   agent-question app of each pack is the backend - the inbox, the endpoints, the stream - and the front-end that will
   replace this page, a small React app pointed at either backend, is on the Node.js pack's backlog (Eric: one front-end
   to maintain in one place, mercury-nodejs `extensions/agent-question`); this pack points to it and keeps the vanilla
   page as the fallback.

4. **The agent-question app generates no page: `GET /questions/app` is retired.** The React UI's bundle at the root
   replaces the vanilla page (Added 9). **Upgrade note:** open `http://127.0.0.1:8092/` instead of `/questions/app`.

5. **`web.crawl` accepts a relative `include`.** A prefix that does not start with `/` now matches anywhere in a link's path,
   since a model names a section as `guides/` as often as `/guides/`: the live drive of the Playground's `site-notes` graph
   showed a crawl returning the start page alone because the model's `include` was relative. The README's Event-over-HTTP
   example lists one route per entry - the engines' map takes no comma-separated list.

6. **A `-D` override value is resolved with the same `${ENV_VAR:default}` substitution as a file value - the engines'
   change of the same day.** `AppConfig.get` returned an override as written, so a key moved from `application.yml` to
   a `-D` flag silently lost its substitution and a credential had to travel on the command line in clear. Now the value
   of a `-D` override (and of `AppConfig.set`) - an environment variable with a default, or a reference to another
   configuration key - is resolved the way a file value is, at read time, so `-Dkey='${ENV_VAR}'` keeps the secret out
   of the process list and container `args` arrays, which do no shell expansion. In lockstep with the Node pack.
   **Upgrade note:** a `-D` value that relied on a literal `${...}` is now resolved, as a file value always was; an
   unresolved reference without a default is no value, as in a file.

7. **The transcript audit store's PostgreSQL pool sets a server-side `statement_timeout` from
   `llm.transcript.audit.postgres.timeout.ms`.** The live drive of 2026-11-17 (mercury-composable
   `docs/test-reports/transcript-audit-live-drive.md`) showed a stopped database failing a write by type within the
   connection timeout, as designed, but a paused one - a TCP black hole - holding the pooled connection's statement, and
   with it the audit function's mailbox, for the outage's length. The statement now times out on the server after the
   same `timeout.ms`, so a stalled database behaves like a stopped one: a logged failure, repaired by the sweep. In
   lockstep with the Node pack. **Upgrade note:** none.

8. **The CI workflows' actions run on Node 24, in step with the engines (mercury #418).** GitHub's runners have retired
   the Node 20 runtime that `actions/checkout@v4` and `actions/setup-python@v5` declare, and run them on Node 24 with a
   deprecation warning. An action declares its own runtime, and Node 24 is the newest GitHub offers, so both move to v7.
   In lockstep with the Node pack. **Upgrade note:** none - CI only; nothing in the package changes.
9. **The supported floor rises to Python 3.11, and CI tests on the floor and the newest Python.** Python 3.10 reached
   its end of life on 2026-10-01 (the developer guide's release schedule), so the package no longer declares it:
   `requires-python >= 3.11`, the classifiers from 3.11 to 3.14, ruff's target `py311` - and with it the
   modernizations the target allows (`datetime.UTC`, the built-in `TimeoutError`, `fromisoformat` reading a trailing
   `Z`, `PostOffice.__aenter__` returning `Self`). The `test` job runs ruff, basedpyright and pytest on a matrix of
   3.11, the floor, and 3.14, the newest release the package lists - the floor catches what a user on it would hit
   (a typing stub, a missing method, as the first run of #84 did on 3.10), the newest the deprecations ahead;
   `fail-fast` is off so both results show. **Upgrade note:** an installation on Python 3.10 stays on 4.12.30 until
   it moves to a supported interpreter; `pip` refuses this release there by the declared floor.
10. **The ask-person and agent-question extensions serve their pages, endpoints and the device stream as `rest.yaml`
    entries - the first adopters of REST automation in the pack (RFC-0018's open question on the hand-mounted routes;
    Eric's direction of 2026-11-25).** Each extension gains a `resources/rest.yaml` and turns `rest.automation` on in
    its `application.yml`; the aiohttp handlers behind `Platform.add_routes` are gone, replaced by private functions
    of the process that read the engines' `AsyncHttpRequest` map (`ask.page`, `ask.wait`, `ask.reply`, `ask.config`;
    `question.config`, `question.list`, `question.events`, `question.decide`, `transcript.list`, `transcript.show`),
    and who is asking is resolved once by the entries' authentication functions (`ask.identity`,
    `ask.reply.identity`, `question.identity` - the configured mode, the channel app's bearer, `decided_by`) and read
    from the request's session map (`who`, `via`). The device stream, `GET /questions/events`, is a streaming entry:
    an interceptor opens it at once with a day's idle allowance (the head's `x-ttl`) and follows the feed from a task
    of its own, so the devices never hold the function's workers; the stream ends at the application's shutdown as
    before. Two host changes it needed: a keep-alive comment that cannot be written ends a stream and closes its
    sink (a device that left was otherwise held until the idle allowance), and `EventStreamWriter.connected` tells a
    long-lived producer that nobody listens - the pack's counterpart of a Java producer's `po.exists(replyTo)`.
    `Platform.add_routes` stays as the escape hatch for what an entry cannot express (a WebSocket). **On the wire:**
    an error is the engines' standard body - `{"status", "message", "type": "error"}` - where the handlers sent
    `{"type", "message"}` (the ticket's `expired` and the engine's `nothing-waiting` bodies are unchanged), so a
    client reading `type` and `message` sees no difference; the stream's frames carry the `question` event name and
    the row (whose `seq` is the cursor, as the React UI already reads it) and no `id:` line, which the engines' SSE
    dialect has not; the JSON the UI reads keeps its nulls (an advice's `state`, a silent engine's `status`), which
    the functions serialize themselves because the engines' renderer omits a null. **Upgrade note:** an installation
    that reads these endpoints with its own client sees the error body gain `status`; nothing else changes. The
    Node.js pack carries the same (mercury-nodejs #148).

11. **Code quality: the findings of a local SonarQube and IDE round (2026-11-29) on this release's code, with no
    behaviour change** - in lockstep with the Node pack. The 32 functions above the cognitive-complexity threshold of
    15 are split along their natural seams, every check in the order it ran and with the message it raised, so the
    shared vector files pass unchanged: in the built-in agent tools the listing and the search, the page ranges, the
    HTML reader's start tag, the address resolution, a fetch and its redirects, the crawl, the database's errors,
    the value renderer, the ingest plan, the schema, the boot and `describe`'s states; in REST automation the stages
    of a request (its ids, its body, its request model), the parts of an upload, an interceptor's reply, a stream's
    head and segments, a built-in's headers, the static-content filter, an entry's service and methods, a JSON body
    and the response mapping; the attachments loader; the settings and validators of ask-person and agent-question,
    and the click of `question.decide`. Repeated literals are constants (the media types, three tool routes, the
    `(cut)` mark of a log line, two configuration keys, two messages); the two expressions of the graph tools that
    spelled out `[A-Za-z0-9_]` use `\w` under `re.ASCII`, which keeps them to those characters; a `list()` copy
    stays only where the loop changes the size of what it walks. In the tests every composite assertion is split
    into single ones, a `pytest.raises` block holds the one call that must raise, and a module global is patched
    through `monkeypatch`. PyCharm's own findings are taken where a local beside an existing guard, a
    `@staticmethod` or a rename settles them. A finding kept on purpose says why on its line (`# NOSONAR - ...`):
    a method that is `async` because its interface is - the in-memory stores beside their PostgreSQL and Redis
    siblings, a callback the host awaits - the copy in the memory store's sweep, and one false positive on
    `dataclasses.replace`. **Upgrade note:** none.

12. **The license file at the project root is named `LICENSE`, as in the other repositories of the Mercury family.**
    It was `LICENSE.txt`. `pyproject.toml` names the file in `license-files` and in the source distribution's list,
    and the README links to it. Its copyright line names Accenture Technology, the holder that `authors` already
    names. The build does not fail when one of the manifest's entries names a file that does not exist: with the
    file renamed and the manifest unchanged, it built both distributions without the license text and without a
    `License-File` line in their metadata. `tests/test_packaging.py` (two tests) fails in that case: every
    `license-files` pattern matches a file, and every entry of the source distribution's list exists.
    **Upgrade note:** the source distribution carries `LICENSE` at its root and the wheel
    `dist-info/licenses/LICENSE`, where each carried `LICENSE.txt`; a script that reads the license by its file name
    reads the new name.

### Documentation

1. **The documentation site gains the REST Automation guide, and the references follow.** `docs/guides/rest-automation.md`
   is the narrative of `rest.yaml` in the pack: turning it on, the file as the router, the function behind an entry
   with the `AsyncHttpRequest` accessors and the reply rules, what the edge does, the authentication function and the
   session map, streaming entries (the idle allowance, the keep-alive, a long-lived producer's `connected`), the bounded
   upload, the `static-content` block, the default entries and the precedence, what a pack refuses and defers, the
   shipped examples and how to test an entry. The HTTP Surface Reference gains the entries' behaviour, the
   Configuration Reference the keys (`rest.automation`, `yaml.rest.automation`, `rest.upload.max.bytes`, the three
   `http.*.header` names, `event.stream.keep.alive`), the AI Agent Guide a pre-write checklist with a minimal entry
   and function, the site index and `llms.txt` their entries. **Upgrade note:** none.

## Version 4.12.30, 11/16/2026

The catch-up round with the engines: the pack moves from 4.12.21 to 4.12.30, the number the Java engine released on
2026-11-05 and the Rust port caught up to (a version names content, not a cadence; a pack catches up when functionality
crosses from the engine to the language packs). This release carries the pack's half of the engines' agent loop
(ADR-0033): `llm.chat` serves one model turn of `llm.run` with the transcript in the helper's own store, in memory or on
Redis (Added 2); the LLM helper reaches Claude through AWS Bedrock as well as the Claude API (Added 1); and the new MCP
binding, `extensions/mcp-binding/`, declares a tool of an MCP server as a composable function with the digest of its
input schema pinned in code (Added 3) - all driven live end to end from the Java engine through this pack
(`docs/test-reports/agent-loop-live-drive.md` and `agent-tool-use-live-drive.md` in the engine repository). The host
leaves the trace records a Java or Rust callee leaves, so a span lineage stays continuous from an engine into this pack
(Changed 4); `@preload` takes route aliases (Added 4); the JSON log presentations label the emitting logger `source`
(Changed 5). The optional extras are `llm`, `bedrock`, `redis` and `mcp`; the package itself keeps its three
dependencies. **Upgrade notes:** the LLM helper lives in `extensions/llm-helper/` (Changed 2), and the `resources`
folder is resolved next to the application file, never in the working directory (Changed 1).

### Added

1. **AWS Bedrock as the LLM helper's second backend (`llm.backend: 'bedrock'`).** The helper reaches the same Claude models
   through the SDK's Bedrock client, signed with the AWS credential chain through IAM (`AWS_ACCESS_KEY_ID` and
   `AWS_SECRET_ACCESS_KEY`, a profile, a role) or a Bedrock API key in `AWS_BEARER_TOKEN_BEDROCK` - no vendor API key, the
   platform-mediated access an enterprise security policy asks for. The new `bedrock` extra adds boto3
   (`pip install 'mercury-composable[llm,bedrock]'`); the region comes from `llm.aws.region` or `AWS_REGION`, and without one
   the helper answers `503 AWS region missing` instead of starting a call. A bare model id is sent with the `anthropic.`
   prefix and an id already spelled for Bedrock as written; server-side refusal fallbacks are never sent there (Bedrock offers
   none); a call whose credential chain is empty is a `503 AWS credential missing` by name. `llm.health` reports `region`
   beside `backend` and `model`, and its check resolves the credential chain the way a call would, without spending a token.
   Bedrock serves Claude on two surfaces and an account may be enabled for one only: `llm.aws.api` selects `mantle` (the
   default, the Anthropic-shaped endpoint with the prefixed ids) or `runtime` (the classic one, every model id sent as written
   - an inference profile id as the account lists it), and `llm.health` names the surface. Certified live on 2026-10-14 against
   an enterprise account, negative controls first (a wrong secret a 401 by name, no credential a 503 by name), then a chat
   reply, a structured verdict and a progressive stream on Haiku 4.5 through the runtime surface, from both packs and through
   the Java engine's shipped triage graph and streaming relay (the engines' `docs/test-reports/llm-helper-certification.md`, Scenario 8, and this pack's own report).
   The routes and the contract are unchanged: the shared vector file gains five Bedrock cases (68), byte-identical with the
   Node pack, and the Bedrock clients, their region and credential checks are pinned by unit tests. **Upgrade note:** none - the
   Claude API backend is the default and behaves as before; `llm.backend` now also accepts `bedrock`.
2. **The loop contract: `llm.chat` serves one model turn of the engines' agent loop (RFC-0011).** A request that carries
   `tools` is a turn of `llm.run`, the agent loop of the Java and Rust engines, which dispatches each tool call to a
   composable-function route. The transcript stays in the helper's own store and the loop holds a reference to it: the
   first turn returns `conversation` and `turn`, a later turn sends them back with `results` (`[{id, output}]` or
   `[{id, error}]`), and the helper appends the one `tool_result` message, in call order, and the model's turn exactly as
   the API returned it, thinking blocks included. The reply carries `status` (`done`, `tool_use`, `refusal` or `cap`),
   `calls [{id, name, input}]`, the cache usage, and `cap` (`max_tokens` or `context`) for a cut-off turn, whose calls
   never run. A stale turn count, or a turn on a run that has ended, is a 409, and each write is a compare-and-set on
   the count, so a duplicated turn can never fork a conversation; an ended or expired one is a 404. The model is pinned
   at the first turn, server-side refusal fallbacks are never sent on a loop turn, and the helper places the cache
   breakpoints (the system prompt, and a top-level one for the growing conversation). `llm.transcript.store` names the
   store: `memory` for one process, `redis` for any number of replicas (the new `redis` extra; one hash per conversation
   under `transcript:{conversation}`, a Lua compare-and-set, a connection from the `llm.transcript.redis.*` keys). Every
   write sets the record's time to live to the turn's `ttl` (default `7d`), and a run the model ends takes `retention`
   (default `0`, which deletes the record). A new shared vector file, `tests/vectors/llm-loop-vectors.json` (66 cases),
   is shared byte for byte with the Node twin, which runs it too (mercury-nodejs #115); the cases run on the memory store, a Redis fake, and a live Redis when
   `LLM_TRANSCRIPT_REDIS_URL` names one. **Upgrade note:** a request without `tools` behaves as before. `tools`,
   `conversation`, `turn`, `results`, `ttl` and `retention` are now fields of the loop contract: on `llm.chat` they need
   `tools`, and on `llm.stream` any of them is a 400. A loop turn needs `llm.transcript.store`; the sample configuration
   sets `memory`.

3. **The MCP binding: `extensions/mcp-binding/`, a composable function per MCP tool (RFC-0011 / ADR-0033, build plan
   step 4; the declaration shape of the engines' `draft-design-specs/agent-tool-use.md`, 2026-11-16).** A library and a
   function host on the official MCP SDK (`mcp` 2.x, the new `mcp` extra: `pip install 'mercury-composable[mcp]'`). A tool
   of an MCP server is declared where every route is declared, in the code:
   `render = bind("mermaid", "validate_and_render_mermaid_diagram", schema_sha256="5ae6…")` names the server, the remote
   tool and the SHA-256 digest of its input schema in canonical JSON and returns the tool as an async callable, and an
   ordinary `@preload` function (`mermaid.render`) calls it - passing the arguments through, shaping them or adding
   behaviour around the call. A route names the capability, never the transport: a tool may start as an MCP tool and later
   be implemented another way, and the graph must not know. Servers are named in `resources/mcp-servers.yml`, each with
   what is environment-specific: its transport (`stdio` with a command this process starts, or `http` with a streamable
   HTTP URL), its credential references (`${VAR}` placeholders resolved from the environment at boot, never logged; a
   stdio subprocess gets the SDK's minimal environment plus the variables listed) and its call timeout. Boot connects
   every server a function binds a tool of, inside the serving loop, lists its tools and refuses to start - by name - when
   a bound server is not configured, a bound tool is missing or its schema no longer matches the pinned digest, so a
   server-side change stops a deploy instead of reaching a model at run time; a configured server nobody binds is not
   connected. A function's body is the tool's arguments (a map, else a 400); its reply is the server's structured content,
   else the text of its content blocks; a result marked `isError` is a 400 carrying the server's text (the agent loop
   returns it to the model as that call's error), a slow call a 408, a protocol failure a 502, a server not connected a
   503. `python mcp_binding.py describe [server]` prints each tool's digest, the `bind` line to paste and a catalog row for
   the graph, for the developer to review: the model reads the graph's descriptions, never the server's. `mcp.health`
   reports each connected server and how many tools its functions bind. Out of the box the default server file names the
   public Mermaid Chart MCP endpoint and the extension's `mermaid.render` binds its one tool, so the binding starts and
   serves a tool with no credential. The shared vector file `tests/vectors/mcp-binding-vectors.json` (version 2; the
   Node.js twin runs the same bytes) pins the digest, the verification of declared bindings and the result mapping; the
   rest of the tests drive a fixture MCP server of this repository over both transports, and the HTTP transport was driven
   live against the Mermaid endpoint. The first shape of this binding (built 2026-11-14, before any release) read a
   `tools` allowlist under each server and registered each tool's route at boot as an alias of a private `mcp.tool`
   function; it is gone, and a leftover `tools` key is refused by name. **With it, `Platform` gains `on_startup(callback)`
   and `on_cleanup(callback)`** - async callbacks run inside the server's event loop before the first request and at
   shutdown, the place for an extension's asynchronous boot work - and `Platform.create_app()`, the hook-bearing
   application `run` serves and a test may serve with aiohttp's runner. **Upgrade note:** none - nothing changes for an
   application that registers no callback.
4. **Route aliases: `@preload` takes one route name or a comma-separated list.** `@preload(route="hello.declarative,
   hello.world")` registers the same function under every name with the same `instances` and visibility - the Java
   engine's `@PreLoad(route = "a.b, c.d")` and the Rust port's `#[preload(route = "a.b, c.d")]`; before, the decorator
   took one name and a list failed as an invalid route name. The value is split on commas and whitespace as the Java
   engine splits it, empty segments are dropped, every name is validated and a repeated name counts once; a value with
   no name is refused with the engine's words (`missing service route(s)`). Each alias has its own mailbox and workers,
   its own line in the startup log and its own row in `/info/routes`, and a handler reads the name it was called as from
   `get_trace().route`, the engines' `my_route`. `FunctionRegistry.register` still takes one route, as the engines'
   `Platform.register` does. The demo app shows it: `hello.world` is an alias of `hello.declarative`.
   **Upgrade note:** none - a single route name behaves as before.

### Changed

1. **The `resources` folder is the one next to the application file; the working directory is never searched.**
   `mercury-serve app.py` reads `resources/application.yml` (`.yaml`, `.properties`) beside `app.py`, and a direct
   `python app.py` beside the script Python ran, wherever the command runs from - the engines' classpath convention: the
   configuration travels with the application and does not depend on the launch directory. Before, the working directory
   was searched first and the application's folder only as a fallback, so a direct `python llm_helper.py` from the
   repository root started with no configuration at all (the default name and port, no health dependencies), and a stray
   `resources/` in the launch directory could shadow the application's own. `--config <file>` still names another file;
   the companion `app-log-context.yaml` follows the same folder; `AppConfig.source` is now the absolute path of the file
   found and `AppConfig.resources_dir` names the folder; the startup log reports `Configuration: <path>`.
   **Upgrade note:** an application that kept `resources/` in the working directory with its application file elsewhere
   passes `--config`, or moves the folder next to the file.
2. **The LLM helper graduates from an example to an extension: `extensions/llm-helper/`.** It is no longer a sample to copy
   but a function host an installation runs to give its engines an LLM, so it moves out of `examples/`, which keeps the
   demo app - in lockstep with the Node twin (mercury-nodejs #114). The files, the routes, the contract and the
   configuration keys are unchanged; the sdist ships the new folder.
   **Upgrade note:** start it as `mercury-serve extensions/llm-helper/llm_helper.py` (or
   `python extensions/llm-helper/llm_helper.py`); a script or a deployment that names the old path changes it.
3. **The Scope allows one subprocess: an MCP server reached over stdio (2026-11-03).** A function still runs in the
   pack's own process. The pack may run a stdio MCP server as its child process, which is the reason the MCP clients of
   the engines' agent loop (RFC-0011) live in the language packs and not in the engines. Nothing starts one yet: the stdio
   MCP binding is a later step. The README's Scope also says the LLM helper is an application on the package, whose
   `llm.chat` is a stateless chat or a loop turn with a configured transcript store. **Upgrade note:** none.
4. **Tracing: the host leaves the records a Java or Rust callee leaves, so a span lineage is continuous from an engine
   into the pack.** A live drive of the engines' agent loop through both packs (2026-11-14) found the pack legs absent
   from the trace: the calling engine's HTTP client leg is in `skip.rpc.tracing` by default and the host suppressed its
   own record for every RPC-served execution, so `llm.chat` and an MCP binding's route appeared only as time inside the
   engine caller's span. Now a traced call arriving at `/api/event` leaves `http.request` (`POST /api/event`, the edge's
   round trip, parented onto the caller's span - the envelope's span, else the `traceparent` header's; the backend's
   SERVER span), `event.api.service` (the ingress, parented onto the edge) and, for an RPC, the function's round-trip
   record with the responder's span and `round_trip`, parented onto the service - the records REST automation,
   `EventApiService` and `InboxBase` leave in the Java engine; a drop-n-forget or streaming function's own record
   parents onto the service; a refusal or a timeout leaves the edge record with its status. A reply now carries the
   responder's span (`WorkerHandler` parity), and the `PostOffice` records a local RPC round trip the way an engine
   inbox does. An untraced call records nothing. **Upgrade note:** a backend shows three more spans per traced call into
   the pack and one per traced local RPC; a dashboard that read the pack's response time off a function's span moves to
   the `http.request` edge record, as for the engines.
5. **The JSON log presentations label the emitting logger and line `source`, as the Java engine's JSON layout does.**
   A line written with `log.format=json` or `compact` carried the logger name and line number under `logger`
   (`"logger": "distributed.tracing:412"`), where the Java engine writes `source`; a polyglot installation that reads
   both in one aggregator now finds the field under one name. The value is unchanged (`name:line`), and so are `time`,
   `level`, `message`, `context` and `exception`; the `text` presentation is untouched. **Upgrade note:** an aggregator
   query or dashboard field that read `logger` from this pack's JSON lines reads `source`.
6. **Code quality: the findings of a local SonarQube and IDE inspection round (2026-11-16) in the package, the
   extensions and the tests, with no behaviour change.** The MCP binding's server parser is split by transport, its
   verification loop no longer shadows the module's `binding`, its suppression comments take the plain `# noqa` form
   with the rationale beside them, a failure inside a server's task is caught as `Exception` (a cancellation still passes
   through), the probe behind `describe` is the public `offered_tools`, and `describe` spells a tool's state without a
   nested conditional. The bus computes an execution's time once and reads a failure's status without a nested
   conditional, the span mapper and the bus rename the names that shadowed `annotations`, the forwarder settings copy
   a fixed header list without a redundant call, and the host's exporter-closing hook binds its narrowed reference. The
   LLM helper's duration pattern uses `\d` and hands the AWS session only the options the client carries. The tests
   split composite assertions, keep one call inside each `pytest.raises`, patch state through `monkeypatch`, and share
   the Event API host fixture through `tests/conftest.py`. **Upgrade note:** none.

7. **Code quality: the cognitive-complexity findings of a second local SonarQube and IDE round (2026-11-16), with no
   behaviour change.** Seven functions the scanner measured above its threshold of 15 are split along their natural
   seams: the Event API host reads the `x-ttl` bound, delivers an RPC and builds an interceptor's envelope in helpers of
   their own, and renders a stream segment through `_classify_segment` - the shape the Node twin already had; the OTLP
   response decoder reads the `partial_success` block and its fields in one helper each; the span mapper computes the
   start time, the status and the attributes apart, and the ISO-8601 parser validates the date-time fields and reads
   the fraction apart; the LLM helper validates one tool, and the shape of a first or a later turn, in helpers of their
   own. Every check runs in the order it did and raises the message it did, so the shared vector files pass unchanged.
   Also: the exporter binds its lazy session through a local the checker can narrow, the MCP binding builds its
   unknown-key list from strings and names the error in its shutdown warning, and the envelope codec drops a `cast` for
   a one-line checker note. **Upgrade note:** none.

## Version 4.12.21, 10/7/2026

The lock-step round with the engines: the pack moves from 4.12.15 to 4.12.21, the number the Java engine and the
Rust port ship in the same round (`conv-ports-adopt-java-release-number` - a version names content, not a
cadence). This release carries the LLM helper app - `llm.chat`, `llm.stream` and `llm.health` on the official
Anthropic SDK, certified in front of both engines with real Claude calls (`docs/test-reports/llm-helper-certification.md`
in the engine repositories) - and the stricter contract and the example layout that came with it; read the two READ
notes under *Changed* before upgrading an example.

### Added

- The **LLM helper app** (`examples/llm-helper/`): a dedicated function host for the AI nodes of the
  agent-orchestration experiment, on the official Anthropic SDK (default model `claude-opus-5-5`).
  `llm.chat` answers once, with optional JSON-schema structured output returned parsed as `data`;
  `llm.stream` relays the model's token batches over the multi-shot reply contract, each batch
  forwarded the moment it is produced and never gathered; `llm.health` reports whether a call could
  be sent, with no network traffic. The contract, the `llm.*` configuration keys, the error contract
  and the backend seam (AWS Bedrock through IAM is the planned second route) are in its README.
- One shared contract file, `tests/vectors/llm-helper-vectors.json`, byte-identical in mercury-nodejs:
  63 cases (request validation, the exact SDK call, replies, errors, streaming) run against a fake
  of the SDK in each pack, so the two helpers cannot drift apart. No token is spent, no credential
  needed. A separate test fails if a token batch is held back.
- A reply that carries nothing usable is an error, never an empty success: a refusal with no text, an
  empty reply, or a structured reply cut off before it is valid JSON is a 422 that names the
  `stop_reason`, the tokens spent and what to raise. A stream that ends before its first token fails
  with a 422 instead of an empty 200.
- Server-side refusal fallbacks (`fallbacks: "default"`) on the models that support them, switchable
  with `llm.fallbacks=off`; `request_id` in every reply and terminal event; usage on the trace
  record (`llm_model`, `llm_stop_reason`, `llm_input_tokens`, `llm_output_tokens`, `llm_request_id`).
- `llm.log.batches` (off by default): log each streamed batch's number, size and arrival time, never its
  text, to tell the hop that holds batches back from the one that forwards them. The certification drive
  used it to show that every batch the helper forwarded reached the engine edge as its own frame. It
  also showed that the cadence of progressive rendering is the API's and differs by model: Haiku 4.5
  streams continuously, Opus 5.5 in bursts about every 600 ms (documented in the README).

### Changed

- The AI nodes moved out of the demo. `examples/demo-app/demo_app.py` is the minimal polyglot demo
  again, with no LLM code; `llm.chat` and `llm.stream` live in `examples/llm-helper/llm_helper.py` on
  the same default port (8086), with the same request surface, so a graph that names those routes (the
  `support-triage` graph) works unchanged.
- **READ - each example app now lives in its own folder**, with its own README and its own `resources/`:
  `examples/demo-app/` and `examples/llm-helper/`. The demo moved from `examples/demo_app.py`, and its
  sample configuration from `examples/resources/application.yml` to
  `examples/demo-app/resources/application.yml`. Start it with
  `mercury-serve examples/demo-app/demo_app.py`; the routes and the default port are unchanged.
- **READ - the contract is stricter than the demo nodes were.** A `params` key outside `provider`,
  `model`, `max_tokens`, `timeout_ms`, `effort` and `stop_sequences` is a 400 (the demo forwarded any
  key to the provider SDK); a `schema` on `llm.stream` is a 400 (it was ignored); on `llm.chat`,
  `params.timeout_ms` bounds the whole call, retries included; provider errors read
  `LLM provider error - {status} {type}: {message} (request_id …)`.
- The `llm` extra is `anthropic>=1,<2` only.

### Removed

- The Gemini provider (`google-genai`) and its selection: the helper serves Claude only, so
  `-Dllm.provider=gemini` is now a 400 that names what is served.

## Version 4.12.15, 9/22/2026

The lock-step round with the engines: the pack moves from 4.12.1 to 4.12.15, the number the Java engine and the
Rust port ship in the same round (`conv-ports-adopt-java-release-number` — a version names content, not a
cadence). Interop evidence for this release: the four-runtime OpenTelemetry certification drive of 2026-09-22 —
this host's forwarder and `llm.stream` node under both engines' edges, one connected trace per request, confirmed
in the backend UI (`docs/test-reports/otel-dynatrace-certification.md`). Off by default; nothing to configure.

### Added

- The **OpenTelemetry trace forwarder** (`mercury_composable.otel`), the lock-step twin of the
  engines' `opentelemetry-forwarder` extension: with `otel.forwarding=true` the host hands
  every distributed-trace dataset it emits to the engines' extension route
  `distributed.trace.forwarder`, where the built-in forwarder maps it to one OpenTelemetry
  span carrying the host's exact W3C ids and exports it over OTLP/HTTP (protobuf) - the same
  `otel.*` keys, span mapping, per-export credential headers, retry policy and failure
  diagnostics as the Java and Rust forwarders. No OpenTelemetry SDK and no new dependency:
  the encoder is the Rust port's hand-written OTLP writer, ported. Off by default.
- The `distributed.trace.forwarder` extension route itself: a function an application
  registers under that name receives every emitted dataset (delivered without a trace, so
  the forwarder's own execution emits none) - the engines' zero-tracing forwarder contract.

### Changed

- The forwarder's span kind now follows the engines' connected-span-tree rule: the record whose
  `service` is `http.request` - an engine edge's round-trip record - is the `SERVER` span, and every
  function execution is `INTERNAL` (a record's `from` no longer decides the kind). A host's own
  records are function executions, so a backend now shows them as `INTERNAL` hops under the
  calling engine's edge span.

- The demo AI nodes' default Gemini model is the stable alias `gemini-flash-latest`: the dated
  `gemini-3.6-flash` id is no longer served (404 on a current key) - the alias moves with the
  provider's current flash model. `llm.model` / `params.model` still pin a specific id.
- The demo `application.yml` carries the `otel.*` keys switched off, wired to the
  `OTLP_API_ENDPOINT`, `OTLP_AUTH_HEADER` and `OTLP_TOKEN` environment variables, so
  `-Dotel.forwarding=true` at run time is enough to export to a backend.

## Version 4.12.1, 9/1/2026

The first PyPI release: `pip install mercury-composable`. The v4.12.0 lock-step line
plus the AI-node demo functions below.

### Added

- `llm.chat` demo function (examples/demo_app.py) - the AI node of the agent-orchestration
  experiment E0: a provider-neutral LLM adapter (Anthropic and Gemini backends behind one
  contract; select with `llm.provider` config / `-Dllm.provider=...` / `params.provider`)
  with structured output (`schema` -> JSON verdicts for graph decision routing;
  additionalProperties defaults closed), usage/stop_reason surfacing, provider-error
  mapping onto the envelope status, and the params.timeout_ms time-budget mapping.
  The SDKs are an optional extra (`pip install "mercury-composable[llm]"`); the package
  itself stays SDK-free (scope fence intact).
- `llm.stream` demo function - the STREAMING AI node: pulls the provider's real token
  stream (Anthropic `messages.stream` or Gemini `generate_content_stream`) and relays
  each token batch over the multi-shot reply contract, so a calling engine renders it
  progressively out its own HTTP edge as SSE. Terminal metadata carries model,
  stop_reason, usage and the trace/business correlation ids; provider errors fail the
  stream in-band. Live-proven end to end with real Gemini tokens (2026-08-31).
- PyPI publication metadata: SPDX license expression (PEP 639), trove classifiers,
  keywords, project URLs, and a constrained sdist (package sources, tests, examples
  and top-level docs only - repo-internal layers never ship).

## 4.12.0 (2026-08-30)

The progressive-rendering milestone release. The version aligns with the Mercury
Composable engine lock-step line (Java and Rust engines, Python and Node.js
language packs all at v4.12.0): token/event streaming end to end with full
OpenTelemetry lineage, business-correlation continuity and application log
context across all four runtimes - useful on its own, and the foundation for
the AI SDLC (agent, MCP and tool adapters as wrapper-side functions with
complete observability).

- **Event streaming** - the platform-wide multi-shot reply contract, both halves.
  Producer: `@preload(..., interceptor=True)` handlers receive the raw envelope
  and stream through `EventStreamWriter` (the engines' exact API - `first`,
  `write`, `write_named`, `close` with trailing metadata, `fail` with the standard
  error key-values); the `/api/event` host answers a caller that accepts
  `text/event-stream` with the platform's hybrid SSE dialect (envelope frames for
  the head, the terminals and non-text segments; raw frames for text tokens),
  refuses a non-accepting caller of a streaming function with the pinned 406, and
  keeps single-shot replies over the capable path byte-identical. Consumer:
  `PostOffice.stream()` (an async iterator yielding the same decoded envelopes an
  engine reply route receives, with the dialect conformance guards) and
  `PostOffice.stream_to()` (the relay form: forward your caller's reply address
  and segments flow through verbatim - engine-parity composition). Under it all,
  the primitive event bus gained the engines' reply_to mechanism: envelope-routed
  delivery to a LOCAL function or per-request reply sink - simple routing, no
  orchestration. Same keep-alive config key as the engines
  (`event.stream.keep.alive`). Engine-identical wire and messages
  (Java PR #299-#301 / Rust PR #216-#218 lineage).
- **Business correlation-id continuity** (the engines' PostOffice parity): the
  client stamps the current context's business correlation-id onto outbound
  events as the engine-managed `my_cid` tag, local bus deliveries inject the
  read-only `my_correlation_id` header view exactly like the HTTP host, and
  `get_trace()` / `trace_context()` carry `my_correlation_id` - so the business
  correlation-id continues across engine⇄wrapper and wrapper⇄wrapper hops.
- **Span lineage** (the engines' telemetry model): every traced execution mints
  a 16-hex span with the caller's span (from the inbound envelope) as its
  parent, outbound events carry the current span so the next hop parents onto
  it (`PostOffice.touch` parity, W3C `traceparent` included), streaming
  segments carry the producer's span, and non-RPC executions emit the engines'
  distributed-trace dataset record on the `distributed.tracing` log stream -
  the same `{"trace": {...}, "annotations": {...}}` shape the Java engine
  logs, so stdout log-ingest agents stitch spans across all four runtimes.
  RPC round-trips are suppressed exactly like the engines (the new `rpc`
  envelope tag rides `request()` calls). `trace_context()` accepts `span_id`
  to parent onto an external OpenTelemetry span. Outbound events and stream
  segments also fill their sender with the executing function's route, and
  the `/api/event` host fills `event.api.service` for an anonymous caller -
  the engines' sender-attribution rules.
- **Application log context** (the engines' app-log-context feature, on by
  default via the packaged `default-log-context.yaml` - the engines' resource
  twin): with `log.format` json/compact, every log line inside a traced
  request carries a `context` block - cid (the business correlation-id),
  traceId, tracePath, spanId, parentSpanId, service, timestamp - so app logs
  and the distributed-trace records correlate end to end. Customize with
  `resources/app-log-context.yaml` (reserved `$tokens` or constants with
  `${ENV:default}`), opt out with `app.log.context=false`, and add
  per-request key-values with `update_context()` (reserved keys guarded).
- Documentation site (mkdocs-material, the engine repo's theme): the three-layer theme
  reference, rationale/design foundations, function-writing patterns, flow and
  knowledge-graph join chapters, a one-page AI agent guide with llms.txt, and
  configuration/HTTP references - published to
  https://accenture.github.io/mercury-python/ by the new CI workflow, which also runs
  the three quality gates (pytest, ruff, basedpyright) on every push and pull request.
- Host polish for engine parity: `GET /` serves the engines' minimal index page linking
  the actuator endpoints (embedded - no static file service by design); actuator JSON
  responses are pretty-printed (the engines' default-serializer presentation); unknown
  paths and non-GET methods answer the engines' error shape
  `{"status": 404, "message": "Resource not found", "type": "error"}`.
- Sync bridge: `PostOffice.request_sync()` / `send_sync()` let a plain `def` handler
  (the synchronous ecosystem - `requests`, NumPy/ML inference, database drivers) call
  sibling or remote functions - the call runs on the host event loop while only the
  handler's worker thread blocks; the trace chain rides across unbroken. Calling the
  bridge from async code, or outside a hosted function, is refused with a teaching
  error. The sync-vs-async handler rationale is now documented (README and the
  registry module).
- Actuator endpoints `/info`, `/info/routes`, `/env`, `/health` and `/livenessprobe` -
  the engines' operational surface, for Kubernetes probes and one-dashboard monitoring
  of polyglot installations. Health check functions are normal registered functions
  speaking the engines' `type=info` / `type=health` interface contract, listed in
  `mandatory.health.dependencies` / `optional.health.dependencies` and called through
  the event bus. `/health` answers `UP` (200) / `DOWN` (400); `/livenessprobe` follows
  the most recent health outcome.
- `log.format` carries the engines' three presentations: `text` (default), `json`
  (pretty-printed) and `compact` (single-line JSONL for log aggregators). A sample
  `examples/resources/application.yml` demonstrates the resources convention and the
  well-known keys.
- Primitive in-process event bus - the single dispatch pipeline: one FIFO mailbox per
  route consumed by `instances` worker tasks (the parameter is faithful); RPC deliveries
  are ttl-bounded with a dead-work skip; drop-n-forget returns the 202-shape ack. The
  HTTP host and the local side of PostOffice are thin ingress adapters over it. No spill
  tier and no queue cap by design - back-pressure belongs to the engines' flows/graphs;
  a leaf host fails fast by deadline.
- PostOffice without an endpoint delivers locally (engine semantics): private routes are
  callable in-app while the wire keeps its 403; headers pass verbatim; the reply envelope
  shape is identical to the remote path.

Repository repurposed for the Mercury Composable **polyglot initiative** (August 2026).

- Lightweight Event-over-HTTP function host (`POST /api/event`) mirroring the engines'
  EventApiService semantics (x-ttl execution bound, x-async drop-n-forget with 202 ack,
  reserved header hygiene, `my_cid` → `my_correlation_id` injection, portable error
  contract, engine-identical error messages).
- Standard event envelope wire format codec, verified against the golden conformance
  vectors shared with the Java and Rust engines; compact format detected and rejected.
- `@preload` function registry with instance-count concurrency limits and private routes.
- `PostOffice` thin client with the engines' relay HTTP contract (octet-stream, x-ttl,
  x-no-stream, trace headers) for calling engine or peer polyglot functions.
- Minimalist utilities in engine-consistent style: `AppConfig` (`${ENV:default}`
  substitution, runtime overrides), logging in the reference log4j2 presentation
  (`log.format=text|json`, `LOG_LEVEL`), and distributed-trace context with reply
  annotations.
- `mercury-serve` developer runner.

The legacy Mercury language-pack implementation (pre-composable, websocket-based) remains
available in the git history prior to this version.
