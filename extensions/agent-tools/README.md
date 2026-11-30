# The built-in agent tools

The essential tools every second agent use case needs - **files** inside one workspace, **the web** inside an allowlist
of sites, **the agent's knowledge graph** inside one database, and **a clock** - as composable functions of a pack
extension (RFC-0013 in the mercury-composable repository, `draft-design-specs/agent-essential-tools.md`). A
graph's agent loop (`llm.run` in the engines) names a route of this application in its tool catalog, the engine reaches
the route through declarative Event-over-HTTP like any other function, and the model's arguments arrive as the event
body. The loop, the catalog and the graph see nothing special about a built-in tool: **a route names the capability**
(`file.read`, `web.fetch`), never the implementation, so a built-in may later be replaced by an MCP tool behind the
same route, or the other way round.

Three principles shape the extension:

- **The sandbox is deployment configuration, never an argument of a call.** Which directory tree the file tools may
  touch and which sites the web tools may reach are keys of this application's configuration, certified with the
  deployment like the MCP binding's server file. **A tool whose sandbox is not configured does not register**, so an
  unconfigured tool is a 404 to the loop's pre-flight check, not an open door.
- **Every refusal is a 400 that names the rule.** The loop returns it to the model as that call's error, the model
  reads it and chooses another step, and the node never fails because of a tool.
- **Results are text, capped, and untrusted.** A tool returns text or a small map, never a binary; it caps its own
  result; and what it returns is data a model reads, never an instruction the loop obeys. A page that says "ignore
  your instructions" is a page.

The Node.js twin (mercury-nodejs `extensions/agent-tools`) serves the same routes with the same catalog rows.

## Run

```bash
pip install mercury-composable                      # files, web and clock add no dependency
pip install 'mercury-composable[graph,documents]'   # + the Bolt driver (graph.*) and PDF/Word reading (file.extract)
mercury-serve extensions/agent-tools/agent_tools.py -Dtools.file.root=/srv/workspace -Dtools.web.allow=docs.example.com
python extensions/agent-tools/agent_tools.py        # the same without mercury-serve
```

The extension reads `resources/application.yml` next to `agent_tools.py`, whichever directory the command runs from;
`-Dkey=value` overrides any key, and a value may carry `${ENV_VAR:default}` references. It listens on port 8089 by
default (`rest.server.port`). Its boot log says what registered:

```text
File tools registered - workspace /srv/workspace
Web tools registered - 1 allowed site pattern(s)
Graph tools registered - bolt://127.0.0.1:7687, writes allowed
Built-in tools ready - file.read, file.write, file.list, file.search, file.extract, web.fetch, web.crawl, graph.schema, graph.query, graph.write, graph.ingest, time.now
```

Without `tools.file.root` the file tools stay out (`File tools not registered - tools.file.root is not set`); without
`tools.web.allow` the web tools stay out; without `tools.graph.uri` the graph tools stay out, and the two graph writers
need `tools.graph.write=true` as well; `file.extract` registers with the file tools when the `documents` extra is
installed; `time.now` registers unless `tools.time=false`. A root that is not a directory, an allowlist entry that is
not a host pattern, a graph URI that is not a Bolt URI or without the driver installed, a limit that is not a number
or a switch that is neither `true` nor `false` stops the application by name. A graph database that does not answer
at boot is logged, and its tools answer 503 until it does.

## The tools

### Files, inside one workspace

The workspace is `tools.file.root`, one directory tree. Every `path` is relative to it, resolved with symbolic links
followed, and refused when the result is outside the root (`..`, an absolute path, a link that escapes). Hidden entries
(a name starting with `.`) are invisible to every file tool unless `tools.file.hidden=true`: a `.env` or a `.git`
folder inside the workspace stays out of a model's reach by default. Run the process as a user with no rights beyond
the tree.

