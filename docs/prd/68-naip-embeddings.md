Issue: bnairn/naip-platform#68

# naip-embeddings 0.1.0: one embedding client with batching, caching and cost

Status: proposed. Bryan merging this file approves it; the planner then splits it into build issues.

## Need

Two apps embed text today, and a third has a proposed plan to start. Each one has written its own client.

| App (by shape) | What it does today | Where the gaps are |
|---|---|---|
| **A: a work-graph service on Neo4j** (an MCP server plus nightly batch jobs) | A 140-line embedding module over the OpenAI SDK. It truncates input to the model's token limit with `tiktoken` (with a character fallback when the vocabulary can't load), sends batches of 64, retries a rejected batch one input at a time so one bad input doesn't fail the run, and records each call as a cost row through its own run tracker. A nightly backfill embeds eight node types; the search tool embeds one query per call. | The batching, truncation and isolation are good but private to this app. There is no cache, so the same query embedded twice is paid twice. |
| **B: a chat assistant (FastAPI + Neo4j memory)** | A 20-line method on its chat client that embeds one text per call, on the same OpenAI-compatible client as its chat model. A background queue and thread embed memories after a request. Usage is priced from a second, hand-kept embedding price table in its own middleware, not naip-cost. Failures are logged by exception type only. | One request per text, even during a backfill of hundreds of rows. Its own price table can drift from naip-cost (the open move to naip-cost prices names this gap). No retry beyond the SDK's own. |
| **C: a document-search app (planned)** | Nothing yet. A proposed decision record in that app chooses Voyage `voyage-3.5` for a chunk-and-embed pipeline over reference documents, with a Neo4j vector index, and plans to add embedding prices so embed runs are costed like its extraction runs. The roadmap's Phase 4 lists this work. | Would write a third client, for a second provider. |

The two apps without embeddings (a chief-of-staff agent and a small web service) don't need one: the agent
searches through app A's MCP tool, so app A embeds the query.

Duplicated code: two OpenAI embedding clients, two ways of costing them (one through naip-cost, one through a
private table), and a third client planned. A and B would both use the package in their next migration, and C
has a concrete plan, so this meets the bar of two or more apps.

What shrinks the case: B's embedding code is small, and A's caching gain is modest, because its backfill only
embeds rows that have no vector yet. Most of the value is one tested batching/truncation/isolation path, one
source of embedding prices, and `llm` events for embedding spend on the dashboards. The cache is a secondary
benefit (see open question 2).

## Problem

- Each app writes its own provider call, its own batching (or none), its own truncation, and its own cost
  recording.
- Embedding spend reaches the shared dashboards only if the app happens to wrap the call in a naip-obs `llm()`
  span. App B's doesn't.
- Embedding prices live in two places. CLAUDE.md says prices live only in naip-cost.
- The next app (C) would add a third copy for a second provider.

## Goals

1. One sync client, `Embedder`, with `embed(texts) -> EmbedResult` and `embed_query(text) -> list[float]`.
2. **Batching:** split input into requests under the provider's per-request limits (input count, total
   tokens), and keep results in the same order as the input.
3. **Truncation:** cut each input to the model's token limit before sending. Exact with `tiktoken` for OpenAI
   models, a conservative character ceiling otherwise. Empty or whitespace-only input becomes `" "` (the APIs
   reject empty strings), the same as app A does now.
4. **Failure isolation:** with `skip_failures=True`, a batch the provider rejects is retried one input at a
   time, and failed inputs come back as `None`. Default `False`, so interactive paths raise.
5. **Retries:** retryable errors (429, 5xx, connection, timeout) use the provider SDK's own retries
   (`max_retries`, passed through). The package adds no second retry loop.
6. **Cache:** keyed by the SHA-256 hex digest of `json.dumps([provider.cache_id, model, dimensions,
   input_type, truncated_text])`. Encoding the fields as one JSON list means two different tuples can't
   produce the same bytes. The fields:
   - `provider.cache_id` is the provider's name plus its endpoint: `"openai"` for OpenAI's own API,
     `"openai:<base_url host>"` for an OpenAI-compatible endpoint, `"voyage"`. Two endpoints that serve
     different models under the same name never share an entry, which matters for `SqliteCache`.
   - `input_type` is in the key because Voyage returns different vectors for `"query"` and `"document"`
     (without it, `embed_query(text)` would get the cached document vector for a chunk with the same text).
     A provider that ignores `input_type` (OpenAI) declares `uses_input_type = False`, and the key then
     holds `null`, so its query and document calls for the same text share one entry.

   It stores the vector under the hash and never stores the text. In-memory LRU by default; an optional
   SQLite file cache (standard library) for batch jobs. Cache hits make no request and cost nothing.
