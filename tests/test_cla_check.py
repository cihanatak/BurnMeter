"""The CLA check (.github/scripts/cla.py) against a stand-in for GitHub's API."""
import base64
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("cla", ROOT / ".github" / "scripts" / "cla.py")
cla = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cla)

ANN, BOB, CIHAN = ({"id": 11, "login": "ann"}, {"id": 22, "login": "bob"}, {"id": 1, "login": "cihanatak"})


class GitHub:
    def __init__(self, authors, signed=(), author=ANN, run=("completed", "failure"), total=None):
        self.commits = [{"sha": f"{i:040x}", "author": a} for i, a in enumerate(authors, 1)]
        self.data = {"signedContributors": [{"id": u["id"], "name": u["login"]} for u in signed]}
        self.pr = {"number": 7, "user": author, "head": {"sha": "abc"}, "commits": total or len(authors)}
        self.run, self.writes, self.reruns, self.conflicts, self.sha = run, [], 0, 0, 1

    def __call__(self, method, path, body=None):
        if path.startswith("/contents/"):
            if method == "GET":
                return 200, {"content": base64.b64encode(json.dumps(self.data).encode()).decode(), "sha": str(self.sha)}
            if self.conflicts:                         # someone else signed between our read and write
                self.conflicts -= 1
                self.data["signedContributors"].append({"id": 900 + self.conflicts, "name": "other"})
                self.sha += 1
            if body["sha"] != str(self.sha):
                return 409, None
            assert body["branch"] == "cla-signatures"
            self.data = json.loads(base64.b64decode(body["content"]))
            self.sha += 1
            self.writes.append(body["message"])
            return 200, {}
        if path.startswith("/pulls/7/commits"):
            page = int(path.rsplit("=", 1)[1])
            return 200, self.commits[(page - 1) * 100:page * 100]
        if path == "/pulls/7":
            return 200, self.pr
        if path.startswith("/actions/workflows/cla.yml/runs"):
            assert "head_sha=abc" in path
            return 200, {"workflow_runs": [{"id": 5, "status": self.run[0], "conclusion": self.run[1]}] if self.run else []}
        if (method, path) == ("POST", "/actions/runs/5/rerun"):
            self.reruns += 1
            return 201, None
        raise AssertionError((method, path))

    def check(self, **kw):
        return cla.check({"pull_request": self.pr}, self, **kw)

    def comment(self, who, body, pull=True):
        issue = {"number": 7, **({"pull_request": {}} if pull else {})}
        return cla.sign({"issue": issue, "repository": {"id": 3},
                         "comment": {"id": 99, "body": body, "user": who, "created_at": "2026-12-31T00:00:00Z"}}, self)


def test_an_unsigned_author_is_told_exactly_what_to_do(tmp_path, capsys):
    gh = GitHub([ANN])
    assert gh.check(summary=str(tmp_path / "s.md")) == 1
    text = (tmp_path / "s.md").read_text(encoding="utf-8")
    assert "@ann" in text and cla.SENTENCE in text and cla.DOCUMENT in text
    assert "::error" in capsys.readouterr().out


def test_signing_turns_the_check_green_and_runs_it_again():
    gh = GitHub([ANN])
    assert gh.comment(ANN, cla.SENTENCE) == 0
    entry = gh.data["signedContributors"][0]
    assert (entry["id"], entry["name"], entry["comment_id"], entry["pullRequestNo"]) == (11, "ann", 99, 7)
    assert gh.writes == ["CLA signed by ann in #7"] and gh.reruns == 1
    assert gh.check() == 0


def test_every_commit_author_has_to_sign_not_only_the_one_who_opened_it(capsys):
    gh = GitHub([ANN, BOB], signed=[ANN])
    assert gh.check() == 1
    out = capsys.readouterr().out
    assert "@bob" in out and "@ann" not in out


