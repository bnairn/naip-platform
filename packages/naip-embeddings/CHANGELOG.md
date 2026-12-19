# naip-embeddings changelog

## 0.2.0 (2026-12-19)
- `MemoryCache` stores vectors as `array('d')` instead of tuples of floats, and takes
  `max_bytes` (default 32 MiB, `None` for no byte bound) alongside `maxsize` (#94). In 0.1.0 a 1536-dimension
  vector took about 49 KB, so the default cache of 10,000 could reach about 490 MB; it now takes about 12.7 KB,
  and the default holds about 2,600 such vectors within 32 MiB. `nbytes` gives the running estimate.
  `get_many()` still returns `list[float]` with the same values.
- New: `search(target, index, query, *, k=10, embedder=None, overfetch=3, match=None, filter=None, rescore=None,
  properties=None, exclude=("embedding",), database=None)`, `asearch()` with the same arguments, and
  `SearchHit(element_id, labels, properties, score, raw_score)` (#101). Vector search over a Neo4j vector
  index: embed a text query once (or take a vector), fetch `k * overfetch` nodes with
  `db.index.vector.queryNodes`, keep those equal to `match` (in Cypher), then the app's `filter` and `rescore`
  callbacks, best first, cut to `k`. One fixed Cypher statement with parameters only. Takes a sync or async
  neo4j driver, session or naip-neo4j client; adds no dependency. New public names, so the next release is a
  minor (0.2.0).

## 0.1.0 (2026-12-16)
- New package (#77, PRD `docs/prd/68-naip-embeddings.md`): one sync embedding client for the apps. Depends on
  `naip-obs>=0.6.0`, `naip-cost>=0.3.0` and `naip-config>=0.1.0`; extras `openai` (`openai>=2.0`, `tiktoken`)
  and `voyage` (`voyageai`). The core install has no other third-party dependency.
- `Embedder(provider, model, *, dimensions, cache, max_tokens, batch_size, purpose, ledger, budget, on_usage)`
  with `embed(texts, *, skip_failures=False, input_type=None) -> EmbedResult` and `embed_query(text)`.
  `Embedder.from_env()` reads `NAIP_EMBED_PROVIDER` (default `openai`), `NAIP_EMBED_MODEL`,
  `NAIP_EMBED_DIMENSIONS`, `NAIP_EMBED_BASE_URL`, `NAIP_EMBED_CACHE` (default `memory`), `OPENAI_API_KEY` and
  `VOYAGE_API_KEY` through naip-config's readers (by string literal, so the released naip-config 0.1.1 works).
- Batching under the provider's input and token limits, in input order; each distinct text is sent once.
  Truncation to the model's token limit (exact with `tiktoken` for OpenAI models, a 3-characters-per-token
  ceiling otherwise or when `tiktoken` can't load, with one warning per process); blank input is sent as `" "`.
  Special-token strings such as `<|endoftext|>` are encoded as ordinary text. `truncate(text, model, max_tokens=None)`.
- `skip_failures=True` retries a rejected batch one input at a time and returns `None` for inputs that still
  fail; failed inputs are never cached. Otherwise a rejected request raises `ProviderError` (an
  `EmbeddingError`) with the SDK's exception on `.original`, unchained so its message can't reach the app's
  spans. A response with the wrong number of vectors raises `EmbeddingError`. Retries are the SDK's own
  (`max_retries`).
- Caches keyed by the SHA-256 of `json.dumps([provider.cache_id, model, dimensions, input_type, text])`, never
  storing the text: `MemoryCache` (default, LRU of 10,000), `SqliteCache` (standard library) and `NoCache`.
- Providers: `OpenAIProvider` (OpenAI or an OpenAI-compatible `base_url`), `VoyageProvider` (maps
  `input_type`), `FakeProvider` for tests.
- Each provider request is a naip-obs `llm()` span and emits one `llm` event (`tokens_out=0`, cost from
  naip-cost). Optional `Ledger` (one entry per request), `BudgetGuard` (checked before each request) and
  `on_usage(EmbedUsage)` hook. Input text, vectors and provider error messages never reach spans, events or
  logs, even with `NAIP_CAPTURE_PAYLOADS=true`.
