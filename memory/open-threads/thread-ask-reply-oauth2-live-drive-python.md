- [ ] **The `oauth2` sign-in of the ask-a-person reply: a live drive against an issuer, and its loose ends - a
  follow-up sprint (the maintainer, 2026-12-07: "for the user authentication for oauth2 sign-in, we will do a
  follow up sprint to do live drive and close any loose ends").**
  The reply page's own sign-in is built: `ask.reply.auth: oauth2`, Authorization Code with PKCE in the page,
  the access token validated against the issuer's published keys. Its tests validate a token against a key set
  that the test serves; the sign-in was never driven live against an issuer. The sign-in of the React UI of the
  agent-question app was, on 2026-11-20. ADR-0039 in mercury-composable declares the drive of the reply page's
  sign-in as no part of its decision. Not started: the sprint's scope and its date are the maintainer's. The
  Node.js twin is `ask-reply-oauth2-live-drive-nodejs`.
  - origin: 2026-12-07-201016
  → serves: vision-mercury-python
  <!-- id: ask-reply-oauth2-live-drive-python | created: 2026-12-07 | last_used: 2026-12-07 | uses: 1 | tier: working | origin: 2026-12-07-201016 -->
