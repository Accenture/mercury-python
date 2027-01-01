- [ ] **A query value is decoded once at the REST edge (issue #126; a contributor's pull request #127 from a fork,
  MERGED 2027-01-01, merge `e62288f`): reviewed and found correct, its loose ends settled on the contributor's
  branch at the maintainer's word; what is left is the Node.js twin.**
  The defect: aiohttp's `request.query_string` is already decoded, and `parse_query` decoded each name and value
  again, so a value with an encoded `%` arrived changed (`q=50%2541` as `50A`), for a function behind an entry and
  for the static content filter; `AsyncHttpRequest.query_string` was the decoded text, where the guide says the raw
  one. #127 reads `request.rel_url.raw_query_string` at both places (`rest_automation.py`, `_prepare` and
  `_run_filter`). Both engines pass the query string as sent and decode once (`HttpRouter.java`, the Rust
  `server.rs`; read, not run). The shared vectors are unchanged: the parser is the same, and the edge is held by
  each pack's tests over HTTP.
  - **The review (2027-01-01):** the pull request's test fails with the source as it was and passes on the branch;
    16 query strings sent as raw request lines - to a function, through an absolute-form target, and to a filter -
    arrive decoded once on the branch, where 6 of 16 arrived wrong before; the same with aiohttp's pure-Python
    parser and with aiohttp 3.10.0. Two loose ends: the filter's line had no test (with that line alone put back,
    every test passed), and the upgrade note had no class.
  - **Settled on the contributor's branch (commit `cc189f0`, pushed with the maintainer's word, and a comment on the
    pull request):** `test_static_content_filter_query_values_are_decoded_once`, which fails on the filter's line as
    it was; the upgrade note marked `ACTION`. The suite with it: 4196 passed, 78 skipped.
  - **What is left: the Node.js twin has the same defect**, confirmed by running the built pack:
    `decodeQueryString` in its `src/rest-automation.ts` reproduces aiohttp's decoded text on purpose and
    `parseQuery` decodes again, at two call sites; nothing there is changed and it has no issue. For its fix:
    `url.search` is not the text as sent, since Node's `URL` encodes `'`, `"`, `<` and `>`, so the values would be
    right and `queryString` is exact only when taken from `req.url`.
  **How to apply:** a text that a framework hands over is checked for whether it is already decoded before the pack's
  parser reads it, in both packs; a fix with two call sites has a test at each, which is shown by putting one line
  back alone.
  <!-- id: query-decoded-once | created: 2027-01-01 | last_used: 2027-01-01 | uses: 1 | tier: working | origin: 2027-01-01-190853 -->
