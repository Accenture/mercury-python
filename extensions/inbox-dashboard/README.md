# The Inbox dashboard

A gateway of the ask-a-person protocol (RFC-0022 in mercury-composable,
`draft-design-specs/ask-a-person-protocol.md`, sections 10 and 12) and the backend that the Inbox dashboard UI will
call (RFC-0024). An engine publishes a question to a Kafka topic and waits; this application keeps the record of every
question, answer and notification, sends a signed-in person's answer to the question's resume link, and keeps the
comments people leave on a question. It is a standalone application on the package, run in its own process, and any
number of instances share one database and one consumer group.

It is built beside `extensions/agent-question`, the channel of the earlier design, which stays until the protocol's
retirement step. This change is the backend alone: the page that calls it is a later step, so nothing is served at the
application's root yet.

- **Intake.** The Kafka flow adapter of [`extensions/minimalist-kafka`](../minimalist-kafka/README.md) binds the
  question topic (`ask-person`) and the notify topic (`notify-person`) to the private function `inbox.intake`, under
  the consumer group `inbox-dashboard` (`resources/kafka-flow-adapter.yaml`). The function reads a message by the
  protocol's rule for a consumer: it accepts a `question`, an `answer` and a `notification` of `ask-person/1`, ignores
  a type it does not know, and refuses another version or a message without a field that its type needs. The reasons
  are the engines' own, word for word (`tests/vectors/ask-person-protocol-vectors.json`, the engines' contract file).
- **Every message is a row.** Messages have no order and may repeat. A message whose id the inbox holds changes
  nothing, and an answer may arrive before its question: the question is then written as answered.
- **States.** A question is `open` until a person submits an answer here (`pending`) or its answer message arrives
  from the notify topic (`answered`), whichever gateway collected the answer. It is `expired` once its `expires_at`
  has passed while it was open. A reply that the engine does not accept returns the question to `open`, and the caller
  gets the engine's reason. Of two answer messages for one question the earlier one stands, by the message's time and
  then its id, whichever arrives first.
- **The token.** A question's `resume` object - the request that answers it, with the token - stays in the row while
  the question is open or pending, because the dashboard needs it to answer. It leaves the row when the wait is over,
  and no call of the API returns it. No log line holds the token, the link, a person's name or a comment's text.
- **Comments** are the dashboard's own in this version: a person adds a note to a question and may ask another person
  to follow up, which assigns the question to them. Whoever may answer the question may still answer it.

The Node.js twin (mercury-nodejs `extensions/inbox-dashboard`) has the same routes, the same schema and the same
statements, pinned by the same vector file, so an installation may run instances of both packs on one database and in
one consumer group.

## Run

Development, with the inbox in memory and no sign-in. A local broker is the Java repository's `kafka-standalone`
helper, or any cluster named by `KAFKA_BOOTSTRAP_SERVERS`:

```bash
pip install 'mercury-composable[kafka]'
KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 mercury-serve extensions/inbox-dashboard/inbox_dashboard.py
curl -s http://127.0.0.1:8093/health
```

With PostgreSQL, in the database of the transcript audit tables:

```bash
pip install 'mercury-composable[kafka,postgres]'
POSTGRES_PASSWORD=... extensions/llm-helper/dev/postgres-up.sh    # the development database with the transcript tables, once
extensions/inbox-dashboard/dev/schema-apply.sh                   # the inbox's schema, safe to repeat
mercury-serve extensions/inbox-dashboard/inbox_dashboard.py -Dinbox.store=postgres -Dinbox.postgres.ssl=false
```

The application reads `resources/application.yml` next to `inbox_dashboard.py`, whichever directory the command runs
from; `-Dkey=value` overrides any key. It listens on port 8093 by default. The boot stops the application by name when
the store is `postgres` without the driver, when the database does not answer, when a setting cannot be read, or when
the sign-in mode is `oauth2` without what it needs. Without `yaml.kafka.flow.adapter` nothing reaches the inbox, and
the boot says so.

