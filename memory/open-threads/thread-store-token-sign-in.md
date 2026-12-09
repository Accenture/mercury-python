- [ ] **The LLM helper's stores sign in with a token instead of a password (#96): the Python helper's seam and its
  first source, `aws`, are in review (#97; brought up to `main` and given a sign-in retry for Redis on 2026-12-09); what is left.** (1) The Node.js twin, with the same settings and messages.
  (2) Another cloud's source in `TOKEN_SOURCES`: Google Cloud's OAuth 2.0 access token (Memorystore, Cloud SQL) and
  Microsoft Entra ID's (Azure Cache for Redis, Azure Database for PostgreSQL); Azure's Redis also needs an open
  connection re-authenticated with `AUTH` before its token expires, which the seam does not do yet. (3) ElastiCache
  Serverless. (4) A live drive against ElastiCache and RDS. (5) Whether the engines' own Redis and PostgreSQL
  connections follow. **How to apply:** a new cloud is a source function and its extra, never a change to the
  stores; the checks every source shares stay in `store_token()`.
  <!-- id: store-token-sign-in | created: 2026-12-01 | last_used: 2026-12-01 | uses: 1 | tier: working | origin: 2026-12-01-225210 -->
