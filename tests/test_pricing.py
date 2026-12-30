"""Pricing correctness — the numbers this product exists to get right.

Why this file exists: v0.3.1 shipped with Sonnet 5 billed at Sonnet 4.x rates
(+50%) and Fable 5.1 cache reads at 4x the real rate, overstating a heavy user's
month by ~24%. Both slipped through 74 passing tests because NOTHING asserted
that a model maps to the right price — only that the arithmetic was consistent.

Rates below were verified against platform.claude.com/docs/en/about-claude/pricing
and developers.openai.com/api/docs/pricing on 2026-12-30. When a provider changes
a price or ships a model, update PRICES *and* this file together; a failure here
means the table drifted from reality.

v0.3.4 repeated the v0.3.1 mistake in a new form: the "opus-5" substring rule also
matched claude-opus-5-5, so Opus 5.5 was billed at Opus 5 rates and reported as
EXACT. This file now pins every shipping id, including the dated and cloud-provider
spellings, so a matcher that confuses two versions fails here first.
"""
from __future__ import annotations

import json

import pytest

from burnmeter import parser
from burnmeter.analytics import pricing_coverage
from burnmeter.parser import parse_line
from burnmeter.pricing import (
    FAST_MODE_MULTIPLIER,
    PRICES,
    PRICES_VERIFIED_AT,
    effective_tokens,
    estimate_cost_usd,
    family_from_model,
    is_price_estimated,
    price_for,
    record_cost_usd,
    resolve_price,
)