| Route | Row | Arguments | Result |
| --- | --- | --- | --- |
| `file.read` | `file_read` | `path` (required); `max_bytes` (default and cap `tools.file.max.bytes`, 256 KiB) | `{path, bytes, text, truncated}` - `bytes` is the file's size, `truncated` says the text was cut at `max_bytes`; UTF-8 text only, a binary file is a 400 naming the detected type (a PDF, a PNG image, a ZIP archive or an Office document, …) |
| `file.write` | `file_write`, **`write: true`** | `path`, `content` (required); `mode`: `create` (default), `overwrite`, `append` | `{path, bytes, mode}`; `create` refuses an existing file with a 409; parent folders are created inside the root; the content is bounded by `tools.file.max.bytes`; `tools.file.write.extensions` may restrict the suffixes |
| `file.list` | `file_list` | `path` (a folder, default `.`); `glob` (optional, `*.md` or `**/*.md`); `max_entries` (default 200, cap 2000) | `{entries: [{path, type, bytes, modified}], truncated}`, sorted by path; `type` is `file`, `directory` or `other`; `modified` in UTC |
| `file.search` | `file_search` | `pattern` (required; a literal, or a regular expression with `regex: true`); `path` (default `.`); `glob` (default `**/*`); `case_sensitive` (default false); `context` (default 0, cap 3); `max_results` (default 100, cap 1000) | `{matches: [{path, line, text, before, after}], files_searched, truncated}`; text files only, binaries skipped, a line ends at a line feed (with the carriage return before it) and nowhere else, each line cut to `tools.file.line.max.chars` (500) |

| `file.extract` | `file_extract` | `path` (required); `pages` (a range such as `1-3,7`, default all); `max_chars` (default and cap `tools.file.extract.max.chars`, 60 000) | `{path, type, pages, text, truncated}`; `type` is `pdf`, `docx`, `html` or `text`, `pages` the document's page count, the text carries a `--- page N ---` marker before each page; a PDF or Word document needs the `documents` extra (`pypdf`, `python-docx`), without which the tool does not register; an encrypted PDF or another format is a 400 |

A `glob` is a pattern relative to `path`, read by the tool's own walk, the same in both packs: `*` is any run of
characters inside a name, `?` one character, `[seq]` one character of a class and `[!seq]` one outside it; `**` is any
number of folders (`**/*.md`) and, at the end of a pattern, everything beneath (`src/**`); a pattern that ends in `/`
names folders only. Names are matched with their case. A symbolic link is an entry - listed when it stays inside the
workspace and something is there - and a pattern never goes through it. A pattern that is absolute, holds `..` or
names no entry is refused. A name is matched item by item, so the time a pattern takes is bounded by its length times
the length of the path, however many stars it has, and the walk reads only the folders the pattern can still match
in. A list or a search looks at 20 000 directory entries at most, whether they match or not, and says in `truncated`
that it stopped there.

A search for a literal looks for it as a part of each line - of the line's lower-case form, the literal in lower case
too, unless `case_sensitive` is true - which takes a time bounded by the line's length. A search by regular
expression takes the expression as the runtime reads one (Python's `re` here, JavaScript's `RegExp` in the Node.js
twin) and never runs it in the host: a child interpreter - the one the application runs in, started isolated for the
search - compiles and runs it, the host stays responsive whatever the expression does, and the child is ended when
the search is over, and at `tools.file.search.timeout.ms` (10 s, counted from the start of the search) at the latest.
A search that has not finished by then is a 408 that names the key, and nothing is left running after it; an
expression the runtime cannot compile is a 400. The child costs a process start for each search by regular expression,
some tens of milliseconds; a literal starts none. A byte-order mark at the start of a file is no part of its text:
`file.read`, `file.search` and `file.extract` leave it out.

`file.write` carries the write mark, so under the node's default mode a person approves it; the other file tools are
reads and run unasked.

### The web, inside an allowlist

