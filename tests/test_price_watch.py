"""The daily price check (.github/scripts/price_watch.py), on pages written from our own table
in the providers' layout, so a price change in burnmeter/pricing.py needs no change here."""
import importlib.util
import json
from pathlib import Path

import pytest

from burnmeter import pricing

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("price_watch", ROOT / ".github" / "scripts" / "price_watch.py")
pw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pw)


def usd(x):
    return "-" if x is None else f"${x:,.3f}"


def anthropic_page(extra=(), change=None):
    rows = ["| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |", "| :-- | :-- | :-- | :-- | :-- | :-- |"]
    for (fam, major, minor) in sorted(v for v in pricing._CLAUDE_VERSIONS if v[1] >= 4):
        name = f"Claude {fam.capitalize()} {major}" + (f".{minor}" if minor else "")
        p = pricing.price_for(f"claude-{fam}-{major}-{minor}")
        for q, note in ((p, " (for prompts up to 100,000 tokens)" if p.long else " ([retired](https://x.y/z))"),
                        (p.long, f" (for prompts over {p.long_prompt_over:,} tokens)")):
            if q:
                v = [q.input_per_mtok, q.cache_write_5m_per_mtok, q.cache_write_1h_per_mtok, q.cache_read_per_mtok, q.output_per_mtok]
                if change and change[0] == name:
                    v = change[1]
                rows.append(f"| {name}{note} | " + " | ".join(f"{usd(x)} / MTok<sup>1</sup>" for x in v) + " |")
    fast = pricing.price_for("claude-opus-5-6")
    return "\n".join(["## Model pricing", "", *rows, *extra, "", "### Fast mode pricing", "", "| Model | Input | Output |", "| -- | -- | -- |",
                      f"| Claude Opus 5.6 | {usd(fast.input_per_mtok * 2)} USD / MTok | {usd(fast.output_per_mtok * 2)} USD / MTok |"])


def openai_page(extra=(), drop=(), change=None):
    flag, plain = [], []
    for mid, r in {**pricing._OPENAI_ROWS, **(change or {})}.items():
        if mid in pw.KEPT_FOR_OLD_LOGS or mid in drop:
            continue
        if len(r) > 3:
            flag.append(f"| {mid} (<272K context length) | {usd(r[0])} | {usd(r[2])} | {usd(r[1])} | - | - | {usd(r[3][0])} | {usd(r[3][2])} | {usd(r[3][1])} | - | - |")
        else:
            plain.append(f"| {mid} | {usd(r[0])} | {usd(r[2])} | {usd(r[1])} |")
    head = ("| Model | Short context input | Short context output | Short context cached input | Short context 30m write | Short context 12h write "
            "| Long context input | Long context output | Long context cached input | Long context 30m write | Long context 12h write |")
    return "\n".join(["Standard", "", "### Standard pricing data", "", head, "| --- " * 11 + "|", *flag, *extra, "", "| Model | Input | Output | Cached input |",
                      "| --- | --- | --- | --- |", *plain, "", "Fast", "", "### Fast pricing data", "", "| Model | Input | Output | Cached input |",
                      "| --- | --- | --- | --- |", "| gpt-5.2 | $99.00 | $99.00 | $99.00 |"])


NEW = "| gpt-7-astra | $6.00 | $30.00 | $0.30 | $7.50 | $15.00 | $12.00 | $45.00 | $0.60 | $15.00 | $30.00 |"


def test_the_same_prices_report_nothing():
    assert pw.differences(anthropic_page(), openai_page()) == []


def test_a_new_openai_model_is_named_with_the_row_to_add():
    found = pw.differences(anthropic_page(), openai_page(extra=[NEW]))
    assert len(found) == 1
    assert "`gpt-7-astra` is not in our table" in found[0] and "which is wrong" in found[0]
    assert '"gpt-7-astra": (6.00, 0.30, 30.00, (12.00, 0.60, 45.00)),' in found[0]


