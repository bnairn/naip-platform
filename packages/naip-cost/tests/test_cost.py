"""naip-cost acceptance criteria (platform-prds/PRD-cost-meter.md section 7). No network."""

import logging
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
              "claude-haiku-4-5", "text-embedding-3-small"]
    assert all(price_for(m) for m in in_use)
    assert price_for("anthropic/claude-opus-5-5") is MODEL_PRICES["claude-opus-5-5"]


def test_ledger_summary_groups_and_totals(tmp_path):
    for sink in ("memory", "jsonl"):
        led = Ledger(sink=sink, path=tmp_path / f"{sink}.jsonl", app="cos")
        led.record("claude-opus-5-5", {"input_tokens": 1_000_000}, feature="chat", user="bryan")
        led.record("claude-opus-5-5", {"output_tokens": 100_000}, feature="chat")
        led.record("claude-haiku-5-5", {"input_tokens": 1_000_000}, feature="prep")
        rows = {r["feature"]: r for r in led.summary(group_by=["app", "feature"])}
        assert rows["chat"]["calls"] == 2 and rows["chat"]["cost_usd"] == pytest.approx(4.0 + 2.0)
        assert rows["prep"]["cost_usd"] == pytest.approx(0.10)
        assert led.spent(feature="prep") == pytest.approx(0.10)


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