# model id -> (input, output, cache_read, cache_write_5m) per 1M tokens
LIVE_RATES = {
    "claude-opus-5-6":            (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-6":          (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5":            (4.00, 20.00, 0.20, 5.00),
    "claude-opus-5":              (5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-8":            (5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-7":            (5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-6":            (5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-5-20251101":   (5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-1-20250805":   (15.00, 75.00, 1.50, 18.75),
    "claude-opus-4-20250514":     (15.00, 75.00, 1.50, 18.75),
    "claude-fable-5-2":           (8.00, 40.00, 0.20, 10.00),
    "claude-mythos-5-2":          (8.00, 40.00, 0.20, 10.00),
    "claude-fable-5-1":           (10.00, 50.00, 0.25, 12.50),
    "claude-mythos-5-1":          (10.00, 50.00, 0.25, 12.50),
    "claude-fable-5":             (10.00, 50.00, 1.00, 12.50),
    "claude-mythos-5":            (10.00, 50.00, 1.00, 12.50),
    "claude-sonnet-5-5":          (2.00, 10.00, 0.10, 2.50),
    "claude-sonnet-5":            (2.00, 10.00, 0.20, 2.50),
    "claude-sonnet-4-6":          (3.00, 15.00, 0.30, 3.75),
    "claude-sonnet-4-5-20250929": (3.00, 15.00, 0.30, 3.75),
    "claude-sonnet-4-20250514":   (3.00, 15.00, 0.30, 3.75),
    "claude-3-5-sonnet-20241022": (3.00, 15.00, 0.30, 3.75),
    "claude-haiku-5-5":           (0.10, 0.50, 0.01, 0.125),
    "claude-haiku-4-5-20251001":  (1.00, 5.00, 0.10, 1.25),
    "claude-3-5-haiku-20241022":  (0.80, 4.00, 0.08, 1.00),
    "gpt-6.3-astra":              (8.00, 40.00, 0.40, 8.00),
    "gpt-6.2-astra":              (8.00, 40.00, 0.40, 8.00),
    "gpt-6.2-sol":                (2.00, 10.00, 0.10, 2.00),
    "gpt-6-astra":                (10.00, 50.00, 1.00, 10.00),
    "gpt-6.1-sol":                (2.00, 10.00, 0.10, 2.00),
    "gpt-6.1-terra":              (1.00, 5.00, 0.05, 1.00),
    "gpt-6-sol":                  (2.00, 10.00, 0.20, 2.00),
    "gpt-6-luna":                 (0.10, 0.50, 0.01, 0.10),
    "gpt-6-cyber":                (20.00, 100.00, 2.00, 20.00),
    "gpt-6-rosalind":             (10.00, 50.00, 1.00, 10.00),
    "gpt-6-astra-law":            (10.00, 50.00, 1.00, 10.00),
    "gpt-5.6-sol":                (5.00, 30.00, 0.50, 5.00),
    "gpt-6.3-astra-law":          (8.00, 40.00, 0.40, 8.00),
    "gpt-6.3-astra-healthcare":   (8.00, 40.00, 0.40, 8.00),
    "gpt-6.2-astra-law":          (8.00, 40.00, 0.40, 8.00),
    "gpt-6.2-astra-healthcare":   (8.00, 40.00, 0.40, 8.00),
    "gpt-6.2-sol-healthcare":     (2.00, 10.00, 0.10, 2.00),
    "gpt-6-astra-healthcare":     (10.00, 50.00, 1.00, 10.00),
    "gpt-6.1-sol-healthcare":     (2.00, 10.00, 0.10, 2.00),
    "gpt-6.1-terra-healthcare":   (1.00, 5.00, 0.05, 1.00),
    "gpt-6-luna-healthcare":      (0.10, 0.50, 0.01, 0.10),
    "gpt-6.2-cyber":              (40.00, 200.00, 2.00, 40.00),
    "gpt-rosalind-research":      (5.00, 25.00, 0.50, 5.00),
    "gpt-rosalind-discovery":     (5.00, 25.00, 0.50, 5.00),
    "gpt-5.6-cyber":              (12.50, 75.00, 1.25, 12.50),
    "gpt-5.5-cyber-preview":      (12.50, 75.00, 1.25, 12.50),
    "gpt-5-search-api":           (1.25, 10.00, 0.125, 1.25),
    "gpt-4.1":                    (2.00, 8.00, 0.50, 2.00),
    "gpt-4.1-mini":               (0.40, 1.60, 0.10, 0.40),
    "gpt-4o":                     (2.50, 10.00, 1.25, 2.50),
    "gpt-4o-mini":                (0.15, 0.60, 0.075, 0.15),
    "gpt-5.6-terra":              (2.00, 12.00, 0.20, 2.00),
    "gpt-5.6-luna":               (0.20, 1.20, 0.02, 0.20),
    "gpt-5.5-pro":                (30.00, 180.00, 30.00, 30.00),
    "gpt-5.5":                    (5.00, 30.00, 0.50, 5.00),
    "gpt-5.4-pro":                (30.00, 180.00, 30.00, 30.00),
    "gpt-5.4":                    (2.50, 15.00, 0.25, 2.50),
    "gpt-5.2-pro":                (21.00, 168.00, 21.00, 21.00),
    "gpt-5.2":                    (1.75, 14.00, 0.175, 1.75),
    "gpt-5.1":                    (1.25, 10.00, 0.125, 1.25),
    "gpt-5-pro":                  (15.00, 120.00, 15.00, 15.00),
    "gpt-5.4-mini":               (0.75, 4.50, 0.075, 0.75),
    "gpt-5.4-nano":               (0.20, 1.25, 0.02, 0.20),
    "gpt-5":                      (1.25, 10.00, 0.125, 1.25),
    "gpt-5-mini":                 (0.25, 2.00, 0.025, 0.25),
    "gpt-5-nano":                 (0.05, 0.40, 0.005, 0.05),
    "gpt-5.3-codex":              (1.75, 14.00, 0.175, 1.75),
    "o4-mini":                    (1.10, 4.40, 0.275, 1.10),
}

# 1-hour cache writes are 2x input everywhere, which makes them easy to get wrong
# when a row is copied from its neighbour.
LIVE_1H_WRITE = {
    "claude-opus-5-5": 8.00,
    "claude-opus-5": 10.00,
    "claude-opus-4-1-20250805": 30.00,
    "claude-fable-5-2": 16.00,
    "claude-mythos-5-2": 16.00,
    "claude-fable-5-1": 20.00,
    "claude-sonnet-5-5": 4.00,
    "claude-sonnet-4-6": 6.00,
    "claude-haiku-5-5": 0.20,
    "claude-haiku-4-5-20251001": 2.00,
    "claude-3-5-haiku-20241022": 1.60,
}


@pytest.mark.parametrize("model,rates", sorted(LIVE_RATES.items()))
def test_rates_match_the_live_price_pages(model, rates):
    p = price_for(model)
    assert (p.input_per_mtok, p.output_per_mtok,
            p.cache_read_per_mtok, p.cache_write_5m_per_mtok) == rates, model


@pytest.mark.parametrize("model,rate", sorted(LIVE_1H_WRITE.items()))
def test_one_hour_write_rates_match_the_live_price_page(model, rate):
    assert price_for(model).cache_write_1h_per_mtok == rate, model


@pytest.mark.parametrize("model", sorted(LIVE_RATES))
def test_every_shipping_model_is_recognised_exactly(model):
    """A model we ship support for must never be priced by family guesswork."""
    assert not is_price_estimated(model), f"{model} fell back to a family rate"


def test_opus_55_is_not_priced_as_opus_5():
    """The v0.3.4 bug: 'opus-5' matched claude-opus-5-5, billed it at Opus 5 rates and
    called that exact. Opus 5.5 is cheaper on every token type; cache reads by 2.5x."""
    assert resolve_price("claude-opus-5-5") == ("opus-5-5", True)
    assert estimate_cost_usd("claude-opus-5-5", cache_read_tokens=1_000_000) == pytest.approx(0.20)
    assert estimate_cost_usd("claude-opus-5", cache_read_tokens=1_000_000) == pytest.approx(0.50)
    assert estimate_cost_usd("claude-sonnet-5-5", cache_read_tokens=1_000_000) == pytest.approx(0.10)


def test_a_snapshot_date_is_never_read_as_a_minor_version():
    """claude-opus-4-20250514 is Opus 4 ($15/$75), not 'Opus 4.20' or Opus 4.5+."""
    assert resolve_price("claude-opus-4-20250514") == ("opus-legacy", True)
    assert resolve_price("claude-sonnet-4-20250514") == ("sonnet-legacy", True)
    assert resolve_price("claude-3-haiku-20240307")[1] is False   # retired, not in the table


@pytest.mark.parametrize("model,tier", [
    ("us.anthropic.claude-opus-4-1-20250805-v1:0", "opus-legacy"),   # Bedrock
    ("claude-opus-4-1@20250805", "opus-legacy"),                     # Vertex
    ("anthropic/claude-opus-4.5", "opus"),                           # dotted version
    ("claude-opus-5-5[1m]", "opus-5-5"),                             # Claude Code alias suffix
])
def test_cloud_and_alias_spellings_resolve_to_the_same_version(model, tier):
    assert resolve_price(model) == (tier, True)


def test_haiku_55_bills_a_long_prompt_at_the_higher_tier():
    """Prompts over 100K tokens (input + cache reads + cache writes) pay 5x on ALL
    tokens of that request, output included."""
    at_limit = estimate_cost_usd("claude-haiku-5-5", input_tokens=40_000,
                                 cache_read_tokens=60_000, output_tokens=1_000_000)
    over = estimate_cost_usd("claude-haiku-5-5", input_tokens=40_000,
                             cache_read_tokens=60_001, output_tokens=1_000_000)
    assert at_limit == pytest.approx((40_000 * 0.10 + 60_000 * 0.01) / 1e6 + 0.50)
    assert over == pytest.approx((40_000 * 0.50 + 60_001 * 0.05) / 1e6 + 2.50)


def test_fast_mode_doubles_every_token_type():
    """Fast mode is $8/$40 on Opus 5.5; the cache multipliers stack on top of it."""
    kw = dict(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000,
              cache_creation_tokens=1_000_000, cache_creation_1h_tokens=500_000)
    std = estimate_cost_usd("claude-opus-5-5", **kw)
    fast = estimate_cost_usd("claude-opus-5-5", speed="fast", **kw)
    assert FAST_MODE_MULTIPLIER == 2.0
    assert std == pytest.approx(4.00 + 20.00 + 0.20 + 0.5 * 5.00 + 0.5 * 8.00)
    assert fast == pytest.approx(2 * std)
    assert estimate_cost_usd("claude-opus-5-5", speed="standard", **kw) == pytest.approx(std)


def test_record_cost_carries_every_billing_input():
    """record_cost_usd must agree with estimate_cost_usd fed the same fields, fast
    mode included — the per-call-site copies are how fast mode went unbilled."""
    line = json.dumps({
        "type": "assistant", "timestamp": "2026-10-29T10:00:00.000Z", "sessionId": "s1",
        "uuid": "u1", "cwd": "/tmp/proj",
        "message": {"id": "m1", "role": "assistant", "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 10, "output_tokens": 2_000,
                              "cache_read_input_tokens": 50_000,
                              "cache_creation_input_tokens": 3_000,
                              "cache_creation": {"ephemeral_1h_input_tokens": 3_000},
                              "speed": "fast"}},
    })
    rec = parse_line(line)
    assert rec is not None and rec.speed == "fast"
    assert record_cost_usd(rec) == pytest.approx(estimate_cost_usd(
        "claude-opus-5-5", input_tokens=10, output_tokens=2_000, cache_read_tokens=50_000,
        cache_creation_tokens=3_000, cache_creation_1h_tokens=3_000, speed="fast"))


def test_gpt5_mini_is_not_priced_as_gpt54_mini():
    """One 'mini' row billed gpt-5-mini at 3x and o4-mini below its real rate."""
    assert estimate_cost_usd("gpt-5-mini", input_tokens=1_000_000) == pytest.approx(0.25)
    assert estimate_cost_usd("gpt-5.4-mini", input_tokens=1_000_000) == pytest.approx(0.75)
    assert estimate_cost_usd("o4-mini", input_tokens=1_000_000) == pytest.approx(1.10)
    assert resolve_price("gpt-5.6-mini") == ("gpt-5.4-mini", False)   # unlisted → flagged


def test_sonnet_5_is_cheaper_than_sonnet_4():
    """The v0.3.1 bug: one 'sonnet' row billed Sonnet 5 at the 4.x rate (+50%)."""
    assert price_for("claude-sonnet-5").input_per_mtok < price_for("claude-sonnet-4-6").input_per_mtok
    assert estimate_cost_usd("claude-sonnet-5", input_tokens=1_000_000) == pytest.approx(2.00)
    assert estimate_cost_usd("claude-sonnet-4-6", input_tokens=1_000_000) == pytest.approx(3.00)


def test_fable_51_cache_reads_are_a_quarter_of_fable_5():
    """The other v0.3.1 bug. Cache reads dominate agentic usage, so a 4x error
    here moved a real month by thousands of dollars."""
    assert estimate_cost_usd("claude-fable-5-1", cache_read_tokens=1_000_000) == pytest.approx(0.25)
    assert estimate_cost_usd("claude-fable-5", cache_read_tokens=1_000_000) == pytest.approx(1.00)


def test_variant_beats_version_for_openai_ids():
    """gpt-5.4-mini is a mini model, not the 5.4 flagship; same for codex/nano."""
    assert resolve_price("gpt-5.4-mini")[0] == "gpt-5.4-mini"
    assert resolve_price("gpt-5.4-nano")[0] == "gpt-5.4-nano"
    assert resolve_price("gpt-5.3-codex")[0] == "gpt-5.3-codex"
    assert resolve_price("gpt-5.5-pro")[0] == "gpt-5.5-pro"   # must beat plain gpt-5.5


def test_gpt56_tiers_are_not_collapsed_into_one_price():
    """Sol/Terra/Luna differ by 20x. Pricing Luna as the flagship reported a
    cost-cutting user's spend at ~25x reality — the tool would look broken."""
    luna = estimate_cost_usd("gpt-5.6-luna", input_tokens=100_000)
    terra = estimate_cost_usd("gpt-5.6-terra", input_tokens=100_000)
    sol = estimate_cost_usd("gpt-5.6-sol", input_tokens=100_000)
    assert (luna, terra, sol) == (pytest.approx(0.020), pytest.approx(0.200), pytest.approx(0.500))
    assert luna < terra < sol < estimate_cost_usd("gpt-6-astra", input_tokens=100_000)


def test_gpt6_astra_is_not_priced_as_gpt55():
    """Astra bills at twice GPT-5.5's input; the generic 'gpt' fallback halved it."""
    assert estimate_cost_usd("gpt-6-astra", input_tokens=100_000, output_tokens=100_000) == \
        pytest.approx(6.00)
    assert resolve_price("gpt-6-astra")[0] == "gpt-6-astra"


def test_codex_turns_with_no_model_are_unknown_not_a_fabricated_flagship():
    """codex_parser used to stamp unresolved turns 'gpt-5', pricing them at a
    flagship rate the user may never have touched. Empty → unknown → surfaced."""
    assert resolve_price("") == ("unknown", True)
    assert estimate_cost_usd("", input_tokens=1_000_000) == 0.0


def test_specific_version_beats_generic_family():
    """fable-5-1 must win over the fable-5 substring it contains."""
    assert resolve_price("claude-fable-5-1")[0] == "fable-5-1"
    assert resolve_price("claude-opus-5")[0] == "opus"


def test_unknown_future_model_is_priced_by_family_and_flagged():
    tier, exact = resolve_price("claude-opus-9-turbo")
    assert tier == "opus-5-5" and exact is False    # newest Opus rate, but not silently
    assert is_price_estimated("claude-opus-9-turbo")


def test_completely_unknown_model_costs_nothing_and_is_flagged():
    tier, exact = resolve_price("some-other-vendor-model")
    assert tier == "unknown" and exact is False
    assert estimate_cost_usd("some-other-vendor-model", input_tokens=1_000_000) == 0.0


def test_internal_markers_are_free_and_never_warn():
    """'<synthetic>' is a Claude Code internal marker with no API cost — warning
    about it would cry wolf on every single report."""
    assert resolve_price("<synthetic>") == ("unknown", True)
    assert not is_price_estimated("<synthetic>")


def test_display_families_are_unchanged_by_the_tier_split():
    """Tiers are per-version; the grouping key the UI uses stays per-family."""
    assert family_from_model("claude-sonnet-5") == "sonnet"
    assert family_from_model("claude-sonnet-4-6") == "sonnet"
    assert family_from_model("claude-fable-5-1") == "fable-5"
    assert family_from_model("claude-opus-5") == "opus"
    assert family_from_model(None) == "unknown"


def test_every_price_tier_is_reachable():
    """A tier no rule can select is dead weight that will silently rot."""
    reachable = {resolve_price(m)[0] for m in LIVE_RATES}
    reachable |= {"unknown"}
    assert set(PRICES) - reachable == set(), "unreachable price tiers"


def test_pricing_coverage_reports_estimates_and_unpriced():
    bmf = [
        {"model_id": "claude-opus-5", "cost_usd": 10.0, "total_tokens": 100},
        {"model_id": "claude-opus-9-turbo", "cost_usd": 4.0, "total_tokens": 40},
        {"model_id": "mystery-model", "cost_usd": 0.0, "total_tokens": 7},
        {"model_id": "<synthetic>", "cost_usd": 0.0, "total_tokens": 3},
    ]
    cov = pricing_coverage(bmf)
    assert [r["model_id"] for r in cov["estimated"]] == ["claude-opus-9-turbo"]
    assert [r["model_id"] for r in cov["unpriced"]] == ["mystery-model"]
    assert cov["estimated_cost_usd"] == pytest.approx(4.0)
    assert cov["unpriced_tokens"] == 7
    assert cov["verified_at"] == PRICES_VERIFIED_AT


def test_clean_report_raises_no_warning():
    cov = pricing_coverage([{"model_id": "claude-opus-5", "cost_usd": 1.0, "total_tokens": 10}])
    assert cov["estimated"] == [] and cov["unpriced"] == []


# --- 1-hour cache-write TTL -------------------------------------------------
# Claude Code writes most of its cache with the 1h TTL, which bills at 2.0x input
# instead of 1.25x. v0.3.2 and earlier billed every write at 5m, under-reporting
# real spend (on the maker's own month, ~80% of writes were 1h).

def test_one_hour_cache_writes_cost_more_than_five_minute():
    five = estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000_000)
    one_h = estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000_000,
                              cache_creation_1h_tokens=1_000_000)
    assert five == pytest.approx(6.25)      # 1.25x $5 input
    assert one_h == pytest.approx(10.00)    # 2.00x $5 input
    assert one_h > five


def test_mixed_ttl_writes_are_split_not_rounded():
    cost = estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000_000,
                             cache_creation_1h_tokens=400_000)
    assert cost == pytest.approx(0.6 * 6.25 + 0.4 * 10.00)