7. **Cost and events:** each provider request is a naip-obs `llm()` span with `purpose="embedding"` (or the
   caller's purpose) and `record_usage()`, so it emits the existing `llm` event with `model`, `tokens_in`,
   `tokens_out=0` and `cost_usd` from naip-cost. **No change to the event schema.** An optional naip-cost
   `Ledger` and `BudgetGuard` work as they do in naip-llm.
8. **Providers:** OpenAI and OpenAI-compatible endpoints (custom `base_url`, as app B uses) in the `openai`
   extra; Voyage in the `voyage` extra. A `FakeProvider` for tests (deterministic vectors from the text hash).
9. **A usage hook:** `on_usage(EmbedUsage)` is called once per provider request with model, token count and
   cost, so app A can keep writing its own cost rows in its run tracker during migration.

## Non-goals

- **No vector storage, index management or similarity search.** Apps keep their Neo4j vector indexes and
  queries. (kg-schema and rag-kit are later items in the component plan.)
- **No chunking.** Splitting documents into chunks is the caller's job (app C's pipeline, or rag-kit later).
- **No async client in 0.1.0.** All three apps call embeddings from sync code or worker threads. Add
  `AsyncEmbedder` when an app needs it.
- **No background queue.** App B keeps its worker thread and calls `embed()` from it.
- **No shared or remote cache** (Redis, Postgres, Neo4j). Consistent with NP-0018: no shared stores until a
  real need appears.
- **No payload capture.** Embedding spans never attach input text, even with `NAIP_CAPTURE_PAYLOADS=true`.
  The text is user data in at least one app, and nothing needs it on a trace.
- **No re-embedding or migration tooling** for a model change.
- **No adapter for `neo4j-graphrag` in 0.1.0.** `embed_query` has the same shape as its `Embedder`
  interface, so an app can wrap it in a few lines. Add it to the package if app C needs one.
- **No local models** (sentence-transformers, Ollama). An OpenAI-compatible local server works through
  `base_url`.

## Public API sketch

```python
# naip.embeddings
@dataclass(frozen=True)
class EmbedUsage:
    provider: str            # "openai" | "voyage" | "fake"
    model: str
    input_tokens: int
    cost_usd: float | None   # None when naip-cost has no price for the model
    inputs: int              # inputs sent in this request (cache hits excluded)

@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float] | None]  # aligned with the input; None only with skip_failures=True
    input_tokens: int                  # sum over requests actually sent
    cost_usd: float | None
    cache_hits: int

class Embedder:
    def __init__(
        self,
        provider: Provider,
        model: str,
        *,
        dimensions: int | None = None,       # passed to providers that support it; part of the cache key
        cache: Cache | None = None,          # default: MemoryCache(maxsize=10_000); pass NoCache() to disable
        max_tokens: int | None = None,       # default: the model's known limit, minus a margin
        batch_size: int | None = None,       # default: provider limit
        purpose: str = "embedding",          # the llm event's purpose
        ledger: Ledger | None = None,
        budget: BudgetGuard | None = None,   # checked before each request
        on_usage: Callable[[EmbedUsage], None] | None = None,
    ) -> None: ...

    @classmethod
    def from_env(cls, **overrides) -> "Embedder": ...
        # NAIP_EMBED_PROVIDER (openai), NAIP_EMBED_MODEL (text-embedding-3-small),
        # NAIP_EMBED_DIMENSIONS (unset), NAIP_EMBED_BASE_URL (unset), NAIP_EMBED_CACHE (memory|sqlite:<path>|none).
        # API keys use each SDK's own variable (OPENAI_API_KEY, VOYAGE_API_KEY), read through naip-config.

    def embed(self, texts: Sequence[str], *, skip_failures: bool = False,
              input_type: Literal["document", "query"] | None = None) -> EmbedResult: ...
    def embed_query(self, text: str) -> list[float]: ...   # input_type="query"; raises on failure

def truncate(text: str, model: str, max_tokens: int | None = None) -> str: ...

# naip.embeddings.providers
class Provider(Protocol):
    name: str
    cache_id: str            # name plus endpoint, e.g. "openai:llm.example.internal"; first field of the cache key
    uses_input_type: bool    # False: input_type is ignored by the API and keyed as null
    max_batch_inputs: int
    max_batch_tokens: int
    def embed(self, texts: list[str], model: str, *, dimensions: int | None,
              input_type: str | None) -> ProviderResponse: ...
class OpenAIProvider: ...   # extra "openai": openai>=2.0; api_key, base_url, max_retries, timeout
class VoyageProvider: ...   # extra "voyage": voyageai; input_type maps to Voyage's query/document
class FakeProvider: ...     # tests: deterministic vectors, records every request, can fail on chosen inputs

# naip.embeddings.cache
class Cache(Protocol):
    def get_many(self, keys: list[str]) -> dict[str, list[float]]: ...
    def put_many(self, items: dict[str, list[float]]) -> None: ...
class MemoryCache: ...   # thread-safe LRU
class SqliteCache: ...   # standard library sqlite3, one table (key TEXT PRIMARY KEY, vector BLOB)
class NoCache: ...
```

