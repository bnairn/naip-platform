"""naip-cost acceptance criteria (platform-prds/PRD-cost-meter.md section 7). No network."""

import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from naip.cost import BudgetExceeded, Ledger, compute_cost, normalize_usage, price_for
from naip.cost import usage as usage_mod
from naip.cost.pricing import MODEL_PRICES


def test_anthropic_usage_with_both_cache_tiers_matches_hand_computed():
    u = SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=20000,
                        cache_creation_input_tokens=3000,
                        cache_creation=SimpleNamespace(ephemeral_5m_input_tokens=2000, ephemeral_1h_input_tokens=1000))
    # Sonnet 5.5: in 2.00, out 10.00, read 0.10, write 5m 2.50, write 1h 4.00 per MTok
    expected = (1000 * 2 + 500 * 10 + 20000 * 0.10 + 2000 * 2.5 + 1000 * 4.0) / 1e6
    assert compute_cost("claude-sonnet-5-5", u) == pytest.approx(expected)


def test_fable_cache_read_rates():
    # claude-api skill, shared/prompt-caching.md "Economics": Fable 5.2 $0.20, Fable 5.1 $0.25 (0.025x);
    # Fable 5 has no listed rate, so it keeps the 0.1x default (issue #31)
    assert price_for("claude-fable-5-2").read == pytest.approx(0.20)
    assert price_for("claude-fable-5-1").read == pytest.approx(0.25)
    assert price_for("claude-fable-5").read == pytest.approx(1.00)
    assert compute_cost("claude-fable-5-1", cache_read_tokens=1_000_000) == pytest.approx(0.25)