def test_records_without_the_split_still_bill_at_five_minutes():
    """Logs written before the field existed must price exactly as they used to."""
    assert estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000_000,
                             cache_creation_1h_tokens=0) == pytest.approx(6.25)


def test_one_hour_split_cannot_exceed_the_total_written():
    """A malformed record must never bill more cache than it wrote."""
    assert estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000,
                             cache_creation_1h_tokens=999_999) == pytest.approx(
        estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000,
                          cache_creation_1h_tokens=1_000))
    assert estimate_cost_usd("claude-opus-5", cache_creation_tokens=1_000,
                             cache_creation_1h_tokens=-5) == pytest.approx(0.00625)


def test_effective_tokens_weights_one_hour_writes_higher():
    """The cost-weighted token count must follow the same split, or the 'effective
    tokens' figure silently disagrees with the dollar figure beside it."""
    five = effective_tokens("claude-opus-5", cache_creation_tokens=1_000_000)
    one_h = effective_tokens("claude-opus-5", cache_creation_tokens=1_000_000,
                             cache_creation_1h_tokens=1_000_000)
    assert one_h > five
    assert one_h == pytest.approx(2_000_000, rel=1e-6)   # 2.00x input-equivalent


def test_parser_reads_the_ttl_split_from_a_real_log_shape():
    """Guards the exact JSON shape Claude Code writes today."""
    line = json.dumps({
        "type": "assistant",
        "timestamp": "2026-09-06T10:00:00.000Z",
        "sessionId": "s1",
        "uuid": "u1",
        "cwd": "/tmp/proj",
        "message": {
            "id": "m1",
            "role": "assistant",
            "model": "claude-opus-5",
            "usage": {
                "input_tokens": 2,
                "output_tokens": 1,
                "cache_read_input_tokens": 37012,
                "cache_creation_input_tokens": 20985,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 5985,
                    "ephemeral_1h_input_tokens": 15000,
                },
            },
        },
    })
    rec = parse_line(line)
    assert rec is not None
    assert rec.cache_creation_tokens == 20985
    assert rec.cache_creation_1h_tokens == 15000


