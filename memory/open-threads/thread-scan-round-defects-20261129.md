- [x] **Behaviours the code-quality round of 2026-11-29 found and did not change - FIXED (PR #91, merge `9eae9d0`,
  2026-11-30; the Node twin mercury-nodejs #152).** Each was a place where the packs answered differently, where
  this one answered a 500, or where a wrong value was accepted without a word: the agent tools' address check and
  globs, the LLM helper's numbers and the audit grace, the ticket rule, the row id, the `rest.yaml` flags, the upload
  bound, the edge's error bodies. Lesson: a round that may not change behaviour still writes down what it reads as
  wrong - the list became the next round's brief, one rule per behaviour, fixed in both packs at once. Full record:
  the session log 2026-11-30-060808.
  <!-- id: scan-round-defects-20261129 | created: 2026-11-30 | last_used: 2026-11-30 | uses: 2 | tier: archive-candidate | origin: 2026-11-30-031840 -->