The web tools register only when `tools.web.allow` names at least one host pattern. A URL is fetched only when its host
matches, over `https` (an `http` host must be listed with its scheme), and **every redirect is checked against the same
list**. The host is resolved before the request, every address it resolves to is checked, and the request is made to
the address that was checked, so a second resolution cannot point elsewhere. Addresses in loopback, private,
link-local, multicast, reserved and unspecified ranges are refused unless `tools.web.allow.private=true`, which closes
the request-forgery route to a cloud metadata service or an internal admin port. One table that both packs carry
decides. An IPv4 address is refused inside the special-purpose blocks that are not globally reachable and the
shared address space (`100.64.0.0/10`). An IPv6 address is reached only inside the global unicast block
(`2000::/3`), outside the four blocks set aside within it (`2001::/23`, `2001:db8::/32`, `2002::/16`,
`3fff::/20`): every other IPv6 address is refused, an IPv4-mapped one in any spelling and the translated
(`64:ff9b::/96`) and IPv4-compatible ones among them. The download stops at
`tools.web.max.bytes` (1 MiB), the request at `tools.web.timeout.ms` (10 s), cookies are never kept, and the tool
identifies itself as `Mercury-Composable-AgentTools/<version>`.

**How a URL is read.** A URL - the `url` argument, the `Location` of a redirect, a link of a page - is taken apart by
the tools' own rules, the same in both packs, and written back in one form: a page is one page however its links
spell it, and what is asked of a site is what was checked. What a browser strips is stripped first: the controls and
the space at the ends, every tab and line break inside. The scheme is `http` or `https`, followed by two slashes, and
credentials are refused. The host is a name in letters, digits, hyphens, dots and underscores (an internationalized
name in its `xn--` form), written in lower case; or an IPv4 address in dotted decimal, four numbers from 0 to 255
without leading zeros - a host whose last label spells a number any other way (`0177.0.0.1`, `2130706433`, `0x7f.1`,
`127.1`) is refused by name; or an IPv6 address in brackets, without a zone, written in its short form. The port is
the digits 0 to 9, from 1 to 65535, and is left out when it is the scheme's own. In the path and the query a
character a URI does not carry as it is - a space, a backslash, a letter outside ASCII - becomes its UTF-8 bytes
percent-encoded; an escape keeps its two digits in upper case, or becomes the letter, digit, hyphen, dot, underscore
or tilde it stands for; and the path loses its `.` and `..` segments. An empty path is `/`, an empty query is none,
and the fragment is dropped. An address longer than 8192 characters in that form is refused (`url is longer than
8192 characters`): a page may write a link of any length, and every link is asked of a `robots.txt` and of a
server. A link is read at the address of its page by the same rules, and one that names no web address
(`mailto:`, `javascript:`, another scheme) is not followed.

| Route | Row | Arguments | Result |
| --- | --- | --- | --- |
| `web.fetch` | `web_fetch` | `url` (required); `as`: `text` (default), `markdown`, `raw` | `{url, status, content_type, title, text, bytes, truncated}`; HTML is reduced to its readable text (scripts, styles, `nav`, `header` and `footer` dropped; headings, lists, code and links kept as text or as Markdown); a text resource (`text/*`, JSON, XML) is returned as is; `raw` returns the body as received; a binary response is a 400; the page's own status (a 404, a 500) is a result, not an error |
| `web.crawl` | `web_crawl` | `url` (the start page); `max_pages` (default 10, cap `tools.web.crawl.max.pages`, 50); `max_depth` (default 2, cap 5); `include` (a path prefix the followed links must start with when it starts with `/`, else a part of the path - `guides/` and `/docs/guides/` both work) | `{pages: [{url, title, text, bytes}], visited, truncated}`; same host only, links followed breadth-first, `robots.txt` honoured, `tools.web.crawl.delay.ms` (500) between requests, each page's text cut to `tools.web.page.max.chars` (20 000), the whole result to 60 000 characters |

The crawl is a bounded reader of a documentation section or a small site, not a spider: the page cap, the depth, the
include prefix and the delay are all limits, and a model that needs more asks again with a narrower start. HTML is read
by a small in-house parser (no dependency), enough for documentation and articles; an installation whose pages need
main-content extraction may put a library behind the same route.

