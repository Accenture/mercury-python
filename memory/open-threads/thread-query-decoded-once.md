- [x] **A query value is decoded once at the REST edge, in both packs (issue #126) - CLOSED 2027-01-01 at the
  maintainer's word, with both fixes merged.** #127, a contributor's pull request from a fork, MERGED 2027-01-01
  (merge `e62288f`) with its loose ends settled on its branch (`cc189f0`); the Node.js twin, mercury-nodejs #180,
  MERGED the same day (merge `bfaaa45`). Each edge gives its parser the query text as sent, for a function and for
  the static content filter, and `query_string` is the raw text the guide describes.
  Lesson: a text that a framework hands over is checked for whether it is already decoded before the pack's parser
  reads it, and a fix with two call sites has a test at each, shown by putting one line back alone. The narrative:
  the log 2027-01-01-190853, and mercury-nodejs's 2027-01-01-192935.
  <!-- id: query-decoded-once | created: 2027-01-01 | last_used: 2027-01-01 | uses: 1 | tier: working | origin: 2027-01-01-190853 -->
