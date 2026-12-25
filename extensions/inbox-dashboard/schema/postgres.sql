-- The inbox: the reference schema (PostgreSQL) of the Inbox dashboard, ADR-0043 in mercury-composable (section 12.2 of
-- draft-design-specs/ask-a-person-protocol.md) - every question, answer and notification of the ask-a-person protocol
-- as the dashboard received it from the two topics, and the comments on a question, of every gateway. It lives beside
-- the transcript tables of the LLM helper (extensions/llm-helper/schema/postgres.sql), which a question joins by
-- correlation_id and graph_id.
--
-- The writer is the dashboard (extensions/inbox-dashboard). Every message is a row, as it was received, under the
-- message's own id: a redelivery changes nothing. A question's row also carries its state. The writes do not depend
-- on the order of the messages: a question that arrives finds its answer row, if one is there, and is answered at
-- once; an answer that arrives marks its question's row, if one is there. A question's message holds its resume link
-- - the request that answers it, with the token - while the question is open or pending, and loses it when the
-- question is answered or expired. A comment is the protocol's fourth message: one that a person writes in the
-- dashboard is published to the notify topic, and one of another gateway arrives from it; each is kept once, under its
-- message's id, with its question, which may arrive after it. Every write takes the next value of inbox_seq, the change
-- sequence that a feed reads from, inside a transaction that begins with pg_advisory_xact_lock(452823510904), so the
-- sequence is in the order of the commits. The dashboard never deletes a row - purge.sql is the installation's.
--
-- An installation that implements the store's contract on another database keeps the tables (or their equivalent),
-- the key, the state values and the indexes. Byte-identical in mercury-python and mercury-nodejs
-- (extensions/inbox-dashboard/schema/postgres.sql). Version 2 of the inbox schema: the comments of every gateway.
-- Applied to a database that holds version 1, this file brings it to version 2 and keeps what it holds; every statement
-- is safe to repeat. The dashboard does not start on an earlier version. The question table of the earlier
-- ask-a-person flow (extensions/ask-person/schema/postgres.sql) is left as it is, and nothing is migrated.

CREATE TABLE IF NOT EXISTS inbox_schema (
  version     INTEGER PRIMARY KEY,
  applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO inbox_schema (version) VALUES (1) ON CONFLICT DO NOTHING;
INSERT INTO inbox_schema (version) VALUES (2) ON CONFLICT DO NOTHING;

CREATE SEQUENCE IF NOT EXISTS inbox_seq;

CREATE TABLE IF NOT EXISTS inbox (
  id              TEXT         PRIMARY KEY,              -- the message's id: a redelivery changes nothing
  seq             BIGINT       NOT NULL,                 -- the change sequence that a feed reads from
  type            TEXT         NOT NULL CHECK (type IN ('question','answer','notification')),
  question_id     TEXT,                                  -- an answer's or a notification's question; a question's own id
  graph_id        TEXT         NOT NULL,                 -- a graph's id, or a flow's
  correlation_id  TEXT         NOT NULL,                 -- the transaction: joins the transcript tables
  node            TEXT,
  turn            INTEGER,
  topic           TEXT         NOT NULL,                 -- the topic it arrived on
  summary         TEXT,                                  -- a question's or a notification's one line, for the list and the search
  message         JSONB        NOT NULL,                 -- the message as received; a question's without its resume link once the wait is over
  sent_at         TIMESTAMPTZ  NOT NULL,                 -- the message's time
  received_at     TIMESTAMPTZ  NOT NULL,
  state           TEXT         CHECK (state IN ('open','pending','answered','expired')),  -- a question's; else null
  screening       TEXT,                                  -- a question's: human, ai or both
  expires_at      TIMESTAMPTZ,                           -- a question's
  assigned_to     TEXT,                                  -- the person asked to follow up, if any
  pending_by      TEXT,                                  -- who submitted an answer through this dashboard
  pending_at      TIMESTAMPTZ,
  answered_by     JSONB,                                 -- the answer message's answered_by: kind, id, via
  answered_at     TIMESTAMPTZ,                           -- the answer message's time
  updated_at      TIMESTAMPTZ  NOT NULL
);
-- the feed, the questions that wait, a case's history, a question's answer and notifications, the list's order
CREATE INDEX IF NOT EXISTS inbox_seq_idx   ON inbox (seq);
CREATE INDEX IF NOT EXISTS inbox_open      ON inbox (state, sent_at) WHERE type = 'question';
CREATE INDEX IF NOT EXISTS inbox_case      ON inbox (correlation_id, sent_at);
CREATE INDEX IF NOT EXISTS inbox_question  ON inbox (question_id);
CREATE INDEX IF NOT EXISTS inbox_sent      ON inbox (sent_at, id);

-- the comments of every gateway: the ones written in this dashboard, which it publishes, and the ones it reads from
-- the notify topic
CREATE TABLE IF NOT EXISTS inbox_comment (
  id           BIGSERIAL    PRIMARY KEY,
  seq          BIGINT       NOT NULL,                    -- the same change sequence as the inbox's
  question_id  TEXT         NOT NULL,                    -- the question it is on, which may arrive after it
  author       TEXT         NOT NULL,                    -- the comment's by.id: who wrote it
  text         TEXT         NOT NULL,
  refer_to     TEXT,                                     -- whoever is asked to follow up: a name, or human or ai
  created_at   TIMESTAMPTZ  NOT NULL,                    -- the comment's time, as its gateway wrote it
  message_id   TEXT,                                     -- the comment message's id: a redelivery changes nothing
  kind         TEXT,                                     -- the comment's by.kind: human or ai
  via          TEXT,                                     -- the comment's by.via: the gateway it was written in
  received_at  TIMESTAMPTZ                               -- when this dashboard took it
);
-- from version 1: the four columns on a table that version 1 created, and its comments as what they are - a person's,
-- written in this dashboard and never published, so without a message id
ALTER TABLE inbox_comment ADD COLUMN IF NOT EXISTS message_id TEXT;
ALTER TABLE inbox_comment ADD COLUMN IF NOT EXISTS kind TEXT;
ALTER TABLE inbox_comment ADD COLUMN IF NOT EXISTS via TEXT;
ALTER TABLE inbox_comment ADD COLUMN IF NOT EXISTS received_at TIMESTAMPTZ;
UPDATE inbox_comment SET kind = 'human', via = 'inbox-dashboard', received_at = created_at WHERE via IS NULL;
CREATE INDEX IF NOT EXISTS inbox_comment_seq_idx  ON inbox_comment (seq);
CREATE INDEX IF NOT EXISTS inbox_comment_question ON inbox_comment (question_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS inbox_comment_message ON inbox_comment (message_id);

-- Roles, for an installation (the development container runs as its one user): the dashboard writes the inbox and
-- reads the transcripts with the least privilege, and people read.
--   GRANT SELECT, INSERT, UPDATE ON inbox TO inbox_writer;
--   GRANT SELECT, INSERT ON inbox_comment TO inbox_writer;
--   GRANT SELECT ON inbox_schema TO inbox_writer;            -- the dashboard reads the version when it starts
--   GRANT USAGE ON SEQUENCE inbox_seq, inbox_comment_id_seq TO inbox_writer;
--   GRANT SELECT ON transcript, transcript_turn TO inbox_writer;
--   GRANT SELECT ON inbox, inbox_comment, inbox_schema TO transcript_reader;