def test_the_maintainer_and_bots_need_no_signature():
    assert GitHub([CIHAN, {"id": 49699333, "login": "dependabot[bot]"}], author=CIHAN).check() == 0


def test_a_renamed_contributor_stays_signed_and_a_taken_name_is_not():
    gh = GitHub([{"id": 11, "login": "ann-new"}], signed=[ANN], author={"id": 11, "login": "ann-new"})
    assert gh.check() == 0
    thief = {"id": 77, "login": "ann"}
    assert GitHub([thief], signed=[ANN], author=thief).check() == 1


def test_a_commit_without_a_github_account_fails(capsys):
    assert GitHub([ANN, None], signed=[ANN]).check() == 1
    assert "0000000" in capsys.readouterr().out


def test_authors_beyond_the_first_page_count_and_unlisted_commits_fail():
    assert GitHub([ANN] * 120 + [BOB], signed=[ANN]).check() == 1
    assert GitHub([ANN] * 120, signed=[ANN]).check() == 0
    assert GitHub([ANN] * 250, signed=[ANN], total=400).check() == 1, "GitHub lists 250 commits at most"


@pytest.mark.parametrize("body", ["I sign", cla.SENTENCE + " not", "> " + cla.SENTENCE, "please recheck", "", None])
def test_other_comments_do_nothing(body):
    gh = GitHub([ANN])
    assert gh.comment(ANN, body) == 0
    assert gh.writes == [] and gh.reruns == 0


def test_spaces_around_the_sentence_are_fine():
    gh = GitHub([ANN])
    gh.comment(ANN, f"  {cla.SENTENCE}\r\n")
    assert gh.writes


def test_a_bystander_and_a_plain_issue_sign_nothing():
    gh = GitHub([ANN])
    gh.comment(BOB, cla.SENTENCE)
    gh.comment(ANN, cla.SENTENCE, pull=False)
    assert gh.writes == [] and gh.reruns == 0


def test_signing_twice_keeps_one_signature_and_two_at_once_keep_both(monkeypatch):
    monkeypatch.setattr(cla.time, "sleep", lambda s: None)
    gh = GitHub([ANN])
    gh.conflicts = 2
    gh.comment(ANN, cla.SENTENCE)
    gh.comment(ANN, cla.SENTENCE)
    assert sorted(s["id"] for s in gh.data["signedContributors"]) == [11, 900, 901]


@pytest.mark.parametrize("run, reruns", [(("completed", "failure"), 1), (("completed", "success"), 0),
                                         (("completed", "action_required"), 0), (None, 0)])
def test_recheck_runs_only_a_check_that_failed(run, reruns):
    gh = GitHub([ANN], run=run)
    assert gh.comment(BOB, "recheck") == 0
    assert gh.reruns == reruns and gh.writes == []


def test_a_github_error_never_counts_as_signed():
    class Down(GitHub):
        def __call__(self, method, path, body=None):
            return (503, None) if path.startswith("/contents/") else super().__call__(method, path, body)
    with pytest.raises(SystemExit) as e:
        Down([ANN]).check()
    assert "503" in str(e.value)


def test_the_workflow_stays_safe():
    """What makes it safe to run on a stranger's pull request."""
    text = (ROOT / ".github" / "workflows" / "cla.yml").read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert "pull_request_target" not in code
    check, sign = code.split("\n  sign:\n")
    assert "write" not in check, "a pull request's own run only reads"
    assert "ref: ${{ github.event.repository.default_branch }}" in sign and "head" not in sign
    assert "permissions: {}" in check
    for line in code.splitlines():                       # no text from a comment or a branch name in a shell line
        assert not (line.strip().startswith("- run:") and "${{" in line)


def test_the_sentence_is_the_same_everywhere():
    for doc in (".github/CLA.md", "CONTRIBUTING.md", ".github/pull_request_template.md"):
        assert cla.SENTENCE in (ROOT / doc).read_text(encoding="utf-8"), doc