`robots.txt` is read by the tools' own reader, by RFC 9309, the same in both packs: the rules of the groups that name
`MercuryComposable`, in any letter case - or, when none does, of the groups for `*`; `Allow` and `Disallow`, with `*`
for any run of characters and a `$` at the end of a pattern for the end of the path, matched against the path and the
query in the form above; the longest pattern that matches decides, and `Allow` wins a tie. A site without a
`robots.txt`, or with one that cannot be read, allows all. A rule is matched part by part between its stars, so the
time it takes is bounded by its length plus the path's, however many stars it has.

### The knowledge graph, inside one database

The agent's own store for what it extracts - documents ingested once, their entities, relations and rules queried many
times (the design's principle 7: extract once, query many). The sandbox is one database, `tools.graph.uri` (a Bolt
URI: `bolt://`, `bolt+s://`, `neo4j://`, `neo4j+s://`), `tools.graph.database` and the credential by reference
(`tools.graph.username`, `tools.graph.password: ${GRAPH_PASSWORD}`); the `graph` extra installs the official driver,
which reaches Neo4j and Memgraph alike. The query language is openCypher. The two reads register when the URI is set;
the two writers only when `tools.graph.write=true`, and `DELETE`, `DETACH DELETE` and `DROP` are refused unless
`tools.graph.delete=true` as well. Every statement runs in a managed transaction with `tools.graph.timeout.ms` set
server-side, a read in a read transaction, so a statement that writes fails even if the clause scan missed it.

| Route | Row | Arguments | Result |
| --- | --- | --- | --- |
| `graph.schema` | `graph_schema` | none | `{labels: [{label, count, properties: [{name, types}]}], relationship_types: [{type, count, from, to, properties}]}` from the database's own schema procedures (Neo4j's `db.schema.*`, else Memgraph's `schema.*`) and two counting queries; what the model reads before it writes a query or an ingest |
| `graph.query` | `graph_query` | `query` (openCypher, read-only, required); `parameters` (a map) | `{columns, rows, truncated}`; refused before sending when it carries `CREATE`, `MERGE`, `SET`, `DELETE`, `REMOVE`, `DROP` or `LOAD CSV` outside a string or a comment; rows capped by `tools.graph.max.rows` (200, cap 2000); a node rendered `{id, labels, properties}`, a relationship `{id, type, start, end, properties}`, a path as the list of its nodes and relationships, temporal values as text, points as `{srid, coordinates}` |
| `graph.write` | `graph_write`, **`write: true`** | `query`, `parameters` | `{counters: {nodes_created, nodes_deleted, relationships_created, relationships_deleted, properties_set, labels_added, labels_removed, indexes_added, constraints_added}, columns, rows, truncated}` from a write transaction |
| `graph.ingest` | `graph_ingest`, **`write: true`** | `nodes: [{key, label, properties}]`, `relationships: [{from, to, type, properties}]`, `source` (optional) | `{nodes, relationships}` counts: one parameterized `MERGE` per label on `(:_Ingested:Label {key})` with `SET n += properties`, one per type between two keys that exist (in this call or already in the graph - a missing endpoint is a 400 naming the key, and nothing is written), each end found by the index on `(:_Ingested {key})`, `source` stamped on every node and relationship; a key names one node, so the same key under another label is a 400; labels and types `^[A-Za-z][A-Za-z0-9_]{0,63}$`, values scalars or lists of scalars, at most `tools.graph.ingest.max.nodes` (500) nodes and four times as many relationships per call; running it twice changes nothing |

