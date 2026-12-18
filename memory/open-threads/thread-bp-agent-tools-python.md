- [x] **(blueprint) The essential built-in tools for agent loops in this pack (RFC-0013, now ADR-0036) - CLOSED
  2026-12-07 on the maintainer's word: "you can close bp-agent-tools-python and bp-agent-tools-nodejs".**
  Built and merged as #63 (the file, web and clock tools), #64 (the knowledge-graph tools and `file.extract`), a
  relative `include` as #65, and the MCP recipes with their digests as #66 and #67; accepted as ADR-0036 on
  2026-11-18 (mercury-composable #650) and shipped in 4.12.31; extended by #89 (the `_Ingested` label) and by
  the bounds of #92 (no text that a model or a site writes decides how long a tool runs).
  Lesson: a thread that waits for a ruling made in another repository is re-read when that ruling lands - this
  one stood open nineteen days after RFC-0013 became ADR-0036, until a memory review read it. The narrative:
  the logs 2026-11-17-094509 to 2026-11-18-090840, and this file's history holds the plan as it was settled.
  → serves: vision-mercury-python
  <!-- id: bp-agent-tools-python | created: 2026-11-17 | last_used: 2026-12-07 | uses: 8 | tier: archive-candidate | origin: 2026-11-17-094509 -->
