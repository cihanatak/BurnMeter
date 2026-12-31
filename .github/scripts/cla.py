"""Contributor License Agreement check (text: .github/CLA.md, workflow: .github/workflows/cla.yml).

  python cla.py check   on `pull_request`: passes when everyone who wrote a commit has signed.
  python cla.py sign    on `issue_comment`: records the signing comment and re-runs the check.

`check` only reads: a pull request from a fork gets a read-only token, so it cannot comment. It
says what to do in its own log and summary, and the pull request form asks for the comment too.

`sign` can write. GitHub runs it from the default branch, it never fetches or runs anything
from the pull request, and it takes only names, ids and one exact sentence from the event.

Signatures: signatures/version1/cla.json on the `cla-signatures` branch, keyed by GitHub's
user id, because a user name can be changed and then taken by someone else.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

SENTENCE = "I have read the CLA Document and I hereby sign the CLA"
RECHECK = "recheck"
BRANCH = "cla-signatures"
PATH = "signatures/version1/cla.json"
WORKFLOW = "cla.yml"
# The maintainer, and bots whose changes carry no copyright of a person.
ALLOWED = ("cihanatak", "dependabot[bot]", "github-actions[bot]")
DOCUMENT = "https://github.com/cihanatak/BurnMeter/blob/main/.github/CLA.md"
MAX_COMMITS = 250          # GitHub lists no more than this for one pull request


class Api:
    def __init__(self, repo: str, token: str, base: str = "https://api.github.com"):
        self.base = f"{base}/repos/{repo}"
        self.token = token

    def __call__(self, method: str, path: str, body: dict | None = None):
        """(status, decoded JSON or None). An HTTP error is a status, not an exception."""
        req = urllib.request.Request(
            self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                     "User-Agent": "burnmeter-cla", **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            return e.code, None


def _need(status: int, what: str) -> None:
    if status >= 300:
        sys.exit(f"cla: GitHub answered {status} while {what}. Re-run this job; nothing was decided.")


def signatures(api) -> tuple[dict, str | None]:
    """(the signature file, its sha for writing it back)."""
    status, doc = api("GET", f"/contents/{PATH}?ref={BRANCH}")
    if status == 404:
        return {"signedContributors": []}, None
    _need(status, "reading the signatures")
    data = json.loads(base64.b64decode(doc["content"]))
    if not isinstance(data.get("signedContributors"), list):
        sys.exit(f"cla: {PATH} on {BRANCH} is not a signature file.")
    return data, doc["sha"]


def authors(api, pr: dict) -> tuple[dict[int, str], list[str]]:
    """Who has to have signed: ({user id: name} of the pull request's and every commit's
    author, commits whose e-mail belongs to no GitHub account)."""
    people = {pr["user"]["id"]: pr["user"]["login"]}
    unknown: list[str] = []
    seen = 0
    for page in range(1, MAX_COMMITS // 100 + 2):
        status, commits = api("GET", f"/pulls/{pr['number']}/commits?per_page=100&page={page}")
        _need(status, "listing the commits")
        for c in commits:
            seen += 1
            who = c.get("author")
            if who and who.get("id"):
                people[who["id"]] = who["login"]
            else:
                unknown.append(c["sha"][:7])
        if len(commits) < 100:
            break
    if (pr.get("commits") or 0) > seen:
        unknown.append(f"{pr['commits'] - seen} more commits that GitHub does not list")
    return people, unknown


def missing(people: dict[int, str], data: dict, allowed=ALLOWED) -> list[str]:
    signed = {s.get("id") for s in data["signedContributors"]}
    return sorted(name for uid, name in people.items() if uid not in signed and name not in allowed)


def explain(names: list[str], unknown: list[str]) -> str:
    out = ["### Contributor License Agreement", ""]
    if names:
        out += [f"Not signed yet: {', '.join('@' + n for n in names)}", "",
                f"Please read the [agreement]({DOCUMENT}). You keep the copyright in your work. To sign, post this "
                "exact comment on the pull request:", "", "```", SENTENCE, "```", "",
                "You sign once. This check then runs again by itself; if it doesn't, comment `recheck`."]
    if unknown:
        out += ["", f"These commits have no GitHub account behind their e-mail address: {', '.join(unknown)}. Add the "
                "address to your account (Settings, Emails) or change the commits' author, then comment `recheck`."]
    return "\n".join(out)


def check(event: dict, api, allowed=ALLOWED, summary: str | None = None) -> int:
    people, unknown = authors(api, event["pull_request"])
    names = missing(people, signatures(api)[0], allowed)
    if not names and not unknown:
        print(f"cla: signed or exempt: {', '.join(sorted(people.values()))}")
        return 0
    text = explain(names, unknown)
    print(text)
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    print("::error title=CLA not signed::" + (f"Comment on this pull request: {SENTENCE}" if names
                                              else "A commit's e-mail address belongs to no GitHub account"))
    return 1


def record(api, user: dict, event: dict, tries: int = 5) -> bool:
    """Add the signature; False when it was there already. A signature written by another run
    in between makes GitHub refuse ours (409): read again and retry."""
    for _ in range(tries):
        data, sha = signatures(api)
        if any(s.get("id") == user["id"] for s in data["signedContributors"]):
            return False
        data["signedContributors"].append({
            "name": user["login"], "id": user["id"], "comment_id": event["comment"]["id"],
            "created_at": event["comment"]["created_at"], "repoId": event["repository"]["id"],
            "pullRequestNo": event["issue"]["number"]})
        body = {"message": f"CLA signed by {user['login']} in #{event['issue']['number']}", "branch": BRANCH,
                "content": base64.b64encode((json.dumps(data, indent=2) + "\n").encode()).decode()}
        status, _doc = api("PUT", f"/contents/{PATH}", {**body, **({"sha": sha} if sha else {})})
        if status in (409, 422):
            time.sleep(1)
            continue
        _need(status, "saving the signature")
        return True
    sys.exit("cla: the signature could not be saved. Comment `recheck` or sign again.")


def rerun(api, head: str, tries: int = 24, pause: float = 5) -> str:
    """Run the newest check of this commit again; says what happened."""
    for _ in range(tries):
        status, found = api("GET", f"/actions/workflows/{WORKFLOW}/runs?event=pull_request&head_sha={head}&per_page=1")
        _need(status, "looking for the check")
        run = (found["workflow_runs"] or [None])[0]
        if run is None:
            return "no check has run for this commit yet"
        if run["conclusion"] == "action_required":
            return "the check waits for the maintainer's approval and will then see the signature"
        if run["status"] == "completed":
            if run["conclusion"] == "success":
                return "the check has passed already"
            status, _doc = api("POST", f"/actions/runs/{run['id']}/rerun")
            _need(status, "starting the check again")
            return "the check runs again"
        time.sleep(pause)
    return "the check is still running; comment `recheck` when it is done"


def sign(event: dict, api, allowed=ALLOWED) -> int:
    said = " ".join((event["comment"]["body"] or "").split())
    if "pull_request" not in event["issue"] or said not in (SENTENCE, RECHECK):
        print("cla: nothing to do")
        return 0
    status, pr = api("GET", f"/pulls/{event['issue']['number']}")
    _need(status, "reading the pull request")
    user = event["comment"]["user"]
    if said == SENTENCE:
        people, _unknown = authors(api, pr)
        if user["id"] not in people:
            print("cla: only someone with a commit in this pull request signs here")
            return 0
        if user["login"] in allowed:
            print("cla: no signature needed")
        else:
            print("cla: signature saved" if record(api, user, event) else "cla: signed before")
    print("cla: " + rerun(api, pr["head"]["sha"]))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("check", "sign"):
        sys.exit(__doc__)
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        event = json.load(f)
    api = Api(os.environ["GITHUB_REPOSITORY"], os.environ.get("GITHUB_TOKEN", ""))
    if argv[1] == "check":
        return check(event, api, summary=os.environ.get("GITHUB_STEP_SUMMARY"))
    return sign(event, api)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