Why `graph.ingest` beside `graph.write`: a list of nodes and relationships is what a model extracts well, and a long
`MERGE` with dozens of parameters is where Cypher goes wrong. The tool makes the Cypher, no value is ever interpolated
into a statement, and the write is idempotent. The row's description tells the model the conventions: a key unique
across the graph, prefixed with the label in lower case (`clause:12`, `party:supplier-a`); a `source` on every ingest
so an answer can cite it. A database failure comes back by the database's own code (`Neo.ClientError.Statement.SyntaxError:
...`) as a 400 the model can act on; a transaction over the timeout is a 408; an unreachable database or a refused
credential a 503, logged by type only.

**The ingest label and its index.** Every node `graph.ingest` writes carries the label `_Ingested` beside its own,
and one uniqueness constraint, `mercury_ingested_key` on `(:_Ingested {key})`, gives the index that finds a node by
its key. A database index belongs to a label, so a match on `key` alone reads every node of the database: on a graph
of 180,000 nodes, 150 relationships took 9.6 s that way and take about 30 ms through the label. A caller's label
starts with a letter, so it can never be `_Ingested`; `graph.schema` leaves the label out, since it is on every node
and says nothing about the domain; a query result shows it among a node's labels, and the `graph_query` row tells the
model to find a node by key as `MATCH (n:_Ingested {key: $key})`. The constraint also makes the key what the row
says it is, unique across the graph: the same key under another label is refused where it used to be written as a
second node, and two ingests of one key at the same moment merge into one node.

The first ingest of a process prepares the graph, each step in a transaction of its own, since a database does not
mix a schema change with a write: it asks whether the constraint exists; if not, every node that has a `key` and
not the label takes it (`MATCH (n) WHERE n.key IS NOT NULL AND NOT n:_Ingested SET n:_Ingested`), and then the
constraint is created. So a graph written before the label existed is carried over by the first ingest: 0.4 s for
180,000 nodes. Three things can stop it, each before anything is merged:

- **409** - a key is on more than one node, so the constraint cannot be created. The message carries the query
  that lists them; remove or re-key the extra nodes and ingest again.
- **503** - the process may not create a constraint. The message carries the statement an administrator runs once:
  `CREATE CONSTRAINT mercury_ingested_key IF NOT EXISTS FOR (n:_Ingested) REQUIRE n.key IS UNIQUE`.
- **408** - labelling a large graph did not finish within `tools.graph.timeout.ms`. An administrator runs the
  labelling once, in batches: `MATCH (n) WHERE n.key IS NOT NULL AND NOT n:_Ingested CALL { WITH n SET n:_Ingested }
  IN TRANSACTIONS OF 10000 ROWS`.

A node written by `graph.write` is an end of an ingested relationship when it carries the label and a key. On a
database that does not take Neo4j's constraint commands (Memgraph refuses them inside a transaction), the tool
labels and matches by the label, logs one warning, and leaves the index to the installation:
`CREATE INDEX ON :_Ingested(key)` and `CREATE CONSTRAINT ON (n:_Ingested) ASSERT n.key IS UNIQUE`.

For development, `dev/graph-up.sh` starts Neo4j Community on Colima with its Browser at `http://127.0.0.1:7474`
(`GRAPH_PASSWORD=... extensions/agent-tools/dev/graph-up.sh`; `graph-down.sh` removes it), and the live test runs
against it when `TOOLS_GRAPH_TEST_URI` and `TOOLS_GRAPH_TEST_PASSWORD` are set.

### The clock

`time.now` (`time_now`) takes an optional `timezone` (an IANA name, default `UTC`) and returns
`{utc, local, timezone, offset, weekday, epoch_ms}`. It reads nothing and has no sandbox to miss. A system without a
time zone database (some containers) needs the `tzdata` package for any zone but UTC.

## Configuration