The store is open before the first record arrives: the application registers its own start-up hook before it adopts
the Kafka extension, and the platform runs the hooks in the order they were registered.

An engine reaches the dashboard through Kafka alone: `ask.person` publishes to the question topic, and the engine
publishes the answer and its notifications to the notify topic. The dashboard reaches the engine through each
question's own resume link.

## The API

`resources/rest.yaml`, the engines' REST automation, served by the pack's host in front of this process's functions.
Every entry but the configuration names `inbox.identity` as its authentication function. An error is the engines'
standard body, `{"status", "message", "type": "error"}`.

| Call | Function | What it answers |
| --- | --- | --- |
| `GET /api/inbox/config` | `inbox.config` | `{auth, title}` and, under `oauth2`, `{issuer, client_id, scopes, audience}`: what a page needs to sign a person in. Open, it holds no secret |
| `GET /api/inbox/messages` | `inbox.messages` | a page, newest first: `{messages, next, more}`. Filters `state`, `type`, `assigned_to`; `q` searches the summary, the description, the graph and the correlation id in any letter case; `limit` (100, at most 1000); `before` is the `next` of the page before |
| `GET /api/inbox/messages?since=<seq>` | `inbox.messages` | the replay: every row and comment that changed after the cursor, oldest change first, `{messages, comments, next, more}`. It takes no filter |
| `GET /api/inbox/messages/{id}` | `inbox.message` | `{message, answer, comments, notifications}`: one message and, for a question, its answer message, its comments and the notifications that name it |
| `GET /api/inbox/events` | `inbox.events` | the stream of changes, as Server-Sent Events (below) |
| `POST /api/inbox/messages/{id}/answer` | `inbox.answer` | body `{answers}`. Sends the reply and answers `{message, outcome: {status, body}}` (below) |
| `POST /api/inbox/messages/{id}/comments` | `inbox.comment` | body `{text, refer_to}`. 201 with `{comment, message}` |
| `GET /api/inbox/transcripts` | `inbox.transcripts` | the conversations of the transcript audit store, newest first, with `before`, `limit` (50, at most 200), `correlation_id`, `graph_id` |
| `GET /api/inbox/transcripts/{conversation}` | `inbox.transcript` | one conversation with its turns |

A page orders the messages by the message's own time and then its id, so two messages of one millisecond are told
apart: `next` is `<time>,<id>` of the last row, and `before` takes it as it is. A message id and a conversation are 32
lower-case hexadecimal characters; a cursor is one to nineteen ASCII digits, no larger than a `BIGINT` holds; a time is
a date, an upper-case `T`, a time, then `Z` or an offset; a comment is at most 10,000 characters, and a name and a
search text at most 200, counted in Unicode code points. Anything else is a 400 that names the parameter. A store that
cannot be read or written is a 503 by its type, never by its message.

### A row

What a page, the replay and the stream carry for a message:

| Field | Meaning |
| --- | --- |
| `id`, `type` | the message's id and its type: `question`, `answer` or `notification` |
| `seq` | the change sequence, new on every change of the row: the cursor of the replay and of the stream |
| `question_id` | for a question its own id; for an answer and a notification the question it names, if any |
| `graph_id`, `correlation_id`, `node`, `turn`, `topic` | from the message, and the topic it arrived on |
| `summary` | from the message: what a list shows |
| `message` | the message as it was received, without `resume` |
| `sent_at`, `received_at`, `updated_at` | the message's time, when the inbox took it, and the row's last change |
| `state`, `screening`, `expires_at` | a question's; null for the other types |
| `assigned_to` | the person a comment asked to follow up |
| `pending_by`, `pending_at` | who submitted an answer here, while the question is pending |
| `answered_by`, `answered_at` | from the answer message: `{kind, id, via}` and the answer's time |

A question joins its transcript by `correlation_id` and `graph_id`:
`GET /api/inbox/transcripts?correlation_id=<id>`.

### The stream

`GET /api/inbox/events` holds a connection open. Its first event is `ready` with `{"seq": <cursor>}`: the cursor the
stream starts from. A `message` event is a changed row and a `comment` event a new comment, each with its `seq`. The
host writes an event name and the data and no `id:` line, so a page keeps the highest `seq` it has seen and comes back
with `?since=<seq>` (or a `Last-Event-ID` header).

