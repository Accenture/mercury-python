-- The inbox's purge: what an installation runs on its own schedule and policy. The dashboard never deletes a row -
-- the inbox is a record, and a person who was away wants to see what happened without them - so an answered or
-- expired question, every answer, every notification and every comment stay until this runs. The interval is the
-- installation's retention (30 days here; the transcript tables keep their own).
-- Byte-identical in mercury-python and mercury-nodejs (extensions/inbox-dashboard/schema/purge.sql).

-- the comments of a question that is about to go
DELETE FROM inbox_comment WHERE question_id IN (
  SELECT id FROM inbox WHERE type = 'question' AND state IN ('answered', 'expired')
    AND updated_at < now() - interval '30 days');

-- a message that waits for nobody and has not changed for the retention
DELETE FROM inbox WHERE (state IS NULL OR state IN ('answered', 'expired'))
  AND updated_at < now() - interval '30 days';

-- a comment whose question the inbox does not hold - it never arrived, or it went in an earlier purge - once the
-- inbox has held the comment for the retention
DELETE FROM inbox_comment c WHERE COALESCE(c.received_at, c.created_at) < now() - interval '30 days'
  AND NOT EXISTS (SELECT 1 FROM inbox q WHERE q.id = c.question_id AND q.type = 'question');