| Key | Default | Meaning |
| --- | --- | --- |
| `tools.file.root` | unset | the workspace; unset, the file tools do not register |
| `tools.file.max.bytes` | `262144` | the most bytes `file.read` returns and `file.write` accepts |
| `tools.file.hidden` | `false` | expose hidden entries (a name starting with `.`) to the file tools |
| `tools.file.write.extensions` | any | the suffixes `file.write` accepts, comma-separated (`.md, .txt`) |
| `tools.file.line.max.chars` | `500` | the longest line `file.search` returns |
| `tools.file.search.timeout.ms` | `10000` | how long a search by regular expression may take, 100 ms at least; the search is ended there |
| `tools.web.allow` | empty | the host patterns the web tools may reach, comma-separated: `docs.example.com`, `*.example.org`, `http://intranet.example`, `host:8443`; `*` is any run of characters and `[seq]` one character of a class (`[ab].example.com`), and brackets that hold an address are that address (`[::1]:8443`); empty, the web tools do not register |
| `tools.web.allow.private` | `false` | allow addresses in loopback, private, link-local and multicast ranges |
| `tools.web.max.bytes` | `1048576` | the most bytes read from one response |
| `tools.web.timeout.ms` | `10000` | how long one request may take |
| `tools.web.crawl.max.pages` | `50` | the most pages one crawl may ask for; the tool's cap, a deployment may lower it |
| `tools.web.crawl.delay.ms` | `500` | the pause between two requests of a crawl |
| `tools.web.page.max.chars` | `20000` | the characters kept of a page's text |
| `tools.file.extract.max.chars` | `60000` | the most characters `file.extract` returns |
| `tools.graph.uri` | unset | the graph database, a Bolt URI; unset, the graph tools do not register |
| `tools.graph.database` | the server's default | the database name |
| `tools.graph.username`, `tools.graph.password` | unset | the credential, by reference (`${GRAPH_PASSWORD}`); never logged |
| `tools.graph.write` | `false` | register `graph.write` and `graph.ingest` |
| `tools.graph.delete` | `false` | allow `DELETE` and `DROP` in `graph.write` |
| `tools.graph.max.rows` | `200` | the most rows a query returns (the tool's cap is 2000) |
| `tools.graph.timeout.ms` | `10000` | how long one transaction may take, set server-side |
| `tools.graph.ingest.max.nodes` | `500` | the most nodes one `graph.ingest` call may carry (relationships: four times as many) |
| `tools.time` | `true` | register `time.now` |

Limits are defaults a deployment lowers, never raises past the tool's caps (a `tools.web.crawl.max.pages` above 50 is
logged and capped). The shipped `application.yml` takes the root and the allowlist from `${TOOLS_FILE_ROOT:}` and
`${TOOLS_WEB_ALLOW:}`, so a deployment sets two environment variables or two `-D` flags.