- Without a cursor the stream starts at the present. The inbox is a record that keeps growing, so what it already
  holds is read with the list, a page at a time. A page that opens the stream, waits for `ready` and then reads the
  list misses no change.
- With a cursor the stream first tells every change after it, then follows. `since=0` tells the whole record.
- A row is told as it stands when the feed reads it. A state that lasts less than a poll - `pending`, when the answer
  message follows at once - may not be told by an instance that did not write it.

### Answering

`POST /api/inbox/messages/{id}/answer` with `{"answers": [{"id": "a1", "value": "2", "note": "..."}]}`:

1. The question must be open and in time: 404 for an id the inbox does not hold, 409 for a message that is no
   question, for an answered question and for one whose answer is pending, 410 for an expired one. Nothing is sent.
2. The question becomes `pending`, by the signed-in person.
3. The reply `{answers, answered_by: {kind: "human", id: <person>, via: "inbox-dashboard"}}` goes to the question's
   resume link, with the link's method and headers as the question gave them. A redirect is not followed: the token
   goes to the URL that the question names.
4. The call answers 200 with the row as it then stands and the outcome: the status and the body of the engine's
   answer. A 2xx outcome leaves the question `pending` until its answer message arrives. Any other outcome returns the
   question to `open`, and `outcome.body` carries the engine's reason. A link that does not answer within
   `inbox.reply.timeout` is the outcome 502.

Whether each answer fits its item is the engine's to say, in its own words. The dashboard checks only that `answers`
is a list of maps. A question that stays pending for longer than `inbox.pending.timeout` is open again: its answer
message normally arrives within seconds.

## Who is at the page

One function, `inbox.identity`, decides, on both paths: as the authentication function of the `rest.yaml` entries, and
when each function of the API asks it for itself. A function never reads the request's session map, because an engine
that relays a call for the UI does not pass this file's `rest.yaml`, and a caller of the event endpoint writes that
map itself.

A field installation integrates its own identity provider by registering its own function under the route
`inbox.identity`: it answers `true` with the person in the `who` header, or the refusal the page sees. The sample is
`inbox.auth`:

- `none`, for development: no sign-in. A page names its user in the `X-Inbox-User` header, and a call without it is
  made by `anonymous`.
- `oauth2`: a bearer access token validated against the issuer's published keys (`inbox.oauth2.issuer`, `.audience`,
  or `.jwks-url`; PyJWT, the `ask` extra). A page signs a person in by Authorization Code with PKCE - a public client
  in the browser - from the issuer and the client id that `GET /api/inbox/config` names. The person is the token's
  `preferred_username`, else its `email`, else its `sub`.

## Configuration

