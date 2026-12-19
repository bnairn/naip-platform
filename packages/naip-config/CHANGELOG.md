# naip-config changelog

## 0.2.0 (2026-12-19)
- `names.py`: constants for what naip-embeddings reads (#77): `NAIP_EMBED_PROVIDER` (default `openai`),
  `NAIP_EMBED_MODEL`, `NAIP_EMBED_DIMENSIONS`, `NAIP_EMBED_BASE_URL`, `NAIP_EMBED_CACHE` (default `memory`),
  `OPENAI_API_KEY` and `VOYAGE_API_KEY`, with the two fixed defaults in `DEFAULTS`. naip-embeddings reads them
  by string literal, so it doesn't need this release.
- The names test also recognises reads through `env_str(`/`env_int(`/`env_float(`/`env_bool(`/`env_list(` with
  a string literal.

## 0.1.1 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links. No code change.

## 0.1.0 (2026-12-14)
- New package (#32). The core, `naip.config`, is standard library only: `env_str`, `env_bool`, `env_int`,
  `env_float` and `env_list` (comma-separated). Unset and blank are the same, values are stripped, and a
  value that doesn't parse raises `ConfigError` naming the variable. `env_bool` accepts `1/true/yes/on` and
  `0/false/no/off` and rejects anything else.
- `require(*names)` returns the values and raises one `ConfigError` whose `missing` lists every unset variable.
- `redacted(mapping)` masks the values of `KEY`, `PASSWORD`, `SECRET`, `TOKEN` and `WEBHOOK` keys, alone or
  as a `_` suffix, any case, for logging the config at startup. Unset secrets stay visible as unset.
- `in_cloud()`: true under Cloud Run (`K_SERVICE` or `CLOUD_RUN_JOB`).
- `naip.config.names`: a constant for every environment variable naip-obs, naip-llm and naip-alerts read
  (naip-cost reads none), plus `NEO4J_*`, with `DEFAULTS` for the fixed defaults. Names and defaults are
  unchanged; a test scans the packages' sources so a rename on either side fails CI.
- `naip.config.settings` (extra `naip-config[settings]`, adds only `pydantic-settings`): `BaseAppSettings`
  (`APP_ENV` default `dev`, `LOG_LEVEL` default `INFO`), the `Neo4jConfig` mixin (`NEO4J_URI`,
  `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` default `neo4j`) and `settings_for(cls)`, a cached
  `get_settings()` with `cache_clear()`. A `.env` file is read when present. Missing fields raise
  `ConfigError` listing every missing variable; `repr()` masks secret-looking fields.
- Never fetches secrets: they arrive as environment variables. No YAML loader and no model settings (those
  stay in naip-llm).