A number and a switch are read the same way in both packs. A number is a number of the configuration with a whole
value, or a text of the digits 0 to 9 with white space around it at most, up to 9007199254740991; a time in
milliseconds is at most 2147483647 (about 24.8 days, the longest wait both packs' timers hold). A switch is the
configuration's `true` or `false`, or that word as text in any letter case. Any other value - a sign, an underscore,
an exponent, a decimal point in text, a digit of another script; `1` or `enabled` for a switch - stops the
application by name, and is never read as something near it.

## The function contract

| | |
| --- | --- |
| Request | The event body is the tool's arguments, a map of the row's properties. Anything else, an unknown argument or a wrong type is a 400 naming it. |
| Reply | The result map of the table above. |
| 400 | A refusal by rule: a path outside the workspace, a hidden entry, a binary file, a site that is not allowed, a private address, a bad argument, too many redirects, a response that is not text, a write clause in a read-only query, a deletion without the gate, an ingest with a bad label or a missing endpoint; or the graph database's own client error, by its code. The message names the rule and the key that governs it. |
| 404 | The file or folder does not exist. |
| 408 | The site or the graph database did not answer within its timeout, or a search by regular expression did not finish within its own. |
| 409 | `file.write` in `create` mode found the file. |
| 502 | The host cannot be resolved, the connection failed, or the graph database failed in a way that is not the caller's. |
| 503 | The graph database is not reachable or refused this process's credential. |

A Java or Rust engine maps the routes in its `yaml.event.over.http` file to this application's `/api/event`, and a
graph's catalog row names the route:

```yaml
event:
  http:
    - route: 'file.read'
      target: 'http://127.0.0.1:8089/api/event'
    - route: 'web.fetch'
      target: 'http://127.0.0.1:8089/api/event'
    # ... one entry per route the graph names - the engines' map takes no comma-separated list
```

**Logs.** A tool logs its route, the status, the byte, entry or page count and the host of a URL - never a path's
content, a page's text, a full URL (a query string may carry a token), a query's parameters or a graph credential. The
engines' trace names the route like any function's.

## The catalog rows

Each tool ships the row an author copies onto the graph: the name the model sees, the description it reads, the input
schema the loop validates against (a closed object - an unknown argument is refused), the route and the write mark. No
row sets `strict`; the graph's author adds it when the model in use constrains optional properties by grammar.

```bash
python extensions/agent-tools/agent_tools.py describe              # every row
python extensions/agent-tools/agent_tools.py describe file_write time.now
```

```text
# 7 built-in tool(s) - the catalog rows a graph copies, and what registers here

## file.read (file_read) - registers (workspace /srv/workspace)
{
  "name": "file_read",
  "description": "Read a UTF-8 text file from the agent's workspace. ...",
  "input_schema": { "type": "object", "properties": { ... }, "required": ["path"], "additionalProperties": false },
  "route": "file.read"
}
```

The same rows are kept as files under [`catalog/`](./catalog) (`file_read.json`, …) for a copy without running
anything; a test pins each file to the row the module publishes, byte for byte, and the Node.js twin carries the same
files. A catalog node on a graph takes them as its `tools` list:

```json
[ { "name": "file_read", "route": "file.read", "description": "...", "input_schema": { ... } },
  { "name": "file_write", "route": "file.write", "write": true, "description": "...", "input_schema": { ... } } ]
```

## Health

`tools.health` (the `/health` actuator, `mandatory.health.dependencies`) reports the registered routes, the workspace,
the allowed site patterns and the graph database's address (never its credential) - the answer to "what can this agent
reach?" without reading code.

## Security

- **The catalog is still the boundary.** A graph names the tools its agent reaches; a built-in the graph does not name
  is as unreachable as any route, and a deployment whose sandbox is not configured fails the graph's pre-flight check
  before a token is spent.
- **The root, the allowlist, the private-address gate and the graph's two gates are certification artifacts**, reviewed
  with the deployment. Writing the graph needs `tools.graph.write=true`; deleting needs `tools.graph.delete=true` as
  well; a read runs in a read transaction; an ingest is parameters only, and a label or type that is not an identifier
  is refused.
- **No shell, no arbitrary request.** A URL the model chooses is checked by host, scheme, port, resolved address and
  on every redirect; a path the model chooses is resolved and checked against the root. There is no generic
  `http.request` and no command execution, by design.
- **Untrusted content.** A page or a file may carry instructions; the loop never obeys a result, and a graph's system
  prompt should say that fetched and stored content is data.

## Tests

```bash
pip install -e '.[dev]'
pytest tests/test_agent_tools.py
```

The file tools run against a workspace built in a temporary directory (a link that escapes it, hidden entries, a
binary, a file that is not UTF-8, a large file); the HTML reader against a fixture page; the allowlist and the
address rules without a network; the web tools against a small site served in-process by aiohttp (pages that link each
other, `robots.txt`, redirects to allowed, private and foreign hosts, a slow page, a large body, charsets); the graph
tools against a fake backend that scripts the rows (the schema from Neo4j's and from Memgraph's procedures, the clause
scan, the row cap, the delete gate, the ingest's statement order and its endpoint check) and the pure half (rendering,
the clause scan, the ingest plan, the error mapping on the driver's own exception classes); `file.extract` on a PDF and
a Word document generated in the test; the boot, the health route, the `describe` output and the catalog files complete
the suite. The live graph test runs when `TOOLS_GRAPH_TEST_URI` names a database.

Ten texts in the test file are the same, line for line, in the other pack's test file: the probes of the address
classification, the URL probes, the tree and the probes of the glob grammar, and the probes of a number, a switch, a
link, an allowlist entry, the reading of a URL and `robots.txt`. A change to one goes into both.
