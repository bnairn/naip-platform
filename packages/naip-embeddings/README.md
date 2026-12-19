# naip-embeddings

One embedding client for every Nairn AI Projects app: batching, truncation, failure isolation, a cache that
never stores text, and cost through naip-obs `llm` events. Design: [`docs/prd/68-naip-embeddings.md`](../../docs/prd/68-naip-embeddings.md).

```
naip-embeddings[openai]>=0.1.0,<0.2     # OpenAI or an OpenAI-compatible endpoint (adds openai and tiktoken)
naip-embeddings[voyage]>=0.1.0,<0.2     # Voyage AI (adds voyageai)
```

```python
from naip.embeddings import Embedder
from naip.embeddings.cache import SqliteCache

emb = Embedder.from_env(cache=SqliteCache("cache/embeddings.sqlite"))

with obs.RunContext("nightly"):
    res = emb.embed([row["text"] for row in rows], skip_failures=True)
    items = [{"id": r["id"], "vec": v} for r, v in zip(rows, res.vectors) if v is not None]

qvec = emb.embed_query(query)    # one llm event, or none on a cache hit
```

Or build it yourself: `Embedder(OpenAIProvider(base_url=..., api_key=...), "text-embedding-3-small",
dimensions=1536, batch_size=64, ledger=ledger, budget=ledger.budget(daily_usd=5), on_usage=track)`.

## What `embed()` does

1. **Prepares each text.** Empty or whitespace-only input becomes `" "` (the APIs reject empty strings). Text over
   `max_tokens` (default: the model's limit minus a margin, 8,000 for OpenAI's models and 31,000 for Voyage's)
   is cut: exactly with `tiktoken` for OpenAI models, otherwise at 3 characters per allowed token. If `tiktoken`
   is missing or can't load its vocabulary, OpenAI models use the character ceiling too, with one warning per
   process. Special-token strings such as `<|endoftext|>` are counted as ordinary text, as the API treats them.
   The ceiling can still overshoot for text near one token per character (CJK, base64): such a request is
   rejected, and `skip_failures=True` isolates it. `truncate(text, model, max_tokens=None)` is the same cut on
   its own.
2. **Looks up the cache** and sends only the misses, each distinct text once.
3. **Batches** the misses in input order, under `batch_size` (default and maximum: the provider's input limit,
   2,048 for OpenAI and 1,000 for Voyage) and the provider's token limit per request (300,000 and 120,000).
4. **Sends** each batch as one request. Retries on 429, 5xx, connection errors and timeouts are the SDK's own
   (`max_retries`, default 2); there is no second retry loop. With `skip_failures=True`, a rejected batch is
   retried one input at a time and the inputs that still fail come back as `None`. By default it raises
   `ProviderError`, with the SDK's exception on `.original` (plus `.error_type`, `.status_code` and the input
   `.position`). The SDK's exception is not chained, because its message can echo the input and a chained
   exception would carry that text onto the app's spans and logs. A response with the wrong number of
   vectors always raises `EmbeddingError` (the base class of `ProviderError`).
5. **Caches** the new vectors after each request (failed inputs are not cached) and returns an `EmbedResult`:
   `vectors` in input order, `input_tokens` and `cost_usd` for the requests sent, and `cache_hits`.

`embed_query(text)` is `embed([text], input_type="query")` and returns one vector; it raises on failure.

## Vector search (`search()`, `asearch()`)

The retrieval step apps repeat over a Neo4j vector index: embed the query once, ask the index for more than you
need, drop what doesn't belong, rescore, cut.

```python
from naip.embeddings import search, asearch

hits = search(driver, "memory_embedding", query, embedder=emb, k=5,
              match={"user_id": user_id, "superseded_by": None},       # equality, in Cypher; None = absent
              filter=lambda h: h.properties["kind"] != "draft",         # Python, after the query
              rescore=lambda h: h.raw_score * recency(h.properties["created_at"]))
for h in hits:
    h.element_id, h.labels, h.properties, h.score, h.raw_score

hits = await asearch(async_driver, "topic_embedding", qvec, k=10)      # a vector instead of text + embedder
```

- **Target**: a neo4j `Driver`, `Session` or naip-neo4j `Neo4j` client (async: `AsyncDriver`, `AsyncSession`,
  `AsyncNeo4j`). Anything with `run()` is used as a session; otherwise `session(database=...)` is opened.
  naip-embeddings doesn't import the driver.
