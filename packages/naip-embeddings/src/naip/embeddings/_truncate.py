"""Token limits, truncation and token estimates.

OpenAI embedding models are cut exactly with ``tiktoken`` (the ``openai`` extra). Other models, and OpenAI
models when ``tiktoken`` is missing or can't load its vocabulary (it downloads it on first use), are cut at a
conservative character ceiling: ``CHARS_PER_TOKEN`` characters per allowed token. The fallback logs one
warning per process.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger("naip.embeddings")

CHARS_PER_TOKEN = 3          # English averages about 4; 3 leaves room for code, numbers and other scripts
DEFAULT_MAX_TOKENS = 8000    # for a model not listed below

# Each model's input limit minus a margin, so a slightly-off count still fits.
MODEL_MAX_TOKENS: dict[str, int] = {
    "text-embedding-3-small": 8000,    # limit 8191
    "text-embedding-3-large": 8000,
    "text-embedding-ada-002": 8000,
    "voyage-3.5": 31000,               # limit 32000
    "voyage-3.5-lite": 31000,
    "voyage-3-large": 31000,
}

_lock = threading.Lock()
_encodings: dict[str, Any] = {}      # model -> tiktoken encoding, or None when it couldn't load
_warned = False


def _bare(model: str) -> str:
    return model.split("/", 1)[1] if model.startswith("openai/") else model


def default_max_tokens(model: str) -> int:
    return MODEL_MAX_TOKENS.get(_bare(model), DEFAULT_MAX_TOKENS)


def _uses_tiktoken(model: str) -> bool:
    return _bare(model).startswith("text-embedding-")


def _warn_once(reason: str) -> None:
    global _warned
    if not _warned:
        _warned = True
        log.warning("naip-embeddings: %s; truncating by a %d-characters-per-token ceiling instead",
                    reason, CHARS_PER_TOKEN)


def _encoding(model: str) -> Any:
    """The tiktoken encoding for an OpenAI model, or None (after one warning) when it can't load."""
    with _lock:
        if model in _encodings:
            return _encodings[model]
        try:
            import tiktoken
        except ImportError:
            enc = None
            _warn_once("tiktoken is not installed")
        else:
            try:
                try:
                    enc = tiktoken.encoding_for_model(_bare(model))
                except KeyError:
                    enc = tiktoken.get_encoding("cl100k_base")
            except Exception as e:  # noqa: BLE001 - a vocabulary download can fail many ways
                enc = None
                _warn_once(f"tiktoken could not load its encoding ({type(e).__name__})")
        _encodings[model] = enc
        return enc


def prepare(text: str, model: str, max_tokens: int) -> tuple[str, int]:
    """The text to send (blank becomes ``" "``, cut to ``max_tokens``) and its token count or estimate."""
    if not text or not text.strip():
        return " ", 1
    enc = _encoding(model) if _uses_tiktoken(model) else None
    if enc is not None:
        # disallowed_special=(): a "<|endoftext|>" in the text is ordinary text to the API, not an error
        tokens = enc.encode(text, disallowed_special=())
        if len(tokens) > max_tokens:
            return enc.decode(tokens[:max_tokens]), max_tokens
        return text, len(tokens)
    ceiling = max_tokens * CHARS_PER_TOKEN
    if len(text) > ceiling:
        text = text[:ceiling]
    return text, max(1, -(-len(text) // CHARS_PER_TOKEN))


def truncate(text: str, model: str, max_tokens: int | None = None) -> str:
    """``text`` cut to the model's token limit (or ``max_tokens``); blank input becomes ``" "``."""
    return prepare(text, model, max_tokens if max_tokens is not None else default_max_tokens(model))[0]