def test_parser_tolerates_logs_without_the_split():
    line = json.dumps({
        "type": "assistant",
        "timestamp": "2026-09-06T10:00:00.000Z",
        "sessionId": "s1",
        "uuid": "u1",
        "cwd": "/tmp/proj",
        "message": {"id": "m2", "role": "assistant", "model": "claude-opus-5",
                    "usage": {"input_tokens": 1, "output_tokens": 1,
                              "cache_creation_input_tokens": 100}},
    })
    rec = parse_line(line)
    assert rec is not None and rec.cache_creation_1h_tokens == 0


def test_record_cache_version_bumped_for_the_new_field():
    """An old parse-cache entry lacks the 1h field and would replay as zero, so the
    cache version MUST change whenever UsageRecord grows a billing field."""
    assert parser._CLAUDE_CACHE_VERSION >= 3   # v3: speed (fast mode)


def test_cache_savings_are_priced_at_each_calls_rates():
    # cache_efficiency once priced per-model sums at base rates, missing fast mode
    # and Haiku 5.5's long-prompt tier, which are decided per request.
    from datetime import datetime, timezone

    from burnmeter.analytics import cache_efficiency
    from burnmeter.parser import UsageRecord

    def rec(model, speed=""):
        return UsageRecord(timestamp=datetime(2026, 10, 29, tzinfo=timezone.utc), session_id="s",
                           project_dir="/p", project_label="p", git_branch="", model=model,
                           message_id=model + speed, input_tokens=0, output_tokens=0,
                           cache_creation_tokens=0, cache_read_tokens=1_000_000, speed=speed)

    saved = lambda *recs: cache_efficiency(list(recs))["usd_saved"]
    assert saved(rec("claude-opus-5-5")) == 3.80                  # $4 input − $0.20 read
    assert saved(rec("claude-opus-5-5", "fast")) == 7.60          # fast mode bills 2x
    assert saved(rec("claude-haiku-5-5")) == 0.45                 # 1M prompt: $0.50 − $0.05