Usage (a nightly backfill and a search tool):

```python
from naip.embeddings import Embedder
from naip.embeddings.cache import SqliteCache

emb = Embedder.from_env(cache=SqliteCache("cache/embeddings.sqlite"))

with obs.RunContext("nightly"):
    res = emb.embed([row["text"] for row in rows], skip_failures=True)
    items = [{"id": r["id"], "vec": v} for r, v in zip(rows, res.vectors) if v is not None]
    neo4j.batch("UNWIND $rows AS item MATCH (n {id: item.id}) SET n.embedding = item.vec", items)

qvec = emb.embed_query(query)    # one llm event, or none on a cache hit
```

Behaviour details that the tests pin:

- Requests go out in input order. Cache lookups happen before batching, and only misses are sent.
- An `EmbedResult` keeps the input order whatever the batching and cache hits.
- A provider response with the wrong number of vectors raises `EmbeddingError` (never a silent misalignment).
- Errors are logged by exception type and input position, never with the input text, the vector or the
  provider's error body (which can echo the input).

## Dependencies

- **naip-obs** (`>=0.6.0`): `llm()` spans and `record_usage()`, so embedding calls produce `llm` events.
- **naip-cost** (`>=0.3.0`): prices through `compute_cost()`; optional `Ledger`/`BudgetGuard`.
- **naip-config** (`>=0.1.0`, core): `env_*` readers, and new `NAIP_EMBED_*` constants in `names.py` (its
  test scans every package, so adding them is required).
- **Third-party, optional extras only:**
  - `openai>=2.0` (extra `openai`): the same SDK and floor naip-llm's `openai` extra uses; both apps already
    install it.
  - `tiktoken` (in the `openai` extra): exact truncation for OpenAI models. App A already uses it. If it
    can't load its vocabulary (it's fetched over the network on first use), the package falls back to a
    character ceiling with a warning, as app A does today.
  - `voyageai` (extra `voyage`): app C's chosen provider. No app installs it today.
- The core install (no extras) has no third-party dependency beyond what the naip packages bring, so the
  `FakeProvider` and caches run in CI with nothing extra.

**naip-cost change in the same release train:** add Voyage prices (`voyage-3.5`, `voyage-3.5-lite`,
`voyage-3-large`) to `pricing.py` with a cited source, and check that `text-embedding-3-small`/`-large`
still match OpenAI's list price. naip-cost already prices both OpenAI embedding models.

## Acceptance criteria

All tests offline, with `FakeProvider` or fake SDK clients. No network, no API keys.

- [ ] `naip-embeddings` 0.1.0 in the workspace with README, CHANGELOG and tests; `scripts/verify.py` passes;
      coverage stays at or above the CI gate.
- [ ] `embed()` of 150 texts with `batch_size=64` sends 3 requests (64, 64, 22) and returns 150 vectors in
      input order.
- [ ] A batch whose estimated tokens exceed `max_batch_tokens` is split further, even under `batch_size`.
- [ ] Input over `max_tokens` is truncated before sending: exactly, with a fake `tiktoken` encoding, and by
      the character ceiling when the encoding fails to load (warning logged once per process).
- [ ] Empty and whitespace-only input is sent as `" "`.
- [ ] With `skip_failures=True`, a batch where the fake provider rejects input 3 is retried one at a time,
      and the result has `None` at position 3 and vectors elsewhere. With the default, the error is raised.
- [ ] A second `embed()` of the same texts sends no request; `cache_hits` equals the input count and
      `cost_usd` is 0. A different `model`, `dimensions`, provider endpoint (`base_url`) or `input_type`
      misses the cache: with a fake provider that has `uses_input_type=True`, `embed_query(t)` after
      `embed([t], input_type="document")` sends a request. With `uses_input_type=False`, it hits.
- [ ] The cache key is the SHA-256 of the JSON-encoded field list: a test shows that two field tuples whose
      plain concatenations are equal (e.g. model `"a"` + text `"bc"` and model `"ab"` + text `"c"`) get
      different keys.
