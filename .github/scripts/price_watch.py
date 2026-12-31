"""Compare burnmeter/pricing.py with the providers' price pages (workflow: price-watch.yml).

  python .github/scripts/price_watch.py            print the differences
  python .github/scripts/price_watch.py --issue    also keep one GitHub issue in step with them

Why: the table is written by hand, and a model that came out after the last check is priced
like its nearest relative. In December 2026 that showed Codex use 28% too high for weeks.

It never changes a price. A page it can't read the way it expects is reported as well: silence
has to mean "compared, and the same". Compared: every Claude model with its long-prompt and fast
prices, and OpenAI's text models on the standard tier. Not compared: image, audio, embedding and
fine-tuning prices, and OpenAI's other tiers.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from burnmeter import pricing  # noqa: E402

ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing.md"
OPENAI = "https://developers.openai.com/api/docs/pricing.md"
LABEL, OWNER = "prices", "cihanatak"
MARK = "<!-- price-watch {} -->"
# In our table for old logs, gone from the pages. Anything else that disappears is reported.
KEPT_FOR_OLD_LOGS = {"gpt-5", "gpt-5-pro", "gpt-5-mini", "gpt-5-nano", "o4-mini", "claude-opus-3", "claude-sonnet-3",
                     "claude-sonnet-3-5", "claude-sonnet-3-7", "claude-haiku-3-5"}
# On OpenAI's page, but an alias for whatever ChatGPT runs: no log names it.
NOT_IN_LOGS = {"chat-latest"}
# Fewer models than this on a page means it was not read right (23 and 43 on 31 Dec 2026).
AT_LEAST = {"Anthropic": 15, "OpenAI": 25}


class Unreadable(Exception):
    """The page no longer has the tables this script knows."""


def fetch(url: str, tries: int = 4) -> str:
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "price-watch/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except OSError as e:
            if n == tries - 1:
                sys.exit(f"price-watch: {url} did not answer: {e}")
            time.sleep(5 * (n + 1))
    raise AssertionError


def _cells(line: str) -> list[str]:
    line = re.sub(r"<sup>.*?</sup>|<a [^>]*>|</a>", "", line)
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _tables(md: str):
    """(nearest heading, nearest line that is only a tier's name, header cells, rows)"""
    heading = tier = ""
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#"):
            heading = line.lstrip("# ")
        elif line in ("Standard", "Fast", "Ultrafast", "Batch", "Flex", "Priority"):
            tier = line
        elif line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|?$", lines[i + 1].strip()):
            head, rows = _cells(line), []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            yield heading, tier, head, rows
            continue
        i += 1


def _usd(cell: str) -> float | None:
    """'$0.20 / MTok' -> 0.2; '-' -> None. Anything else is a page we don't understand."""
    if cell in ("-", "–", "—", ""):
        return None
    m = re.fullmatch(r"\$([\d,]+(?:\.\d+)?)(?: ?USD)?(?: ?/ ?MTok)?", cell)
    if not m:
        raise Unreadable(f"a price reads {cell[:40]!r}")
    return float(m.group(1).replace(",", ""))


def read_anthropic(md: str) -> tuple[dict, dict]:
    """({id: {"short": rates, "long": rates or None, "over": tokens}}, {id: fast (input, output)});
    rates = (input, cache read, output, 5m write, 1h write)."""
    models: dict[str, dict] = {}
    fast: dict[str, tuple] = {}

    def model_id(cell: str) -> str:
        m = re.match(r"Claude ([A-Z][a-z]+) (\d+(?:\.\d+)?)\b", cell)
        if not m:
            raise Unreadable(f"a model is called {cell[:40]!r}")
        return f"claude-{m.group(1).lower()}-{m.group(2).replace('.', '-')}"

    for heading, _tier, head, rows in _tables(md):
        if heading == "Model pricing" and head[0] == "Model":
            col = {}
            for name, word in (("in", "base input"), ("w5", "5m cache"), ("w1", "1h cache"), ("read", "cache hits"), ("out", "output")):
                hit = [i for i, h in enumerate(head) if h.lower().startswith(word)]
                if len(hit) != 1:
                    raise Unreadable(f"no column {word!r} in the Claude table")
                col[name] = hit[0]
            for r in rows:
                rates = tuple(_usd(r[col[c]]) for c in ("in", "read", "out", "w5", "w1"))
                entry = models.setdefault(model_id(r[0]), {"short": None, "long": None, "over": 0})
                over = re.search(r"over ([\d,]+) tokens", r[0])
                if over:
                    entry["long"], entry["over"] = rates, int(over.group(1).replace(",", ""))
                else:
                    entry["short"] = rates
        elif heading == "Fast mode pricing" and head[0] == "Model":
            for r in rows:
                fast[model_id(r[0])] = (_usd(r[1]), _usd(r[2]))
    if len(models) < AT_LEAST["Anthropic"] or any(m["short"] is None for m in models.values()):
        raise Unreadable(f"only {len(models)} complete Claude models found")
    if not fast:
        raise Unreadable("the fast mode table is gone")
    return models, fast


def read_openai(md: str) -> dict:
    """{id: {"short": (input, cached or None, output), "long": the same or None}}, standard tier."""
    models: dict[str, dict] = {}

    def put(name: str, which: str, inp, cached, out) -> None:
        mid = name.split()[0]
        if mid in NOT_IN_LOGS or (which == "long" and inp is None):
            return
        if inp is None or out is None:
            raise Unreadable(f"{mid} has no price")
        models.setdefault(mid, {"short": None, "long": None})[which] = (inp, cached, out)

    for heading, tier, head, rows in _tables(md):
        h = [x.lower() for x in head]
        if heading == "Standard pricing data" and h[:4] == ["model", "short context input", "short context output", "short context cached input"]:
            at = [h.index(f"long context {x}") for x in ("input", "cached input", "output")]
            for r in rows:
                put(r[0], "short", _usd(r[1]), _usd(r[3]), _usd(r[2]))
                put(r[0], "long", *(_usd(r[i]) for i in at))
        elif heading == "Standard pricing data" and h == ["model", "input", "output", "cached input"]:
            for r in rows:
                put(r[0], "short", _usd(r[1]), _usd(r[3]), _usd(r[2]))
        elif tier == "Standard" and h[:5] == ["category", "model", "input", "output", "cached input"]:
            for r in rows:
                if r[0] in ("Embedding", "Moderation"):
                    continue
                put(r[1], "long" if "(long context)" in r[1] else "short", _usd(r[2]), _usd(r[4]), _usd(r[3]))
    if len(models) < AT_LEAST["OpenAI"] or any(m["short"] is None for m in models.values()):
        raise Unreadable(f"only {len(models)} complete GPT models found")
    return models


def _show(rates) -> str:
    return "none" if rates is None else " / ".join("-" if x is None else f"${x:g}" for x in rates)


def _same(a, b) -> bool:
    return len(a) == len(b) and all(abs(x - y) < 1e-9 for x, y in zip(a, b))


def compare_anthropic(models: dict, fast: dict) -> list[str]:
    out = []
    for mid, page in models.items():
        row, exact = pricing.resolve_price(mid)
        p = pricing.price_for(mid)
        if p is None:
            out.append(f"`{mid}` is on the page and has no price in Burnmeter at all: {_show(page['short'])}.")
            continue
        ours = [(q.input_per_mtok, q.cache_read_per_mtok, q.output_per_mtok, q.cache_write_5m_per_mtok, q.cache_write_1h_per_mtok)
                if q else None for q in (p, p.long)]
        wrong = not _same(ours[0], page["short"]) or (page["long"] is None) != (ours[1] is None) or (
            page["long"] is not None and (not _same(ours[1], page["long"]) or p.long_prompt_over != page["over"]))
        if not exact:
            out.append(f"`{mid}` is not in our table. Page: {_show(page['short'])} (input / cache read / output / 5m write / 1h write). "
                       f"We price it like `{row}`, " + ("which is wrong." if wrong else "which happens to be right, marked as an estimate."))
        elif wrong:
            out.append(f"`{mid}` differs. Page: {_show(page['short'])}, long {_show(page['long'])}. Ours: {_show(ours[0])}, long {_show(ours[1])}.")
    for mid, rates in fast.items():
        base = models.get(mid)
        if base and not _same(rates, [x * pricing.FAST_MODE_MULTIPLIER for x in (base["short"][0], base["short"][2])]):
            out.append(f"Fast mode of `{mid}` is {_show(rates)} (input / output), not {pricing.FAST_MODE_MULTIPLIER:g} times the standard price.")
    known = {f"claude-{fam}-{major}" + (f"-{minor}" if minor else "") for fam, major, minor in pricing._CLAUDE_VERSIONS}
    for mid in sorted(known - set(models) - KEPT_FOR_OLD_LOGS):
        out.append(f"`{mid}` is in our table but no longer on the page.")
    return out


def compare_openai(models: dict) -> list[str]:
    out = []

    def full(r):                   # no cached price on the page = no discount
        return None if r is None else (r[0], r[0] if r[1] is None else r[1], r[2])

    for mid, page in models.items():
        row, exact = pricing.resolve_price(mid)
        p = pricing.price_for(mid)
        if p is None:
            out.append(f"`{mid}` is on the page and has no price in Burnmeter at all: {_show(page['short'])} (input / cached / output).")
            continue
        ours = [(q.input_per_mtok, q.cache_read_per_mtok, q.output_per_mtok) if q else None for q in (p, p.long)]
        want = [full(page["short"]), full(page["long"])]
        wrong = not _same(ours[0], want[0]) or (want[1] is None) != (ours[1] is None) or (want[1] is not None and not _same(ours[1], want[1]))
        if not exact:
            literal = ", ".join("None" if x is None else f"{x:.2f}" if x >= 0.1 else f"{x:g}" for x in page["short"])
            if page["long"]:
                literal += ", (" + ", ".join("None" if x is None else f"{x:.2f}" if x >= 0.1 else f"{x:g}" for x in page["long"]) + ")"
            out.append(f"`{mid}` is not in our table. Page: {_show(page['short'])} (input / cached / output), long {_show(page['long'])}. "
                       f"We price it like `{row}`, " + ("which is wrong." if wrong else "which happens to be right, marked as an estimate.")
                       + f" Row: `\"{mid}\": ({literal}),`")
        elif wrong:
            out.append(f"`{mid}` differs. Page: {_show(want[0])}, long {_show(want[1])} (input / cached / output). Ours: {_show(ours[0])}, long {_show(ours[1])}.")
    for mid in sorted(set(pricing._OPENAI_ROWS) - set(models) - KEPT_FOR_OLD_LOGS):
        out.append(f"`{mid}` is in our table but no longer on the page.")
    return out


def differences(anthropic_md: str, openai_md: str) -> list[str]:
    out = []
    for name, url, md, read, compare in (("Anthropic", ANTHROPIC, anthropic_md, read_anthropic, lambda r: compare_anthropic(*r)),
                                         ("OpenAI", OPENAI, openai_md, read_openai, compare_openai)):
        try:
            page = read(md)
        except (Unreadable, IndexError, ValueError) as e:
            out.append(f"{name}'s page could not be read ({e}). Its prices were **not** compared: {url}")
        else:
            out += compare(page)       # an error in here is ours, not the page's: the run fails and GitHub says so
    return out


def body(found: list[str]) -> str:
    mark = MARK.format(hashlib.sha256("\n".join(sorted(found)).encode()).hexdigest()[:16])
    return "\n".join([
        "The daily check found prices in `burnmeter/pricing.py` that don't match the official pages "
        f"([Anthropic]({ANTHROPIC.removesuffix('.md')}), [OpenAI]({OPENAI.removesuffix('.md')})). $ per million tokens, standard tier.", "",
        *(f"- {f}" for f in found), "",
        "To fix: update `burnmeter/pricing.py` and `tests/test_pricing.py`, set `PRICES_VERIFIED_AT`, and release. "
        "This issue follows the pages and closes by itself when they match.", "", mark])


def gh(*args: str, stdin: str | None = None) -> str:
    r = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        sys.exit(f"price-watch: gh {args[0]} {args[1]} failed: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def sync_issue(found: list[str], run=gh) -> str:
    """One open issue at most: opened, updated (with a comment, so a change is noticed) or closed."""
    issues = json.loads(run("issue", "list", "--state", "open", "--label", LABEL, "--json", "number,body", "--limit", "20"))
    mine = [i for i in issues if MARK.split("{")[0] in (i["body"] or "")]
    if not found:
        for i in mine:
            run("issue", "close", str(i["number"]), "--comment", "The table matches both pages again.")
        return f"closed {len(mine)}" if mine else "nothing to report"
    text = body(found)
    title = f"Prices: {len(found)} difference{'s' if len(found) != 1 else ''} from the official pages"
    if not mine:
        run("label", "create", LABEL, "--force", "--color", "D97757", "--description", "burnmeter/pricing.py against the official price pages")
        # Assigned, because the owner of a repository isn't told about its issues unless watching it.
        return "opened " + run("issue", "create", "--title", title, "--label", LABEL, "--assignee", OWNER, "--body-file", "-", stdin=text)
    if text.splitlines()[-1] in mine[0]["body"]:
        return f"issue {mine[0]['number']} is up to date"
    n = str(mine[0]["number"])
    run("issue", "edit", n, "--title", title, "--body-file", "-", stdin=text)
    run("issue", "comment", n, "--body", "The differences changed; the list above is the current one.")
    return f"updated issue {n}"


def main(argv: list[str]) -> int:
    found = differences(fetch(ANTHROPIC), fetch(OPENAI))
    print("\n".join(f"- {f}" for f in found) or "Every price matches both pages.")
    if "--issue" in argv:
        print("issue:", sync_issue(found))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