| Key | Default | Meaning |
| --- | --- | --- |
| `yaml.kafka.flow.adapter` | `classpath:/kafka-flow-adapter.yaml` | the two bindings; the cluster is `KAFKA_BOOTSTRAP_SERVERS` or client templates of your own (the Kafka extension's guide) |
| `inbox.store` | `memory` | `memory` (development and the tests: empty again after a restart, and no transcripts) or `postgres` |
| `inbox.postgres.host` / `.port` / `.database` / `.username` / `.password` / `.ssl` / `.timeout.ms` | the transcript audit store's defaults | the connection; the password a `${POSTGRES_PASSWORD}` reference, resolved from the environment and never logged |
| `inbox.poll` | `1s` | how often the feed looks for changes that another instance wrote |
| `inbox.sweep` | `15s` | how often open questions past their expiry are marked expired, and stale pending ones reopened |
| `inbox.pending.timeout` | `5m` | how long a question stays pending without its answer message |
| `inbox.reply.timeout` | `10s` | how long a resume link may take to answer a reply |
| `inbox.auth` | `none` | `none` or `oauth2` |
| `inbox.oauth2.issuer` / `.audience` / `.jwks-url` | - | with `oauth2`: the token's validation. A URL that holds a user id and a password stops the boot, by the key's name |
| `inbox.oauth2.client-id` / `.scopes` | - / `openid profile email` | with `oauth2`: the page's sign-in (PKCE) |
| `inbox.title` | `Inbox` | the page's title, told through `GET /api/inbox/config` |

A setting is read by the pack's one rule, whether a YAML file holds the value or a `${NAME:default}` reference or a
`-D` override gives it as text: a port and `.timeout.ms` are whole numbers; the four durations are seconds, or `ms`,
`s`, `m`, `h`, `d` right after the number, more than zero and at most 2147483647 ms; `inbox.postgres.ssl` is `true` or
`false`. A value that is none of these stops the boot by the key's name.

## The store

`schema/postgres.sql` holds two tables and a sequence: `inbox`, one row for each message; `inbox_comment`; and
`inbox_seq`, the change sequence that both tables draw from. It is applied once, by an installation's own migration
or by `dev/schema-apply.sh`, and every statement is safe to repeat.

Every write takes one advisory lock for its transaction (`pg_advisory_xact_lock(452823510904)`), so the change
sequence is in the order of the commits. That is what lets a feed read "every change after my cursor" and miss none,
and what makes a question and its answer that two instances write at the same moment leave the question answered.

The rows and the comments after a cursor are read as of one instant: the two statements run in one transaction that
begins with `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY`. Read on two snapshots, a comment written
between the two statements could be told while the row written before it was not, and a reader that went on from the
comment's sequence would never be told that row.

The dashboard never deletes a row. The inbox is a record, and a person who was away wants to see what happened
without them. `schema/purge.sql` is the purge an installation runs on its own schedule: answered and expired
questions with their comments, answers and notifications that have not changed for 30 days. `dev/inbox-purge.sh` runs
it against the development container.

## What to know before a deployment

- **A refused message is a dead letter.** `inbox.intake` answers 400 for a message it refuses. The adapter retries a
  failure of any kind and then writes the record to the binding's `dlq-topic`, `inbox-dashboard-dlq`. With the
  adapter's defaults the messages behind it on the same topic wait for about 1.5 seconds; the other topic does not
  wait. The log line names the reason.
- **A store that does not answer for longer than the adapter retries sends the messages that arrive meanwhile to the
  dead-letter topic.** The retries are the Kafka extension's, `kafka.flow.max.retries` and
  `kafka.flow.retry.backoff.ms`, and apply to every failure alike. Publishing the dead letters to their topic again is
  safe at any time, since a message whose id the inbox holds changes nothing; the record's `dlq.origin.topic` header
  names the topic.
- **The health check reads the store.** `inbox.health` is a mandatory dependency beside `kafka.health`: when the
  database cannot be read, `/health` answers DOWN with the failure's type.
- **Another instance's change arrives with the poll.** The instance that wrote a change tells its own streams at
  once; the others find it within `inbox.poll`.
- **A question's answer is the engine's.** Only an answer message from the notify topic makes a question `answered`.
  The dashboard's own `pending` says that a reply was sent, not that the engine acted on it.

## Tests

`tests/test_inbox_dashboard.py` runs the shared vectors (`tests/vectors/inbox-dashboard-vectors.json`, written by
`scripts/generate-inbox-dashboard-vectors.py`, whose `--check` the tests run): what the intake does with a message and
the row it writes, how the states move step by step, the request an answer sends, what the list is asked for and the
page it returns, the replay, the stream's cursor, and a page size, a time, a text, a message id and a setting as the
one rule reads them. It drives the application in process: the intake, the API over the host with `rest.yaml`, an
answer accepted, refused and unanswered against a stand-in for the engine, the sweep, the comments, the stream, the
two sign-in modes on both paths, a replaced identity function, the transcripts, the health check and the log's lines.
The PostgreSQL store runs on a recording fake of the pool and, gated on `INBOX_TEST_URL`, on a live PostgreSQL: every
state case and the page case against the reference store, 24 questions with their answers written at the same
moment, and a comment written between the two statements of a read.
