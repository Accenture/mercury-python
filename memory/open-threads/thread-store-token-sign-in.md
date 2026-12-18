- [ ] **(blueprint) The LLM helper's stores sign in with a token instead of a password (#96, registered as RFC-0020
  on 2026-12-16): the Python helper's seam and its first source, `aws`, are on `main` (#97, MERGED 2026-12-16, merge
  `2d51666`; brought up to `main` and given a sign-in retry for Redis on 2026-12-09; reviewed 2026-12-16, three
  defects fixed on the branch; issue #96 closed at the maintainer's word), with the shared vector file and the
  `AWS_REGION` fix (#117, MERGED 2026-12-16, merge `b4d7667`); what is left.**
  **The record of the maintainer's direction, which this thread lacked:** the first log of this work says the build
  began after the maintainer agreed to the proposal in #96, and quotes no word; #96 has no comment. On 2026-12-16,
  after reviewing #97, the maintainer said: "create a RFC from the design specs", "fix the defects", and "once python
  PR is merged, proceed to the node twin". The proposal is RFC-0020, Open, in mercury-composable's register; its eight
  questions have the proposal's answers and no ruling yet.
  (1) The Node.js twin, with the same settings and messages: DONE, mercury-nodejs #171, MERGED 2026-12-16 (merge
  `4df89cc`).
  (2) Another cloud's source in `TOKEN_SOURCES`: Google Cloud's OAuth 2.0 access token (Memorystore, Cloud SQL) and
  Microsoft Entra ID's (Azure Cache for Redis, Azure Database for PostgreSQL); Azure's Redis also needs an open
  connection re-authenticated with `AUTH` before its token expires, which the seam does not do yet. (3) ElastiCache
  Serverless. (4) A live drive against ElastiCache and RDS - and, since the transcript store has a client for a
  Redis Cluster (#119, 2026-12-18), a token sign-in on a managed cluster: there the sign-in and its one retry are
  pinned on the client's settings and were not driven. (5) Whether the engines' own Redis and PostgreSQL
  connections follow. **How to apply:** a new cloud is a source function and its extra, never a change to the
  stores; the checks every source shares stay in `store_token()`.
  - **The review's three fixes (2026-12-16), each with a test that fails without it:** the retry is on both methods
    through which redis-py opens a connection - `connect()`, and `connect_check_health()`, which a command calls from
    redis-py 6 when it finds its connection closed - with a guard so that one refusal is one retry; the RDS signer
    makes its client for each token, since a boto3 client keeps the credentials it was made with; a store signs for
    its own region (`<prefix>aws.region`), else `llm.aws.region`. **Lesson:** a stand-in with one method cannot show
    which method the library calls; a retry on a library's connection class is tested over that class and a socket,
    and read again in the source of every supported major version.
  - **The Node.js twin and the shared vector file (2026-12-16, after the merge of #97; mercury-nodejs #171 and #117
    here, both MERGED the same day):** `tests/vectors/llm-store-auth-vectors.json`, the same file in mercury-nodejs -
    30 sets of settings with how the store's client signs in or the refusal that stops the start, and 6 tokens, each
    boto3's own and held as its SHA-256, which both packs sign to the same text. The file holds a digest because the
    repository's secret guard stops a commit that writes a presigned token out. **A fourth defect, found while the
    shared cases were written and missed by the review:** the token source took the region from boto3's session, and
    boto3 does not read `AWS_REGION`, which the helper's message and README name; the helper now reads it before the
    session's. Three cases of the shared file fail without the fix. **Lesson:** a statement of the README about the
    environment is checked by a run with only that variable set; and what two packs say is found by writing the case
    both must answer. RFC-0020's entry gained both steps with mercury-composable #739, MERGED 2026-12-16 (`bc30cc877`).
  → proposal: RFC-0020 (mercury-composable)
  → serves: vision-mercury-python
  <!-- id: store-token-sign-in | created: 2026-12-01 | last_used: 2026-12-18 | uses: 6 | tier: working | origin: 2026-12-01-225210 -->
