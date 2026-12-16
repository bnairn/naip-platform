"""naip-embeddings: one embedding client for every app, with batching, truncation, a cache and cost.

    from naip.embeddings import Embedder
    from naip.embeddings.cache import SqliteCache

    emb = Embedder.from_env(cache=SqliteCache("cache/embeddings.sqlite"))
    res = emb.embed([row["text"] for row in rows], skip_failures=True)   # None where an input failed
    qvec = emb.embed_query(query)                                         # one llm event, or none on a cache hit
"""

from naip.embeddings._truncate import truncate
from naip.embeddings.embedder import Embedder, EmbedResult, EmbedUsage
from naip.embeddings.errors import EmbeddingError, ProviderError

__all__ = ["EmbedResult", "EmbedUsage", "Embedder", "EmbeddingError", "ProviderError", "truncate"]
__version__ = "0.1.0"