def test_cache_creation_without_split_counts_as_5m():
    n = normalize_usage({"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 400})
    assert (n.cache_write_5m_tokens, n.cache_write_1h_tokens) == (400, 0)


def test_openai_usage_shape():
    n = normalize_usage({"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 200}})
    assert (n.input_tokens, n.output_tokens, n.cache_read_tokens) == (800, 50, 200)


def test_unknown_model_costs_zero_and_warns_once(caplog):
    usage_mod._warned.discard("mystery-model")
    with caplog.at_level(logging.WARNING, logger="naip.cost"):
        assert compute_cost("mystery-model", input_tokens=100) == 0.0
        assert compute_cost("mystery-model", input_tokens=100) == 0.0
    assert sum("mystery-model" in r.message for r in caplog.records) == 1


def test_every_model_our_apps_use_is_priced():
    in_use = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-4-8", "claude-sonnet-4-6",
              "claude-haiku-4-5", "text-embedding-3-small", "gpt-4o", "gpt-4o-mini",
              "openai/gpt-4o", "openai/gpt-4o-mini", "grok-4.20", "x-ai/grok-4.20"]
    assert [m for m in in_use if price_for(m) is None] == []
    assert price_for("x-ai/grok-4.20") is MODEL_PRICES["grok-4.20"]
    assert price_for("anthropic/claude-opus-5-5") is MODEL_PRICES["claude-opus-5-5"]
    assert price_for("anthropic/claude-sonnet-4-6") is MODEL_PRICES["claude-sonnet-4-6"]
    assert price_for("openai/gpt-4o-mini") is MODEL_PRICES["gpt-4o-mini"]
    assert price_for("someone/gpt-4o") is None       # only known provider prefixes are stripped


def test_openai_chat_prices_count_cached_input():
    # 1M prompt tokens of which 400K cached, 100K completion, gpt-4o-mini: 0.6*0.15 + 0.4*0.075 + 0.1*0.60
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 100_000,
             "prompt_tokens_details": {"cached_tokens": 400_000}}
    assert compute_cost("gpt-4o-mini", usage) == pytest.approx(0.18)
    assert compute_cost("openai/gpt-4o", input_tokens=1_000_000, output_tokens=1_000_000) == pytest.approx(12.50)


def test_grok_price_from_openrouter():
    # OpenRouter's models API, 2026-12-16 (issue #57): $1.25 in, $2.50 out, $0.20 cached input per MTok.
    # 1M prompt tokens of which 500K cached, 200K completion: 0.5*1.25 + 0.5*0.20 + 0.2*2.50
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 200_000,
             "prompt_tokens_details": {"cached_tokens": 500_000}}
    assert compute_cost("x-ai/grok-4.20", usage) == pytest.approx(1.225)


@pytest.mark.parametrize(("model", "rate"), [
    # Voyage's pricing page and OpenRouter's models API for OpenAI, both read 2026-12-16 (issue #76)
    ("voyage-4-large", 0.12), ("voyage-4", 0.06), ("voyage-4-lite", 0.02),
    ("voyage-3-large", 0.18), ("voyage-3.5", 0.06), ("voyage-3.5-lite", 0.02),
    ("text-embedding-3-small", 0.02), ("text-embedding-3-large", 0.13),
])
def test_embedding_models_charge_input_only(model, rate):
    usage = {"input_tokens": 250_000, "output_tokens": 1_000}
    assert compute_cost(model, usage) == pytest.approx(250_000 * rate / 1e6)
    assert price_for(model).output == 0.0


def test_haiku_5_5_long_prompts_use_the_long_context_rate():
    # Up to 100K prompt tokens: $0.10 in; beyond: $0.50 in, $2.50 out (issue #7)
    assert compute_cost("claude-haiku-5-5", input_tokens=150_000) == pytest.approx(0.075)
    assert compute_cost("claude-haiku-5-5", input_tokens=50_000) == pytest.approx(0.005)
    assert compute_cost("claude-haiku-5-5", input_tokens=100_000) == pytest.approx(0.01)       # at the threshold
    assert compute_cost("claude-haiku-5-5", input_tokens=150_000, output_tokens=1_000) == pytest.approx(0.0775)
    assert compute_cost("anthropic/claude-haiku-5-5", input_tokens=150_000) == pytest.approx(0.075)


def test_long_context_threshold_counts_cached_prompt_tokens():
    # 10K uncached + 80K cache read + 20K 5m write = 110K prompt -> long tier: read 0.05, write 0.625
    u = {"input_tokens": 10_000, "output_tokens": 100, "cache_read_input_tokens": 80_000,
         "cache_creation_input_tokens": 20_000}
    expected = (10_000 * 0.50 + 100 * 2.50 + 80_000 * 0.05 + 20_000 * 0.625) / 1e6
    assert compute_cost("claude-haiku-5-5", u) == pytest.approx(expected)


def test_models_without_a_long_context_tier_are_unchanged():
    p = price_for("claude-sonnet-5-5")
    assert p.long_context is None and p.for_prompt(1_000_000) is p
    assert compute_cost("claude-sonnet-5-5", input_tokens=500_000) == pytest.approx(1.0)


def test_ledger_summary_groups_and_totals(tmp_path):
    for sink in ("memory", "jsonl"):
        led = Ledger(sink=sink, path=tmp_path / f"{sink}.jsonl", app="cos")
        led.record("claude-opus-5-5", {"input_tokens": 1_000_000}, feature="chat", user="bryan")
        led.record("claude-opus-5-5", {"output_tokens": 100_000}, feature="chat")
        led.record("claude-haiku-5-5", {"input_tokens": 1_000_000}, feature="prep")
        rows = {r["feature"]: r for r in led.summary(group_by=["app", "feature"])}
        assert rows["chat"]["calls"] == 2 and rows["chat"]["cost_usd"] == pytest.approx(4.0 + 2.0)
        assert rows["prep"]["cost_usd"] == pytest.approx(0.50)            # 1M-token prompt: long-context rate
        assert led.spent(feature="prep") == pytest.approx(0.50)


def test_budget_guard_soft_then_hard():
    led = Ledger(app="cos")
    soft = []
    guard = led.budget(daily_usd=5.0, on_soft=lambda spent, cap, window: soft.append((round(spent, 2), window)))
    led.record("claude-opus-5-5", {"input_tokens": 1_000_000})   # $4 -> past 80% soft line
    guard.check()
    guard.check()                                                # soft fires once per window
    assert soft == [(4.0, "daily")]
    led.record("claude-opus-5-5", {"input_tokens": 300_000})     # $5.20 -> over the cap
    with pytest.raises(BudgetExceeded) as e, guard:
        pass
    assert e.value.window == "daily" and e.value.cap == 5.0


def test_budget_windows_ignore_older_spend():
    led = Ledger()
    e = led.record("claude-opus-5-5", {"input_tokens": 2_000_000})
    e.ts = datetime(2026, 1, 1, tzinfo=UTC).isoformat()          # old spend
    led.budget(daily_usd=1.0, monthly_usd=1.0).check(now=datetime(2026, 12, 11, 12, tzinfo=UTC))


def test_naive_since_is_treated_as_utc(tmp_path):
    for sink in ("memory", "jsonl"):
        led = Ledger(sink=sink, path=tmp_path / f"{sink}.jsonl")
        old, new = (led.record("claude-opus-5-5", {"input_tokens": 1_000_000}) for _ in range(2))
        old.ts = datetime(2026, 1, 1, 23, 30, tzinfo=UTC).isoformat()
        if sink == "memory":
            new.ts = datetime(2026, 1, 2, 0, 30, tzinfo=UTC).isoformat()
        else:
            led.path.write_text("".join(json.dumps({**asdict(e), "ts": ts}) + "\n" for e, ts in (
                (old, old.ts), (new, datetime(2026, 1, 2, 0, 30, tzinfo=UTC).isoformat()))))
        assert len(led.entries(since=datetime(2026, 1, 2))) == 1                # naive: midnight UTC
        assert len(led.entries(since="2026-01-02T00:00:00")) == 1             # naive ISO string too
        assert led.spent(since=datetime(2026, 1, 1, 23)) == pytest.approx(8.0)
        led.budget(daily_usd=5.0).check(now=datetime(2026, 1, 3, 12))          # naive now: no TypeError
