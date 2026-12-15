# naip-cost

Cost metering for Nairn AI Projects apps: one dated model price table, usage normalisation across providers, a ledger with attribution, and a budget guard. No dependencies.

Part of [naip-platform](https://github.com/bnairn/naip-platform), the shared libraries for Nairn AI Projects.
Built for those apps; versions follow the package's [CHANGELOG](CHANGELOG.md), and there is no stability
promise for anyone else.

```python
from naip.cost import compute_cost

compute_cost("claude-opus-5-5", resp.usage)                              # a provider usage object or dict
compute_cost("claude-opus-5-5", input_tokens=1000, output_tokens=200)    # or token counts by keyword
```

The keywords are `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_5m_tokens` and
`cache_write_1h_tokens` (the `Usage` field names). There are no `in_tokens`/`out_tokens` aliases.

The full API, settings and environment variables are in
[ARCHITECTURE.md](https://github.com/bnairn/naip-platform/blob/main/ARCHITECTURE.md#naip-cost-packages-naip-cost).
