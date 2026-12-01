- [ ] **Readings of the 4.12.31 live drive that are this pack's wait for the maintainer's ruling
  (2026-12-01).** The drive ran both engines through both packs; nothing failed, and the Node.js pack showed
  the same three.
  - **A `stream: true` entry sends its response head with its first chunk.** `GET /questions/events` from a cursor
    that is current - what the UI sends after its replay - answered nothing for 30 seconds, then the head and the
    first keep-alive (`: ping`), measured with `curl` on both packs. Until then the UI's header reads *connecting*,
    though the replay has shown every row and no event is lost; a proxy that waits less than 30 seconds for a
    response head would close such a stream. A fix would be the host's: the head written when the stream opens.
  - **A conversation's `model` in the audit store is the configured name for a loop (`claude-haiku-4-5`) and the
    provider's name for a single call (`claude-haiku-4-5-20251001`).** One of the two is the intended one.
  - **The README of `extensions/agent-question` names `extensions/llm-helper/dev/schema-apply.sh`,** a script
    neither pack ships: the audit schema applies when `postgres-up.sh` first starts the database.
  - **The development stores are reachable from the network, and one script puts a password on a command line.**
    `postgres-up.sh`, `graph-up.sh` and the pages' `docker run` for Redis publish their ports on every interface
    (`-p 5432:5432`, `-p 8081:8081`, `-p 7474:7474 -p 7687:7687`, `-p 6379:6379`); under Colima they listened on
    `*` on the host while the drive ran - Redis without a password, and pgweb, which serves the database without
    a login. `postgres-up.sh` gives pgweb the database password inside its `--url` argument, so it is readable
    in the container's arguments. A change would bind the ports to `127.0.0.1` and hand pgweb its URL through its
    environment. Seen when the maintainer asked whether the drive's own credential echo - a throwaway password in
    a command's arguments, printed by a timeout's error text - was in shipped code: it was the drive's script.
  - Not a defect, recorded for the page: a wait decided at the engine itself stays `open` in the question record
    until it expires or a click meets `nothing-waiting`, since the pack learns of a decision only when the
    decision passes through it.
  - origin: 2026-12-01-023851
  → serves: vision-mercury-python
  <!-- id: live-drive-readings-20261201 | created: 2026-12-01 | last_used: 2026-12-01 | uses: 1 | tier: working | origin: 2026-12-01-023851 -->