def test_the_cache_card_reads_the_same_hit_rate_as_the_totals():
    # The cache card left cache writes out and read 100.0% beside an
    # Efficiency row of 98.2% for the same logs.
    from datetime import datetime, timezone

    from burnmeter.analytics import Totals, cache_efficiency
    from burnmeter.parser import UsageRecord

    recs = [UsageRecord(timestamp=datetime(2026, 10, 29, tzinfo=timezone.utc), session_id="s",
                        project_dir="/p", project_label="p", git_branch="", model="claude-opus-5-5",
                        message_id=f"m{i}", input_tokens=10, output_tokens=0,
                        cache_creation_tokens=cw, cache_read_tokens=cr)
            for i, (cw, cr) in enumerate([(2_000, 50_000), (0, 98_000), (30_000, 0)])]
    totals = Totals()
    for r in recs:
        totals.add(r)
    assert cache_efficiency(recs)["hit_rate"] == round(totals.cache_hit_rate, 4) == 0.8221


# --- 0.3.9: Fable/Mythos 5.2 and the OpenAI id table ---------------------------

@pytest.mark.parametrize("model", ["claude-fable-5-2", "claude-mythos-5-2"])
def test_fable_and_mythos_52_are_exact_and_priced(model):
    assert resolve_price(model) == ("fable-5-2", True)
    assert estimate_cost_usd(model, input_tokens=1_000_000, output_tokens=1_000_000,
                             cache_read_tokens=1_000_000, cache_creation_tokens=1_000_000,
                             cache_creation_1h_tokens=500_000) == pytest.approx(
        8.00 + 40.00 + 0.20 + 0.5 * 10.00 + 0.5 * 16.00)
    assert resolve_price("claude-fable-5-1") == ("fable-5-1", True)   # keeps its own row
    assert price_for("claude-fable-5-1").cache_read_per_mtok == 0.25


