# Minimalist Kafka

The pack's opt-in Kafka extension: an application on this pack subscribes to topics and publishes to them as an
engine application does. The Python twin of the Java engine's `system/minimalist-kafka` and of the Rust engine's
`mercury-minimalist-kafka` crate, built for RFC-0022 in the mercury-composable repository; the Node.js twin is
mercury-nodejs `extensions/minimalist-kafka`.

- **Inbound - the Kafka flow adapter.** A `kafka-flow-adapter.yaml` in the engines' grammar binds a topic to a
  function. A pack runs no flows, so a binding names its function through the routing rules
  (`default -> task://inbox.intake`). The function receives the record as the dataset an engine's flow receives -
  `header`, `metadata`, `body` - and the offset is committed after it returns, so delivery is at least once. A
  failure is retried and then written to the binding's `dlq-topic`.
- **Outbound - `simple.kafka.notification`.** An event with a `topic` header is published to that topic: the other
  headers travel as Kafka headers, the body is bytes as they are or a map or a list as JSON, and the caller is
  answered when the broker has acknowledged the record.
- **Health - `kafka.health`.** One Metadata request, for `mandatory.health.dependencies`.

Nothing connects to Kafka until an application adopts it.

## Adopt it

1. `pip install 'mercury-composable[kafka]'` - the Confluent client over librdkafka, the client family of the Rust
   engine. Its wheel carries a native library.
2. Copy `minimalist_kafka.py` next to your application file and import it there:

```python
import minimalist_kafka  # noqa: F401
```

3. To consume, copy `sample/kafka-flow-adapter.yaml` into the `resources` folder next to your application file,
   make the bindings yours, and name the file in `application.yml`:

```yaml
yaml.kafka.flow.adapter: 'classpath:/kafka-flow-adapter.yaml'
mandatory.health.dependencies: 'kafka.health'
```

4. Name the cluster with `KAFKA_BOOTSTRAP_SERVERS`, or with client templates of your own.

An adapter file, a setting or a template that cannot be used stops the start, and the line names what is wrong.

## What is in this folder

| File | What it is |
|------|------------|
| `minimalist_kafka.py` | The extension: the flow adapter, `simple.kafka.notification`, `kafka.health` |
| `sample/kafka-flow-adapter.yaml` | An adapter file to start from |
| `sample/kafka-consumer.properties`, `sample/kafka-producer.properties` | The client templates the extension uses when the `resources` folder holds none |

The pure half of the extension - the adapter file's grammar with every refusal, the routing rules, the dataset of a
record, the record of a publish, the client's settings and the outcome of one delivery - is held by
`tests/vectors/minimalist-kafka-vectors.json`, the file that the Node.js pack holds too, and by
`tests/test_minimalist_kafka.py`. `scripts/generate-minimalist-kafka-vectors.py` writes the file; with `--check`
it says whether the file is what it writes.

## Run its tests against a broker

The tests run without a broker. One test needs one and is skipped without it:

```bash
KAFKA_TEST_SERVERS=127.0.0.1:9092 .venv/bin/pytest -q tests/test_minimalist_kafka.py
```

The `kafka-standalone` helper of the mercury-composable repository is such a broker. The test publishes two
records through `simple.kafka.notification`, reads them through a binding, sees the one its function refuses on
the dead-letter topic, and asks `kafka.health`; its topics and groups are its run's own.

## The guide

[Minimalist Kafka](../../docs/guides/minimalist-kafka.md) is the page: the adapter file and its rules, what a
function receives, retries and the dead-letter topic, the publish, the client templates and the consumer group
protocol, the health function, what the log holds, the differences from the engines and the limits of version 1.