def test_a_new_claude_model_is_named_even_when_our_guess_is_right():
    p = pricing.price_for("claude-opus-9-9")
    row = "| Claude Opus 9.9 | " + " | ".join(f"{usd(x)} / MTok" for x in (
        p.input_per_mtok, p.cache_write_5m_per_mtok, p.cache_write_1h_per_mtok, p.cache_read_per_mtok, p.output_per_mtok)) + " |"
    found = pw.differences(anthropic_page(extra=[row]), openai_page())
    assert len(found) == 1 and "`claude-opus-9-9`" in found[0] and "happens to be right" in found[0]


def test_changed_prices_are_reported_on_both_sides():
    changed = pw.differences(anthropic_page(change=("Claude Sonnet 5.6", [3.0, 3.75, 6.0, 0.15, 15.0])),
                             openai_page(change={"gpt-6.3-astra": (8.0, 0.4, 40.0, (16.0, 0.9, 60.0))}))
    assert [c.split("`")[1] for c in changed] == ["claude-sonnet-5-6", "gpt-6.3-astra"]


def test_a_name_of_a_new_kind_is_not_skipped():
    row = "| orion-1 | $6.00 | $30.00 | $0.30 | - | - | - | - | - | - | - |"
    found = pw.differences(anthropic_page(), openai_page(extra=[row, row.replace("orion-1", "chat-latest")]))
    assert len(found) == 1 and "`orion-1`" in found[0]


def test_a_claude_model_that_goes_is_reported():
    page = "\n".join(x for x in anthropic_page().splitlines() if "Claude Sonnet 5.6" not in x)
    assert pw.differences(page, openai_page()) == ["`claude-sonnet-5-6` is in our table but no longer on the page."]


def test_our_own_error_is_not_blamed_on_the_page(monkeypatch):
    page = openai_page()
    monkeypatch.delattr(pricing, "_OPENAI_ROWS")
    with pytest.raises(AttributeError):
        pw.differences(anthropic_page(), page)


def test_a_long_prompt_price_that_appears_or_a_model_that_goes_is_reported():
    row = pricing._OPENAI_ROWS["gpt-5.3-codex"]
    found = pw.differences(anthropic_page(), openai_page(drop=["gpt-4o"], change={"gpt-5.3-codex": (*row, (9.0, 0.9, 90.0))}))
    assert any("`gpt-5.3-codex` differs" in f for f in found) and any("`gpt-4o` is in our table but no longer" in f for f in found)


@pytest.mark.parametrize("a, o", [("# moved", None), (None, "Sorry, try again"), (None, "TRUNCATED"), ("PRICE WORDS", None)])
def test_a_page_it_cannot_read_is_never_silence(a, o):
    page_a = anthropic_page() if a is None else anthropic_page().replace("$8.000 / MTok", "from $8 / MTok") if a == "PRICE WORDS" else a
    page_o = openai_page() if o is None else openai_page()[:900] if o == "TRUNCATED" else o
    found = pw.differences(page_a, page_o)
    assert len(found) == 1 and "could not be read" in found[0] and "**not** compared" in found[0]


class Gh:
    def __init__(self, issues=()):
        self.issues, self.calls = list(issues), []

    def __call__(self, *args, stdin=None):
        self.calls.append(args[:2])
        if args[:2] == ("issue", "list"):
            return json.dumps(self.issues)
        if args[:2] == ("issue", "create"):
            assert "--assignee" in args and "cihanatak" in args
            self.issues.append({"number": 5, "body": stdin})
        if args[:2] == ("issue", "edit"):
            self.issues[0]["body"] = stdin
        if args[:2] == ("issue", "close"):
            self.issues.clear()
        return ""


def test_one_issue_is_opened_kept_updated_and_closed():
    gh = Gh()
    pw.sync_issue(["a", "b"], gh)
    assert ("issue", "create") in gh.calls
    gh.calls.clear()
    pw.sync_issue(["b", "a"], gh)
    assert gh.calls == [("issue", "list")], "the same differences the next day: no new notification"
    pw.sync_issue(["a"], gh)
    assert gh.calls[-2:] == [("issue", "edit"), ("issue", "comment")]
    pw.sync_issue([], gh)
    assert gh.calls[-1] == ("issue", "close") and gh.issues == []


def test_an_issue_someone_else_wrote_is_left_alone():
    gh = Gh([{"number": 9, "body": "my own note about prices"}])
    pw.sync_issue([], gh)
    assert gh.calls == [("issue", "list")]