def test_unknown_future_fable_is_estimated_at_the_newest_row():
    assert resolve_price("claude-fable-6-0") == ("fable-5-2", False)
    assert is_price_estimated("claude-fable-6-0")


@pytest.mark.parametrize("model", [m for m in LIVE_RATES if m.startswith(("gpt-", "o4"))])
def test_listed_openai_ids_are_exact_with_their_own_price(model):
    assert resolve_price(model) == (model, True)


def test_a_trailing_date_does_not_make_an_openai_id_unlisted():
    assert resolve_price("gpt-5.3-codex-2026-10-01") == ("gpt-5.3-codex", True)
    assert resolve_price("gpt-5-2025-08-07") == ("gpt-5", True)


def test_codex_variants_do_not_share_the_gpt53_codex_price_as_exact():
    # v0.3.8: any id containing "codex" was exact at $1.75/$14.
    for m in ("gpt-5.1-codex-mini", "gpt-5.1-codex-max", "gpt-5.1-codex", "gpt-5-codex",
              "codex-mini-latest", "gpt-5.5-codex"):
        assert resolve_price(m)[1] is False, m
        assert is_price_estimated(m)
    assert resolve_price("gpt-5.1-codex-mini")[0] != "gpt-5-codex"


def test_gpt51_and_gpt52_are_not_billed_at_gpt55_rates():
    assert estimate_cost_usd("gpt-5.1", input_tokens=1_000_000) == pytest.approx(1.25)
    assert estimate_cost_usd("gpt-5.2", output_tokens=1_000_000) == pytest.approx(14.00)