- [ ] `SqliteCache` survives a reopen of the same file; its table holds no column with the input text.
- [ ] Each provider request produces exactly one naip-obs `llm` event with `purpose`, `model`, `tokens_in`
      and `cost_usd` from naip-cost (checked with an in-memory OTLP log exporter passed to naip-obs's `configure_events`). No event or span attribute
      contains the input text, with `NAIP_CAPTURE_PAYLOADS=true` set.
- [ ] Logs on failure contain the exception type and position, not the input text (a test asserts a
      sentinel string in the input never appears in captured logs).
- [ ] A `BudgetGuard` over its cap raises `BudgetExceeded` before any request is sent; a `Ledger` gets one
      entry per request.
- [ ] `on_usage` is called once per request with the right counts.
- [ ] `OpenAIProvider` passes `base_url`, `dimensions` and `max_retries` to the SDK (fake client), and maps
      `usage.prompt_tokens` to `input_tokens`. `VoyageProvider` maps `input_type` (fake client).
- [ ] A response with fewer vectors than inputs raises `EmbeddingError`.
- [ ] `from_env()` reads every `NAIP_EMBED_*` variable through naip-config, and naip-config's names test
      lists them.
- [ ] README.md lists naip-embeddings in its package table and both install blocks.
- [ ] `ARCHITECTURE.md` gets a naip-embeddings section and dependency-table row. The event schema section is
      unchanged except to say `llm` events also come from naip-embeddings with `tokens_out=0`.

## Rollout

1. **naip-cost:** Voyage embedding prices with a cited source, under `## Unreleased`. Agent PR.
2. **naip-embeddings 0.1.0:** the package, its `NAIP_EMBED_*` constants in naip-config, docs (including the
   README package table and both install blocks, and ARCHITECTURE.md). A new package
   arrives with a version, so merging it is the release: the PR sets `version = "0.1.0"`, is labelled
   `needs-approval`, and Bryan merges it (as with naip-config, #32). `releases/consumers.json` needs no change.
   The template doesn't get it in 0.1.0 (open question 4).
3. **Bryan releases naip-cost** with step 1, so app C's costs are priced on day one.
4. **App A (work-graph service):** replace its embedding module with `Embedder` (`skip_failures=True` in the
   backfill, `embed_query` in the search tool), keep its run-tracker cost rows through `on_usage`, and keep its
   `EMBEDDING_MODEL`/`EMBEDDING_DIMENSIONS` settings by passing them in. Deletes about 140 lines and its own
   `tiktoken` handling. The tests for truncation and isolation move to the package. Goes first: its module is
   the source of the batching and isolation design, so a regression there shows up quickly in its nightly run.
5. **App B (chat assistant):** its embed method calls `Embedder` (same model, same base URL, same key), its
   worker and backfill keep their queue, and its backfill sends batches instead of one request per memory.
   Deletes the method body and its private embedding price table (prices come from naip-cost). Its embedding
   spend shows up as `llm` events on the dashboards for the first time. In-memory cache only.
6. **App C (document search):** its planned pipeline uses `Embedder(VoyageProvider(...))` from the start, with
   `SqliteCache` so a re-run after a chunking change doesn't pay twice for unchanged chunks. Depends on its own
   decision record being accepted and on Bryan adding the Voyage key. Nothing to delete.

Each app step is one PR in that app's repo, filed there with app-specific detail, and waits for the release
in step 2 and the pin-bump PR it triggers.

## Open questions for Bryan

1. **A new package or a method on naip-llm?** `LLM.embed()` would save a package and a release line, but
   naip-llm requires `anthropic` and its retry/fallback policy is built around chat models. **Recommended: a
   separate `naip-embeddings` package** as the issue proposes. It depends on naip-obs and naip-cost the way
   naip-llm does, and an app that only embeds doesn't install the Anthropic SDK.
2. **Which cache in 0.1.0?** The measured need is modest: app A's backfill skips rows that already have a
   vector, and app B already reuses the query vector within a request. The SQLite cache mostly helps app C's
   re-runs. **Recommended: ship `MemoryCache` (default) and `SqliteCache`**, both standard library, about 80
   lines together. Drop `SqliteCache` if you'd rather wait for app C to need it.
3. **Is Voyage in 0.1.0 or added when app C starts?** Its decision record is still proposed and needs a key.
   **Recommended: include `VoyageProvider` in 0.1.0** behind the `voyage` extra, tested with a fake client. It
   keeps the `Provider` interface honest about a second provider (`input_type`, different limits). Nobody
   installs `voyageai` until app C opts in.
4. **Template:** should the copier template get naip-embeddings? **Recommended: no.** Most generated apps
   don't embed; add a copier question later if two template apps need it.
5. **Payload capture:** this PRD says embedding spans never attach input text, even with
   `NAIP_CAPTURE_PAYLOADS=true`, which differs from naip-llm. **Recommended: keep it off with no override.**
   Vectors and text have no debugging value on a trace, and at least one app embeds personal data.
