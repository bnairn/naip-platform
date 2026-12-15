# naip-config

One way to read settings, for the naip packages and the apps. The core has no dependencies; the
pydantic-settings classes for apps are an extra. It never fetches secrets: they arrive as environment
variables, as they do now.

```bash
uv add "naip-config[settings] @ https://github.com/bnairn/naip-platform/archive/refs/tags/naip-config-v0.1.0.tar.gz#subdirectory=packages/naip-config"
```

Drop `[settings]` if you only need the core.

## Core: `naip.config`

```python
from naip.config import ConfigError, env_bool, env_int, env_list, env_str, in_cloud, names, redacted, require

require(names.NEO4J_URI, names.NEO4J_PASSWORD)          # one ConfigError listing every missing variable
timeout = env_int(names.NAIP_LLM_TIMEOUT, 600)
fallbacks = env_list(names.NAIP_LLM_FALLBACK_MODELS)    # "a, b,,c" -> ["a", "b", "c"]
debug = env_bool("DEBUG")                               # 1/true/yes/on, 0/false/no/off; else ConfigError
log.info("config %s", redacted(dict(os.environ)))       # *_KEY, *_PASSWORD, *_SECRET, *_TOKEN, *_WEBHOOK -> ***
in_cloud()                                              # K_SERVICE or CLOUD_RUN_JOB is set
```

- Unset and blank mean the same thing (the default), and values are stripped.
- A value that doesn't parse raises `ConfigError` (a `ValueError`) naming the variable: `NAIP_LLM_TIMEOUT='fast':
  expected a number`.
- Every reader takes `environ=` (a mapping) for tests.
- `names` has a constant for every variable naip-obs, naip-llm and naip-alerts read, plus `NEO4J_*`, and
  `names.DEFAULTS` for the fixed defaults. Import the constant, and a typo is an `ImportError`.

## App settings: `naip.config.settings`

```python
from naip.config.settings import BaseAppSettings, Neo4jConfig, settings_for

class Settings(BaseAppSettings, Neo4jConfig):
    max_iterations: int = 6          # app-specific fields only

get_settings = settings_for(Settings)  # cached; get_settings.cache_clear() in tests
```

| Field | Variable | Default |
|---|---|---|
| `app_env` | `APP_ENV` | `dev` |
| `log_level` | `LOG_LEVEL` | `INFO` |
| `neo4j_uri` | `NEO4J_URI` | required |
| `neo4j_username` | `NEO4J_USERNAME` | required |
| `neo4j_password` | `NEO4J_PASSWORD` | required (a plain `str`) |
| `neo4j_database` | `NEO4J_DATABASE` | `neo4j` |

The environment wins over a `.env` file in the working directory, which is optional. Unknown variables are
ignored. Missing required fields raise one `ConfigError` whose `missing` lists every variable, and
`repr(settings)` shows `***` for secret-looking fields. Log the whole config with
`redacted(settings.model_dump())`.

Not in 0.1.0: YAML files (an app that has one keeps it) and model settings (they stay in naip-llm).