- **Query**: a vector, or a text with `embedder=` (one `embed_query()` call: one `llm` event, none on a cache
  hit; `asearch()` runs it in a worker thread).
- **Order of work**: `db.index.vector.queryNodes(index, k * overfetch, vector)` (`overfetch` defaults to 3) →
  `match` in the same Cypher statement → `filter(hit)` → `rescore(hit)` sets `score` (`raw_score` keeps the
  index's) → sort by `score`, best first → the first `k`. If the filters drop more than the over-fetch covers,
  fewer than `k` come back; raise `overfetch` for selective filters.
- **Returned properties**: all of the node's, less `exclude` (default `("embedding",)`, so the vector isn't
  sent back), or only the names in `properties=[...]` (missing ones are `None`).
- **Cypher**: one fixed statement (`naip.embeddings._search.CYPHER`); the index name, `match`, `properties` and
  `exclude` are parameters, so no input is ever spliced into the query text. Driver errors (a missing index)
  propagate.
- Nothing here logs or traces the query text, the vector or the returned properties.

## Cache

The key is the SHA-256 hex digest of `json.dumps([provider.cache_id, model, dimensions, input_type, text])`,
where `text` is the truncated text sent. `cache_id` is `"openai"` for OpenAI's API, `"openai:<host>"` for a
compatible endpoint and `"voyage"`. `input_type` is keyed only for providers whose vectors depend on it
(Voyage); for OpenAI it is `null`, so a query and a document with the same text share one entry. The text
itself is never stored.

- `MemoryCache(maxsize=10_000, max_bytes=32 * 1024 * 1024)`: the default, a thread-safe LRU that evicts once
  it holds `maxsize` vectors or its estimate (`nbytes`) passes `max_bytes`. Vectors are stored as `array('d')`,
  about 12.7 KB per 1536-dimension vector with its key, so the default holds about 2,600 of them (about 1,300
  at 3072 dimensions) in at most 32 MiB. `max_bytes=None` bounds by count alone. A long-running process that
  embeds a large backlog stays within the bound; pass a smaller `max_bytes` for a tight container.
- `SqliteCache(path)`: one table `embeddings(key TEXT PRIMARY KEY, vector BLOB)`, for batch jobs that re-run.
- `NoCache()`: off.

## Cost, events and privacy

Each provider request is a naip-obs `llm()` span with `purpose` (default `"embedding"`), so it emits one `llm`
event with `model`, `tokens_in`, `tokens_out=0` and `cost_usd` from naip-cost (none when naip-cost has no price
for the model). Cache hits send nothing and emit nothing. An optional naip-cost `Ledger` gets one entry per
request, a `BudgetGuard` is checked before each request (`BudgetExceeded` before anything is sent), and
`on_usage(EmbedUsage)` is called once per request with the provider, model, tokens, cost and input count.

Input text, vectors and the provider's error message are never put on a span, an event or a log line, even with
`NAIP_CAPTURE_PAYLOADS=true`, and nothing overrides that. Failures are logged by exception type and input
position.

## Environment (`Embedder.from_env()`)

| Env | Default | Meaning |
|---|---|---|
| `NAIP_EMBED_PROVIDER` | `openai` | `openai` or `voyage` |
| `NAIP_EMBED_MODEL` | `text-embedding-3-small` (openai), `voyage-3.5` (voyage) | the model |
| `NAIP_EMBED_DIMENSIONS` | unset | output size, for models that support it; part of the cache key |
| `NAIP_EMBED_BASE_URL` | OpenAI's API | an OpenAI-compatible endpoint |
| `NAIP_EMBED_CACHE` | `memory` | `memory`, `none` or `sqlite:<path>` |
| `OPENAI_API_KEY`, `VOYAGE_API_KEY` | unset | provider keys |

Keyword arguments override the environment: `provider` (a name or a provider object), `model`, `dimensions`,
`base_url`, `api_key`, `client` (an SDK client you already have), `max_retries`, `timeout`, `cache`, and any
other `Embedder` argument.

## Tests

`FakeProvider` gives deterministic vectors from a hash of the text, records every request, and can reject
chosen inputs (`fail_on`) or drop vectors (`drop_vectors`). The package's own tests use it and fake SDK modules:
no network, no keys.