def test_gpt56_tier_names_count_only_as_gpt_56_tier():
    assert resolve_price("gpt-5-console-sol") == ("gpt-5.5", False)
    assert resolve_price("my-luna-model")[1] is False
    assert resolve_price("my-luna-model")[0] == "unknown"
    assert resolve_price("gpt-5.6-sol") == ("gpt-5.6-sol", True)
    assert resolve_price("gpt-5.6-other") == ("gpt-5.6-sol", False)


def test_gpt61_sol_is_its_own_row_not_astra_or_gpt56_sol():
    assert resolve_price("gpt-6.1-sol") == ("gpt-6.1-sol", True)
    assert resolve_price("gpt-6.1-sol-2026-11-01") == ("gpt-6.1-sol", True)
    assert estimate_cost_usd("gpt-6.1-sol", input_tokens=100_000) == pytest.approx(0.20)
    assert resolve_price("gpt-6.1-sol")[0] not in ("gpt-6-astra", "gpt-5.6-sol")
    # and the reverse: 5.6 / 6 sol are different rows
    assert resolve_price("gpt-5.6-sol")[0] == "gpt-5.6-sol"
    assert price_for("gpt-6-sol").cache_read_per_mtok != price_for("gpt-6.1-sol").cache_read_per_mtok


def test_unlisted_gpt6_ids_and_codex_auto_review_are_flagged():
    assert resolve_price("gpt-6.4-sol") == ("gpt-6.2-sol", False)
    tier, exact = resolve_price("codex-auto-review")
    assert exact is False and tier == "gpt-5.3-codex"
    assert is_price_estimated("codex-auto-review")


