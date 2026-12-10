# naip-platform

Shared, versioned building blocks for Nairn AI Projects (`naip`), one `uv` workspace with independently
versioned packages. Plan: `AI-PLATFORM-COMPONENT-PLAN.md` and the PRDs in `platform-prds/` (private).

| Package | What | Version |
|---|---|---|
| [`naip-obs`](packages/naip-obs) | Structured logs, OpenTelemetry traces, LLM spans with tokens and cost; Langfuse via OTLP | 0.1.0 |

## Install in an app

Pin a tag (no git needed in the image):

```
naip-obs @ https://github.com/bnairn/naip-platform/archive/refs/tags/naip-obs-v0.1.0.tar.gz#subdirectory=packages/naip-obs
```

## naip-obs in 30 seconds

```python
from naip.obs import configure, RunContext, llm, tool

configure(service="my-app")                 # JSON logs in the cloud; tracing if a sink is configured
with RunContext("nightly-job", user="bryan") as run:
    with tool("fetch", items=12):
        ...
    with llm("claude-opus-5-5", purpose="summarise") as call:
        resp = client.messages.create(...)
        call.record_usage(resp.usage)       # tokens + cost on the span
```

Environment: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` turn on the Langfuse sink
(`NAIP_TRACE_SINK` = `none|stdout|otlp|langfuse` overrides). **Prompt and response text are never captured
unless `NAIP_CAPTURE_PAYLOADS=true`.** `NAIP_FLUSH_ON_RUN_END=true` flushes at the end of each run (default
on in Cloud Run jobs). Prices for cost live in `naip/obs/pricing.py` (dated).

## Develop

```bash
uv sync && uv run ruff check . && uv run pytest
```

macOS + iCloud Drive: iCloud marks files in `.venv` as hidden and Python 3.13 skips hidden `.pth` files, so the
editable install isn't importable. Fix with `chflags nohidden .venv/lib/python*/site-packages/*.pth`, or keep the
environment outside iCloud (`UV_PROJECT_ENVIRONMENT=~/.venvs/naip-platform`).
