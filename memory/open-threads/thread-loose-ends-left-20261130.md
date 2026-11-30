- [ ] **What the loose-ends round of 2026-11-30 found and left (PR #92, merge `00e9afb`; the Node twin
  mercury-nodejs #153, merged the same day). No further round is decided: the maintainer rules whether any of these is worth one.** The
  same in both packs unless said. (1) YAML at the parser's level: PyYAML takes U+0085, U+2028 and U+2029 as line
  breaks, limits anchor names and starts a comment at a `#` right after a quoted scalar - the 308 of 126,316
  generated scalars on which this pack and a reference of the core schema differ. (2) A number above 2^53-1 read
  from JSON text is exact here and rounded in the Node pack: the engine's answer, a row read back, a request
  body. (3) Agent tools: a "character" is a code point here and a UTF-16 unit there (a line cut to 500); charset
  labels differ (`iso-8859-1`, `utf-16` with a mark, and `idna` raises here); two `href` on one link; the order
  of two refusals in one request (10 of 351 probes); `file.search` reads each file whole; how deep a regular
  expression may nest: more than about 490 nested groups are refused here by the interpreter's recursion limit,
  while in the Node pack the worker's stack decides, so 30,000 nested groups are a 400 on one platform and run
  on another, inside the search's bound either way. (4) The MCP binding's
  `timeout_ms` and `mcp.call.timeout.ms` still go through each runtime's own number reader. (5)
  `otel.exporter.otlp.timeout` and its connect timeout are read with a silent fallback. (6) `.properties` files
  take `key=value` lines only, without Java's escapes. The rule for a fix, if one is asked for:
  [[conv-one-rule-and-a-bound]].
  <!-- id: loose-ends-left-20261130 | created: 2026-11-30 | last_used: 2026-11-30 | uses: 1 | tier: working | origin: 2026-11-30-083700 -->
