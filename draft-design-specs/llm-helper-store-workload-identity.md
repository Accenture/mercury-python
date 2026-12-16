# The LLM helper's stores sign in with the workload's identity, not a stored password — design spec

**Status:** DRAFT, proposed with [pull request #97](https://github.com/Accenture/mercury-python/pull/97) (Python, AWS
first), which builds sections 4 to 7. Raised as [issue #96](https://github.com/Accenture/mercury-python/issues/96).
Registered as **RFC-0020** in mercury-composable's proposal register (`docs/arch-decisions/RFC.md`), status Open:
the register holds the proposal and its questions for the maintainer's rulings, and this paper the detail.
**Repo scope:** the packs' LLM helper: mercury-python first; the Node.js helper (mercury-nodejs) follows the same
contract in its own change. The engines' own Redis and PostgreSQL connections are out of scope (section 10, Q5).
**Extends:** the transcript store (mercury-composable `draft-design-specs/llm-helper-agent-loop.md`, section 3.3) and
the transcript audit store (mercury-composable `draft-design-specs/transcript-audit-store.md`): it changes how both
sign in, and nothing they store.
**Source of truth:** once merged, the code, its tests and the helper's README ("Signing in to the stores with a
token"). This paper records the problem, the options and the reasons.

---

## 1. The problem

The helper has two stores: the **transcript store** (Redis), which holds a conversation while an agent loop runs, and
the **transcript audit store** (PostgreSQL), which records every model turn. Each signs in with a fixed password from
its settings (`llm.transcript.redis.password`, `llm.transcript.audit.postgres.password`).

A fixed password has to be stored somewhere, rotated, and handed to the helper's process. A deployment in a cloud
already gives that process an identity, such as a Kubernetes pod's role, a container task's role, or a virtual
machine's managed identity. The helper already uses that identity to sign its Bedrock calls. Each major cloud's
managed Redis-compatible store and managed PostgreSQL also accept a short-lived token made from that identity, in place
of the password. With such a token, the stores need no stored credential at all.

A token cannot simply be set as the password: it lasts between 15 minutes and an hour, so the first connection after
it expires fails. The helper has to get a fresh token whenever it opens a connection.

**Terms used here.** A *workload identity* is the identity a cloud gives a running program rather than a person. A
*token source* is the code that turns that identity into a token for one store. *IAM* is a cloud's identity and access
management service. *TLS* (Transport Layer Security) encrypts the connection.

## 2. Principles

1. **The default is unchanged.** A store signs in with its password unless its `auth` setting names a token source.
2. **The stores know nothing of the cloud.** A store asks for a user and a token when it connects; which cloud made
   the token is the source's business. A new cloud is a new source, with no change to the stores.
3. **No credential in a file.** As for the model's credential, the token comes from the environment's credential
   chain, never from `application.yml`.
4. **A token travels only over TLS,** because it goes where a password would.
5. **Wrong settings stop the helper at start, by name,** as the helper's other settings do. A missing setting is not
   discovered at the first conversation.
6. **Each cloud's software development kit (SDK) is optional,** installed through an extra only by the deployments
   that use it.

## 3. What each cloud offers

From each service's documentation (section 12):

| Cloud | Redis-compatible store | PostgreSQL | Token lifetime | Open connections |
|---|---|---|---|---|
| AWS | ElastiCache (Valkey or Redis OSS): IAM authentication, a SigV4-signed `connect` request made locally | RDS: IAM database authentication, `generate_db_auth_token`, made locally | 15 minutes | ElastiCache closes a connection after 12 hours unless it sends `AUTH` or `HELLO` with a new token |
| Google Cloud | Memorystore for Valkey: IAM authentication through `AUTH` | Cloud SQL: IAM database authentication, the access token as the password | 1 hour by default | Cloud SQL checks the token when a connection opens |
| Azure | Azure Cache for Redis: Microsoft Entra ID, the token as the password, the identity's object id as the user | Azure Database for PostgreSQL: Microsoft Entra ID, the token as the password | Up to 1 hour (up to 24 hours for a system-assigned managed identity) | Azure Cache for Redis needs `AUTH` with a fresh token on each open connection before the old one expires |

All of them require TLS for this kind of sign-in, or advise it.

**What the token is.** In every case it goes where the password would, and the helper gets it from the cloud's SDK
with the identity the process already has. What it is differs:

| Cloud | Token | Made by | Checked by |
|---|---|---|---|
| AWS | A presigned request: a URL for the `connect` action, signed with AWS Signature Version 4 (SigV4) using the process's temporary keys. Not a JSON Web Token (JWT) | The helper, locally, with no network call | The store, which asks AWS to verify the signature and the role's permission (`elasticache:Connect`, `rds-db:connect`) |
| Google Cloud | An OAuth 2.0 access token, an opaque string | Google's token service, through the process's service account | The store, which checks it with Google |
| Azure | A Microsoft Entra ID OAuth 2.0 access token, a JWT, issued for the service's scope | Microsoft Entra ID, through the managed identity or workload identity | The store, which validates the JWT's signature, audience and expiry |

So on AWS the token is a signature the helper makes, and on Google Cloud and Azure it is a bearer token the cloud
issues. A signed request proves possession of a key without sending the key, and works only for the action it names;
a bearer token works for whoever holds it until it expires. Both are short-lived and need nothing stored.

## 4. The design

### 4.1 Settings

One setting per store names how it signs in:

| Setting | Values |
|---|---|
| `llm.transcript.redis.auth` | `password` (the default), or a token source |
| `llm.transcript.audit.postgres.auth` | `password` (the default), or a token source |

A source may need settings the connection does not already give. AWS's ElastiCache token names the replication group,
so the `aws` source reads `llm.transcript.redis.aws.cache`. A token is signed for the region its store runs in: the
store's own `aws.region` key (`llm.transcript.redis.aws.region`, `llm.transcript.audit.postgres.aws.region`), else
`llm.aws.region`, which is the region of the Bedrock calls, else `AWS_REGION`, else what the SDK finds
(`AWS_DEFAULT_REGION`, the profile). boto3 does not read `AWS_REGION`, so the helper reads it. A deployment that
calls Bedrock in another region than the one its stores run in sets the store's key.

### 4.2 The seam: a token source

```
store (Redis or PostgreSQL)
   │  asks, for each new connection: user, token
   ▼
StoreToken  ── keeps one token per store, renews it a minute before expiry
   │  asks, when a token is needed
   ▼
TOKEN_SOURCES["aws" | …](endpoint)  ── signs with the cloud's SDK
```

- **`StoreEndpoint`** describes what a token is for: the store's kind, its settings prefix, host, port and user.
- **`TOKEN_SOURCES`** maps a source's name to a function that receives a `StoreEndpoint` and returns a `StoreToken`.
  Adding a cloud means adding an entry.
- **`StoreToken`** caches one token per store and renews it a minute before it expires (`TOKEN_RENEW_S`), so a burst
  of new connections signs once. On the asynchronous path it signs in a worker thread, off the event loop. `renew()`
  drops the cached token, for the retry of section 4.4.
- **`store_token()`** makes the checks every source shares (section 4.5) and builds the store's sign-in.

### 4.3 How each store takes the token

- **Redis:** redis-py's credential provider. The client asks it for the user and a current token each time it opens a
  connection. redis-py 6 and later ask asynchronously; 5.x asks synchronously.
- **PostgreSQL:** `psycopg_pool` takes its connection settings as a function, so each new pooled connection gets a
  current token as its password. This needs psycopg-pool 3.3 or later, which the helper checks at start when a token
  source is set; password users may stay on 3.2.

A server checks the token only when a connection opens, so an open connection outlives its token. That is enough for
PostgreSQL on every cloud and for ElastiCache within its 12-hour limit (section 9).

### 4.4 A refused sign-in is tried once more

The first IAM sign-in after a quiet period can be refused while the cloud's identity service warms up. ElastiCache
was seen to answer `IAM Authentication service is not available.` once and accept the next sign-in.

- **Redis:** with a token source, the pool makes its connections from a class that catches a `ResponseError` or
  `AuthenticationError` from the handshake of a connection it opens, before any command has run on it. It logs the
  server's answer, waits one second (`SIGN_IN_RETRY_S`), takes a new token and signs in once more. A second refusal
  is the store's answer: `503 transcript store unreachable` on the turn. redis-py opens a connection through two
  methods, and the class covers both: `connect()`, which the pool calls for a new connection, and
  `connect_check_health()`, which a command calls from redis-py 6 when it finds its connection closed. The first
  calls the second, so the retry is at whichever is called from outside, and one refusal is one retry.
- **PostgreSQL:** needs no retry of its own. `psycopg-pool` retries a failed connection in the background (about one
  second, then doubling, for up to five minutes), and each attempt takes the current token.

### 4.5 Refused at start, by name

The helper stops at start, with a message naming the setting, when a token source is set and:
- the store has no user to sign in as;
- a password is set too (one way to sign in, never two);
- TLS is off (`llm.transcript.redis.ssl: true`; PostgreSQL's `ssl` is on by default);
- the source is unknown (the message lists the known ones);
- the source's own needs are missing: for `aws`, the cache name, the region, or boto3.

### 4.6 Dependencies

A new extra per cloud: `aws` adds boto3, for deployments that use the token without Bedrock. A start-up check names a
missing package, as `MISSING_REDIS_SDK` does. Google Cloud's (`google-auth`) and Azure's (`azure-identity`) extras
come with their sources.

## 5. The first source: `aws`

- **ElastiCache:** the request `connect` for the user on the replication group, as
  `http://<cache>/?Action=connect&User=<user>`, presigned with SigV4 for the service `elasticache`, valid 900 seconds,
  sent without its scheme. This is AWS's documented form.
- **RDS:** boto3's `generate_db_auth_token` for the host, port and user. The client is made for each token: a boto3
  client keeps the credentials it was made with, so one made when the store is built, before the credential chain
  had any, would never sign.

Neither call reaches the network. In the account:
- the user is IAM-enabled: an ElastiCache user whose authentication mode is IAM (its name and id must be equal), or a
  PostgreSQL role granted `rds_iam`;
- the process's role has `elasticache:Connect` on the replication group and the user, or `rds-db:connect` on the
  database user.

The role decides which user a process may become; the store decides what that user may do. A process can sign in only
as the users its role names, and then only within that user's access rules (for example, a Redis access string that
allows only `transcript:*` keys).

## 6. Security

- **Nothing to store or rotate.** A leaked token works for at most its lifetime (15 minutes on AWS).
- **A token is never logged.** The helper logs a refused sign-in by its error's type and message, and no store's
  message contains the password sent.
- **botocore logs signatures.** It logs each signature it computes at DEBUG (`botocore.auth`), as it already does for
  the Bedrock calls. Deployments keep that logger above DEBUG where tokens matter; the README says so.
- **TLS is required,** checked at start (section 4.5).
- **The stores' health checks** (`llm.transcript.health`, `llm.audit.health`) use the store's own connection and so
  its token sign-in. A probe exercises the same sign-in a turn uses and holds no credential of its own.

## 7. Testing

- **Unit tests,** with no network and no cloud account (`tests/test_llm_store_auth.py`):
  - the seam, with a made-up source, signing in to both stores;
  - renewal before expiry with a fixed clock;
  - each start-up refusal;
  - the retry of a refused Redis sign-in, over a stand-in and over redis-py's own connection class with a scripted
    server on the loopback interface;
  - a signer made before the credential chain has credentials, which signs once it has them;
  - a store's own region;
  - `tests/vectors/llm-store-auth-vectors.json`, the same file in the Node.js pack: how each store signs in for a
    set of settings, every refusal that stops the start, and tokens that both packs sign to the same text;
  - the ElastiCache token compared with botocore's own presign, with fixed credentials and a fixed clock;
  - no token in the helper's logs.
- **Against a real Redis in Docker:** a Redis whose user accepts only a token shows the sign-in, the retry after a
  refusal, and the health check through the token.
- **In an AWS account:** the steps in the pull request's "How to test":
  - an ElastiCache replication group with TLS and an IAM-enabled user;
  - an RDS for PostgreSQL instance with IAM database authentication and a role granted `rds_iam`;
  - a process role allowed `elasticache:Connect` and `rds-db:connect` on those users.

  The released helper cannot sign in to either store. The helper with this change signs in to both, records a
  conversation in Redis and its turns in PostgreSQL, and its health checks report both stores as up.

## 8. Alternatives considered

- **A stored password from a secrets manager** (AWS Secrets Manager, Google Secret Manager, Azure Key Vault), handed
  to the helper through the environment. Rejected: the password still has to be created, rotated and delivered to
  every copy of the helper, and a leaked one works until it is rotated. It stays the default for deployments that
  have no workload identity.
- **Client certificates (mutual TLS).** Rejected: not every managed store offers it (ElastiCache does not), and the
  certificate's key is a stored secret with the same rotation work as a password.
- **A sign-in proxy beside the helper,** such as Cloud SQL Auth Proxy or RDS Proxy. Rejected: one more component per
  store and cloud, and RDS Proxy still expects a token or a password from the client.
- **A token set as the password, renewed by restarting the helper.** Rejected: the first connection after the token
  expires fails.

OpenID Connect (OIDC) is not an alternative: no store accepts an OIDC token. Where a platform uses it, for example a
Kubernetes service account exchanged for cloud credentials, the exchange happens inside the cloud's SDK before the
helper asks for a token, so this design works the same with or without it.

## 9. Known limitations

- **ElastiCache Serverless is not covered.** Its token adds `ResourceType=ServerlessCache`, and it offers only a
  cluster endpoint, which the helper's single-server client cannot use.
- **ElastiCache closes an IAM connection after 12 hours.** The client then connects again with a new token. Sending
  `AUTH` with a new token on open connections would keep them; it is left for the Azure source, which needs it.
- **redis-py 5.x** asks for credentials synchronously, so the token is signed on the event loop: microseconds, plus a
  few milliseconds when the role's credentials refresh, about every 14 minutes. redis-py 6 and later do it
  asynchronously.

## 10. Questions

| Topic | Question | Proposed answer |
|---|---|---|
| Q1 Shape | Is one `auth` setting per store, naming a token source, the right shape? | Yes; built in #97 |
| Q2 First cloud | May the first change implement AWS only? | Yes; the seam is tested with a made-up source |
| Q3 Other clouds | Do Google Cloud and Azure follow as their own changes? | Yes, each with its extra and tests; Azure's adds `AUTH` on open Redis connections |
| Q4 Both packs | Does the Node.js helper follow the same contract? | Yes, in its own change: node-redis's `credentialsProvider`, and `pg`'s `password` as an asynchronous function |
| Q5 The engines | Should the engines' own Redis and PostgreSQL connections (`redis-connection`, `minigraph-state-redis`, `reactive-postgres`) follow? | Later, so one deployment signs in the same way everywhere |
| Q6 Settings vectors | Should the shared vector files gain start-up cases for the new settings? | Yes, with the Node.js change |

## 11. Build plan

1. mercury-python: the seam, the `aws` source, the retry, tests, README and the sample `application.yml` (#97).
2. mercury-nodejs: the same contract and messages.
3. Google Cloud and Azure sources, each in both packs.
4. The engines' connections, if Q5 is agreed.

## 12. References

- AWS, ElastiCache IAM authentication: https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/auth-iam.html
- AWS, RDS IAM database authentication: https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.IAMDBAuth.html
- Google Cloud, Cloud SQL IAM database authentication: https://docs.cloud.google.com/sql/docs/postgres/iam-authentication
- Google Cloud, Memorystore for Valkey IAM authentication: https://docs.cloud.google.com/memorystore/docs/valkey/about-iam-auth
- Azure, Microsoft Entra ID for Azure Cache for Redis: https://learn.microsoft.com/en-us/azure/azure-cache-for-redis/cache-azure-active-directory-for-authentication
- Azure, Microsoft Entra ID for Azure Database for PostgreSQL: https://learn.microsoft.com/en-us/azure/postgresql/security/security-entra-concepts
- The helper's README: `extensions/llm-helper/README.md`, "Signing in to the stores with a token"