@pytest.mark.parametrize("model, row", [
    ("gpt-6.4-sol", "gpt-6.2-sol"),
    ("gpt-7-sol", "gpt-6.2-sol"),
    ("gpt-6.2-terra", "gpt-6.1-terra"),
    ("gpt-6.5-luna", "gpt-6-luna"),
    ("gpt-6.4-astra", "gpt-6.3-astra"),   # not the first astra's price, as gpt-6.3 got in 0.3.9
    ("gpt-6.4", "gpt-6.3-astra"),
])
def test_unlisted_gpt6_release_falls_to_its_own_tier(model, row):
    # An unlisted point release keeps its tier's price (flagged), not the flagship's.
    assert resolve_price(model) == (row, False)


# id -> (long input, long cached, long output), same page: above 272,000 input tokens.
LONG_RATES = {
    "gpt-6.3-astra": (16.00, 0.80, 60.00),
    "gpt-6.2-astra": (16.00, 0.80, 60.00),
    "gpt-6-astra":   (20.00, 2.00, 75.00),
    "gpt-6.2-sol":   (4.00, 0.20, 15.00),
    "gpt-6.1-sol":   (4.00, 0.20, 15.00),
    "gpt-6-sol":     (4.00, 0.40, 15.00),
    "gpt-6.1-terra": (2.00, 0.10, 7.50),
    "gpt-6-luna":    (0.20, 0.02, 0.75),
    "gpt-5.6-sol":   (10.00, 1.00, 45.00),
    "gpt-5.6-terra": (4.00, 0.40, 18.00),
    "gpt-5.6-luna":  (0.40, 0.04, 1.80),
    "gpt-5.5":       (10.00, 1.00, 45.00),
    "gpt-5.4":       (5.00, 0.50, 22.50),
}


@pytest.mark.parametrize("model", LONG_RATES)
def test_openai_long_prompts_bill_the_whole_request_at_the_long_rates(model):
    inp, cached, out = LONG_RATES[model]
    # 272,000 tokens of prompt, cached part included, is still short; one more is long.
    at_limit = estimate_cost_usd(model, input_tokens=2_000, cache_read_tokens=270_000, output_tokens=1_000)
    s = LIVE_RATES[model]
    assert at_limit == pytest.approx((2_000 * s[0] + 270_000 * s[2] + 1_000 * s[1]) / 1e6)
    over = estimate_cost_usd(model, input_tokens=2_001, cache_read_tokens=270_000, output_tokens=1_000)
    assert over == pytest.approx((2_001 * inp + 270_000 * cached + 1_000 * out) / 1e6)


def test_models_without_a_long_tier_keep_one_price():
    for m in ("gpt-5.3-codex", "gpt-5.2", "gpt-5.4-mini", "claude-opus-5-6", "claude-fable-5-2"):
        assert price_for(m).long is None, m


def test_a_long_codex_chat_is_priced_call_by_call():
    """0.3.9 billed gpt-6.3-astra at gpt-6-astra's $1 cached rate: a December of real use
    read $20,332 where OpenAI's price list gives $15,906."""
    short = estimate_cost_usd("gpt-6.3-astra", input_tokens=1_000, cache_read_tokens=200_000, output_tokens=300)
    long = estimate_cost_usd("gpt-6.3-astra", input_tokens=1_000, cache_read_tokens=600_000, output_tokens=300)
    assert short == pytest.approx(0.008 + 0.080 + 0.012)
    assert long == pytest.approx(0.016 + 0.480 + 0.018)
