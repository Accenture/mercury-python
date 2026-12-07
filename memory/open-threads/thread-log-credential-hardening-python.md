- [ ] **RFC-0019 work package 8 in this pack: the log lines by the engines' rules and the elective log-masking
  extension - BUILT 2026-12-06 and OPENED as #100 and #101 (the maintainer, in the Java engine's session: "please proceed with
  WP8 for the language packs"; then "Yes, open them"); both MERGED the same day (merges `67b8fb2` and
  `94743d9`).**
  Two commits: `ea4f3ef` on `fix/log-credential-hardening` (the trace path, `mask_url()`, the refused
  endpoints, the access line, the trace record at any level, the pages), merged as #100; and `67aa942` on
  `feat/log-masking-extension` (`add_log_filter()`, `extensions/log-masking`, the module search path of
  `mercury-serve`, the guide page), #101, whose base GitHub moved to `main` when the first branch was
  deleted, marked ready on the maintainer's word and merged. `67aa942` is `e0b11e4` amended: the type check of the Python 3.11 job failed on the hook's
  filter type, which now follows the running Python ([[conv-python-quality-gates]]). The Node.js twin is
  built the same way in its repository. The rule is [[log-lines-by-the-engines-rules]].
  **Ruled (the maintainer, 2026-12-06): "Your notes about OTLP and MCP. Both of these protocols do not use
  plain user id and password encoded in URL so it should not be a security issue."**
  - **No refusal is built for the `url` of an MCP server.** The MCP binding's line with the error text of the
    MCP SDK stays declared on the page; the server file has `headers` for a credential.
  - **The endpoint of the OpenTelemetry forwarder: the question of refusal or mask is closed.** What #100
    merged stays - the refusal when the forwarder starts. That it stays is my reading of the ruling.

  **What the survey found and left, for the maintainer's ruling:**
  - **`ask.graphs` and `ask.reply.url` with a user id and a password are masked in the lines and not refused.**
    A reply URL with a credential would go into every link that a person receives.
  - **The line for a function that fails with no caller waiting writes a structured error body in full.** The
    engines name such a body by its kind and size in their graph lines; this line is declared as it is.
  - **`GraphSandbox.address` drops the credential of the graph URI by its own code,** not through
    `mask_url()`: it writes no `***` where a credential was.
  - **Not built:** a refusal for a rule that uses more than the shared pattern subset, which the page
    declares and no check enforces; the analyzer re-scan of this change.
  **Driven live 2026-12-06** with the two engines and the Node.js pack, the released version of each runtime
  as the control (mercury-composable `docs/test-reports/log-content-live-drive.md`); RFC-0019 was accepted as
  ADR-0040 the same day (mercury-composable #723).
  **Next:** the rulings above.
  - origin: 2026-12-06-161356
  → serves: vision-mercury-python
  <!-- id: log-credential-hardening-python | created: 2026-12-06 | last_used: 2026-12-07 | uses: 2 | tier: working | origin: 2026-12-06-161356 -->
